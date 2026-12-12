from typing import Any, cast

import pytest

from app.engines import ENDPOINTS, engine_search
from app.schemas import SearchHit


class Response:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict[str, Any]:
        return self.data


class Client:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.request: tuple[str, dict[str, Any]] | None = None

    async def post(self, endpoint: str, **kwargs: Any) -> Response:
        self.request = (endpoint, kwargs)
        return Response(self.data)


@pytest.mark.asyncio
async def test_bocha_request_and_result_mapping() -> None:
    client = Client(
        {
            "data": {
                "webPages": {
                    "value": [
                        {
                            "name": "标题",
                            "url": "https://example.test/page",
                            "summary": "摘要",
                            "datePublished": "2026-12-01",
                        }
                    ]
                }
            }
        }
    )
    hits = await engine_search(cast(Any, client), "bocha", "secret", "学习路线", 3)
    assert client.request is not None
    endpoint, request = client.request
    assert endpoint == ENDPOINTS["bocha"]
    assert request["headers"]["Authorization"] == "Bearer secret"
    assert request["json"] == {"query": "学习路线", "count": 3, "summary": True}
    assert hits == [
        SearchHit(
            title="标题",
            url="https://example.test/page",
            snippet="摘要",
            published_at="2026-12-01",
        )
    ]


@pytest.mark.asyncio
async def test_anysearch_anonymous_request_uses_legacy_headers_and_body() -> None:
    client = Client(
        {
            "code": 0,
            "data": {
                "results": [
                    {
                        "title": "标题",
                        "url": "https://example.test/page",
                        "content": "摘" * 400,
                        "published_at": "2026-12-01",
                    }
                ]
            },
        }
    )
    hits = await engine_search(cast(Any, client), "anysearch", "", "关键词", 2)
    assert client.request is not None
    endpoint, request = client.request
    assert endpoint == ENDPOINTS["anysearch"]
    assert "Authorization" not in request["headers"]
    assert request["headers"]["X-Anysearch-Client"] == "classroom/1.0"
    assert request["json"] == {"query": "关键词", "max_results": 2}
    assert len(hits[0].snippet) == 300


@pytest.mark.asyncio
async def test_tavily_request_uses_basic_search() -> None:
    client = Client(
        {"results": [{"title": "标题", "url": "https://example.test", "content": "正文"}]}
    )
    hits = await engine_search(cast(Any, client), "tavily", "key", "query", 5)
    assert client.request is not None
    endpoint, request = client.request
    assert endpoint == ENDPOINTS["tavily"]
    assert request["headers"]["Authorization"] == "Bearer key"
    assert request["json"] == {"query": "query", "max_results": 5, "search_depth": "basic"}
    assert hits[0].snippet == "正文"
