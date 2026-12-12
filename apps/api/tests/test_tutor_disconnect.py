import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect
from starlette.types import Message, Scope, Send

from app.backend import TextDelta, ToolCall
from app.db import Database
from app.fake import FakeBackend, Step
from app.main import app
from app.services.tutor import TutorService, TutorStream


@pytest.fixture()
async def classroom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[int, Database, FakeBackend, TutorService]]:
    monkeypatch.setenv("APP_MODE", "fake")
    monkeypatch.setenv("CLASSROOM_DB", str(tmp_path / "disconnect.db"))
    async with app.router.lifespan_context(app):
        db: Database = app.state.db
        course_id = db.create_course()
        with db.transaction() as con:
            cursor = con.execute(
                "INSERT INTO nodes(course_id,key,position,title,goal,kind,why,keywords_json) "
                "VALUES (?, 'disconnect-test', 0, '测试节点', '验证断连', '概念', '测试', '[]')",
                (course_id,),
            )
            assert cursor.lastrowid is not None
            node_id = cursor.lastrowid
        yield node_id, db, app.state.backend, app.state.tutor


@pytest.fixture()
def body_started(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    started = asyncio.Event()
    original = StreamingResponse.stream_response

    async def observe(response: StreamingResponse, send: Send) -> None:
        iterator = response.body_iterator

        async def observed_body() -> AsyncIterator[Any]:
            started.set()
            async for chunk in iterator:
                yield chunk

        response.body_iterator = observed_body()
        await original(response, send)

    monkeypatch.setattr(StreamingResponse, "stream_response", observe)
    return started


async def request(
    node_id: int,
    send: Send,
    *,
    spec_version: str = "2.4",
    disconnect: asyncio.Event | None = None,
) -> None:
    path = f"/api/nodes/{node_id}/ask"
    body = json.dumps({"text": "断连问题"}).encode()
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"test"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
        "server": ("test", 80),
        "client": ("127.0.0.1", 12345),
    }
    received = False

    async def receive() -> Message:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": body, "more_body": False}
        if disconnect is not None:
            await disconnect.wait()
            return {"type": "http.disconnect"}
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    await app(scope, receive, send)


async def assert_closed_and_retry(
    classroom: tuple[int, Database, FakeBackend, TutorService],
    paused: Step,
    stream: TutorStream,
    *,
    model_started: bool = True,
    expected_calls: int = 1,
    expected_content: str = "",
    has_sources: bool = False,
) -> None:
    node_id, db, backend, tutor = classroom
    tasks = list(tutor._tasks)
    await asyncio.wait_for(asyncio.gather(*tasks), 5)
    assert all(task.done() for task in tasks)
    assert not tutor._tasks
    assert not tutor.active(node_id)
    assert not any(
        task.get_name().startswith("tutor-answer-") for task in asyncio.all_tasks()
    )
    assert stream.disconnected
    assert stream.events.empty()  # No events are queued after the consumer disappears.
    assert paused.cancelled.is_set() is model_started
    assert len(backend.calls) == (expected_calls if model_started else 0)
    # Database.all uses a separate SQLite connection, after the independent task exits.
    rows = db.all("SELECT * FROM messages WHERE node_id=? ORDER BY id", (node_id,))
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[1]["content"] == expected_content
    assert rows[1]["error"] == "页面已关闭"
    assert bool(json.loads(rows[1]["links_json"])) is has_sources
    if not has_sources:
        assert json.loads(rows[1]["links_json"]) == []

    backend.steps.clear()
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_final", value=[TextDelta("下一次正常回答")])
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    await asyncio.wait_for(request(node_id, send), 5)
    assert sent[0]["type"] == "http.response.start" and sent[0]["status"] == 200
    body = b"".join(message.get("body", b"") for message in sent).decode()
    assert body.count("event: done") == 1 and "event: error" not in body
    rows = db.all("SELECT * FROM messages WHERE node_id=? ORDER BY id", (node_id,))
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert rows[-1]["content"] == "下一次正常回答" and rows[-1]["error"] is None
    assert f'"message_id": {rows[-1]["id"]}' in body
    assert not tutor.active(node_id) and not tutor._tasks


