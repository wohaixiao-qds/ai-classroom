"""H3 unified parent ledger, tool accounting and cumulative deadline fixtures."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from http.client import HTTPMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from urllib.request import OpenerDirector, Request

from app.agent import tools
from app.core import call_budget, llm
from app.core.call_budget import (
    CallBudget,
    HarnessLedger,
    active_span,
    harness_budget_context,
    observed_tool,
    run_tool_attempt,
)
from app.core.deadline import DeadlineExceeded


class HarnessRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = HarnessLedger(
            Path(self.temp.name) / "unified-ledger.json",
            task_id="task-fixture",
            budget_run_id="budget-fixture",
            revision_id="revision-fixture",
            work_item_id="work-fixture",
        )
        self.raw = MagicMock()
        self.raw.with_options.return_value = self.raw
        self.client_patch = patch.object(llm, "_raw_client", return_value=self.raw)
        self.client_patch.start()
        self.addCleanup(self.client_patch.stop)
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def invoke(self, response: SimpleNamespace | None = None) -> SimpleNamespace:
        response = SimpleNamespace(
            usage=SimpleNamespace(
                input_tokens=11,
                output_tokens=5,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            )
        ) if response is None else response
        self.raw.messages.create.return_value = response
        with harness_budget_context(self.ledger):
            return SimpleNamespace(**vars(llm._ObservedClient().messages.create(
                model="fixture",
                max_tokens=16,
                messages=[{"role": "user", "content": "fixture"}],
            )))

    def test_reason_category_separates_review_protocol_from_review_gates(self) -> None:
        from app.services.harness_runtime import _reason_category

        for reason in (
            "local_review_previous_failure",
            "local_review_request_unresolved",
            "research_review_protocol_retries_exhausted",
            "research_review_not_recoverable",
            "review_unavailable",
        ):
            with self.subTest(reason=reason):
                self.assertEqual(_reason_category(reason), "execution/protocol")

        for reason in (
            "continuation_review_proof_required",
            "complete_independent_review_first",
            "work_item_dependency_not_accepted",
            "section_review_blocked",
        ):
            with self.subTest(reason=reason):
                self.assertEqual(_reason_category(reason), "gate/dependency")

        self.assertEqual(_reason_category("local_review_retry_exhausted"), "cost/resource")
        self.assertEqual(
            _reason_category("unrecognized_review_transport_error"), "execution/protocol"
        )

    def test_model_call_is_one_logical_call_and_one_attempt_with_usage(self) -> None:
        self.invoke()
        saved = HarnessLedger(
            self.ledger.path,
            task_id="task-fixture",
            budget_run_id="budget-fixture",
        ).snapshot()
        self.assertEqual(len(saved["logical_calls"]), 1)
        self.assertEqual(len(saved["attempts"]), 1)
        self.assertEqual(saved["attempts"][0]["kind"], "model")
        self.assertTrue(saved["attempts"][0]["usage_complete"])
        self.assertEqual(saved["attempts"][0]["usage"]["output_tokens"], 5)
        self.assertGreater(saved["active_time_seconds"], 0)
        self.assertNotIn("messages", saved["attempts"][0]["request"])

    def test_prep_local_budget_and_unified_ledger_both_record_call(self) -> None:
        local = CallBudget(Path(self.temp.name) / "prep-budget.json")
        token = call_budget._CURRENT.set(local)
        try:
            self.invoke()
        finally:
            call_budget._CURRENT.reset(token)
        self.assertEqual(len(local.snapshot()["logical_calls"]), 1)
        self.assertEqual(len(local.snapshot()["attempts"]), 1)
        self.assertEqual(len(self.ledger.snapshot()["logical_calls"]), 1)
        self.assertEqual(len(self.ledger.snapshot()["attempts"]), 1)

    def test_tool_action_has_separate_logical_and_attempt_records(self) -> None:
        with harness_budget_context(self.ledger):
            with observed_tool("fixture_search", stage="research", request={"query": "safe"}):
                time.sleep(0.001)
        saved = self.ledger.snapshot()
        self.assertEqual(len(saved["logical_calls"]), 1)
        self.assertEqual(len(saved["attempts"]), 1)
        self.assertEqual(saved["attempts"][0]["kind"], "tool")
        self.assertTrue(saved["attempts"][0]["usage_complete"])
        self.assertEqual(saved["logical_calls"][0]["operation"], "tool")
        self.assertEqual(saved["tool_actions"][0]["name"], "fixture_search")
        self.assertEqual(saved["tool_actions"][0]["attempt_ids"], [saved["attempts"][0]["id"]])

    def test_phase_span_charges_only_time_outside_child_attempts(self) -> None:
        self.raw.messages.create.return_value = SimpleNamespace(
            usage=SimpleNamespace(
                input_tokens=4,
                output_tokens=2,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            )
        )
        with harness_budget_context(self.ledger):
            with active_span(stage="research", operation="material_review"):
                self.invoke()
        saved = self.ledger.snapshot()
        phase = saved["phase_spans"][0]
        child = saved["logical_calls"][-1]
        self.assertEqual(child["parent_logical_call_id"], phase["logical_call_id"])
        self.assertEqual(len(saved["attempts"]), 1)
        self.assertLessEqual(
            saved["active_time_seconds"],
            saved["attempts"][0]["active_time_seconds"]
            + phase["unassigned_active_time_seconds"] + 0.00001,
        )

    def test_inflight_active_time_reservation_survives_reload(self) -> None:
        self.ledger.data["active_time_limit_seconds"] = 10
        logical_id = self.ledger.logical(stage="research")
        attempt_id = self.ledger.attempt(
            logical_id, {"max_tokens": 8}, reserved_active_seconds=8
        )
        resumed = HarnessLedger(
            self.ledger.path,
            task_id="task-fixture",
            budget_run_id="budget-fixture",
        )
        self.assertEqual(resumed.attempt_reservation(attempt_id), 8)
        self.assertAlmostEqual(resumed.remaining_seconds(), 2, places=3)
        self.assertFalse(resumed.snapshot()["usage_complete"])

    def test_concurrent_model_calls_reserve_only_their_timeout(self) -> None:
        self.ledger.data["active_time_limit_seconds"] = 10
        entered = threading.Barrier(3)
        release = threading.Event()
        self.addCleanup(release.set)

        def respond(**kwargs: Any) -> SimpleNamespace:
            entered.wait(timeout=2)
            if not release.wait(2):
                raise AssertionError("fixture response was not released")
            return SimpleNamespace(usage=SimpleNamespace(
                input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                cache_creation_input_tokens=0))

        self.raw.messages.create.side_effect = respond
        with harness_budget_context(self.ledger), ThreadPoolExecutor(max_workers=2) as pool:
            def invoke() -> Any:
                return llm._ObservedClient(options={"timeout": 2}).messages.create(
                    model="fixture", max_tokens=16,
                    messages=[{"role": "user", "content": "fixture"}])

            futures = [pool.submit(copy_context().run, invoke) for _ in range(2)]
            try:
                entered.wait(timeout=2)
                saved = HarnessLedger(self.ledger.path, task_id="task-fixture",
                                      budget_run_id="budget-fixture")
                reservations = [item["reserved_active_seconds"]
                                for item in saved.snapshot()["attempts"]]
                self.assertEqual(len(reservations), 2)
                self.assertTrue(all(0 < value <= 2 for value in reservations))
                self.assertGreaterEqual(saved.remaining_seconds(), 6)
                self.assertFalse(saved.snapshot()["usage_complete"])
            finally:
                release.set()
            for future in futures:
                future.result(timeout=2)
        self.assertTrue(self.ledger.snapshot()["usage_complete"])

    def test_each_network_retry_is_a_separate_attempt(self) -> None:
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"fixture result"

        def request() -> str:
            return tools._http_read(
                Request("https://fixture.test/search?q=fixture",
                        headers={"Authorization": "Bearer fixture-secret"}),
                lambda result: str(result.read().decode()),
                provider="fixture", action="search", timeout=1,
            )

        with (harness_budget_context(self.ledger),
              patch.object(time, "sleep", return_value=None),
              patch.object(tools.urllib.request, "getproxies", return_value={}),
              patch.object(tools.urllib.request, "proxy_bypass", return_value=True),
              patch.object(OpenerDirector, "open", side_effect=[
                  URLError("fixture network failure"), response]),
              patch.object(tools, "run_tool_attempt", wraps=run_tool_attempt) as attempts):
            with observed_tool("fixture_search", stage="research"):
                self.assertEqual(tools._net_retry(request), "fixture result")
        self.assertEqual(attempts.call_count, 2)
        self.assertEqual(attempts.call_args_list[0].kwargs["route"],
                         attempts.call_args_list[1].kwargs["route"])
        saved = self.ledger.snapshot()
        self.assertEqual(len(saved["logical_calls"]), 1)
        self.assertEqual(len(saved["attempts"]), 2)
        self.assertEqual([item["status"] for item in saved["attempts"]], ["failed", "finished"])
        self.assertEqual(len(saved["tool_actions"]), 1)
        self.assertNotIn("fixture-secret", json.dumps(saved))

    def test_http_redirect_has_own_attempt_and_drops_cross_origin_auth(self) -> None:
        headers = HTTPMessage()
        headers["Location"] = "https://other.test/result"
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"redirect result"
        with (harness_budget_context(self.ledger),
              patch.object(tools.urllib.request, "getproxies", return_value={}),
              patch.object(tools.urllib.request, "proxy_bypass", return_value=True),
              patch.object(OpenerDirector, "open", side_effect=[
                  HTTPError("https://fixture.test/start", 302, "Found", headers, None),
                  response]) as transport):
            with observed_tool("fixture_fetch", stage="research"):
                result = tools._http_read(
                    Request("https://fixture.test/start", headers={
                        "Authorization": "Bearer fixture-secret", "X-Api-Key": "fixture-key",
                        "Cookie": "fixture-cookie"}),
                    lambda received: bytes(received.read()),
                    provider="fixture", action="fetch", timeout=1,
                )
        self.assertEqual(result, b"redirect result")
        self.assertEqual(transport.call_count, 2)
        redirected = transport.call_args_list[1].args[0]
        self.assertEqual(redirected.full_url, "https://other.test/result")
        self.assertEqual(redirected.get_header("Host"), "other.test")
        for name in ("Authorization", "X-api-key", "Cookie"):
            self.assertFalse(redirected.has_header(name))
        saved = self.ledger.snapshot()
        self.assertEqual(len(saved["attempts"]), 2)
        self.assertEqual([item["status"] for item in saved["attempts"]], ["failed", "finished"])

    def test_late_tool_result_is_not_returned_after_deadline(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        self.ledger.data["active_time_limit_seconds"] = 0.04
        self.ledger.save()

        def slow() -> str:
            release.wait(1)
            return "late tool result"

        returned: list[str] = []
        with harness_budget_context(self.ledger):
            with self.assertRaises(DeadlineExceeded):
                with observed_tool("fixture_fetch", stage="research"):
                    returned.append(run_tool_attempt(slow))
        release.set()
        saved = self.ledger.snapshot()
        self.assertEqual(returned, [])
        self.assertEqual(len(saved["attempts"]), 1)
        self.assertEqual(saved["attempts"][0]["status"], "failed")
        self.assertFalse(saved["attempts"][0]["usage_complete"])

    def test_missing_model_usage_is_unknown_and_reservation_is_kept(self) -> None:
        self.raw.messages.create.return_value = SimpleNamespace()
        self.invoke(SimpleNamespace())
        saved = self.ledger.snapshot()
        attempt = saved["attempts"][0]
        self.assertFalse(attempt["usage_complete"])
        self.assertIsNone(attempt["usage"]["output_tokens"])
        self.assertGreater(attempt["reserved_active_seconds"], 0)
        self.assertFalse(saved["usage_complete"])

    def test_cumulative_deadline_blocks_new_model_call(self) -> None:
        self.ledger.data["active_time_limit_seconds"] = 1
        self.ledger.data["active_time_seconds"] = 0.99
        self.ledger.save()
        self.raw.messages.create.side_effect = lambda **_: time.sleep(0.2)
        with harness_budget_context(self.ledger):
            with self.assertRaises(DeadlineExceeded):
                llm._ObservedClient().messages.create(
                    model="fixture",
                    max_tokens=8,
                    messages=[{"role": "user", "content": "fixture"}],
                )
        self.assertEqual(self.raw.messages.create.call_count, 1)
        self.assertFalse(self.ledger.snapshot()["attempts"][0]["usage_complete"])


if __name__ == "__main__":
    unittest.main()
