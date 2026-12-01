"""One Research format opportunity, without resetting local or shared budgets."""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import test_harness_checkpoint_recovery
import test_harness_vertical

from app.agent import research
from app.core import harness_store
from app.core.config import settings
from app.core.trace import digest
from app.services import harness_runtime
from app.services import research_progress as progress_module
from app.services.evidence_review import review_claims
from app.services.research_progress import (
    CheckpointCommitError,
    MaterialProgress,
    research_review_context,
)

# Recorded final text only; no thinking blocks. SHA256 bound by the test.
_RESPONSE023 = (
    '{"gaps":[],"requirements":[{"id":"operation:explain-boundary","status"'
    ':"covered","reason":"已由模型文本意图、Harness执行工具调用、tool_result回填及Harness决定停止的'
    '材料组成工具调用流程，能标注意图、执行和停止归属。","point_ids":["g1p1","g1p3","g1p5","g3p1","g'
    '3p5","g3p6","g3p9"]},{"id":"operation:diagnose-failure","status":"cove'
    'red","reason":"已提供长任务案例中的可观察失败现象、显式提示、状态文件、测试和可观测性条件，可对模型、Harness或二者交互'
    '失败作可复核归因。","point_ids":["g5p5","g5p6","g5p7","g5p8","g5p9","g6p4","g6p'
    '5","g6p6"]},{"id":"criterion:boundary","status":"covered","reason":"解释'
    '覆盖模型输出意图、Harness调用模型和处理工具调用、Harness停止职责，以及scaffolding和软件侧状态上下文管理。","po'
    'int_ids":["g1p1","g1p2","g1p3","g1p5","g3p9","g3p11","g4p1","g4p3"]},{'
    '"id":"criterion:diagnosis","status":"covered","reason":"失败归因引用了耗尽上下文、提'
    '前宣布完成、缺少端到端验证、环境欠指定和缺少可观测性等冻结材料支持的可观察证据。","point_ids":["g5p1","g5p2","'
    'g5p3","g5p5","g5p6","g5p9","g6p4","g6p5"]},{"id":"evidence:claims-grou'
    'nded","status":"covered","reason="关键事实点均配有冻结原文quote和来源身份，且g3p12、g6p6对早'
    '前表述作限定，未把推断冒充原文事实。","point_ids":["g1p1","g1p3","g3p5","g3p12","g4p3","'
    'g5p5","g5p6","g5p9","g6p4","g6p6"]},{"id":"depth","status":"covered","'
    'reason="材料不止给定义，包含五步工具调用流程、状态管理限制、多类失败模式、Harness修复机制和停止条件，达到intermedia'
    'te深度。","point_ids":["g3p5","g4p1","g5p1","g5p2","g5p3","g5p9","g6p4","'
    'g6p6"]},{"id":"applicability","status":"covered","reason="材料限定在冻结的Agen'
    't与Harness术语和案例条件内，明确不据此判断供应商当前产品能力，也未引入供应商价格比较或生产环境部署操作。","point_ids":'
    '["g1p4","g5p5","g5p7","g5p8","g6p1","g6p5","g6p6"]}]}'
)


class ResearchFormatCounterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "material.json"
        self.progress = MaterialProgress(self.path, "topic", "scope", {})
        self.progress.budget.update(
            research_format_policy="research-format-repair-v1", research_format_repairs=0)

    def failure(self) -> None:
        self.progress.record_review_failure(
            scope="coverage", input_hash="a" * 64, category="format", complete=True)

    def test_once_is_persistent_across_restore_and_scope(self) -> None:
        self.failure()
        self.assertTrue(self.progress.claim_format_repair("coverage", "a" * 64))
        restored = MaterialProgress(self.path, "topic", "scope", {})
        restored.record_review_failure(
            scope="material", input_hash="b" * 64, category="format", complete=True)
        self.assertFalse(restored.claim_format_repair("material", "b" * 64))
        self.assertEqual(restored.budget["research_format_repairs"], 1)

    def test_concurrent_callers_cannot_claim_twice(self) -> None:
        self.failure()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.progress.claim_format_repair(
                "coverage", "a" * 64), range(2)))
        self.assertEqual(sorted(results), [False, True])

    def test_nonformat_or_incomplete_cannot_spend(self) -> None:
        for category, complete in [("transport", False), ("deadline", False),
                                   ("configuration", True), ("content", True),
                                   ("format", False), ("unknown", False)]:
            with self.subTest(category=category, complete=complete):
                self.progress.record_review_failure(
                    scope="coverage", input_hash="a" * 64,
                    category=category, complete=complete)
                self.assertFalse(self.progress.claim_format_repair("coverage", "a" * 64))
                self.assertEqual(self.progress.budget["research_format_repairs"], 0)

    def test_wrong_input_and_no_time_are_pure_rejections(self) -> None:
        self.failure()
        before = copy.deepcopy(self.progress.state)
        decision = progress_module.research_format_admission(
            self.progress.state, "coverage", "b" * 64, remaining_seconds=100)
        self.assertEqual(decision, "research_format_input_changed")
        self.assertEqual(progress_module.research_format_admission(
            self.progress.state, "coverage", "a" * 64, remaining_seconds=0),
            "research_format_budget_exhausted")
        self.assertEqual(self.progress.state, before)

    def test_legacy_state_does_not_implicitly_gain_opportunity(self) -> None:
        legacy = MaterialProgress(None, "topic", "scope", {})
        legacy.record_review_failure(
            scope="coverage", input_hash="a" * 64, category="format", complete=True)
        self.assertFalse(legacy.claim_format_repair("coverage", "a" * 64))
        self.assertNotIn("research_format_repairs", legacy.budget)
        self.assertIsInstance(json.dumps(legacy.state), str)


