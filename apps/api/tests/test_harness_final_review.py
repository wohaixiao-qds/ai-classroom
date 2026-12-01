"""Harness final review uses real SDK protocol and isolated frozen inputs only."""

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

from app.core import call_budget, llm
from app.core.call_budget import HarnessExecutionIdentity, HarnessLedger, harness_budget_context
from app.core.config import settings
from app.core.trace import digest
from app.services.csl_validator import validate_course
from app.services.evidence import locate_material
from app.services.publication import (
    PublicationBlocked,
    assert_publishable,
    review_course,
    review_harness_course,
)


class HarnessFinalReviewTests(unittest.TestCase):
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
        for variable in (call_budget._CURRENT, call_budget._HARNESS):
            token = variable.set(None)
            self.addCleanup(variable.reset, token)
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
        self.contract = {"sections": self.plan, "learning_goal": "解释各操作并验证历史保留"}
        self.course = {"id": "revision-fixture", "title": "离线终审", "version": 2,
                       "scenario": "自学", "meta": {"source_notes": ["fixture:offline-material"],
                       "publication_required": True, "sources": self.material["sources"],
                       "evidence": self.material["evidence"]}, "sections": [
            {"id": item["id"], "heading": item["heading"], "blocks": [
                {"type": "p", "text": f"操作{index}只追加变化,保留历史。",
                 "evidence_ids": [f"g{index}p1"]},
                {"type": "quiz", "id": f"{item['id']}-cp", **item["goal_check"]},
            ]} for index, item in enumerate(self.plan, 1)]}
        validation = validate_course(self.course, check_model_support=False)
        self.assertEqual(validation["errors"], [], validation)
        self.path = settings.data_dir / "harness-artifacts/task/revision/final/reviews/course.json"
        self.arguments = {"frozen_contract": self.contract, "isolated_report_path": self.path}
        self.legacy = settings.courses_dir / "revision-fixture.csl.json"
        self.legacy.write_bytes(b"existing confirmed projection")
        self.requests: list[dict[str, Any]] = []

    def protocol(
        self, mutate: Callable[[list[dict[str, Any]], list[dict[str, Any]]], None] | None = None,
    ) -> Any:
        def handler(request: httpx.Request) -> httpx.Response:
            data = json.loads(request.content)
            self.requests.append(data)
            text = data["messages"][0]["content"]
            claims = json.loads(text[text.index('[{"id": '):])
            items = [{"id": claim["id"], "verdict": "supported", "reason": "固定原文支持"}
                     for claim in claims]
            if mutate is not None:
                mutate(items, claims)
            return httpx.Response(200, json={"id": "msg-final", "type": "message",
                "role": "assistant", "model": "fixture", "stop_reason": "end_turn",
                "stop_sequence": None, "content": [{"type": "text", "text": json.dumps({
                    "items": items})}], "usage": {"input_tokens": 9, "output_tokens": 7,
                    "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})

        client = Anthropic(api_key="offline", base_url="https://fixture.invalid", max_retries=0,
                           http_client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.addCleanup(client.close)
        return patch.object(llm, "_raw_client", return_value=client)

    def approve(self) -> dict[str, Any]:
        with self.protocol(), patch("app.services.publication._contract",
                                   side_effect=AssertionError("legacy Plan forbidden")):
            report = review_course(self.course, self.material, **self.arguments)
        self.assertEqual(report["publication_status"], "allowed", report)
        return report

    def assert_current(self, **updates: Any) -> None:
        assert_publishable(self.course, material=self.material, **{**self.arguments, **updates})

    def test_real_final_review_and_exact_offline_replay_never_write_course_projection(self) -> None:
        first = self.approve()
        self.assertEqual(first["publication_status"], "allowed")
        self.assertEqual(first["contract_hash"], digest(self.contract))
        self.assertEqual(first["semantic_review_record"]["required_scopes"], ["blocks", "goals"])
        before = {path: path.read_bytes() for path in self.path.parent.iterdir() if path.is_file()}
        summary = copy.deepcopy(self.course["meta"]["publication_review"])
        with patch.object(llm, "_raw_client", side_effect=AssertionError("SDK forbidden")):
            replay = review_course(self.course, self.material, **self.arguments, allow_model=False)
            self.assert_current()
        self.assertEqual(replay, first)
        self.assertEqual(self.course["meta"]["publication_review"], summary)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertEqual(self.legacy.read_bytes(), b"existing confirmed projection")
        self.assertFalse((settings.data_dir / "publication").exists())
        self.assertFalse((settings.data_dir / "research/revision-fixture.plan.json").exists())

    def test_final_wrapper_uses_shared_task_revision_and_final_reservation(self) -> None:
        identity = HarnessExecutionIdentity(task_id="task", revision_id="revision",
            budget_run_id="budget", attempt_id="final-attempt", work_item_id="final", owner_epoch=1)
        ledger = HarnessLedger(settings.data_dir / "ledger.json", task_id="task",
                               budget_run_id="budget", revision_id="revision", work_item_id="final")
        with self.protocol(), harness_budget_context(ledger, identity=identity):
            report = review_harness_course(self.course, self.material, **self.arguments)
        self.assertEqual(report["publication_status"], "allowed")
        paths = list((settings.data_dir / "research/budgets/harness").glob("*.json"))
        self.assertEqual(len(paths), 1)
        budget = json.loads(paths[0].read_bytes())
        self.assertEqual(budget["harness_scope"]["task_id"], "task")
        self.assertEqual(budget["harness_scope"]["revision_id"], "revision")
        self.assertEqual(len(budget["attempts"]), len(self.requests))
        self.assertEqual(len(ledger.snapshot()["attempts"]), len(self.requests))
        self.assertEqual({item["stage"] for item in budget["logical_calls"]},
                         {"review:block", "review:goals"})
        before = paths[0].read_bytes()
        with harness_budget_context(ledger, identity=identity), patch.object(
            llm, "_raw_client", side_effect=AssertionError("SDK forbidden")
        ):
            replay = review_harness_course(self.course, self.material, **self.arguments,
                                           allow_model=False)
        self.assertEqual(replay, report)
        self.assertEqual(paths[0].read_bytes(), before)

    def test_missing_receipts_block_offline_without_model(self) -> None:
        with patch.object(llm, "_raw_client", side_effect=AssertionError("SDK forbidden")):
            report = review_course(self.course, self.material, **self.arguments, allow_model=False)
        self.assertEqual(report["publication_status"], "blocked")
        with self.assertRaises(PublicationBlocked):
            self.assert_current()

    def test_changed_material_plan_or_candidate_cannot_reuse_approval(self) -> None:
        self.approve()
        original_course = copy.deepcopy(self.course)
        original_material = copy.deepcopy(self.material)
        for name in ("snapshot", "evidence", "plan", "course"):
            with self.subTest(name=name):
                self.course = copy.deepcopy(original_course)
                self.material = copy.deepcopy(original_material)
                arguments = copy.deepcopy(self.arguments)
                if name == "snapshot":
                    self.material["source_snapshots"]["https://fixture.test/a"]["text"] += "x"
                elif name == "evidence":
                    self.course["sections"][0]["blocks"][0]["evidence_ids"] = ["g2p1"]
                elif name == "plan":
                    arguments["frozen_contract"]["sections"][0]["goal_check"]["question"] += "变化"
                else:
                    self.course["sections"][0]["blocks"][0]["text"] += "改动"
                with self.assertRaises(PublicationBlocked):
                    assert_publishable(self.course, material=self.material, **arguments)

    def test_removed_or_tampered_receipt_cannot_be_replaced_by_report_claims(self) -> None:
        self.approve()
        checkpoint = self.path.with_suffix(".checkpoint.json")
        original = checkpoint.read_bytes()
        for replacement in (None, b"{", original.replace(b'"supported"', b'"partial"')):
            with self.subTest(replacement=replacement):
                if replacement is None:
                    checkpoint.unlink()
                else:
                    checkpoint.write_bytes(replacement)
                with self.assertRaises(PublicationBlocked):
                    self.assert_current()
                checkpoint.write_bytes(original)

    def test_rehashed_report_cannot_forge_the_program_gate_inputs(self) -> None:
        report = self.approve()
        report["program_checks"][0]["input_hash"] = "a" * 64
        report["gate_report"]["gates"][0]["input_hash"] = "a" * 64
        payload = {key: value for key, value in report["gate_report"].items()
                   if key != "report_hash"}
        report["gate_report"]["report_hash"] = digest(payload)
        self.path.write_text(json.dumps(report))
        history = self.path.with_name(f"{self.course['id']}-{digest(report)[:12]}.json")
        history.write_text(json.dumps(report))
        self.course["meta"]["publication_review"]["report_hash"] = digest(report)
        with self.assertRaisesRegex(PublicationBlocked, "reproduce"):
            self.assert_current()

    def test_changed_reviewer_or_prompt_policy_invalidates_saved_report(self) -> None:
        self.approve()
        with patch.object(settings, "evidence_review_model", "changed-model"):
            with self.assertRaises(PublicationBlocked):
                self.assert_current()
        with patch("app.services.publication._review_prompt", return_value="changed prompt"):
            with self.assertRaises(PublicationBlocked):
                self.assert_current()

    def test_partial_content_stays_blocked_and_reuses_actual_receipt(self) -> None:
        def partial(items: list[dict[str, Any]], _claims: list[dict[str, Any]]) -> None:
            items[0].update(verdict="partial", reason="缺少适用条件")

        with self.protocol(partial):
            report = review_course(self.course, self.material, **self.arguments)
        self.assertEqual(report["publication_status"], "blocked")
        count = len(self.requests)
        with patch.object(llm, "_raw_client", side_effect=AssertionError("SDK forbidden")):
            again = review_course(self.course, self.material, **self.arguments)
        self.assertEqual(len(self.requests), count)
        self.assertEqual(again["publication_status"], "blocked")
        self.assertIn("partial", {item["verdict"] for item in again["items"]})

    def test_gate_failures_precede_actual_sdk_calls(self) -> None:
        self.course["sections"].pop()
        with patch.object(llm, "_raw_client", side_effect=AssertionError("SDK forbidden")):
            report = review_course(self.course, self.material, **self.arguments)
        self.assertEqual(report["program_status"], "blocked")
        self.assertEqual(report["model_review_status"], "not_run")

    def test_report_or_receipt_symlinks_cannot_leave_isolated_root(self) -> None:
        self.path.parent.mkdir(parents=True)
        outside = self.root / "outside.json"
        outside.write_text("{}")
        for target in (self.path, self.path.with_suffix(".checkpoint.json")):
            with self.subTest(target=target.name):
                target.symlink_to(outside)
                with self.assertRaises(PublicationBlocked):
                    review_course(self.course, self.material, **self.arguments)
                target.unlink()
        self.assertEqual(outside.read_text(), "{}")

    def test_owner_loss_after_model_refuses_report_or_projection_commit(self) -> None:
        owner = {"valid": True}

        def guard() -> None:
            if not owner["valid"]:
                raise RuntimeError("fixture owner lost")

        def revoke(_items: list[dict[str, Any]], _claims: list[dict[str, Any]]) -> None:
            owner["valid"] = False

        with self.protocol(revoke), self.assertRaisesRegex(RuntimeError, "owner lost"):
            review_course(self.course, self.material, **self.arguments, before_commit=guard)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.legacy.read_bytes(), b"existing confirmed projection")

    def test_expired_deadline_cannot_replay_or_commit_saved_review(self) -> None:
        self.approve()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(PublicationBlocked, "deadline"):
            review_course(self.course, self.material, **self.arguments,
                          deadline=time.perf_counter() - 1, allow_model=False)
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
