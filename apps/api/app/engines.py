"""Request shapes adapted from archive/main: app/agent/tools.py:190-258."""

from typing import Any

import httpx

from app.schemas import SearchHit

ENDPOINTS = {
    "bocha": "https://api.bochaai.com/v1/web-search",
    "anysearch": "https://api.anysearch.com/v1/search",
    "tavily": "https://api.tavily.com/search",
}


async def engine_search(
    client: httpx.AsyncClient,
    name: str,
    key: str,
    query: str,
    count: int,
    endpoint: str | None = None,
) -> list[SearchHit]:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body: dict[str, Any]
    if name == "bocha":
        body = {"query": query, "count": count, "summary": True}
    elif name == "anysearch":
        headers["X-Anysearch-Client"] = "classroom/1.0"
        body = {"query": query, "max_results": count}
    else:
        body = {"query": query, "max_results": count, "search_depth": "basic"}
    response = await client.post(
        endpoint or ENDPOINTS[name],
        headers=headers,
        json=body,
        timeout=20 if name == "anysearch" else 15,
    )
    response.raise_for_status()
    data = response.json()
    if name == "bocha":
        rows = (data.get("data") or {}).get("webPages", {}).get("value", [])
        return [
            SearchHit(
                title=str(r.get("name") or "无题"),
                url=r["url"],
                snippet=str(r.get("summary") or "")[:300],
                published_at=r.get("datePublished"),
            )
            for r in rows
        ][:count]
    if name == "anysearch":
        if data.get("code", 0) != 0:
            raise ValueError("服务返回非零 code")
        rows = (data.get("data") or {}).get("results") or []
    else:
        rows = data.get("results") or []
    return [
        SearchHit(
            title=str(r.get("title") or "无题"),
            url=r["url"],
            snippet=str(r.get("content") or r.get("snippet") or "")[:300],
            published_at=r.get("published_at") if name == "anysearch" else r.get("published_date"),
        )
        for r in rows
    ][:count]