async def test_response_start_oserror_before_body_cancels_model_and_releases_node(
    classroom: tuple[int, Database, FakeBackend, TutorService], body_started: asyncio.Event
) -> None:
    node_id, _, backend, tutor = classroom
    paused = backend.plan("tutor_prepare", pause=True)
    streams: list[TutorStream] = []

    async def send(message: Message) -> None:
        assert message["type"] == "http.response.start"
        await asyncio.wait_for(paused.entered.wait(), 5)
        streams.extend(tutor._tasks.values())
        assert not body_started.is_set()
        # The first answer is still in flight, so a concurrent question is rejected.
        rejected: list[Message] = []

        async def send_rejected(message: Message) -> None:
            rejected.append(message)

        await request(node_id, send_rejected)
        assert rejected[0]["status"] == 409
        raise OSError("disconnected before response headers")

    with pytest.raises(ClientDisconnect):
        await asyncio.wait_for(request(node_id, send), 5)
    assert not body_started.is_set()
    assert len(streams) == 1
    await assert_closed_and_retry(classroom, paused, streams[0])


async def test_disconnect_while_response_start_waits_cancels_model_and_releases_node(
    classroom: tuple[int, Database, FakeBackend, TutorService], body_started: asyncio.Event
) -> None:
    node_id, _, backend, tutor = classroom
    paused = backend.plan("tutor_prepare", pause=True)
    disconnected = asyncio.Event()
    start_cancelled = asyncio.Event()
    streams: list[TutorStream] = []

    async def send(message: Message) -> None:
        assert message["type"] == "http.response.start"
        await paused.entered.wait()
        streams.extend(tutor._tasks.values())
        assert not body_started.is_set()
        disconnected.set()
        try:
            await asyncio.Event().wait()
        finally:
            start_cancelled.set()

    await asyncio.wait_for(request(node_id, send, spec_version="2.0", disconnect=disconnected), 5)
    assert start_cancelled.is_set() and not body_started.is_set()
    assert len(streams) == 1
    await assert_closed_and_retry(classroom, paused, streams[0])


async def test_request_cancelled_during_response_start_still_finishes_answer(
    classroom: tuple[int, Database, FakeBackend, TutorService], body_started: asyncio.Event
) -> None:
    node_id, _, backend, tutor = classroom
    paused = backend.plan("tutor_prepare", pause=True)
    start_entered = asyncio.Event()
    streams: list[TutorStream] = []

    async def send(message: Message) -> None:
        assert message["type"] == "http.response.start"
        await paused.entered.wait()
        streams.extend(tutor._tasks.values())
        start_entered.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(request(node_id, send))
    await asyncio.wait_for(start_entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not body_started.is_set()
    await assert_closed_and_retry(classroom, paused, streams[0])


async def test_disconnect_before_producer_first_step_still_saves_answer(
    classroom: tuple[int, Database, FakeBackend, TutorService], body_started: asyncio.Event
) -> None:
    node_id, _, backend, tutor = classroom
    paused = backend.plan("tutor_prepare", pause=True)
    streams: list[TutorStream] = []

    async def send(message: Message) -> None:
        assert message["type"] == "http.response.start"
        streams.extend(tutor._tasks.values())
        assert not paused.entered.is_set()
        raise OSError("immediate header failure")

    with pytest.raises(ClientDisconnect):
        await request(node_id, send)
    assert not body_started.is_set()
    await assert_closed_and_retry(classroom, paused, streams[0], model_started=False)


@pytest.mark.parametrize("spec_version", ["2.4", "2.0"])
async def test_response_body_disconnect_saves_partial_with_sources_and_releases_node(
    classroom: tuple[int, Database, FakeBackend, TutorService],
    body_started: asyncio.Event,
    spec_version: str,
) -> None:
    node_id, _, backend, tutor = classroom
    paused = Step(pause=True)
    backend.plan("tutor_prepare", value=[ToolCall("search", "web_search", '{"query":"test"}')])
    backend.plan("tutor_prepare", value=[])
    backend.plan("tutor_final", value=[TextDelta("部分回答"), paused])
    disconnected = asyncio.Event()
    body_sends: list[Message] = []
    streams: list[TutorStream] = []

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            return
        body_sends.append(message)
        assert b"event: delta" in message["body"]
        await paused.entered.wait()
        streams.extend(tutor._tasks.values())
        if spec_version == "2.4":
            raise OSError("disconnected during body send")
        disconnected.set()
        await asyncio.Event().wait()

    call = request(node_id, send, spec_version=spec_version, disconnect=disconnected)
    if spec_version == "2.4":
        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(call, 5)
    else:
        await asyncio.wait_for(call, 5)
    assert body_started.is_set() and len(body_sends) == 1
    await assert_closed_and_retry(
        classroom,
        paused,
        streams[0],
        expected_calls=4,
        expected_content="部分回答",
        has_sources=True,
    )
