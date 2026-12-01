"""H7 R3: truncated SDK streams stay inert and use only bounded recovery."""

from __future__ import annotations

import copy
import json
import unittest
from typing import Any
from unittest.mock import patch

import httpx
import test_plan_evidence
from anthropic import Anthropic

from app.agent.prep import run_prep
from app.core import llm


def _streamed_plan(plan: list[dict[str, Any]], *, complete: bool) -> bytes:
    events: list[dict[str, Any]] = [
        {"type": "message_start", "message": {"id": "h7-plan", "type": "message",
            "role": "assistant", "model": "fixture", "content": [], "stop_reason": None,
            "stop_sequence": None, "usage": {"input_tokens": 7, "output_tokens": 0}}},
        {"type": "content_block_start", "index": 0, "content_block": {
            "type": "tool_use", "id": "h7-submit", "name": "submit_plan", "input": {}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta",
            "partial_json": json.dumps({"sections": plan}, ensure_ascii=False)}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
            "usage": {"output_tokens": 32}},
    ]
    if complete:
        events.append({"type": "message_stop"})
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                   for event in events).encode()


class PrepTruncatedStreamRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.plan = copy.deepcopy(self.fixture.plan)
        self.requests: list[dict[str, Any]] = []
        self.stream_attempts = 0
        self.review_calls = 0
        self.complete_after_first = True

        def respond(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            self.requests.append(body)
            if body.get("stream"):
                self.stream_attempts += 1
                complete = self.complete_after_first and self.stream_attempts > 1
                return httpx.Response(200, content=_streamed_plan(self.plan, complete=complete),
                                      headers={"content-type": "text/event-stream"})
            self.review_calls += 1
            return httpx.Response(200, json={"id": "h7-review", "type": "message",
                "role": "assistant", "model": "fixture", "stop_reason": "end_turn",
                "stop_sequence": None, "content": [{"type": "text", "text": json.dumps({
                    "items": [{"id": claim_id, "verdict": "supported",
                               "reason": "冻结夹具支持", "issues": []}
                              for claim_id in ("s1:plan", "s2:plan", "s3:plan",
                                               "plan:coverage")]})}],
                "usage": {"input_tokens": 11, "output_tokens": 13}})

        self.client = Anthropic(api_key="fixture", base_url="https://fixture.invalid",
            max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond)))
        self.addCleanup(self.client.close)
        self.client_patch = patch.object(llm, "_raw_client", return_value=self.client)
        self.client_patch.start()
        self.addCleanup(self.client_patch.stop)

    def _run(self, checkpoints: list[dict[str, Any]]) -> dict[str, Any]:
        return run_prep(self.fixture.material, learning_goal="逐节说明工具循环", source="test",
                        planning_only=True, on_checkpoint=checkpoints.append)

    def test_truncated_plan_stream_is_inert_then_bounded_retry_is_accepted(self) -> None:
        checkpoints: list[dict[str, Any]] = []
        result = self._run(checkpoints)

        failed = [snapshot for snapshot in checkpoints
                  if snapshot["runtime"]["call_failures"].get("plan")]
        self.assertTrue(failed)
        after_truncation = failed[0]
        self.assertIsNone(after_truncation["sections"])
        self.assertEqual(after_truncation["runtime"]["call_failures"]["plan"][0]["kind"],
                         "incomplete_stream")
        self.assertEqual(after_truncation["runtime"]["stage_calls"].get("plan"), 1)
        self.assertEqual(after_truncation["runtime"]["transport_retries"].get("plan"), 1)
        self.assertEqual(after_truncation["runtime"]["plan_candidates"], [])

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["sections"], self.plan)
        self.assertEqual(result["stage_calls"]["plan"], 2)
        self.assertEqual(self.stream_attempts, 2)
        self.assertGreater(self.review_calls, 0)
        self.assertEqual(result["stage_usage"]["plan"]["failed_calls"], 1)
        self.assertEqual(len(self.requests), self.stream_attempts + self.review_calls)
        self.assertTrue(any("上次响应没有完整交付" in message["content"]
                            for message in self.requests[1]["messages"]))
        failed_attempt = next(attempt for attempt in result["budget"]["attempts"]
                              if attempt["stage"] == "plan" and attempt["status"] == "failed")
        self.assertFalse(failed_attempt["usage_complete"])
        self.assertEqual(failed_attempt["usage"]["output_tokens"], 32)

    def test_repeated_truncation_stops_at_existing_failure_limit_without_candidate(self) -> None:
        self.complete_after_first = False
        checkpoints: list[dict[str, Any]] = []
        result = self._run(checkpoints)

        self.assertFalse(result["ok"])
        self.assertEqual(result["stop_code"], "author_failed")
        self.assertEqual(result["stage_calls"]["plan"], 2)
        self.assertEqual(self.stream_attempts, 2)
        self.assertEqual(self.review_calls, 0)
        self.assertEqual(len(self.requests), 2)
        final = checkpoints[-1]
        self.assertIsNone(final["sections"])
        self.assertEqual(final["runtime"]["transport_retries"]["plan"], 1)
        self.assertEqual(final["runtime"]["plan_candidates"], [])
        failures = final["runtime"]["call_failures"]["plan"]
        self.assertEqual(len(failures), 2)
        self.assertTrue(all(item["kind"] == "incomplete_stream" for item in failures))
        plan_attempts = [attempt for attempt in result["budget"]["attempts"]
                         if attempt["stage"] == "plan"]
        self.assertEqual(len(plan_attempts), 2)
        self.assertTrue(all(not attempt["usage_complete"] for attempt in plan_attempts))


if __name__ == "__main__":
    unittest.main()
