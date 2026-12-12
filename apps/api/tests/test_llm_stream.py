import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from app.backend import LLMError, LLMTruncatedError, TextDelta, ToolCall
from app.config import Settings
from app.llm import RealBackend


class FakeStream:
    def __init__(self, chunks: Any) -> None:
        self.chunks = chunks

    def __aiter__(self) -> AsyncIterator[Any]:
        async def events() -> AsyncIterator[Any]:
            for chunk in self.chunks:
                if isinstance(chunk, Exception):
                    raise chunk
                yield chunk

        return events()

    async def close(self) -> None:
        pass


class Client:
    def __init__(self, stream: Any) -> None:
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.stream = stream

    async def create(self, **kwargs: Any) -> Any:
        return self.stream


def chunk(content: Any = None, calls: Any = None, finish: str | None = None) -> Any:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=content, tool_calls=calls), finish_reason=finish
            )
        ],
        usage=None,
    )


def call_part(index: Any, call_id: Any = None, name: Any = None, arguments: Any = None) -> Any:
    function = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(index=index, id=call_id, function=function)


def backend(chunks: Any) -> Any:
    settings = Settings(
        llm_base_url="https://example.test/v1",
        llm_api_key=SecretStr("test-key"),
        llm_model="test-model",
    )
    return RealBackend(settings, client=Client(FakeStream(chunks)))


@pytest.mark.asyncio
async def test_stream_splits_text_and_reassembles_tool_call() -> None:
    llm = backend(
        [
            chunk("hello"),
            chunk(calls=[call_part(0, "id-", "web_", '{"q')]),
        chunk("after-tool-start"),
            chunk(calls=[call_part(0, "1", "search", 'uery":"x"}')], finish="tool_calls"),
        ]
    )
    events = [
        event async for event in llm.stream_text(kind="intent", system="", messages=[], tools=[])
    ]
    assert isinstance(events[0], TextDelta) and events[0].text == "hello"
    assert events[1] == ToolCall("id-1", "web_search", '{"query":"x"}')
    assert events[2] == TextDelta("after-tool-start")


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["length", "content_filter", None])
async def test_stream_reports_incomplete_finish(finish: str | None) -> None:
    llm = backend([chunk("partial", finish=finish)])
    with pytest.raises(LLMTruncatedError if finish == "length" else LLMError):
        _ = [event async for event in llm.stream_text(kind="intent", system="", messages=[])]


@pytest.mark.asyncio
async def test_text_delta_is_yielded_before_stream_finishes() -> None:
    release = asyncio.Event()

    class GatedStream(FakeStream):
        def __aiter__(self) -> AsyncIterator[Any]:
            async def events() -> AsyncIterator[Any]:
                yield chunk("first")
                await release.wait()
                yield chunk("second", finish="stop")

            return events()

    llm = backend([])
    llm.client = Client(GatedStream([]))
    stream = llm.stream_text(kind="intent", system="", messages=[])
    first = await anext(stream)
    assert first == TextDelta("first")
    release.set()
    assert [event async for event in stream] == [TextDelta("second")]


@pytest.mark.asyncio
async def test_stream_failure_preserves_already_yielded_partial_text() -> None:
    llm = backend([chunk("partial"), RuntimeError("connection lost")])
    received = []
    with pytest.raises(LLMError):
        async for event in llm.stream_text(kind="intent", system="", messages=[]):
            received.append(event)
    assert received == [TextDelta("partial")]


@pytest.mark.asyncio
async def test_reasoning_content_is_not_exposed() -> None:
    delta = SimpleNamespace(content=None, reasoning_content="hidden", tool_calls=None)
    llm = backend(
        [SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason="stop")], usage=None)]
    )
    assert [event async for event in llm.stream_text(kind="intent", system="", messages=[])] == []
