"""完整真实 harness + SDK 协议替身,验证单次材料到发布及任务完成。"""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from typing import Any
from unittest.mock import PropertyMock, patch

import httpx
import test_plan_evidence
from anthropic import Anthropic

from app.agent.prep import run_prep
from app.core import catalog_store, llm
from app.core.config import settings
from app.core.job_progress import reset_job_context, set_job_context
from app.core.job_store import bind_material, get_binding
from app.core.prep_state import capability
from app.services.publication import ensure_publication
from app.services.tts_compile import publish_courses


def streamed_tool(name: str, arguments: dict[str, Any]) -> bytes:
    events: list[dict[str, Any]] = [
        {"type": "message_start", "message": {"id": "msg-fixture", "type": "message",
            "role": "assistant", "model": "fixture", "content": [], "stop_reason": None,
            "stop_sequence": None, "usage": {"input_tokens": 7, "output_tokens": 0,
                "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}},
        {"type": "content_block_start", "index": 0, "content_block": {
            "type": "tool_use", "id": "tool-fixture", "name": name, "input": {}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta",
            "partial_json": json.dumps(arguments, ensure_ascii=False)}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
            "usage": {"output_tokens": 9}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                   for event in events).encode()


class HarnessEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        database = patch.object(catalog_store, "_DB", settings.data_dir / "catalog.db")
        database.start()
        self.addCleanup(database.stop)

    def test_material_plan_sections_review_publish_done_with_exact_bytes(self) -> None:
        action = catalog_store.record_action("outline_prep", "fixture::course")
        binding = bind_material("outline_prep", "fixture::course", self.fixture.material)
        binding["action_id"] = action["id"]
        token = set_job_context("outline_prep", "fixture::course", action["id"])
        self.addCleanup(reset_job_context, token)
        authored: list[str] = []
        reviewed: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            data = json.loads(request.content)
            tools = {tool["name"] for tool in data.get("tools", [])}
            if tools:
                arguments: dict[str, Any]
                if "submit_plan" in tools:
                    name, arguments = "submit_plan", {"sections": self.fixture.plan}
                elif "init_course" in tools:
                    name, arguments = "init_course", {"id": "fixture", "title": "协议课",
                        "scenario": "自学", "source_notes": ["fixture"], "depends_on": []}
                else:
                    number = 1 + authored.count("write_section")
                    sid = f"s{number}"
                    section = self.fixture.part(sid, f"g{number}p1")
                    section["heading"] = self.fixture.plan[number - 1]["heading"]
                    section["blocks"][0]["text"] = self.fixture.quotes[number - 1]
                    section["blocks"][-1].update(self.fixture.plan[number - 1]["goal_check"])
                    name, arguments = "write_section", {"section": section}
                authored.append(name)
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      content=streamed_tool(name, arguments))
            text = data["messages"][0]["content"]
            position = text.index('[{"id": ')
            claims = json.loads(text[position:])
            reviewed.extend(claim["id"] for claim in claims)
            items = [{"id": claim["id"], "verdict": "supported", "reason": "固定夹具支持",
                      "issues": []} for claim in claims]
            return httpx.Response(200, json={"id": "msg-review", "type": "message",
                "role": "assistant", "model": "fixture", "stop_reason": "end_turn",
                "stop_sequence": None, "content": [{"type": "text", "text": json.dumps({
                    "items": items})}], "usage": {"input_tokens": 10, "output_tokens": 10,
                        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})

        client = Anthropic(api_key="fixture", base_url="https://fixture.invalid",
            max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.addCleanup(client.close)
        published = settings.data_dir / "published"
        with (patch.object(llm, "_raw_client", return_value=client),
              patch.object(type(settings), "web_public_courses", new_callable=PropertyMock,
                           return_value=published), contextlib.redirect_stdout(io.StringIO())):
            prepared = run_prep(self.fixture.material, job_binding=binding,
                                learning_goal="逐节说明", source="test")
            self.assertTrue(prepared["ok"], prepared["report"])
            course = ensure_publication(prepared["course"], self.fixture.material,
                job_binding=binding, learning_goal="逐节说明", deadline=prepared["deadline"])
            publish_courses(course["id"])
            catalog_store.set_status("fixture::course", "done", course["id"],
                                     action_id=action["id"])
        source = settings.courses_dir / f"{course['id']}.csl.json"
        self.assertEqual(source.read_bytes(), (published / source.name).read_bytes())
        self.assertEqual(authored, ["submit_plan", "init_course"] + ["write_section"] * 3)
        self.assertIn("plan:coverage", reviewed)
        self.assertIn("course:goals", reviewed)
        budget_path = next((settings.data_dir / "research/budgets").glob("*.json"))
        budget = json.loads(budget_path.read_bytes())
        self.assertGreater(len(budget["logical_calls"]), len(authored))
        self.assertEqual(len(budget["logical_calls"]), len(budget["attempts"]))
        self.assertTrue(budget["usage_complete"])
        current = get_binding("outline_prep", "fixture::course")
        self.assertIsNotNone(current)
        self.assertEqual(capability(current)["phase"], "ready_to_publish")
        job = catalog_store.latest_job("outline_prep", "fixture::course")
        assert job is not None
        self.assertEqual(job["status"], "done")
