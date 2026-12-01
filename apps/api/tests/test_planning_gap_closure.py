from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import test_plan_evidence
from test_prep_recovery import plan_issue

from app.agent import prep
from app.core.prep_state import unverified_material_gap
from app.core.trace import digest
from app.services import evidence_review, publication


class PlanningGapClosureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.plan = copy.deepcopy(self.fixture.plan)
        self.checks = [{"operation": f"操作{index}", "question": f"如何完成任务{index}？",
                        "pass_rule": f"必须说明步骤{index}"} for index in range(1, 5)]

    def review(self, status: str = "supported", **extra: Any) -> tuple[dict[str, Any], Any]:
        def judge(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("review_scope") == "material_gap":
                return {"items": [{"id": claim["id"], "verdict": status,
                                   "reason": "全库核查结果", "evidence_ids": ["g3p1"],
                                   "required_goal_quote": "", **extra} for claim in claims]}
            value = self.fixture.supported(claims)
            claim = claims[0]
            value["items"][0].update(verdict="partial", reason="本节缺少运行轨迹",
                issues=[plan_issue(claim, "本节缺少运行轨迹", "missing_evidence")])
            return value

        with patch.object(publication, "review_claims", side_effect=judge) as mocked:
            result = json.loads(self.fixture.dispatch["submit_plan"]({"sections": self.plan}))
        return result, mocked

    def test_all_operations_compile_to_questions_and_mandatory_rules(self) -> None:
        check = publication.compile_goal_check({"checks": self.checks})
        self.assertIn("缺任一项均不通过", check["pass_rule"])
        self.assertIn("4. 如何完成任务4", check["question"])
        self.assertIn("【操作4】必须说明步骤4", check["pass_rule"])
        self.assertEqual(check["checks"], self.checks)
        self.assertEqual(publication.compile_goal_check(check), check)

    def test_weaker_summary_cannot_override_atomic_contract(self) -> None:
        check = publication.compile_goal_check({"checks": self.checks})
        check["pass_rule"] = "命中前三类即通过"
        with self.assertRaisesRegex(ValueError, "较宽松"):
            publication.compile_goal_check(check)

    def test_invalid_atomic_contracts_fail_closed(self) -> None:
        for checks in ([], self.checks * 3, [{"operation": "操作"}],
                       [self.checks[0], self.checks[0]],
                       [{**self.checks[0], "pass_rule": " "}]):
            with self.subTest(checks=checks), self.assertRaises(ValueError):
                publication.compile_goal_check({"checks": checks})

    def test_new_tool_exposes_atomic_checks(self) -> None:
        tool = prep._plan_tool(self.fixture.state, self.fixture.tools[0])
        schema = tool["input_schema"]["properties"]["sections"]["items"]
        self.assertEqual(schema["properties"]["goal_check"]["required"], ["checks"])

    def test_atomic_plan_is_saved_and_reviewed_as_one_contract(self) -> None:
        self.plan[0]["goal_check"] = {"checks": self.checks}
        with patch.object(publication, "review_claims", side_effect=self.fixture.supported):
            result = self.fixture.dispatch["submit_plan"]({"sections": self.plan})
        self.assertIn("规划通过", result)
        check = self.fixture.state["plan"][0]["goal_check"]
        self.assertEqual(check, publication.compile_goal_check({"checks": self.checks}))

    def test_legacy_plan_remains_compatible(self) -> None:
        self.assertEqual(publication.compile_goal_check(self.plan[0]["goal_check"]),
                         self.plan[0]["goal_check"])

    def test_local_missing_evidence_requires_full_material_verification(self) -> None:
        result, mocked = self.review()
        self.assertFalse(result["ok"])
        self.assertEqual(mocked.call_count, 2)
        gap_claim = mocked.call_args.args[0][0]
        self.assertEqual([item["id"] for item in gap_claim["evidence"]],
                         ["g1p1", "g2p1", "g3p1"])
        issue = result["issues"][0]
        self.assertEqual(issue["failure_type"], "evidence_unsupported")
        self.assertEqual(issue["gap_verification"]["status"], "evidence_available")
        self.assertEqual(self.fixture.state["stop_code"], "")
        self.assertIsNone(self.fixture.state["plan"])
        self.assertEqual(self.fixture.state["section_budgets"], {})
        self.assertIn("g3p1", result["repair"]["candidate_evidence_ids"])

    def test_verified_candidates_still_require_assignment_and_plan_review(self) -> None:
        self.review()
        draft = self.fixture.state["planning_draft"]
        self.assertNotIn("g3p1", draft["sections"][0]["evidence_ids"])
        with patch.object(publication, "review_claims", side_effect=self.fixture.supported):
            result = self.fixture.dispatch["submit_plan"]({
                "expected_candidate_hash": draft["candidate_hash"], "patches": [{
                    "id": "s1", "evidence_ids": ["g1p1", "g3p1"]}]})
        self.assertIn("规划通过", result)
        self.assertEqual(self.fixture.state["plan"][0]["evidence_ids"], ["g1p1", "g3p1"])

    def test_confirmed_global_gap_stops_and_retains_evidence_scope(self) -> None:
        result, _ = self.review("unsupported", evidence_ids=[],
                                required_goal_quote="逐节说明工具循环")
        self.assertEqual(self.fixture.state["stop_code"], "needs_material")
        self.assertEqual(result["issues"][0]["gap_verification"]["status"], "missing")
        self.assertEqual(result["issues"][0]["gap_verification"]["checked_evidence_ids"],
                         ["g1p1", "g2p1", "g3p1"])
        saved = json.loads(Path(self.fixture.state["runtime_path"]).read_bytes())
        self.assertEqual(saved["runtime"]["stop_code"], "needs_material")

    def test_missing_claim_without_original_goal_cannot_confirm_global_gap(self) -> None:
        result, _ = self.review("unsupported", evidence_ids=[],
                                required_goal_quote="作者自行增加的真实实验")
        self.assertEqual(result["failure_type"], "review_unavailable")
        self.assertEqual(self.fixture.state["stop_code"], "review_unavailable")

    def test_unknown_global_candidate_is_not_accepted(self) -> None:
        result, _ = self.review(evidence_ids=["g99p1"])
        self.assertEqual(result["failure_type"], "review_unavailable")
        self.assertIsNone(self.fixture.state["plan"])

    def test_uncertain_global_review_does_not_release_author_or_publish(self) -> None:
        result, _ = self.review("uncertain", evidence_ids=[])
        self.assertEqual(result["failure_type"], "review_unavailable")
        self.assertEqual(self.fixture.state["section_budgets"], {})

    def test_atomic_patch_cannot_bypass_mandatory_items(self) -> None:
        self.plan[0]["goal_check"] = {"checks": self.checks}
        self.review()
        draft = self.fixture.state["planning_draft"]
        result = self.fixture.dispatch["submit_plan"]({
            "expected_candidate_hash": draft["candidate_hash"], "patches": [{
                "id": "s1", "goal_check": {"pass_rule": "前三项通过即可"}}]})
        self.assertIn("不得绕过必答项", result)

    def test_global_review_preserves_required_fields_in_cache(self) -> None:
        client = MagicMock()
        client.with_options.return_value = client
        claim = {"id": "gap:0", "learning_goal": "分析真实轨迹", "evidence": [
            {"id": "g1p1", "quote": "actual trace", "context": "actual trace"}]}
        client.messages.create.return_value = SimpleNamespace(
            stop_reason="end_turn", usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            content=[SimpleNamespace(type="text", text=json.dumps({"items": [{
                "id": "gap:0", "verdict": "supported", "reason": "存在原始轨迹",
                "evidence_ids": ["g1p1"], "required_goal_quote": ""}]}))])
        with patch.object(evidence_review, "get_llm_client", return_value=client):
            checked = evidence_review.review_claims([claim], course_mode=True,
                                                     review_scope="material_gap")
            cached = evidence_review.review_claims([claim], course_mode=True,
                review_scope="material_gap", previous=checked)
        self.assertEqual(client.messages.create.call_count, 1)
        self.assertEqual(cached["items"][0]["evidence_ids"], ["g1p1"])

    def test_legacy_local_gap_can_only_resume_review_with_existing_counters(self) -> None:
        self.review("unsupported", evidence_ids=[], required_goal_quote="逐节说明工具循环")
        path = Path(self.fixture.state["runtime_path"])
        saved = json.loads(path.read_bytes())
        runtime = saved["runtime"]
        self.assertFalse(unverified_material_gap(runtime))
        runtime["planning_draft"]["issues"][0].pop("gap_verification")
        runtime["stage_calls"]["plan"] = 2
        self.assertTrue(unverified_material_gap(runtime))
        prep._restore_runtime(self.fixture.state, saved)
        self.assertTrue(self.fixture.state["resume_review"])
        self.assertEqual(self.fixture.state["stop_code"], "")
        self.assertEqual(self.fixture.state["stage_calls"]["plan"], 2)

    def test_rejected_missing_assessment_can_add_checkpoint_without_changing_goal(self) -> None:
        sections = copy.deepcopy(self.plan)
        sections[0].pop("goal_check")
        sections[0]["has_quiz"] = False
        draft: dict[str, Any] = {
            "sections": sections, "candidate_hash": digest(sections), "issues": [{
                "section_ids": ["s1"], "failure_type": "goal_mismatch", "target_field": "goal"}]}
        revised = prep._merge_plan_patches(draft, [{"id": "s1", "goal_check": {
            "checks": self.checks}}], draft["candidate_hash"])
        self.assertTrue(revised[0]["has_quiz"])
        self.assertEqual(revised[0]["goal"], sections[0]["goal"])
        self.assertEqual(revised[1:], sections[1:])

    def test_new_assessment_patch_uses_atomic_contract(self) -> None:
        sections = copy.deepcopy(self.plan)
        sections[0].pop("goal_check")
        self.fixture.state["planning_draft"] = {
            "sections": sections, "candidate_hash": digest(sections), "issues": [{
                "section_ids": ["s1"], "failure_type": "goal_mismatch", "target_field": "goal"}]}
        tool = prep._plan_tool(self.fixture.state, self.fixture.tools[0])
        variant = tool["input_schema"]["properties"]["patches"]["items"]["oneOf"][0]
        self.assertEqual(variant["properties"]["goal_check"]["required"], ["checks"])

    def test_new_review_rules_do_not_consume_old_protocol_retry_credit(self) -> None:
        claim = {"id": "x", "text": "事实", "exemplary": False}
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.return_value = SimpleNamespace(
            stop_reason="end_turn", usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            content=[SimpleNamespace(type="text", text=json.dumps({"items": [{
                "id": "x", "verdict": "supported", "reason": "有据"}]}))])
        with patch.object(evidence_review, "get_llm_client", return_value=client):
            previous = evidence_review.review_claims([claim])
            previous.update(items=[], attempts=[{}], prompt_hash="old-rules")
            client.messages.create.reset_mock()
            budget = MagicMock()
            budget.retry_review.return_value = False
            with patch.object(evidence_review, "current_budget", return_value=budget):
                checked = evidence_review.review_claims([claim], previous=previous)
        budget.retry_review.assert_not_called()
        self.assertEqual(client.messages.create.call_count, 1)
        self.assertEqual(checked["items"][0]["verdict"], "supported")


if __name__ == "__main__":
    unittest.main()
