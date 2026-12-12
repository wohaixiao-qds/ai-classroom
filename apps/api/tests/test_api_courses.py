from typing import Any

from pydantic import SecretStr

from app.config import Settings
from app.llm import RealBackend
from app.schemas import Draft, DraftItem


def test_course_endpoints_and_missing_model(client: Any) -> None:
    health = client.get("/api/health").json()
    assert health["mode"] == "fake"
    course = client.post("/api/courses").json()
    assert course["route_version"] == 0
    assert client.get("/api/courses").status_code == 200
    assert client.get(f"/api/courses/{course['id']}").status_code == 200
    assert client.get(f"/api/courses/{course['id']}/messages").json()


def test_model_backed_endpoints_return_503_when_configuration_is_missing(client: Any) -> None:
    backend = RealBackend(
        Settings(llm_base_url="", llm_api_key=SecretStr(""), llm_model="")
    )
    client.app.state.intent.backend = backend
    client.app.state.route.backend = backend
    client.app.state.generation.backend = backend
    course = client.post("/api/courses").json()
    course_id = course["id"]
    draft = Draft(topic=DraftItem(value="模型缺配置测试", origin="user"))
    with client.app.state.db.transaction() as con:
        con.execute(
            "UPDATE courses SET draft_json=? WHERE id=?",
            (draft.model_dump_json(), course_id),
        )
    chat = client.post(f"/api/courses/{course_id}/chat", json={"text": "继续"})
    route = client.post(f"/api/courses/{course_id}/route")
    assert chat.status_code == route.status_code == 503
    assert "LLM_BASE_URL" in chat.json()["detail"]
