"""Section admission with real review protocol; every artifact lives in temporary roots."""

from __future__ import annotations

import copy
import json
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from anthropic import Anthropic

from app.core import llm
from app.core.config import settings
from app.core.trace import digest
from app.services.evidence import locate_material
from app.services.harness_reports import required_gate_codes, verify_stage_admission_report
from app.services.harness_section_review import (
    review_section_candidate,
    section_review_policy_binding,
    verify_section_candidate_receipt,
)


class HarnessSectionReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("data_dir", "courses_dir", "traces_dir"):
            directory = self.root / name
            directory.mkdir()
            setting = patch.object(settings, name, directory)
            setting.start()
            self.addCleanup(setting.stop)
        quote = "Append changes and preserve the existing history."
        self.material, errors = locate_material({
            "sources": [{"id": 1, "title": "Offline source", "url": "https://fixture.test/a"}],
            "groups": [{"heading": f"材料{index}", "points": [
                {"text": f"操作{index}保留历史。", "source_id": 1, "quote": quote},
            ]} for index in range(1, 4)],
        }, {"https://fixture.test/a": quote})
        self.assertEqual(errors, [])
        self.plan = [{"id": f"s{index}", "heading": f"节{index}", "has_quiz": True,
                      "covers": f"材料{index}", "evidence_ids": [f"g{index}p1"],
                      "complexity": "basic", "complexity_reason": "单步操作与核验",
                      "goal_check": {"question": f"操作{index}如何保留历史？",
                                     "pass_rule": "答出只追加变化"}}
                     for index in range(1, 4)]
        self.section = {"id": "s1", "heading": "节1", "blocks": [
            {"type": "p", "text": "只追加变化,保留历史。", "evidence_ids": ["g1p1"]},
            {"type": "quiz", "id": "s1-cp", **self.plan[0]["goal_check"]},
        ]}
        self.course = {"id": "isolated", "title": "离线小节", "version": 2,
                       "scenario": "自学", "meta": {"source_notes": ["fixture"],
                       "sources": self.material["sources"], "evidence": self.material["evidence"]},
                       "sections": []}
        self.arguments = {"course": self.course, "section": self.section,
                          "material": self.material, "plan": self.plan,
                          "learning_goal": "解释各操作并验证历史保留",
                          "candidate_hash": digest(self.section),
                          "context_hash": digest({"task": "isolated", "plan": self.plan}),
                          "receipt_path": settings.data_dir / "receipts/section.json"}
        self.requests: list[dict[str, Any]] = []

    def protocol(
        self, mutate: Callable[[list[dict[str, Any]], list[dict[str, Any]]], None] | None = None,
    ) -> Any:
        def handler(request: httpx.Request) -> httpx.Response:
            data = json.loads(request.content)
            self.requests.append(data)
            text = data["messages"][0]["content"]
            claims = json.loads(text[text.index('[{"id": '):])
            items = [{"id": item["id"], "verdict": "supported", "reason": "固定原文支持"}
                     for item in claims]
            if mutate is not None:
                mutate(items, claims)
            return httpx.Response(200, json={"id": "msg-section", "type": "message",
                "role": "assistant", "model": "fixture", "stop_reason": "end_turn",
                "stop_sequence": None, "content": [{"type": "text", "text": json.dumps({
                    "items": items})}], "usage": {"input_tokens": 9, "output_tokens": 7,
                    "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})

        client = Anthropic(api_key="offline", base_url="https://fixture.invalid", max_retries=0,
                           http_client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.addCleanup(client.close)
        return patch.object(llm, "_raw_client", return_value=client)

    def test_real_review_receipt_replays_exact_candidate_without_another_request(self) -> None:
        with self.protocol():
            first = review_section_candidate(**self.arguments)
            self.assertEqual(len(self.requests), 1)
            second = verify_section_candidate_receipt(**self.arguments)
        self.assertEqual(first["errors"], [])
        self.assertEqual(first["report"], second["report"])
        self.assertTrue(second["receipt_reused"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(first["budget"]["logical_calls"]), 1)
        self.assertEqual(len(first["budget"]["attempts"]), 1)
        self.assertEqual(second["budget"], first["budget"])
        report = first["report"]
        self.assertEqual({gate["code"] for gate in report["gates"]}, required_gate_codes("section"))
        self.assertTrue(verify_stage_admission_report(
            report, stage="section", candidate_hash=self.arguments["candidate_hash"],
            context_hash=self.arguments["context_hash"], material_hash=report["material_hash"],
            require_passed=True))
        receipt = json.loads(self.arguments["receipt_path"].read_text())
        self.assertEqual(receipt["review"]["input_hash"], digest(receipt["claims"]))
        self.assertEqual(receipt["policy"], section_review_policy_binding())
        self.assertNotIn("只追加变化", Path(first["report_path"]).read_text())

    def test_gate_failures_precede_model_review(self) -> None:
        for name in ("schema", "snapshot", "source", "unknown", "unassigned", "quiz", "goal", "id"):
            with self.subTest(name=name):
                arguments = copy.deepcopy(self.arguments)
                if name == "schema":
                    arguments["section"]["blocks"] = []
                elif name == "snapshot":
                    snapshot = arguments["material"]["source_snapshots"]["https://fixture.test/a"]
                    snapshot["text"] += "x"
                elif name == "source":
                    arguments["course"]["meta"]["sources"][0]["url"] = "https://wrong.test"
                elif name in {"unknown", "unassigned"}:
                    arguments["section"]["blocks"][0]["evidence_ids"] = [
                        "missing" if name == "unknown" else "g2p1"]
                elif name == "quiz":
                    arguments["section"]["blocks"].pop()
                elif name == "goal":
                    arguments["section"]["blocks"][-1]["pass_rule"] = "只复述定义"
                else:
                    arguments["section"]["id"] = "outside-plan"
                with patch("app.services.evidence_review.review_claims") as model:
                    result = review_section_candidate(**arguments)
                model.assert_not_called()
                self.assertEqual(result["report"]["admission_status"], "blocked")
                self.assertEqual(result["report"]["semantic_review"]["status"], "not_run")
                self.assertTrue(result["errors"])

    def test_missing_receipt_in_offline_mode_does_not_call_model(self) -> None:
        with patch("app.services.evidence_review.review_claims") as model:
            result = verify_section_candidate_receipt(**self.arguments)
        model.assert_not_called()
        self.assertEqual(result["failure_type"], "review_unavailable")
        self.assertFalse(self.arguments["receipt_path"].exists())

    def test_corrupt_or_rebound_receipt_blocks_without_repairing_it(self) -> None:
        with self.protocol():
            review_section_candidate(**self.arguments)
        path = self.arguments["receipt_path"]
        original = path.read_bytes()
        for replacement in (b"{", original.replace(b'"s1:1"', b'"s1:3"')):
            with self.subTest(replacement=replacement[:20]):
                path.write_bytes(replacement)
                with patch("app.services.evidence_review.review_claims") as model:
                    result = review_section_candidate(**self.arguments)
                model.assert_not_called()
                self.assertEqual(result["failure_type"], "failed_integrity")
                self.assertEqual(path.read_bytes(), replacement)

    def test_changed_model_requires_new_review_but_never_an_author(self) -> None:
        with self.protocol():
            review_section_candidate(**self.arguments)
        self.requests.clear()
        with patch.object(settings, "evidence_review_model", "changed-fixture-model"):
            with patch("app.services.evidence_review.review_claims") as model:
                unavailable = verify_section_candidate_receipt(**self.arguments)
            model.assert_not_called()
            self.assertEqual(unavailable["failure_type"], "review_unavailable")
            with self.protocol():
                result = review_section_candidate(**self.arguments)
            self.assertEqual(result["errors"], [])
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(self.requests[0]["model"], "changed-fixture-model")

    def test_partial_review_is_saved_and_offline_replay_preserves_rejection(self) -> None:
        def partial(items: list[dict[str, Any]], _claims: list[dict[str, Any]]) -> None:
            items[0].update(verdict="partial", reason="遗漏适用条件")

        with self.protocol(partial):
            result = review_section_candidate(**self.arguments)
            replay = verify_section_candidate_receipt(**self.arguments)
        self.assertEqual(result["failure_type"], "content")
        self.assertEqual(result["report"]["admission_status"], "blocked")
        self.assertEqual(result["report"], replay["report"])
        self.assertEqual(result["issues"][0]["verdict"], "partial")
        self.assertEqual(len(self.requests), 1)

    def test_incomplete_review_never_becomes_supported(self) -> None:
        def omit(items: list[dict[str, Any]], _claims: list[dict[str, Any]]) -> None:
            items.clear()

        with self.protocol(omit):
            result = review_section_candidate(**self.arguments)
        self.assertEqual(result["failure_type"], "review_unavailable")
        self.assertEqual(result["report"]["admission_status"], "blocked")
        self.assertTrue(all(item["verdict"] == "unreviewed" for item in result["issues"]))

    def test_frozen_goal_issue_preserves_verdict_and_marks_exact_plan_contract(self) -> None:
        def reject_check(items: list[dict[str, Any]], _claims: list[dict[str, Any]]) -> None:
            items[-1].update(verdict="unsupported", reason="冻结考题需要未分配的操作轨迹",
                             target_field="goal_check.question", issue_type="missing_evidence")

        with self.protocol(reject_check):
            result = review_section_candidate(**self.arguments)
            replay = verify_section_candidate_receipt(**self.arguments)
        issue = result["issues"][0]
        self.assertEqual(issue["id"], "s1:2")
        self.assertEqual(issue["verdict"], "unsupported")
        self.assertEqual(issue["contract_hash"], digest(self.plan[0]["goal_check"]))
        self.assertEqual(replay["issues"], result["issues"])
        self.assertEqual(result["failure_type"], "content")
        self.assertEqual(result["report"]["admission_status"], "blocked")
        self.assertEqual(len(self.requests), 1)

    def test_only_declared_exemplary_blocks_may_use_not_applicable(self) -> None:
        def exempt(items: list[dict[str, Any]], _claims: list[dict[str, Any]]) -> None:
            items[0]["verdict"] = "not_applicable"

        with self.protocol(exempt):
            result = review_section_candidate(**self.arguments)
        self.assertEqual(result["report"]["admission_status"], "blocked")
        self.section["blocks"][0]["exemplary"] = True
        arguments = {**self.arguments, "candidate_hash": digest(self.section),
                     "receipt_path": settings.data_dir / "receipts/exemplary.json"}
        with self.protocol(exempt):
            result = review_section_candidate(**arguments)
        self.assertEqual(result["report"]["admission_status"], "passed")
        receipt = json.loads(arguments["receipt_path"].read_text())
        self.assertEqual(receipt["review"]["items"][0]["verdict"], "not_applicable")

    def test_expired_deadline_stops_before_model_and_late_results_cannot_pass(self) -> None:
        with patch("app.services.evidence_review.review_claims") as model:
            early = review_section_candidate(**self.arguments, deadline=time.perf_counter() - 1)
        model.assert_not_called()
        self.assertEqual(early["failure_type"], "deadline_exhausted")
        with (self.protocol(), patch("app.services.harness_section_review.remaining_seconds",
                                      side_effect=[100.0, 0.0])):
            late = review_section_candidate(**self.arguments, deadline=time.perf_counter() + 60)
        self.assertEqual(late["failure_type"], "deadline_exhausted")
        self.assertEqual(late["report"]["admission_status"], "blocked")

    def test_owner_loss_propagates_before_receipt_or_report_commit(self) -> None:
        calls = 0

        def guard() -> None:
            nonlocal calls
            calls += 1
            if calls >= 3:
                raise RuntimeError("fixture owner lost")

        with self.protocol(), self.assertRaisesRegex(RuntimeError, "owner lost"):
            review_section_candidate(**self.arguments, before_commit=guard)
        receipt = json.loads(self.arguments["receipt_path"].read_text())
        self.assertIsNone(receipt["review"])
        self.assertEqual(list((settings.data_dir / "research").glob("harness-reports/*")), [])

    def test_receipt_cas_refuses_intervening_writer(self) -> None:
        def competing_writer(_items: list[dict[str, Any]], _claims: list[dict[str, Any]]) -> None:
            self.arguments["receipt_path"].write_text('{"changed":true}')

        with self.protocol(competing_writer), self.assertRaisesRegex(ValueError, "版本冲突"):
            review_section_candidate(**self.arguments)
        self.assertEqual(self.arguments["receipt_path"].read_text(), '{"changed":true}')


if __name__ == "__main__":
    unittest.main()
