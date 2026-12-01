from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import test_llm_response
import test_prep_budget
from anthropic import Anthropic, APITimeoutError, PermissionDeniedError
from test_prep_recovery import response, section

from app.agent import prep
from app.core import llm
from app.core.llm import LLMResponseError


def json_error() -> json.JSONDecodeError:
    return json.JSONDecodeError("fixture-private-message", "fixture-private-body", 0)


class PrepCallRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_prep_budget.PrepBudgetTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.init()
        self.client = MagicMock()
        self.client.with_options.return_value = self.client
        self.enterContext(patch.object(prep, "get_llm_client", return_value=self.client))

    def run_calls(self, replies: list[Any], *, resume: str | None = "test") -> dict[str, Any]:
        self.client.messages.create.side_effect = replies
        return prep.run_prep(self.fixture.material, resume_course_id=resume, source="test")

    def completed_sections(self) -> list[SimpleNamespace]:
        return [
            response(("write_section", {"section": section(f"s{index}")})) for index in range(1, 4)
        ]

    def test_single_parse_failure_retries_inside_existing_budget(self) -> None:
        result = self.run_calls([json_error(), *self.completed_sections()])
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(result["stage_calls"]["section:s1"], 2)
        saved = prep._load(prep._plan_path("test"))
        assert saved is not None
        self.assertEqual(saved["runtime"]["write_attempts"]["s1"], 1)
        self.assertEqual(len(saved["runtime"]["call_failures"]["section:s1"]), 1)
        calls = self.client.messages.create.call_args_list
        self.assertTrue(all(call.kwargs["collect_stream"] for call in calls))
        self.assertIn("上次响应没有完整交付", calls[1].kwargs["messages"][-1]["content"])
        self.assertEqual(self.client.with_options.call_args.kwargs["max_retries"], 0)

    def test_retry_hint_does_not_claim_a_completed_tool_was_not_executed(self) -> None:
        result = self.run_calls(
            [
                json_error(),
                response(("write_section", {"section": section("s2")})),
                *self.completed_sections(),
            ]
        )
        self.assertTrue(result["ok"], result["report"])
        calls = self.client.messages.create.call_args_list
        self.assertIn("上次响应没有完整交付", calls[1].kwargs["messages"][-1]["content"])
        self.assertIsInstance(calls[2].kwargs["messages"][-1]["content"], list)

    def test_restored_protocol_failure_uses_remaining_turn_and_keeps_old_record(self) -> None:
        path = prep._plan_path("test")
        saved = json.loads(path.read_text())
        saved["runtime"]["stage_calls"] = {"section:s1": 1}
        saved["runtime"]["call_failures"] = {
            "section:s1": [{"call": 1, "kind": "JSONDecodeError", "retryable": True}]
        }
        path.write_text(json.dumps(saved))
        result = self.run_calls(self.completed_sections())
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(result["stage_calls"]["section:s1"], 2)
        self.assertEqual(len(result["call_failures"]["section:s1"]), 1)
        self.assertIn(
            "上次响应没有完整交付",
            self.client.messages.create.call_args_list[0].kwargs["messages"][-1]["content"],
        )

    def test_real_sdk_empty_response_recovers_through_actual_prep_dispatch(self) -> None:
        payloads = [
            b"",
            *[
                test_llm_response.stream_body(json.dumps({"section": section(f"s{index}")}))
                for index in range(1, 4)
            ],
        ]
        requests: list[dict[str, Any]] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            payload = payloads.pop(0)
            return httpx.Response(
                200,
                content=payload,
                headers={"content-type": "text/event-stream" if payload else "application/json"},
            )

        with Anthropic(
            api_key="offline-fixture",
            base_url="https://invalid.local",
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        ) as client:
            with (
                patch.object(llm, "_raw_client", return_value=client),
                patch.object(prep, "get_llm_client", return_value=llm._ObservedClient()),
            ):
                result = prep.run_prep(
                    self.fixture.material, resume_course_id="test", source="test"
                )
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(len(requests), 4)
        self.assertTrue(all(request["stream"] for request in requests))
        self.assertEqual(result["stage_calls"]["section:s1"], 2)
        self.assertEqual(len(result["course"]["sections"]), 3)

    def test_repeated_protocol_failure_saves_gaps_and_does_not_refill_on_resume(self) -> None:
        failed = self.run_calls([json_error(), json_error()])
        self.assertFalse(failed["ok"])
        self.assertIn("JSONDecodeError", failed["report"])
        self.assertNotIn("fixture-private", json.dumps(failed))
        self.assertEqual(self.client.messages.create.call_count, 2)
        self.client.messages.create.reset_mock()
        resumed = self.run_calls([])
        self.client.messages.create.assert_not_called()
        self.assertEqual(resumed["stage_calls"]["section:s1"], 2)
        self.assertEqual(len(resumed["call_failures"]["section:s1"]), 2)

    def test_max_tokens_never_executes_even_valid_looking_tool_arguments(self) -> None:
        truncated = response(("write_section", {"section": section("s1")}))
        truncated.stop_reason = "max_tokens"
        truncated.usage = SimpleNamespace(input_tokens=7, output_tokens=8192)
        result = self.run_calls([truncated, *self.completed_sections()])
        self.assertTrue(result["ok"], result["report"])
        saved = prep._load(prep._plan_path("test"))
        assert saved is not None
        self.assertEqual(saved["runtime"]["write_attempts"]["s1"], 1)
        self.assertEqual(result["stage_usage"]["section:s1"]["output_tokens"], 8192)
        self.assertEqual(result["call_failures"]["section:s1"][0]["kind"], "output_truncated")
        self.assertEqual(self.client.messages.create.call_args_list[1].kwargs["max_tokens"], 16384)

    def test_repeated_truncation_keeps_section_gap_and_continues_other_sections(self) -> None:
        truncated = response(("write_section", {"section": section("s1")}))
        truncated.stop_reason = "max_tokens"
        result = self.run_calls([truncated, truncated, *self.completed_sections()[1:]])
        self.assertFalse(result["ok"])
        self.assertEqual([item["id"] for item in result["course"]["sections"]], ["s2", "s3"])
        self.assertIn("s1", result["report"])
        self.assertEqual(result["stage_calls"]["section:s1"], 2)
        self.client.messages.create.reset_mock()
        resumed = self.run_calls([])
        self.client.messages.create.assert_not_called()
        self.assertFalse(resumed["ok"])

    def test_timeout_is_retried_but_permission_failure_is_not(self) -> None:
        error = APITimeoutError(request=httpx.Request("POST", "https://invalid.local"))
        result = self.run_calls([error, *self.completed_sections()])
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(result["stage_calls"]["section:s1"], 2)

    def test_permission_failure_stops_with_safe_diagnostic(self) -> None:
        response_http = httpx.Response(
            403, request=httpx.Request("POST", "https://invalid.local/private")
        )
        error = PermissionDeniedError(
            "fixture-private-message",
            response=response_http,
            body={"private": "fixture-private-body"},
        )
        result = self.run_calls([error])
        self.assertFalse(result["ok"])
        self.assertEqual(self.client.messages.create.call_count, 1)
        self.assertNotIn("fixture-private", json.dumps(result))
        self.assertEqual(result["call_failures"]["section:s1"][0]["diagnostic"]["status_code"], 403)

    def test_last_remaining_turn_is_not_refunded_by_parse_failure(self) -> None:
        path = prep._plan_path("test")
        saved = json.loads(path.read_text())
        saved["runtime"]["stage_calls"] = {"section:s1": 4}
        path.write_text(json.dumps(saved))
        result = self.run_calls([json_error()])
        self.assertFalse(result["ok"])
        self.assertEqual(self.client.messages.create.call_count, 1)
        self.assertEqual(result["stage_calls"]["section:s1"], 5)

    def test_wall_clock_prevents_retry_and_includes_failed_call_time(self) -> None:
        clock = {"now": 0.0}

        def fail(**kwargs: Any) -> Any:
            clock["now"] = prep.MAX_PREP_SECONDS + 1.0
            raise json_error()

        self.client.messages.create.side_effect = fail
        with patch.object(time, "perf_counter", side_effect=lambda: clock["now"]):
            result = prep.run_prep(self.fixture.material, resume_course_id="test", source="test")
        self.assertFalse(result["ok"])
        self.assertEqual(self.client.messages.create.call_count, 1)
        self.assertIn("墙钟", result["report"])
        self.assertEqual(result["stage_usage"]["section:s1"]["author_seconds"], 1801.0)

    def test_known_usage_from_partial_response_is_counted_and_flagged(self) -> None:
        error = LLMResponseError(
            "incomplete_stream",
            message=SimpleNamespace(usage=SimpleNamespace(input_tokens=7, output_tokens=32)),
        )
        result = self.run_calls([error, *self.completed_sections()])
        self.assertTrue(result["ok"], result["report"])
        measured = result["stage_usage"]["section:s1"]
        self.assertEqual(measured["input_tokens"], 7)
        self.assertEqual(measured["output_tokens"], 32)
        self.assertEqual(measured["usage_incomplete_calls"], 1)

    def test_unexpected_programming_error_still_propagates(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "programming fixture"):
            self.run_calls([RuntimeError("programming fixture")])
        self.assertEqual(self.client.messages.create.call_count, 1)

    def test_planning_failure_before_skeleton_returns_persisted_draft(self) -> None:
        result = self.run_calls([json_error(), json_error()], resume=None)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["course"])
        self.assertEqual(result["stage_calls"]["plan"], 2)
        self.assertTrue(Path(result["draft_path"]).is_file())

    def test_corrupt_failure_budget_is_rejected(self) -> None:
        path = prep._plan_path("test")
        saved = json.loads(path.read_text())
        saved["runtime"]["call_failures"] = {"section:s1": [{"kind": "invalid"}] * 3}
        path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError, "调用失败记录"):
            self.run_calls([])
        self.client.messages.create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
