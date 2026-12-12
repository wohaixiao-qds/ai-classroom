import asyncio
import json
from typing import Any

from app.backend import TextDelta, ToolCall
from app.fake import FakeBackend
from app.schemas import Draft, FetchedPage, IntentOutput, Knowledge, RouteOutput
from app.services.deck import split_slides


def test_fake_backend_covers_every_call_type() -> None:
    backend = FakeBackend()
    intent = asyncio.run(
        backend.complete_json(
            kind="intent",
            system="",
            user=json.dumps({"text": "Python", "history": [], "draft": Draft().model_dump()}),
            schema=IntentOutput,
        )
    )
    route = asyncio.run(
        backend.complete_json(kind="route", system="", user="{}", schema=RouteOutput)
    )
    knowledge = asyncio.run(
        backend.complete_json(
            kind="knowledge", system="", user="{}", schema=Knowledge
        )
    )
    slides = asyncio.run(backend.complete_text(kind="slides", system="", user="{}"))

    async def collect() -> tuple[list[Any], list[Any], FetchedPage]:
        events = [
            event
            async for event in backend.stream_text(
                kind="tutor_prepare", system="", messages=[], tools=[{}]
            )
        ]
        answer = [
            event
            async for event in backend.stream_text(
                kind="tutor_final", system="", messages=[{"role": "user", "content": "?"}]
            )
        ]
        hits = await backend.search("query", count=2)
        page = await backend.fetch_page(hits[0].url)
        return events, answer, page

    events, answer, page = asyncio.run(collect())
    assert intent.reply and route.nodes and knowledge.concepts and knowledge.practices
    assert len(split_slides(slides)) >= 6
    assert isinstance(events[0], TextDelta) and any(isinstance(event, ToolCall) for event in events)
    assert answer and isinstance(answer[0], TextDelta)
    assert page.status == "ok" and len(page.text) >= 300


def test_fake_backend_can_pause_a_call_until_released() -> None:
    backend = FakeBackend()
    gate = backend.plan("slides", value="paused content", pause=True)
    result: list[str] = []

    async def run() -> None:
        task = asyncio.create_task(
            backend.complete_text(kind="slides", system="", user="test")
        )
        await gate.entered.wait()
        assert not task.done()
        gate.release.set()
        result.append(await task)

    asyncio.run(run())
    assert result == ["paused content"]
