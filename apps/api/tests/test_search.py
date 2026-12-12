import json
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

import httpx
import pytest
from pydantic import SecretStr

from app.backend import SearchError
from app.config import Settings
from app.engines import ENDPOINTS
from app.schemas import SearchHit
from app.search import SearchService, canonical_url


class Response:
    def __init__(self, data: dict[str, Any], *, status: int = 200) -> None:
        self.data = data
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError("request failed")

    def json(self) -> dict[str, Any]:
        return self.data


class SearchClient:
    def __init__(self, responses: list[Response]) -> None:
        self.responses = responses
        self.requests: list[tuple[str, dict[str, Any]]] = []

    async def post(self, endpoint: str, **kwargs: Any) -> Response:
        self.requests.append((endpoint, kwargs))
        return self.responses.pop(0)


class PageResponse:
    def __init__(self, status: int, headers: dict[str, str], body: bytes = b"") -> None:
        self.status_code = status
        self.headers = headers
        self.body = body
        self.is_redirect = status in (301, 302, 303, 307, 308)
        self.encoding = "utf-8"

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError("request failed")

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        yield self.body


class PageClient:
    def __init__(self, responses: list[PageResponse]) -> None:
        self.responses = responses
        self.requests: list[tuple[str, str, dict[str, Any]]] = []

    @asynccontextmanager
    async def stream(self, method: str, url: str, **kwargs: Any) -> AsyncIterator[PageResponse]:
        self.requests.append((method, url, kwargs))
        yield self.responses.pop(0)


@pytest.mark.asyncio
async def test_search_falls_through_failed_engine_to_anonymous_anysearch() -> None:
    client = SearchClient(
        [
            Response({}, status=403),
            Response(
                {
                    "code": 0,
                    "data": {
                        "results": [
                            {
                                "title": "结果",
                                "url": "https://example.test/page",
                                "content": "摘要",
                            }
                        ]
                    },
                }
            ),
        ]
    )
    settings = Settings(search_api_key=SecretStr("bocha"))
    service = SearchService(settings, client=cast(Any, client))
    hits = await service.search("query", count=4)
    assert [item[0] for item in client.requests] == [
        "https://api.bochaai.com/v1/web-search",
        "https://api.anysearch.com/v1/search",
    ]
    assert hits == [SearchHit(title="结果", url="https://example.test/page", snippet="摘要")]


@pytest.mark.asyncio
async def test_all_search_engines_fail_with_each_reason() -> None:
    client = SearchClient([Response({}, status=502)])
    service = SearchService(Settings(), client=cast(Any, client))
    with pytest.raises(SearchError, match="anysearch"):
        await service.search("query")
    assert len(client.requests) == 1


def test_canonical_url_ignores_scheme_www_and_trailing_slash() -> None:
    assert canonical_url("https://www.example.test/path/#anchor") == "example.test/path"
    assert canonical_url("http://example.test/path") == "example.test/path"


@pytest.mark.asyncio
async def test_redirect_to_private_address_is_blocked_before_second_request() -> None:
    client = PageClient([PageResponse(302, {"location": "http://127.0.0.1/admin"})])
    service = SearchService(Settings(), client=cast(Any, client), resolver=lambda _: ["8.8.8.8"])
    page = await service.fetch_page("https://example.test/redirect")
    assert page.status == "blocked"
    assert len(client.requests) == 1
    method, url, request = client.requests[0]
    assert method == "GET" and url == "https://example.test/redirect"
    assert request["follow_redirects"] is False
    assert request["headers"] == {
        "User-Agent": "Mozilla/5.0 (compatible; ClassroomResearch/1.0)",
        "Accept": "text/html,text/plain",
    }


@pytest.mark.asyncio
async def test_plain_text_page_is_limited_and_too_short_page_is_reported() -> None:
    client = PageClient(
        [
            PageResponse(200, {"content-type": "text/plain"}, b"learn " * 60),
            PageResponse(200, {"content-type": "text/plain"}, b"short"),
            PageResponse(200, {"content-type": "application/pdf"}),
        ]
    )
    service = SearchService(Settings(), client=cast(Any, client), resolver=lambda _: ["8.8.8.8"])
    enough = await service.fetch_page("https://example.test/text")
    short = await service.fetch_page("https://example.test/short")
    unsupported = await service.fetch_page("https://example.test/file")
    assert enough.status == "ok" and len(enough.text) <= 6000
    assert short.status == "too_short"
    assert unsupported.status == "unsupported"


@pytest.mark.asyncio
async def test_real_http_search_relay_download_limits_and_extract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
    article = (
        "<html><head><title>技术实践</title></head><body><article>"
        "<h1>验证一个最小项目</h1>"
        + "<p>先检查输入条件，运行最小示例并核对输出，最后记录适用边界。</p>" * 40
        + "<pre><code>print('verified')</code></pre></article></body></html>"
    ).encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, dict(self.headers), body))
            if self.path == "/bocha":
                self.send_error(403)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "code": 0,
                        "data": {
                            "results": [
                                {
                                    "title": "技术实践",
                                    "url": base_url + "/article",
                                    "content": "最小验证",
                                }
                            ]
                        },
                    }
                ).encode()
            )

        def do_GET(self) -> None:
            requests.append((self.path, dict(self.headers), {}))
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1/admin")
                self.end_headers()
                return
            if self.path == "/large":
                body = b"x" * 2_000_001
                mime = "text/plain"
            elif self.path == "/pdf":
                body, mime = b"pdf", "application/pdf"
            else:
                body, mime = article, "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base_url = f"http://localhost:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setitem(ENDPOINTS, "bocha", base_url + "/bocha")
    monkeypatch.setitem(ENDPOINTS, "anysearch", base_url + "/anysearch")
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            service = SearchService(
                Settings(search_api_key=SecretStr("test-bocha")),
                client=client,
                resolver=lambda _: ["8.8.8.8"],
            )
            hits = await service.search("验证", count=6)
            assert len(hits) == 1 and hits[0].url == base_url + "/article"
            assert [path for path, _, _ in requests] == ["/bocha", "/anysearch"]
            assert requests[0][1]["Authorization"] == "Bearer test-bocha"
            assert "Authorization" not in requests[1][1]
            page = await service.fetch_page(hits[0].url)
            assert page.status == "ok" and "最小" in page.text
            assert "verified" in page.text
            assert (await service.fetch_page(base_url + "/large")).status == "unsupported"
            assert (await service.fetch_page(base_url + "/pdf")).status == "unsupported"
            assert (await service.fetch_page(base_url + "/redirect")).status == "blocked"
            count = len(requests)
            assert (await service.fetch_page("http://127.0.0.1/admin")).status == "blocked"
            assert len(requests) == count
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
