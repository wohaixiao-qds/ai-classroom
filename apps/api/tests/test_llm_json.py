from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from app.backend import LLMOutputError
from app.config import Settings
from app.llm import RealBackend
from app.schemas import RouteOutput


class FakeStream:
    def __init__(self, text: str, finish: str = "stop") -> None:
        self.text, self.finish = text, finish

    def __aiter__(self) -> AsyncIterator[Any]:
        async def events() -> AsyncIterator[Any]:
            yield SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content=self.text, tool_calls=None),
                        finish_reason=self.finish,
                    )
                ],
                usage=None,
            )

        return events()

    async def close(self) -> None:
        pass


class Completions:
    def __init__(self, streams: Any) -> None:
        self.streams = list(streams)
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        value = self.streams.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def backend(streams: Any) -> Any:
    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions(streams)))
    settings = Settings(
        llm_base_url="https://example.test/v1",
        llm_api_key=SecretStr("test-key"),
        llm_model="test-model",
    )
    return RealBackend(settings, client=client), client.chat.completions


ROUTE_JSON = (
    '{"nodes":['
    + ",".join(
        f'{{"title":"Node {index}","goal":"Check behavior {index}",'
        '"kind":"概念","why":"Reason","keywords":["test"]}'
        for index in range(3)
    )
    + '],"assumptions":[]}'
)


@pytest.mark.asyncio
async def test_complete_json_parses_fence_and_repairs_validation() -> None:
    llm, calls = backend([FakeStream("```json\n{}\n```"), FakeStream(ROUTE_JSON)])
    result = await llm.complete_json(
        kind="route", system="system", user="route", schema=RouteOutput
    )
    assert len(result.nodes) == 3
    assert len(calls.calls) == 2
    assert "上一次输出不合格" in calls.calls[1]["messages"][1]["content"]


@pytest.mark.asyncio
async def test_complete_json_doubles_budget_on_length() -> None:
    llm, calls = backend([FakeStream("{}", "length"), FakeStream(ROUTE_JSON)])
    await llm.complete_json(kind="route", system="system", user="route", schema=RouteOutput)
    assert [call["max_tokens"] for call in calls.calls] == [16384, 32768]


@pytest.mark.asyncio
async def test_complete_json_rejects_second_invalid_result() -> None:
    llm, _ = backend([FakeStream("{}"), FakeStream("{}")])
    with pytest.raises(LLMOutputError):
        await llm.complete_json(kind="route", system="system", user="route", schema=RouteOutput)
