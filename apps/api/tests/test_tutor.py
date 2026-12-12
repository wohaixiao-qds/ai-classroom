import asyncio
import contextlib
import json
import threading
import time
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from app.backend import LLMError, LLMTruncatedError, SearchError, TextDelta, ToolCall
from app.db import Database, dumps
from app.fake import FakeBackend, Step
from app.schemas import Link
from app.services.tutor import TutorService


def _ready_node(client: TestClient) -> int:
    course = client.post("/api/courses").json()
    cid = course["id"]
    for text in ("我想学 Python", "做项目"):
        client.post(f"/api/courses/{cid}/chat", json={"text": text})
    node_id = int(client.post(f"/api/courses/{cid}/route").json()["nodes"][0]["id"])
    client.post(f"/api/nodes/{node_id}/generate")
    for _ in range(100):
        if client.get(f"/api/nodes/{node_id}").json()["status"] == "ready":
            return node_id
        time.sleep(0.01)
    raise AssertionError("node did not become ready")


def test_tutor_events_are_terminal_and_saved(client: Any) -> None:
    node_id = _ready_node(client)
    response = client.post(f"/api/nodes/{node_id}/ask", json={"text": "讲一下"})
    assert response.status_code == 200
    assert "event: delta" in response.text
    assert "event: done" in response.text
    messages = client.get(f"/api/nodes/{node_id}/messages").json()
    assert messages[-1]["role"] == "assistant" and messages[-1]["error"] is None


def _make_tutor(client: TestClient) -> tuple[int, Database, FakeBackend, TutorService]:
    app_state = cast(Any, client.app).state
    db = app_state.db
    backend = app_state.backend
    assert isinstance(backend, FakeBackend)
    course_id = db.create_course()
    with db.transaction() as con:
        cursor = con.execute(
            "INSERT INTO nodes(course_id,key,position,title,goal,kind,why,keywords_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (course_id, "tutor-test", 0, "测试节点", "验证答疑", "概念", "测试", "[]"),
        )
        assert cursor.lastrowid is not None
        node_id = cursor.lastrowid
    return node_id, db, backend, app_state.tutor


def _set_tutor_reply(backend: FakeBackend, text: str | list[Any]) -> None:
    backend.plan("tutor_prepare", value=[TextDelta("隐藏的准备过程")])
    pieces = [TextDelta(text)] if isinstance(text, str) else text
    backend.plan("tutor_final", value=pieces)


