import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.llm import RealBackend
from app.main import app


def _events(body: str) -> list[dict[str, Any]]:
    result = []
    for frame in body.split("\n\n"):
        event = next((line[7:] for line in frame.splitlines() if line.startswith("event: ")), None)
        data = next((line[6:] for line in frame.splitlines() if line.startswith("data: ")), None)
        if event and data:
            result.append({"type": event, **json.loads(data)})
    return result


def test_real_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.getenv("RUN_REAL_LLM") != "1":
        pytest.skip("RUN_REAL_LLM 不等于 1；真实模型冒烟未跑")
    monkeypatch.setenv("APP_MODE", "real")
    monkeypatch.setenv("CLASSROOM_DB", str(tmp_path / "real-smoke.db"))
    settings = Settings()
    if settings.missing:
        pytest.skip("模型配置不全；真实模型冒烟未跑")

    search_counts = {"calls": 0, "hits": 0}
    original_search = RealBackend.search

    async def counted_search(
        backend: RealBackend, query: str, *, count: int = 5
    ) -> list[Any]:
        results = await original_search(backend, query, count=count)
        search_counts["calls"] += 1
        search_counts["hits"] += len(results)
        return results

    monkeypatch.setattr(RealBackend, "search", counted_search)
    usage_logs: list[str] = []

    class UsageHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "token=" in record.getMessage():
                usage_logs.append(record.getMessage())

    logger = logging.getLogger("app.llm")
    handler = UsageHandler()
    logger.addHandler(handler)
    try:
        with TestClient(app) as client:
            started = time.monotonic()
            created = client.post("/api/courses")
            assert created.status_code == 201
            course_id = created.json()["id"]
            chat = client.post(
                f"/api/courses/{course_id}/chat",
                json={"text": "我想學 FastAPI，目標是理解 API 基础并完成一个本地服务实践。"},
            )
            assert chat.status_code == 200, f"定位失败：HTTP {chat.status_code}"
            chat_seconds = time.monotonic() - started

            started = time.monotonic()
            route = client.post(f"/api/courses/{course_id}/route")
            assert route.status_code == 200, f"路线失败：HTTP {route.status_code}"
            nodes = route.json()["nodes"]
            assert 3 <= len(nodes) <= 20
            route_seconds = time.monotonic() - started

            started = time.monotonic()
            node_id = nodes[0]["id"]
            generated = client.post(f"/api/nodes/{node_id}/generate")
            assert generated.status_code == 202
            deadline = time.monotonic() + 600
            node: dict[str, Any] = {}
            while time.monotonic() < deadline:
                response = client.get(f"/api/nodes/{node_id}")
                assert response.status_code == 200
                node = response.json()
                if node["status"] in ("ready", "error"):
                    break
                time.sleep(0.5)
            assert node.get("status") == "ready", f"节点生成失败：{node.get('error')}"
            assert node["knowledge"]["concepts"] and node["knowledge"]["practices"]
            assert 6 <= len(node["slides"]) <= 25
            generation_seconds = time.monotonic() - started
            dropped = node["dropped"] or {"pitfalls": 0, "experiences": 0}

            tutor_searches_before = search_counts["calls"]
            tutor_hits_before = search_counts["hits"]
            started = time.monotonic()
            answer = client.post(
                f"/api/nodes/{node_id}/ask",
                json={"text": "请搜索 FastAPI 当前最新稳定版本，并说明如何核实发布日期。"},
            )
            assert answer.status_code == 200
            events = _events(answer.text)
            deltas = "".join(event["text"] for event in events if event["type"] == "delta")
            links = [
                link for event in events if event["type"] == "links" for link in event["links"]
            ]
            assert search_counts["calls"] > tutor_searches_before
            assert search_counts["hits"] > tutor_hits_before
            assert deltas.strip()
            assert links
            assert events[-1]["type"] == "done"
            tutor_seconds = time.monotonic() - started

            print(
                json.dumps(
                    {
                        "seconds": {
                            "intent": round(chat_seconds, 2),
                            "route": round(route_seconds, 2),
                            "generation": round(generation_seconds, 2),
                            "tutor": round(tutor_seconds, 2),
                        },
                        "dropped": dropped,
                        "tutor_search_calls": search_counts["calls"] - tutor_searches_before,
                        "tutor_search_hits": search_counts["hits"] - tutor_hits_before,
                        "answer_links": len(links),
                        "token_usage": usage_logs,
                    },
                    ensure_ascii=False,
                )
            )
    finally:
        logger.removeHandler(handler)
