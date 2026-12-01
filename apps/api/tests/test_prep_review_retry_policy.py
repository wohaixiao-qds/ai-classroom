"""Approved B policy through real SDK requests and persistent local/shared ledgers."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from anthropic import Anthropic

from app.core import call_budget, llm
from app.core.call_budget import BudgetExceeded, CallBudget, HarnessLedger, harness_budget_context
from app.core.deadline import DeadlineExceeded
from app.services import evidence_review

POLICY = "prep-review-retries-v2"


def record_observation(name: str, **values: Any) -> None:
    root = getattr(sys.modules.get("offline_guard"), "ROOT", None)
    if isinstance(root, Path):
        (root / f"b-{name}.json").write_text(
            json.dumps(values, ensure_ascii=False, indent=2, default=str) + "\n")


class PrepReviewRetryPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "prep.json"
        self.budget = CallBudget(self.path, review_policy=POLICY)
        self.budget.save()
        token = call_budget._CURRENT.set(self.budget)
        self.addCleanup(call_budget._CURRENT.reset, token)
        final_token = call_budget._FINAL.set(False)
        self.addCleanup(call_budget._FINAL.reset, final_token)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.ledger = HarnessLedger(self.root / "ledger.json", task_id="fixture-task",
                                   budget_run_id="fixture-budget")
        self.enterContext(harness_budget_context(self.ledger))
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.stop_reason = "end_turn"
        self.local_error = False
        self.network_errors = 0
        self.body: Any = {"items": [{"id": "p1", "verdict": "supported",
                                     "reason": "quotation supports this claim"}]}
        self.client = Anthropic(api_key="offline-fixture", base_url="https://b.fixture",
            max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(self.respond)))
        self.addCleanup(self.client.close)
        self.enterContext(patch.object(llm, "_raw_client", return_value=self.client))
        self.claims = [{"id": "p1", "text": "bounded claim", "quote": "bounded claim"}]

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        if self.local_error:
            raise TypeError("fixture observer implementation error")
        if self.network_errors:
            self.network_errors -= 1
            raise httpx.ConnectError("fixture connection reset", request=request)
        if self.status != 200:
            return httpx.Response(self.status, json=self.body,
                                  headers={"request-id": "b-fixture-error"})
        return httpx.Response(200, json={"id": "b-fixture", "type": "message",
            "role": "assistant", "model": "fixture",
            "content": [{"type": "text", "text": self.body if isinstance(self.body, str)
                         else json.dumps(self.body)}], "stop_reason": self.stop_reason,
            "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 12,
                "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})

    def review(self, **kwargs: Any) -> dict[str, Any]:
        return evidence_review.review_claims(self.claims, course_mode=True, **kwargs)

    def test_eof_two_attempts_one_logical_no_format_charge_or_third_on_resume(self) -> None:
        self.status, self.body = 502, {"error": {"type": "api_error",
            "message": "upstream POST: EOF"}}
        result = self.review()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(self.budget.snapshot()["logical_calls"]), 1)
        self.assertEqual(len(self.ledger.snapshot()["logical_calls"]), 1)
        self.assertEqual(self.budget.snapshot()["format_retries"], 0)
        self.assertFalse(self.budget.snapshot()["usage_complete"])
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        before = len(self.requests)
        resumed = self.review(previous=result)
        self.assertEqual(len(self.requests), before)
        self.assertEqual(resumed["items"][0]["verdict"], "unreviewed")
        record_observation("eof-bounded", local=self.budget.snapshot(),
                           shared=self.ledger.snapshot(), first=result, resumed=resumed,
                           requests=self.requests)

    def test_nonfinal_format_uses_two_repairs_and_final_can_use_remaining(self) -> None:
        self.body = "HTTP success, invalid final JSON"
        result = self.review()
        self.assertEqual(len(self.requests), 3)  # initial + two repairs
        self.assertEqual(self.budget.snapshot()["format_retries"], 2)
        self.assertEqual(self.budget.snapshot()["format_retries_nonfinal"], 2)
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        token = call_budget._FINAL.set(True)
        self.addCleanup(call_budget._FINAL.reset, token)
        self.body = {"items": [{"id": "p1", "verdict": "supported", "reason": "supported"}]}
        reviewed = self.review(previous=result)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.budget.snapshot()["format_retries"], 3)
        self.assertEqual(reviewed["items"][0]["verdict"], "supported")
        record_observation("format-final-reserve", local=self.budget.snapshot(),
                           initial=result, final=reviewed, requests=self.requests)

    def test_authentication_stops_without_spending_format_pool(self) -> None:
        self.status, self.body = 401, {"error": {"type": "authentication_error",
                                               "message": "fixture authentication"}}
        result = self.review()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.budget.snapshot()["format_retries"], 0)
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")

    def test_content_partial_returns_to_author_without_rejudging_or_format_charge(self) -> None:
        self.body = {"items": [{"id": "p1", "verdict": "partial",
                                "reason": "author must narrow the unsupported scope"}]}
        result = self.review()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.budget.snapshot()["format_retries"], 0)
        self.assertEqual(result["items"][0]["verdict"], "partial")

    def test_unclassified_502_and_reported_output_exhaustion_are_not_transport(self) -> None:
        for message, category in (("unclassified service failure", "service_unclassified"),
                                  ("empty-reply: reasoning token budget exhausted",
                                   "output_resource")):
            self.claims[0]["text"] = message
            self.status, self.body = 502, {"error": {"message": message}}
            before = len(self.requests)
            result = self.review()
            self.assertEqual(len(self.requests) - before, 1)
            self.assertEqual(result["attempts"][-1]["category"], category)
            self.assertEqual(self.budget.snapshot()["format_retries"], 0)

    def test_local_observer_exception_is_not_retried_as_network(self) -> None:
        self.local_error = True
        result = self.review()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(result["attempts"][-1]["category"], "code")

    def test_sdk_connection_failure_then_success_is_two_identical_attempts(self) -> None:
        self.network_errors = 1
        result = self.review()
        self.assertEqual(result["items"][0]["verdict"], "supported")
        self.assertEqual(self.requests[0], self.requests[1])
        self.assertEqual(len(self.budget.snapshot()["logical_calls"]), 1)
        self.assertEqual(self.budget.snapshot()["format_retries"], 0)
        self.assertFalse(self.budget.snapshot()["usage_complete"])

    def test_transport_permission_cannot_spend_final_attempt_reserve(self) -> None:
        self.budget.data["limits"]["attempts"] = 17
        self.status, self.body = 502, {"error": {"message": "upstream POST: EOF"}}
        result = self.review()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(result["attempts"][-1]["error"], "budget_exhausted")
        self.assertEqual(self.budget.snapshot()["format_retries"], 0)
        self.assertEqual(self.budget.remaining(final=True)["attempts"], 16)

    def test_max_tokens_cannot_accept_valid_looking_items_or_spend_format_pool(self) -> None:
        self.stop_reason = "max_tokens"
        result = self.review()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        self.assertEqual(result["attempts"][-1]["category"], "output_resource")
        self.assertEqual(self.budget.snapshot()["format_retries"], 0)

    def test_final_can_spend_all_three_remaining_repairs(self) -> None:
        token = call_budget._FINAL.set(True)
        self.addCleanup(call_budget._FINAL.reset, token)
        self.body = "invalid JSON"
        self.review()
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.budget.snapshot()["format_retries"], 3)
        self.assertEqual(self.budget.snapshot()["format_retries_nonfinal"], 0)
        record_observation("final-three-repairs", local=self.budget.snapshot(),
                           requests=self.requests)

    def test_format_pool_is_atomic_and_survives_reload(self) -> None:
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.budget.retry_review(), range(8)))
        self.assertEqual(sum(results), 2)
        resumed = CallBudget(self.path, review_policy=POLICY)
        self.assertEqual(resumed.remaining()["review_retries"], 0)
        self.assertEqual(resumed.remaining(final=True)["review_retries"], 1)
        self.assertFalse(resumed.retry_review())
        token = call_budget._FINAL.set(True)
        try:
            self.assertTrue(resumed.retry_review())
            self.assertFalse(resumed.retry_review())
        finally:
            call_budget._FINAL.reset(token)

    def test_first_closed_transport_failure_resumes_same_logical_and_unknown(self) -> None:
        self.status, self.body = 502, {"error": {"message": "upstream POST: EOF"}}
        reserve = self.budget.attempt
        calls = 0

        def before_second(logical: str, request: dict[str, Any]) -> str:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise DeadlineExceeded("fixture local deadline before second attempt")
            return reserve(logical, request)

        with patch.object(self.budget, "attempt", side_effect=before_second):
            result = self.review()
        self.assertEqual(len(self.requests), 1)
        self.budget = CallBudget(self.path, review_policy=POLICY)
        token = call_budget._CURRENT.set(self.budget)
        self.addCleanup(call_budget._CURRENT.reset, token)
        before = self.path.read_bytes()
        required = evidence_review.review_resource_requirements(
            self.claims, course_mode=True, previous=result, budget=self.budget)
        self.assertEqual(required["logical_calls"], 0)
        self.assertEqual(required["review_retries"], 0)
        self.assertEqual(self.path.read_bytes(), before)
        self.status, self.body = 200, {"items": [{"id": "p1", "verdict": "supported",
                                                "reason": "supported"}]}
        reviewed = self.review(previous=result)
        self.assertEqual(reviewed["items"][0]["verdict"], "supported")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(self.budget.snapshot()["logical_calls"]), 1)
        self.assertEqual(len(self.ledger.snapshot()["logical_calls"]), 1)
        self.assertFalse(self.budget.snapshot()["usage_complete"])
        record_observation("resume-one-transport", local=self.budget.snapshot(),
                           shared=self.ledger.snapshot(), first=result, resumed=reviewed,
                           projected=required, requests=self.requests)

    def test_unclosed_request_is_inspectable_without_provider_or_reset(self) -> None:
        request = evidence_review._review_batch_request(evidence_review._review_prompt(
            course_mode=True, review_scope="block"),
            evidence_review.settings.evidence_review_model or evidence_review.settings.llm_model,
            self.claims, review_scope="block", feedback={})
        with call_budget.call_stage("review:block"):
            logical = self.budget.review_logical(request)
            self.budget.attempt(logical, request)
        result = self.review()
        self.assertEqual(self.requests, [])
        self.assertEqual(result["attempts"][-1]["blocking_reason"],
                         "local_review_request_unresolved")

    def test_resource_shortfall_does_not_consume_format_repair(self) -> None:
        self.body = "invalid JSON"
        self.budget.data["limits"].update(logical_calls=13)
        result = self.review()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.budget.snapshot()["format_retries"], 0)
        self.assertEqual(result["attempts"][-1]["blocking_reason"],
                         "local_logical_calls_exhausted")

    def test_compatible_unchanged_items_are_reused_after_author_narrows_partial(self) -> None:
        self.claims.append({"id": "p2", "text": "too broad", "quote": "narrow scope"})
        self.body = {"items": [{"id": "p1", "verdict": "supported", "reason": "supported"},
                                {"id": "p2", "verdict": "partial", "reason": "narrow this"}]}
        first = self.review()
        self.claims[1]["text"] = "narrow scope"
        self.body = {"items": [{"id": "p2", "verdict": "supported", "reason": "now supported"}]}
        result = self.review(previous=first)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual([item["verdict"] for item in result["items"]], ["supported"] * 2)
        self.assertNotIn('"id": "p1"', self.requests[-1]["messages"][0]["content"])
        self.assertEqual(self.budget.snapshot()["format_retries"], 0)

    def test_policy_mismatch_never_creates_a_new_budget_path(self) -> None:
        legacy = self.root / "legacy.json"
        old = CallBudget(legacy)
        old.retry_review()
        raw = legacy.read_bytes()
        with self.assertRaisesRegex(ValueError, "政策"):
            CallBudget(legacy, review_policy=POLICY)
        self.assertEqual(legacy.read_bytes(), raw)
        with self.assertRaisesRegex(ValueError, "政策"):
            self.budget.require_review_policy(None)

    def test_recovery_projection_does_not_mutate_or_claim_exhausted_format(self) -> None:
        self.body = "invalid JSON"
        previous = self.review()
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        with self.assertRaisesRegex(BudgetExceeded, "local_review_retry_exhausted"):
            evidence_review.review_resource_requirements(
                self.claims, course_mode=True, previous=previous, budget=self.budget)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        final = evidence_review.review_resource_requirements(
            self.claims, course_mode=True, previous=previous, budget=self.budget, final=True)
        self.assertEqual(final["review_retries"], 1)


class PrepReviewBIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        import test_harness_vertical

        self.fixture = test_harness_vertical.HarnessVerticalTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def test_marked_revision_exact_budget_and_recovery_claim_boundary(self) -> None:
        from app.core import harness_store
        from app.services import harness_runtime as runtime

        fixture = self.fixture
        started, _ = fixture.research_step()
        task = started["task_id"]
        manifest = harness_store.get_current_revision(task)["manifest"]
        self.assertEqual(manifest["prep_review_retry_policy"], POLICY)
        runtime.run_next_work_item(task, workers={"plan": runtime.run_plan_work_item},
            idempotency_key="b-plan", ledger_root=fixture.fixture.ledger_root)
        budget = fixture.local_budget(started)
        self.assertEqual(budget.review_policy, POLICY)

        class PersistentIssue(dict[str, Any]):
            def pop(self, key: str, default: Any = None) -> Any:
                return self.get(key, default)

        fixture.section_issues = PersistentIssue({"s1:1": {
            "verdict": "unreviewed", "reason": "fixture missing valid item"}})
        failed = runtime.run_next_work_item(task,
            workers={"section": runtime.run_section_work_item},
            idempotency_key="b-section-format", ledger_root=fixture.fixture.ledger_root)
        self.assertEqual(failed.result.outcome, "blocked")
        budget = fixture.local_budget(started)
        self.assertEqual(budget.snapshot()["format_retries"], 2)
        self.assertEqual(budget.remaining(final=True)["review_retries"], 1)
        plan = runtime.preview_recovery_plan(task, ledger_root=fixture.fixture.ledger_root)
        blocked = next(work for work in plan["work_items"]
                       if work["work_item_id"] == failed.work_item["work_item_id"])
        self.assertEqual(blocked["reason_code"], "local_review_retry_exhausted")
        before = len(fixture.requests)
        with self.assertRaisesRegex(runtime.RecoveryPlanError, "local_review_retry_exhausted"):
            runtime.start_planned_attempt(plan, blocked["work_item_id"],
                idempotency_key="no-b-claim", ledger_root=fixture.fixture.ledger_root)
        self.assertEqual(len(fixture.requests), before)
        selected = runtime.next_dispatchable_work_item(plan)
        self.assertNotEqual(selected["work_item_id"], blocked["work_item_id"])
        fixture.section_issues = {}
        result = runtime.run_claimed_work_item(plan, selected["work_item_id"],
            worker=runtime.run_section_work_item, idempotency_key="b-independent-first-review",
            ledger_root=fixture.fixture.ledger_root)
        self.assertEqual(result.outcome, "succeeded", result.value)
        old_plan = runtime.preview_recovery_plan(task, ledger_root=fixture.fixture.ledger_root)
        budget = fixture.local_budget(started)
        budget.logical()
        selected = runtime.next_dispatchable_work_item(old_plan)
        with self.assertRaisesRegex(runtime.RecoveryPlanError, "stale"):
            runtime.start_planned_attempt(old_plan, selected["work_item_id"],
                idempotency_key="b-drift", ledger_root=fixture.fixture.ledger_root)
        record_observation("actual-work-item-boundary", manifest=manifest,
            stopped=plan, selected=selected, runtime=harness_store.get_runtime_snapshot(task),
            local=fixture.local_budget(started).snapshot(), requests=fixture.requests)

    def test_unmarked_revision_uses_legacy_budget_without_reclassification(self) -> None:
        from app.core import harness_store
        from app.services import harness_runtime as runtime

        original = harness_store._revision_manifest
        with patch.object(harness_store, "_revision_manifest", side_effect=lambda contract,
                contract_hash, **_kwargs: original(contract, contract_hash)):
            started, _ = self.fixture.research_step()
        task = started["task_id"]
        self.assertNotIn("prep_review_retry_policy", harness_store.get_current_revision(task)[
            "manifest"])
        runtime.run_next_work_item(task, workers={"plan": runtime.run_plan_work_item},
            idempotency_key="legacy-plan", ledger_root=self.fixture.fixture.ledger_root)
        budget = self.fixture.local_budget(started)
        self.assertIsNone(budget.review_policy)
        for _ in range(3):
            self.assertTrue(budget.retry_review())
        raw = budget.path.read_bytes()
        self.assertFalse(CallBudget(budget.path, harness_scope=(task, started["revision_id"])
                         ).retry_review())
        self.assertEqual(budget.path.read_bytes(), raw)
        self.assertNotIn("format_retries", json.loads(raw))

    def test_author_transport_cannot_gain_an_outer_third_attempt(self) -> None:
        from app.core import harness_store
        from app.services import harness_runtime as runtime

        fixture = self.fixture
        started, _ = fixture.research_step()
        requests: list[bytes] = []

        def eof(request: httpx.Request) -> httpx.Response:
            requests.append(request.content)
            return httpx.Response(502, json={"error": {"message": "upstream POST: EOF"}})

        with Anthropic(api_key="offline-fixture", base_url="https://author.fixture",
                max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(eof))) as raw:
            with patch.object(llm, "_raw_client", return_value=raw):
                failed = runtime.run_next_work_item(started["task_id"],
                    workers={"plan": runtime.run_plan_work_item}, idempotency_key="b-author-eof",
                    ledger_root=fixture.fixture.ledger_root)
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0], requests[1])
        budget = fixture.local_budget(started).snapshot()
        self.assertEqual(len(budget["logical_calls"]), 1)
        self.assertEqual(len(budget["attempts"]), 2)
        self.assertEqual(budget["format_retries"], 0)
        self.assertFalse(budget["usage_complete"])
        saved = harness_store.read_latest_checkpoint(failed.work_item["work_item_id"])
        failures = saved["envelope"]["state"]["runtime"]["call_failures"]["plan"]
        self.assertEqual(len(failures), 1)
        self.assertFalse(failures[0]["retryable"])
        record_observation("author-no-outer-third", local=budget, failures=failures,
                           requests=[json.loads(request) for request in requests])

    def test_legacy_confirmed_course_remains_readable(self) -> None:
        from app.core import harness_store

        original = harness_store._revision_manifest
        with patch.object(harness_store, "_revision_manifest", side_effect=lambda contract,
                contract_hash, **_kwargs: original(contract, contract_hash)):
            self.fixture.test_actual_final_preview_confirmation_and_tutor_use_same_candidate_bytes()


if __name__ == "__main__":
    unittest.main()
