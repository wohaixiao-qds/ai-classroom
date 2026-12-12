import asyncio
import json
from typing import Any

from app.backend import LLMError


def test_intent_chat_and_route_gate(client: Any) -> None:
    course = client.post("/api/courses").json()
    cid = course["id"]
    first = client.post(f"/api/courses/{cid}/chat", json={"text": "我想学 Python"})
    assert first.status_code == 200
    assert first.json()["draft"]["topic"]["value"]
    second = client.post(f"/api/courses/{cid}/chat", json={"text": "做一个小项目"})
    assert second.json()["ready"] is True
    assert client.post(f"/api/courses/{cid}/route").status_code == 200
    assert client.post(f"/api/courses/{cid}/route").status_code == 409


def test_intent_concurrent_request_is_rejected(client: Any) -> None:
    service = client.app.state.intent
    step = service.backend.plan("intent", pause=True)
    cid = client.post("/api/courses").json()["id"]

    async def run() -> None:
        first = asyncio.create_task(service.chat(cid, "我想学测试"))
        await service.backend.steps["intent"][0].entered.wait()
        try:
            await service.chat(cid, "第二句")
        except ValueError as exc:
            assert "上一句" in str(exc)
        step.release.set()
        await first

    asyncio.run(run())


def test_fifth_question_shows_confirmation_and_sixth_is_replaced_by_fixed_reply(
    client: Any,
) -> None:
    course = client.post("/api/courses").json()
    course_id = course["id"]
    first = client.post(f"/api/courses/{course_id}/chat", json={"text": "我想学 Python"})
    assert first.status_code == 200
    backend = client.app.state.backend
    saved_draft = first.json()["draft"]
    planned = {
        "reply": "还有一个问题？",
        "asked": True,
        "ready": False,
        "draft": saved_draft,
    }
    for question_number in range(2, 6):
        backend.plan("intent", value=planned)
        response = client.post(
            f"/api/courses/{course_id}/chat", json={"text": f"补充回答 {question_number}"}
        )
        assert response.status_code == 200
        if question_number == 5:
            assert response.json()["ask_count"] == 5
            assert response.json()["ready"] is True
            assert response.json()["reply"] == "还有一个问题？"
    backend.plan("intent", value=planned)
    last = client.post(f"/api/courses/{course_id}/chat", json={"text": "再补充一句"})
    assert last.status_code == 200
    assert last.json()["ask_count"] == 5
    assert last.json()["ready"] is True
    assert last.json()["reply"].startswith("能问的我都问过了")
    messages = client.get(f"/api/courses/{course_id}/messages").json()
    assert messages[-1]["content"] == last.json()["reply"]


def test_intent_model_failure_does_not_save_question_or_draft(client: Any) -> None:
    course = client.post("/api/courses").json()
    course_id = course["id"]
    before_messages = client.get(f"/api/courses/{course_id}/messages").json()
    backend = client.app.state.backend
    backend.plan("intent", value=LLMError("test failure"))
    before_draft = client.get(f"/api/courses/{course_id}").json()
    response = client.post(f"/api/courses/{course_id}/chat", json={"text": "我想学测试"})
    assert response.status_code == 502
    after = client.get(f"/api/courses/{course_id}").json()
    assert client.get(f"/api/courses/{course_id}/messages").json() == before_messages
    assert after["draft"] == before_draft["draft"]
    assert after["ask_count"] == before_draft["ask_count"]
    calls = backend.calls
    payload = json.loads(calls[-1]["user"])
    assert payload["history"] == before_messages
    assert payload["remaining_questions"] == 5