class ResearchFormatWireTests(unittest.TestCase):
    """Real Messages SDK; only the HTTP transport supplies scripted responses."""

    def setUp(self) -> None:
        self.fixture = test_harness_vertical.HarnessVerticalTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.enterContext(patch.object(settings, "zhipu_api_key_backup", ""))
        self.requests: list[dict[str, Any]] = []
        self.answers: list[tuple[int, str, str]] = []
        self.fixture.client._client._transport.handler = self.handler
        self.progress = MaterialProgress(
            Path(self.fixture.fixture.temp.name) / "format.json", "topic", "scope", {})
        self.progress.budget.update(
            research_format_policy="research-format-repair-v1", research_format_repairs=0)
        self.context = harness_runtime.bind_research_context_to_contract(
            self.fixture.fixture.contract, {})
        self.material: dict[str, Any] = {
            "sources": [{"id": 1, "title": "原文", "url": self.fixture.urls[0]}],
            "groups": [{"heading": "运行", "points": [
                {"text": "Harness执行工具", "quote": self.fixture.quote, "source_id": 1}]}],
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        self.assertTrue(self.answers, "Unexpected third review request")
        status, text, stop = self.answers.pop(0)
        if status != 200:
            return httpx.Response(status, json={"type": "error", "error": {
                "type": "api_error", "message": text}})
        body = self.fixture.message([{"type": "text", "text": text}], stop)
        if hasattr(self, "usage_override"):
            body["usage"] = self.usage_override
        return httpx.Response(200, json=body)

    def valid_answer(self, *, missing: bool = False) -> str:
        required = research._coverage_constraints(self.context)["required_items"]
        return json.dumps({"gaps": ["缺少运行示例"] if missing else [], "requirements": [
            {"id": item["id"], "status": "missing" if missing else "covered",
             "reason": "固定SDK协议夹具", "point_ids": [] if missing else ["g1p1"]}
            for item in required]}, ensure_ascii=False)

    def review(self) -> list[str]:
        with research_review_context(self.progress):
            return research.review_material_coverage(self.material, self.context)

    def test_format_repair_has_precise_feedback_and_bound_request(self) -> None:
        bad = '{"gaps"=[]}'
        self.answers = [(200, bad, "end_turn"), (200, self.valid_answer(), "end_turn")]
        self.assertEqual(self.review(), [])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0]["messages"][0], self.requests[1]["messages"][0])
        feedback = self.requests[1]["messages"][-1]["content"]
        self.assertIn("Expecting ':' delimiter", feedback)
        self.assertIn('"column": 8', feedback)
        self.assertIn("不得为了格式通过改判", feedback)
        self.assertEqual(self.progress.budget["research_format_repairs"], 1)
        receipt = self.material["research_coverage_review"]
        self.assertEqual(receipt["request_hash"], digest(self.requests[-1]))
        rebuilt = research._coverage_review_binding(self.material, self.context)
        self.assertEqual(rebuilt["request_hash"], receipt["request_hash"])

    def test_second_format_failure_stops_without_a_third_request(self) -> None:
        self.answers = [(200, '{"gaps"=[]}', "end_turn")] * 2
        self.assertTrue(self.review())
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.progress.budget["research_format_repairs"], 1)
        self.assertEqual(self.material["research_coverage_review"]["status"], "failed")
        self.assertTrue(self.review())
        self.assertEqual(len(self.requests), 2)

    def test_content_gaps_do_not_consume_format_opportunity(self) -> None:
        self.answers = [(200, self.valid_answer(missing=True), "end_turn")]
        self.assertTrue(self.review())
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.progress.budget["research_format_repairs"], 0)
        self.assertEqual(self.progress.state["review_failure"]["category"], "content")

    def test_service_and_truncation_do_not_consume_format_opportunity(self) -> None:
        for status, text, stop in ((503, "unavailable", "end_turn"),
                                   (401, "unauthorized", "end_turn"),
                                   (200, self.valid_answer(), "max_tokens")):
            with self.subTest(status=status, stop=stop):
                self.answers = [(status, text, stop)]
                self.requests.clear()
                self.assertTrue(self.review())
                self.assertEqual(len(self.requests), 1)
                self.assertEqual(self.progress.budget["research_format_repairs"], 0)

    def test_missing_required_field_is_reported_to_the_single_repair(self) -> None:
        self.answers = [(200, '{"gaps":[]}', "end_turn"),
                        (200, self.valid_answer(), "end_turn")]
        self.assertEqual(self.review(), [])
        self.assertEqual(len(self.requests[1]["messages"]), 2)
        self.assertIn("requirements", self.requests[1]["messages"][-1]["content"])
        self.assertEqual(self.progress.budget["research_format_repairs"], 1)

    def test_original_response023_is_strictly_rejected_then_diagnosed(self) -> None:
        self.assertEqual(hashlib.sha256(_RESPONSE023.encode()).hexdigest(),
                         "5a990c8d07d4d60be02d755ff8e3f805a83b869a679736afad55b53ecc3c90af")
        self.answers = [(200, _RESPONSE023, "end_turn"),
                        (200, self.valid_answer(missing=True), "end_turn")]
        self.assertTrue(self.review())  # Legal JSON with missing content still blocks.
        feedback = self.requests[1]["messages"][-1]["content"]
        self.assertIn("Expecting ':' delimiter", feedback)
        self.assertIn('"column": 875', feedback)
        self.assertNotEqual(digest(self.requests[0]), digest(self.requests[1]))
        self.assertEqual(self.material["research_coverage_review"]["status"], "blocked")

    def test_field_type_error_has_exact_path(self) -> None:
        self.answers = [(200, '{"gaps":[1]}', "end_turn"),
                        (200, self.valid_answer(), "end_turn")]
        self.assertEqual(self.review(), [])
        feedback = self.requests[1]["messages"][-1]["content"]
        self.assertIn('"loc": ["gaps", 0]', feedback)
        self.assertIn("string_type", feedback)

    def semantic(self, previous: dict[str, Any] | None = None) -> dict[str, Any]:
        with research_review_context(self.progress):
            return review_claims([{"id": "g1p1", "text": "claim", "quote": "quote"}],
                                 previous=previous, review_scope="material")

    def test_semantic_format_repair_retains_partial_and_has_diagnostic(self) -> None:
        self.answers = [(200, '{"items"=[]}', "end_turn"),
                        (200, '{"items":[{"id":"g1p1","verdict":"partial",'
                         '"reason":"缺少条件"}]}', "end_turn")]
        result = self.semantic()
        self.assertEqual(result["items"][0]["verdict"], "partial")
        self.assertEqual(self.progress.budget["research_format_repairs"], 1)
        self.assertIn("Expecting ':' delimiter",
                      self.requests[1]["messages"][-1]["content"])
        self.assertEqual(result["attempts"][-1]["request_hash"], digest(self.requests[-1]))

    def test_coverage_and_semantics_share_one_opportunity(self) -> None:
        self.answers = [(200, '{"gaps"=[]}', "end_turn"),
                        (200, self.valid_answer(), "end_turn")]
        self.assertEqual(self.review(), [])
        self.answers = [(200, '{"items"=[]}', "end_turn")]
        result = self.semantic()
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.progress.budget["research_format_repairs"], 1)

    def test_semantic_twice_invalid_has_no_legacy_three_retry_pool(self) -> None:
        self.answers = [(200, '{"items"=[]}', "end_turn")] * 2
        result = self.semantic()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        self.assertEqual(self.progress.budget["research_format_repairs"], 1)
        self.assertIn("research_format_retry_exhausted", result["error"])
        self.semantic(previous=result)
        self.assertEqual(len(self.requests), 2)

    def test_semantic_complete_receipt_reuses_offline_when_opportunity_spent(self) -> None:
        self.answers = [(200, '{"items":[{"id":"g1p1","verdict":"supported",'
                         '"reason":"原文支持"}]}', "end_turn")]
        first = self.semantic()
        self.progress.budget["research_format_repairs"] = 1
        second = self.semantic(previous=first)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(second["items"], first["items"])

    def test_semantic_unavailable_does_not_use_format_or_legacy_retry(self) -> None:
        self.answers = [(503, "service unavailable", "end_turn")]
        result = self.semantic()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        self.assertEqual(self.progress.budget["research_format_repairs"], 0)

    def test_unknown_usage_does_not_become_a_format_opportunity(self) -> None:
        full = {"input_tokens": 7, "output_tokens": 9,
                "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        variants = [None, {k: v for k, v in full.items() if k != "input_tokens"},
                    {k: v for k, v in full.items() if k != "output_tokens"},
                    {**full, "output_tokens": -1}, {**full, "input_tokens": True}]
        for usage in variants:
            with self.subTest(usage=usage):
                self.usage_override = usage
                self.requests.clear()
                self.answers = [(200, '{"gaps"=[]}', "end_turn")]
                self.assertTrue(self.review())
                self.assertEqual(self.progress.state["review_failure"]["category"], "unknown")
                self.assertFalse(self.progress.state["review_failure"]["complete"])
                self.assertEqual(len(self.requests), 1)
                self.answers = [(200, '{"items"=[]}', "end_turn")]
                result = self.semantic()
                self.assertEqual(result["items"][0]["verdict"], "unreviewed")
                self.assertFalse(result["usage_complete"])
                self.assertEqual(result["attempts"][0]["category"], "unknown")
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.progress.budget["research_format_repairs"], 0)
                if usage is None:
                    self.assertIsNone(result["usage"]["input_tokens"])
                    self.assertIsNone(result["usage"]["output_tokens"])

    def test_actual_research_loop_recovers_before_store_admission(self) -> None:
        coverage_requests: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            data = json.loads(request.content)
            if not data.get("tools") and "课程约束(程序注入" in data["messages"][0]["content"]:
                coverage_requests.append(data)
                if len(coverage_requests) == 1:
                    return httpx.Response(200, json=self.fixture.message(
                        [{"type": "text", "text": _RESPONSE023}]))
            return self.fixture.handler(request)

        self.fixture.client._client._transport.handler = handler
        start = harness_runtime.start_approved_harness_task
        with patch.object(harness_runtime, "start_approved_harness_task",
                          side_effect=lambda **kwargs: start(
                              **kwargs, research_format_policy="research-format-repair-v1")):
            started, _ = self.fixture.research_step()
        self.assertEqual(self.fixture.research_turns, 3)
        self.assertEqual(len(coverage_requests), 2)
        snapshot = harness_store.get_runtime_snapshot(started["task_id"])
        work = next(item for item in snapshot["work_items"] if item["kind"] == "research")
        self.assertEqual(work["status"], "accepted")
        checkpoint = harness_store.read_latest_checkpoint(work["work_item_id"])
        state = checkpoint["envelope"]["state"]
        self.assertEqual(state["budget"]["research_format_repairs"], 1)
        self.assertIn("coverage_format_repair", state)
        self.assertIn("material_review_receipt", state)
        self.assertEqual(state["budget"]["fetch_page"], 6)
        ledger = json.loads(next(self.fixture.fixture.ledger_root.rglob("*.json")).read_text())
        self.assertTrue(ledger["usage_complete"])
        self.assertEqual({row["budget_run_id"] for row in snapshot["attempts"]},
                         {started["budget_run"]["budget_run_id"]})


class ResearchFormatCheckpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_harness_checkpoint_recovery.HarnessCheckpointRecoveryTests()
        self.addCleanup(self.fixture.doCleanups)
        create = harness_store.create_task
        with patch.object(harness_store, "create_task", side_effect=lambda **kwargs: create(
                **kwargs, research_format_policy="research-format-repair-v1")):
            self.fixture.setUp()

    def test_two_restored_objects_cannot_commit_two_format_claims(self) -> None:
        first = self.fixture.start("format-claim")
        with first:
            progress = self.fixture.progress(first)
            progress.record_review_failure(scope="coverage", input_hash="a" * 64,
                                           category="format", complete=True)
            stale = MaterialProgress(progress.path, progress.topic, progress.subtopic,
                                     progress.context, on_checkpoint=progress._on_checkpoint)
            self.assertTrue(progress.claim_format_repair("coverage", "a" * 64))
            with self.assertRaises(CheckpointCommitError):
                stale.claim_format_repair("coverage", "a" * 64)
            latest = self.fixture.latest()["envelope"]["state"]
            self.assertEqual(latest["budget"]["research_format_repairs"], 1)
            self.assertEqual(latest["budget"]["research_format_claim_id"],
                             progress.budget["research_format_claim_id"])

    def test_failure_diagnostic_survives_owner_checkpoint_restore(self) -> None:
        first = self.fixture.start("format-initial")
        with first:
            progress = self.fixture.progress(first)
            progress.record_review_failure(scope="coverage", input_hash="a" * 64,
                category="format", complete=True, diagnostic={"column": 875})
            first.complete("failed", terminal={"stop_code": "coverage_review_incomplete"})
        second = self.fixture.start("format-resume")
        with second:
            restored = self.fixture.progress(second)
            self.assertEqual(restored.state["review_failure"]["diagnostic"], {"column": 875})
            self.assertEqual(restored.budget["research_format_repairs"], 0)
            self.assertTrue(restored.claim_format_repair("coverage", "a" * 64))

    def test_spent_format_action_is_blocked_before_another_claim(self) -> None:
        first = self.fixture.start("format-spend")
        with first:
            progress = self.fixture.progress(first)
            self.fixture.seed(progress)
            key = research._coverage_material_hash(progress.material(), progress.context)
            progress.record_review_failure(scope="coverage", input_hash=key,
                                           category="format", complete=True)
            self.assertTrue(progress.claim_format_repair("coverage", key))
            first.complete("failed", terminal={"stop_code": "coverage_review_incomplete"})
        before = harness_store.get_runtime_snapshot(self.fixture.task["task_id"])
        plan = self.fixture.preview()
        work = next(row for row in plan["work_items"]
                    if row["work_item_id"] == self.fixture.work["work_item_id"])
        self.assertEqual(work["decision"], "blocked")
        self.assertEqual(work["reason_code"], "research_format_retry_exhausted")
        with self.assertRaises(harness_runtime.RecoveryPlanError):
            harness_runtime.start_planned_attempt(plan, work["work_item_id"],
                idempotency_key="forbidden-third", ledger_root=self.fixture.ledger_root)
        after = harness_store.get_runtime_snapshot(self.fixture.task["task_id"])
        self.assertEqual(before["attempts"], after["attempts"])
