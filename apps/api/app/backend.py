from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from app.schemas import FetchedPage, SearchHit

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    pass


class LLMOutputError(LLMError):
    pass


class LLMTruncatedError(LLMError):
    pass


class NotConfigured(Exception):
    pass


class SearchError(Exception):
    pass


@dataclass
class TextDelta:
    text: str


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


class Backend(Protocol):
    def ensure_configured(self) -> None: ...

    async def complete_json(
        self,
        *,
        kind: str,
        system: str,
        user: str,
        schema: type[T],
        validate: Callable[[T], None] | None = None,
    ) -> T: ...

    async def complete_text(
        self,
        *,
        kind: str,
        system: str,
        user: str,
        validate: Callable[[str], None] | None = None,
    ) -> str: ...

    def stream_text(
        self,
        *,
        kind: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 8192,
    ) -> AsyncIterator[TextDelta | ToolCall]: ...

    async def search(self, query: str, *, count: int = 5) -> list[SearchHit]: ...

    async def fetch_page(self, url: str, *, follow_redirects: bool = True) -> FetchedPage: ...

    async def close(self) -> None: ...
