import asyncio
import ipaddress
import logging
import socket
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

import httpx
import trafilatura

from app.backend import SearchError
from app.config import Settings
from app.engines import engine_search
from app.schemas import FetchedPage, SearchHit

log = logging.getLogger(__name__)


def canonical_url(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    port = parts.port
    suffix = f":{port}" if port and port not in (80, 443) else ""
    return host + suffix + parts.path.rstrip("/") + ("?" + parts.query if parts.query else "")


def resolve(host: str) -> list[str]:
    return list({str(entry[4][0]) for entry in socket.getaddrinfo(host, None)})


def check_url(url: str, resolver: Callable[[str], list[str]] = resolve) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("只允许 http 或 https 地址")
    if parts.username or parts.password:
        raise ValueError("不允许带认证信息的地址")
    try:
        addresses = [str(ipaddress.ip_address(parts.hostname))]
    except ValueError:
        addresses = resolver(parts.hostname)
    if not addresses or any(
        not ipaddress.ip_address(ip).is_global or ipaddress.ip_address(ip).is_multicast
        for ip in addresses
    ):
        raise ValueError("地址不是公网地址，已阻止抓取")


def extract_text(html: str, url: str) -> FetchedPage:
    text = (
        trafilatura.extract(
            html, output_format="markdown", include_comments=False, fast=True, url=url
        )
        or ""
    )
    if len(text.strip()) < 300:
        text = trafilatura.html2txt(html) or ""
    if len(text.strip()) < 300:
        return FetchedPage(status="too_short", detail="正文不足 300 字")
    return FetchedPage(status="ok", text=text[:6000])


class SearchService:
    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient | None = None,
        resolver: Callable[[str], list[str]] = resolve,
    ) -> None:
        self.settings = settings
        self.client = client or httpx.AsyncClient()
        self.resolver = resolver

    async def search(self, query: str, *, count: int = 5) -> list[SearchHit]:
        errors = []
        for name, secret in [
            ("bocha", self.settings.search_api_key),
            ("anysearch", self.settings.anysearch_api_key),
            ("tavily", self.settings.tavily_api_key),
        ]:
            key = secret.get_secret_value()
            if name != "anysearch" and not key:
                continue
            try:
                results = await engine_search(self.client, name, key, query, count)
                return [hit for hit in results if urlsplit(hit.url).scheme in ("http", "https")]
            except Exception as exc:
                reason = (
                    f"HTTP {exc.response.status_code}"
                    if isinstance(exc, httpx.HTTPStatusError)
                    else type(exc).__name__
                )
                errors.append(f"{name}: {reason}")
                log.warning("搜索 %s 失败: %s", name, reason)
        raise SearchError("搜索不可用：" + "；".join(errors))

    async def fetch_page(self, url: str, *, follow_redirects: bool = True) -> FetchedPage:
        try:
            async with asyncio.timeout(15):
                current = url
                for hop in range(4):
                    try:
                        await asyncio.to_thread(check_url, current, self.resolver)
                    except ValueError as exc:
                        return FetchedPage(status="blocked", detail=str(exc))
                    async with self.client.stream(
                        "GET",
                        current,
                        follow_redirects=False,
                        timeout=15,
                        headers={
                            "User-Agent": "Mozilla/5.0 (compatible; ClassroomResearch/1.0)",
                            "Accept": "text/html,text/plain",
                        },
                    ) as response:
                        if response.is_redirect:
                            if not follow_redirects:
                                return FetchedPage(
                                    status="unreachable", detail="定向来源不接受重定向"
                                )
                            if hop == 3 or not response.headers.get("location"):
                                return FetchedPage(status="unreachable", detail="重定向超过 3 跳")
                            current = urljoin(current, response.headers["location"])
                            continue
                        response.raise_for_status()
                        mime = response.headers.get("content-type", "").split(";")[0].strip()
                        if mime not in ("text/html", "text/plain"):
                            return FetchedPage(status="unsupported", detail="只支持 HTML 或纯文本")
                        data = bytearray()
                        async for chunk in response.aiter_bytes():
                            data.extend(chunk)
                            if len(data) > 2_000_000:
                                return FetchedPage(
                                    status="unsupported", detail="下载超过 2,000,000 字节"
                                )
                        text = data.decode(response.encoding or "utf-8", errors="replace")
                        if mime == "text/plain":
                            return (
                                FetchedPage(status="ok", text=text[:6000])
                                if len(text.strip()) >= 300
                                else FetchedPage(status="too_short", detail="正文不足 300 字")
                            )
                        return await asyncio.to_thread(extract_text, text, current)
        except Exception as exc:
            reason = (
                f"HTTP {exc.response.status_code}"
                if isinstance(exc, httpx.HTTPStatusError)
                else type(exc).__name__
            )
            return FetchedPage(status="unreachable", detail=f"抓取失败：{reason}")
        return FetchedPage(status="unreachable", detail="未取得正文")

    async def close(self) -> None:
        await self.client.aclose()