def test_done_is_not_emitted_until_answer_transaction_commits(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    backend.plan(
        "tutor_prepare",
        value=[
            TextDelta("隐藏的准备过程"),
            ToolCall("search-1", "web_search", '{"query":"test"}'),
        ],
    )
    backend.plan("tutor_final", value=[TextDelta("完整回答"), TextDelta("后半段")])
    inserted = threading.Event()
    release_commit = threading.Event()

    def blocked_save(
        target_id: int,
        course_id: int,
        key: str,
        content: str,
        error: str | None,
        links: list[Link],
    ) -> int:
        with db.transaction() as con:
            assert con.execute(
                "SELECT 1 FROM nodes WHERE id=? AND key=?", (target_id, key)
            ).fetchone()
            cursor = con.execute(
                "INSERT INTO messages(course_id,node_id,role,content,links_json,error) "
                "VALUES (?,?, 'assistant',?,?,?)",
                (
                    course_id,
                    target_id,
                    content,
                    dumps([link.model_dump() for link in links]),
                    error,
                ),
            )
            assert cursor.lastrowid is not None
            inserted.set()
            if not release_commit.wait(timeout=5):
                raise TimeoutError("test commit barrier timed out")
            return cursor.lastrowid

    monkeypatch.setattr(tutor, "_save", blocked_save)
    seen: list[dict[str, Any]] = []

    async def consume() -> None:
        async for event in tutor.ask(node_id, "问题"):
            seen.append(event)
            if event["type"] == "done":
                row = db.one("SELECT * FROM messages WHERE id=?", (event["message_id"],))
                assert row["content"] == "完整回答后半段"
                assert row["error"] is None
            if event["type"] == "links":
                row = db.one(
                    "SELECT * FROM messages WHERE node_id=? AND role='assistant' "
                    "ORDER BY id DESC LIMIT 1",
                    (node_id,),
                )
                assert json.loads(row["links_json"]) == event["links"]

    async def run() -> None:
        task = asyncio.create_task(consume())
        assert await asyncio.to_thread(inserted.wait, 5)
        assert not task.done()
        assert (
            db.all("SELECT id FROM messages WHERE node_id=? AND role='assistant'", (node_id,)) == []
        )
        assert not any(event["type"] == "done" for event in seen)
        release_commit.set()
        await task

    try:
        asyncio.run(run())
    finally:
        release_commit.set()
    assert [event["type"] for event in seen] == ["delta", "delta", "links", "done"]
    assert "隐藏的准备过程" not in "".join(
        event.get("text", "") for event in seen if event["type"] == "delta"
    )
    done = seen[-1]
    saved = db.one("SELECT * FROM messages WHERE id=?", (done["message_id"],))
    assert saved["content"] == "完整回答后半段"
    assert saved["error"] is None
    assert json.loads(saved["links_json"]) == seen[-2]["links"]


def test_save_failure_sends_error_and_clears_active_state(client: Any) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    _set_tutor_reply(backend, "will fail to save")
    with db.transaction() as con:
        con.execute(
            "CREATE TRIGGER fail_answer BEFORE INSERT ON messages "
            "WHEN NEW.role='assistant' AND NEW.node_id IS NOT NULL "
            "AND NEW.content='will fail to save' "
            "BEGIN SELECT RAISE(ABORT,'test insert failure'); END"
        )

    async def collect(question: str) -> list[dict[str, Any]]:
        return [event async for event in tutor.ask(node_id, question)]

    events = asyncio.run(collect("第一次"))
    assert [event["type"] for event in events] == ["delta", "error"]
    assert "回答没有保存成功" in events[-1]["message"]
    assert not any(event["type"] == "done" for event in events)
    assert db.all("SELECT * FROM messages WHERE node_id=? AND role='assistant'", (node_id,)) == []
    assert db.all("SELECT * FROM messages WHERE node_id=? AND role='user'", (node_id,))
    assert not tutor.active(node_id)
    with db.transaction() as con:
        con.execute("DROP TRIGGER fail_answer")
    _set_tutor_reply(backend, "second answer")
    next_events = asyncio.run(collect("第二次"))
    assert next_events[-1]["type"] == "done"
    assert not tutor.active(node_id)


@pytest.mark.parametrize(
    ("pieces", "expected_content"),
    [
        ([TextDelta("partial"), RuntimeError("连接中断")], "partial"),
        ([LLMTruncatedError("length"), LLMTruncatedError("length")], ""),
    ],
)
def test_error_is_emitted_only_after_incomplete_answer_is_saved(
    client: Any, pieces: list[Any], expected_content: str
) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_final", value=pieces)
    backend.plan("tutor_final", value=[LLMTruncatedError("length")])

    async def run() -> list[dict[str, Any]]:
        events = [event async for event in tutor.ask(node_id, "问题")]
        if events[-1]["type"] == "error":
            rows = db.all(
                "SELECT * FROM messages WHERE node_id=? AND role='assistant' ORDER BY id",
                (node_id,),
            )
            assert len(rows) == 1
            assert rows[0]["content"] == expected_content
            assert rows[0]["error"]
        return events

    events = asyncio.run(run())
    assert events[-1]["type"] == "error"
    assert not any(event["type"] == "done" for event in events)
    assert not tutor.active(node_id)


def test_error_terminal_waits_for_incomplete_answer_commit(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_final", value=[TextDelta("部分回答"), RuntimeError("连接中断")])
    inserted = threading.Event()
    release_commit = threading.Event()

    def blocked_save(
        target_id: int,
        course_id: int,
        key: str,
        content: str,
        error: str | None,
        links: list[Link],
    ) -> int:
        with db.transaction() as con:
            assert con.execute(
                "SELECT 1 FROM nodes WHERE id=? AND key=?", (target_id, key)
            ).fetchone()
            cursor = con.execute(
                "INSERT INTO messages(course_id,node_id,role,content,links_json,error) "
                "VALUES (?,?, 'assistant',?,?,?)",
                (course_id, target_id, content, "[]", error),
            )
            assert cursor.lastrowid is not None
            inserted.set()
            if not release_commit.wait(timeout=5):
                raise TimeoutError("test commit barrier timed out")
            return cursor.lastrowid

    monkeypatch.setattr(tutor, "_save", blocked_save)
    seen: list[dict[str, Any]] = []

    async def consume() -> None:
        async for event in tutor.ask(node_id, "问题"):
            seen.append(event)
            if event["type"] == "error":
                row = db.one(
                    "SELECT * FROM messages WHERE node_id=? AND role='assistant' "
                    "ORDER BY id DESC LIMIT 1",
                    (node_id,),
                )
                assert row["content"] == "部分回答"
                assert row["error"]

    async def run() -> None:
        task = asyncio.create_task(consume())
        assert await asyncio.to_thread(inserted.wait, 5)
        assert not task.done()
        assert (
            db.all("SELECT id FROM messages WHERE node_id=? AND role='assistant'", (node_id,)) == []
        )
        assert not any(event["type"] in ("done", "error") for event in seen)
        release_commit.set()
        await task

    try:
        asyncio.run(run())
    finally:
        release_commit.set()
    assert [event["type"] for event in seen] == ["delta", "error"]
    assert not tutor.active(node_id)


@pytest.mark.parametrize("delete", [True, False], ids=["deleted", "key-changed"])
def test_removed_node_discards_answer_and_emits_error(client: Any, delete: bool) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    gate = Step(value=None, pause=True)
    _set_tutor_reply(backend, [gate, TextDelta("not saved")])

    async def run() -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []

        async def consume() -> None:
            async for event in tutor.ask(node_id, "问题"):
                events.append(event)

        task = asyncio.create_task(consume())
        await gate.entered.wait()
        with db.transaction() as con:
            if delete:
                con.execute("DELETE FROM nodes WHERE id=?", (node_id,))
            else:
                con.execute("UPDATE nodes SET key='replacement' WHERE id=?", (node_id,))
        gate.release.set()
        await task
        return events

    events = asyncio.run(run())
    assert [event["type"] for event in events] == ["delta", "error"]
    assert "已经被删掉" in events[-1]["message"]
    assert db.all("SELECT * FROM messages WHERE node_id=? AND role='assistant'", (node_id,)) == []
    if delete:
        assert db.all("SELECT * FROM messages WHERE node_id=?", (node_id,)) == []
    assert not tutor.active(node_id)


@pytest.mark.parametrize("include_text", [False, True])
def test_page_disconnect_saves_empty_or_partial_answer(
    include_text: bool, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    paused = Step(value=None, pause=True)
    final_events = ([TextDelta("partial answer")] if include_text else []) + [paused]
    backend.plan("tutor_prepare", value=[ToolCall("search", "web_search", '{"query":"test"}')])
    backend.plan("tutor_prepare", value=[TextDelta("NO_SEARCH")])
    backend.plan("tutor_final", value=final_events)
    saved = threading.Event()
    original_save = tutor._save

    def observe_save(*args: Any, **kwargs: Any) -> int:
        row_id = original_save(*args, **kwargs)
        saved.set()
        return row_id

    monkeypatch.setattr(tutor, "_save", observe_save)

    async def run() -> None:
        stream = tutor.ask(node_id, "disconnect")
        next_event = asyncio.create_task(stream.__anext__())
        if include_text:
            delta = await next_event
            assert delta["type"] == "delta"
            next_event = asyncio.create_task(stream.__anext__())
        await paused.entered.wait()
        next_event.cancel()
        with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
            await next_event
        await stream.aclose()
        assert await asyncio.to_thread(saved.wait, 5)

    asyncio.run(run())
    answer = db.one(
        "SELECT * FROM messages WHERE node_id=? AND role='assistant' ORDER BY id DESC LIMIT 1",
        (node_id,),
    )
    assert answer["error"] == "页面已关闭"
    assert answer["content"] == ("partial answer" if include_text else "")
    assert bool(json.loads(answer["links_json"])) is include_text
    assert paused.cancelled.is_set()
    assert not tutor.active(node_id)


def test_service_shutdown_saves_restart_reason(client: Any) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    paused = Step(value=None, pause=True)
    _set_tutor_reply(backend, [TextDelta("partial before restart"), paused])

    async def run() -> None:
        stream = tutor.ask(node_id, "question")
        next_event = asyncio.create_task(stream.__anext__())
        first = await next_event
        assert first["type"] == "delta"
        next_event = asyncio.create_task(stream.__anext__())
        await paused.entered.wait()
        await tutor.close()
        next_event.cancel()
        with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
            await next_event
        await stream.aclose()

    asyncio.run(run())
    answer = db.one(
        "SELECT * FROM messages WHERE node_id=? AND role='assistant' ORDER BY id DESC LIMIT 1",
        (node_id,),
    )
    assert answer["content"] == "partial before restart"
    assert answer["error"] == "服务重启，这条提问没有得到回答"
    assert not tutor.active(node_id)


@pytest.mark.parametrize("prepared_text", ["NO_SEARCH", "这是一段准备轮的完整回答"])
def test_preparation_text_is_always_hidden(client: Any, prepared_text: str) -> None:
    node_id, _, backend, tutor = _make_tutor(client)
    backend.plan("tutor_prepare", value=[TextDelta(prepared_text)])
    backend.plan("tutor_final", value=[TextDelta("最终回答")])

    async def run() -> list[dict[str, Any]]:
        return [event async for event in tutor.ask(node_id, "问题")]

    events = asyncio.run(run())
    assert [event["type"] for event in events] == ["delta", "done"]
    assert events[0]["text"] == "最终回答"
    assert not any(call["kind"] == "search" for call in backend.calls)


def test_two_searches_are_merged_and_only_first_call_in_each_round_executes(client: Any) -> None:
    node_id, _, backend, tutor = _make_tutor(client)
    for index in range(2):
        backend.plan(
            "tutor_prepare",
            value=[
                TextDelta("隐藏文字"),
                ToolCall(f"call-{index}", "web_search", f'{{"query":"query-{index}"}}'),
                ToolCall(f"ignored-{index}", "web_search", '{"query":"ignored"}'),
            ],
        )
    backend.plan("tutor_final", value=[TextDelta("按来源回答[1]")])

    async def run() -> list[dict[str, Any]]:
        return [event async for event in tutor.ask(node_id, "问题")]

    events = asyncio.run(run())
    searches = [call for call in backend.calls if call["kind"] == "search"]
    assert len(searches) == 2
    assert searches[0]["query"] == "query-0" and searches[1]["query"] == "query-1"
    links = events[-2]["links"]
    assert [link["n"] for link in links] == list(range(1, len(links) + 1))
    assert len({link["url"] for link in links}) == len(links)
    final = [call for call in backend.calls if call["kind"] == "tutor_final"][0]
    assert final["tools"] is None
    records = [message for message in final["messages"] if message.get("tool_calls")]
    results = [message for message in final["messages"] if message["role"] == "tool"]
    assert [message["tool_calls"][0]["id"] for message in records] == [
        message["tool_call_id"] for message in results
    ]
    assert all(len(message["tool_calls"]) == 1 for message in records)


@pytest.mark.parametrize(
    "call", [ToolCall("bad-name", "unknown", "{}"), ToolCall("bad-json", "web_search", "{")]
)
def test_invalid_tool_calls_return_paired_error_without_search(client: Any, call: ToolCall) -> None:
    node_id, _, backend, tutor = _make_tutor(client)
    backend.plan("tutor_prepare", value=[call])
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_final", value=[TextDelta("工具不可用")])

    async def run() -> None:
        assert [event async for event in tutor.ask(node_id, "问题")][-1]["type"] == "done"

    asyncio.run(run())
    assert not any(item["kind"] == "search" for item in backend.calls)
    final = [item for item in backend.calls if item["kind"] == "tutor_final"][0]
    result = [message for message in final["messages"] if message["role"] == "tool"]
    assert len(result) == 1 and result[0]["tool_call_id"] == call.id
    assert "错误" in result[0]["content"] or "失败" in result[0]["content"]


def test_search_failure_is_given_to_final_model(client: Any) -> None:
    node_id, _, backend, tutor = _make_tutor(client)
    backend.plan("tutor_prepare", value=[ToolCall("id", "web_search", '{"query":"test"}')])
    backend.plan("tutor_prepare", value=[])
    backend.plan("search", value=SearchError("搜索不可用"))
    backend.plan("tutor_final", value=[TextDelta("这次没有查到")])

    async def run() -> None:
        assert [event async for event in tutor.ask(node_id, "问题")][-1]["type"] == "done"

    asyncio.run(run())
    final = [item for item in backend.calls if item["kind"] == "tutor_final"][0]
    assert any("搜索失败" in message.get("content", "") for message in final["messages"])


@pytest.mark.parametrize(
    "failure", [LLMTruncatedError("length"), LLMError("过滤"), LLMError("断流")]
)
def test_partial_failure_does_not_retry(client: Any, failure: Exception) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    _set_tutor_reply(backend, [TextDelta("部分"), failure])

    async def run() -> list[dict[str, Any]]:
        return [event async for event in tutor.ask(node_id, "问题")]

    events = asyncio.run(run())
    assert [event["type"] for event in events] == ["delta", "error"]
    assert sum(call["kind"] == "tutor_final" for call in backend.calls) == 1
    assert (
        db.messages(
            db.one("SELECT course_id FROM nodes WHERE id=?", (node_id,))["course_id"], node_id
        )[-1]["content"]
        == "部分"
    )


def test_length_before_text_retries_once_with_double_budget(client: Any) -> None:
    node_id, _, backend, tutor = _make_tutor(client)
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_final", value=[LLMTruncatedError("length")])
    backend.plan("tutor_final", value=[TextDelta("成功")])

    async def run() -> list[dict[str, Any]]:
        return [event async for event in tutor.ask(node_id, "问题")]

    events = asyncio.run(run())
    assert [event["type"] for event in events] == ["delta", "done"]
    final_calls = [call for call in backend.calls if call["kind"] == "tutor_final"]
    assert [call["max_tokens"] for call in final_calls] == [8192, 16384]


def test_history_uses_ids_excludes_incomplete_pairs_and_keeps_last_six(client: Any) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    course_id = db.one("SELECT course_id FROM nodes WHERE id=?", (node_id,))["course_id"]
    with db.transaction() as con:
        for index in range(8):
            for role, content in [("user", f"问{index}"), ("assistant", f"答{index}")]:
                con.execute(
                    "INSERT INTO messages(course_id,node_id,role,content,error,created_at) "
                    "VALUES (?,?,?,?,?, '2026-01-01 00:00:00')",
                    (
                        course_id,
                        node_id,
                        role,
                        content,
                        "没有写完" if index == 7 and role == "assistant" else None,
                    ),
                )
    _set_tutor_reply(backend, "本次回答")

    async def run() -> None:
        _ = [event async for event in tutor.ask(node_id, "新问题")]

    asyncio.run(run())
    final = [call for call in backend.calls if call["kind"] == "tutor_final"][0]
    history = [
        message["content"]
        for message in final["messages"]
        if message["role"] in ("user", "assistant")
    ][:-1]
    assert history == [value for index in range(1, 7) for value in (f"问{index}", f"答{index}")]


@pytest.mark.parametrize("failure", [False, True], ids=["complete", "failed"])
def test_disconnect_during_save_preserves_actual_completed_result(
    client: Any, monkeypatch: pytest.MonkeyPatch, failure: bool
) -> None:
    node_id, db, backend, tutor = _make_tutor(client)
    _set_tutor_reply(
        backend,
        [TextDelta("已经完整结束"), LLMError("模型实际失败")] if failure else "已经完整结束",
    )
    reached_save = threading.Event()
    release_save = threading.Event()
    saved = threading.Event()
    original_save = tutor._save

    def blocked_save(*args: Any, **kwargs: Any) -> int:
        reached_save.set()
        assert release_save.wait(5)
        result = original_save(*args, **kwargs)
        saved.set()
        return result

    monkeypatch.setattr(tutor, "_save", blocked_save)

    async def run() -> None:
        stream = tutor.ask(node_id, "问题")
        assert (await anext(stream))["type"] == "delta"
        assert await asyncio.to_thread(reached_save.wait, 5)
        await stream.aclose()
        release_save.set()
        assert await asyncio.to_thread(saved.wait, 5)
        await asyncio.gather(*tutor._tasks)

    try:
        asyncio.run(run())
    finally:
        release_save.set()
    answer = db.messages(
        db.one("SELECT course_id FROM nodes WHERE id=?", (node_id,))["course_id"], node_id
    )[-1]
    assert answer["content"] == "已经完整结束"
    assert answer["error"] == ("模型实际失败" if failure else None)
    assert not tutor.active(node_id)


def test_shutdown_before_producer_starts_still_saves_restart_reason(client: Any) -> None:
    node_id, db, backend, tutor = _make_tutor(client)

    async def run() -> None:
        stream = tutor.ask(node_id, "服务退出前的问题")
        assert not backend.calls
        await tutor.close()
        assert stream.disconnected
        assert not tutor._tasks and not tutor.active(node_id)

    asyncio.run(run())
    answer = db.all("SELECT * FROM messages WHERE node_id=? ORDER BY id", (node_id,))[-1]
    assert answer["role"] == "assistant" and answer["content"] == ""
    assert answer["error"] == "服务重启，这条提问没有得到回答"
    assert json.loads(answer["links_json"]) == []
