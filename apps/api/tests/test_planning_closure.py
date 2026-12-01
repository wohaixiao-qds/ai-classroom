from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import test_plan_evidence
from test_prep_recovery import plan_issue, response

from app.agent import prep
from app.core.trace import digest
from app.services import evidence_review, publication
from app.services.evidence import find_material_evidence


class PlanningClosureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.state = self.fixture.state
        self.dispatch = self.fixture.dispatch
        self.material = self.fixture.material
        self.plan = self.fixture.plan

    def reject(self, claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        value = self.fixture.supported(claims)
        claim = next(item for item in claims if item["id"] == "s1:plan")
        target = next(item for item in value["items"] if item["id"] == claim["id"])
        target.update(
            verdict="partial",
            reason="判分缺少call_id的原文支持",
            issues=[plan_issue(claim, "判分缺少call_id的原文支持")],
        )
        return value

    def draft(self) -> dict[str, Any]:
        with patch.object(publication, "review_claims", side_effect=self.reject):
            result: dict[str, Any] = json.loads(
                self.dispatch["submit_plan"]({"sections": self.plan})
            )
            return result

    def payload(self, **changes: Any) -> dict[str, Any]:
        return {
            "patches": [{"id": "s1", **changes}],
            "expected_candidate_hash": self.state["planning_draft"]["candidate_hash"],
        }

    def test_rejection_returns_structured_issue_hash_and_candidate_evidence(self) -> None:
        feedback = self.draft()
        self.assertEqual(feedback["issues"][0]["target_field"], "goal_check.pass_rule")
        self.assertEqual(feedback["issues"][0]["section_ids"], ["s1"])
        self.assertEqual(
            feedback["repair"]["expected_candidate_hash"],
            digest(self.state["planning_draft"]["sections"]),
        )
        self.assertIn("g3p1", feedback["repair"]["candidate_evidence_ids"])
        self.assertIsNone(self.state["plan"])
        self.assertEqual(self.state["section_budgets"], {})

    def test_patch_merges_only_rejected_field_and_preserves_original_operations_baseline(
        self,
    ) -> None:
        self.draft()
        before = copy.deepcopy(self.state["planning_draft"]["sections"])
        with patch.object(
            publication, "review_claims", side_effect=self.fixture.supported
        ) as judge:
            result = self.dispatch["submit_plan"](
                self.payload(
                    goal_check={"pass_rule": "说明操作与适用条件,并说明回填过程"},
                    evidence_ids=["g1p1", "g3p1"],
                )
            )
        self.assertIn("规划通过", result)
        self.assertEqual(self.state["plan"][1:], before[1:])
        claims = judge.call_args.args[0]
        revised = json.loads(next(item["text"] for item in claims if item["id"] == "s1:revision"))
        self.assertEqual(revised["baseline_goal_check"], before[0]["goal_check"])
        actual = next(item for item in claims if item["id"] == "s1:plan")
        self.assertIn("g3p1", [item["id"] for item in actual["section"]["evidence"]])

    def test_full_resubmission_is_blocked_after_first_semantic_candidate(self) -> None:
        self.draft()
        with patch.object(publication, "review_claims") as judge:
            result = self.dispatch["submit_plan"]({"sections": self.plan})
        self.assertIn("候选已固定", result)
        judge.assert_not_called()

    def test_stale_hash_is_rejected_without_replacing_draft(self) -> None:
        self.draft()
        before = copy.deepcopy(self.state["planning_draft"])
        payload = self.payload(goal_check={"pass_rule": "更新判分"})
        payload["expected_candidate_hash"] = "stale"
        result = self.dispatch["submit_plan"](payload)
        self.assertIn("候选版本已变化", result)
        self.assertEqual(self.state["planning_draft"]["sections"], before["sections"])
        candidate = json.loads(Path(self.state["candidate_plan"]["audit_path"]).read_text())
        self.assertEqual(candidate["patches"], payload["patches"])

    def test_unreviewed_fields_and_passed_sections_cannot_change(self) -> None:
        self.draft()
        for changes in (
            {"goal": "降低目标"},
            {"complexity": "basic"},
            {"id": "s2"},
            {"goal_check": {"question": "擅改未拒字段"}},
        ):
            with self.subTest(changes=changes):
                with patch.object(publication, "review_claims") as judge:
                    result = json.loads(self.dispatch["submit_plan"](self.payload(**changes)))
                self.assertEqual(result["failure_type"], "invalid_plan_patch")
                judge.assert_not_called()

    def test_evidence_cannot_be_removed_to_hide_counterexamples(self) -> None:
        self.draft()
        result = self.dispatch["submit_plan"](self.payload(evidence_ids=[]))
        self.assertIn("不得删除已有证据", result)

    def test_unknown_material_id_is_rejected_before_semantic_review(self) -> None:
        self.draft()
        with patch.object(publication, "review_claims") as judge:
            result = self.dispatch["submit_plan"](self.payload(evidence_ids=["g1p1", "g99p1"]))
        self.assertIn("不存在的证据ID", result)
        judge.assert_not_called()
        self.assertEqual(self.state["planning_draft"]["sections"][0]["evidence_ids"], ["g1p1"])

    def test_unchanged_patch_and_duplicate_sections_are_rejected(self) -> None:
        self.draft()
        payload = self.payload(evidence_ids=["g1p1"])
        self.assertIn("没有实际变化", self.dispatch["submit_plan"](payload))
        payload["patches"] *= 2
        self.assertIn("id重复", self.dispatch["submit_plan"](payload))

    def test_goal_weakening_remains_subject_to_original_operation_review(self) -> None:
        self.draft()

        def reject_weakening(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            value = self.fixture.supported(claims)
            claim = next(item for item in claims if item["id"] == "s1:revision")
            target = next(item for item in value["items"] if item["id"] == claim["id"])
            target.update(
                verdict="partial",
                reason="删除了适用条件操作",
                issues=[plan_issue(claim, "删除了适用条件操作", "goal_mismatch")],
            )
            return value

        with patch.object(publication, "review_claims", side_effect=reject_weakening):
            result = self.dispatch["submit_plan"](
                self.payload(goal_check={"pass_rule": "记住定义"})
            )
        self.assertIn("删除了适用条件操作", result)
        self.assertIsNone(self.state["plan"])
        self.assertEqual(
            self.state["planning_draft"]["baseline"][0]["goal_check"], self.plan[0]["goal_check"]
        )

    def test_coverage_issue_only_authorizes_explicitly_targeted_sections(self) -> None:
        self.draft()
        draft = self.state["planning_draft"]
        draft["issues"] = [
            {
                "id": "plan:coverage",
                "target_field": "coverage",
                "failure_type": "goal_mismatch",
                "section_ids": ["s1"],
            }
        ]
        result = self.dispatch["submit_plan"](
            {
                "patches": [{"id": "s2", "goal_check": {"pass_rule": "改其它节"}}],
                "expected_candidate_hash": draft["candidate_hash"],
            }
        )
        self.assertIn("不得改动已通过节", result)

    def test_local_lookup_returns_original_ids_and_keeps_persisted_limit(self) -> None:
        self.draft()
        lookup = self.dispatch["find_material_evidence"]
        first = json.loads(lookup({"query": "call_id"}))
        self.assertEqual(first["evidence"][0]["id"], "g3p1")
        self.assertEqual(first["evidence"][0]["quote"], self.fixture.quotes[2])
        lookup({"query": "call_id"})
        self.assertIn("额度已用完", lookup({"query": "call_id"}))
        saved = json.loads(Path(self.state["runtime_path"]).read_text())
        _, _, restored = prep._make_tools([], material=self.material)
        prep._restore_runtime(restored, saved)
        self.assertEqual(restored["plan_lookups"], 2)
        self.assertEqual(
            restored["planning_draft"]["candidate_hash"],
            self.state["planning_draft"]["candidate_hash"],
        )

    def test_local_lookup_rejects_material_drift(self) -> None:
        self.draft()
        self.material["subtopic"] += "变更"
        self.assertIn("指纹变化", self.dispatch["find_material_evidence"]({"query": "call_id"}))
        self.assertEqual(self.state["plan_lookups"], 0)

    def test_plan_patch_rejects_material_drift(self) -> None:
        self.draft()
        before = copy.deepcopy(self.state["planning_draft"]["sections"])
        self.material["subtopic"] += "变更"
        result = json.loads(
            self.dispatch["submit_plan"](self.payload(evidence_ids=["g1p1", "g3p1"]))
        )
        self.assertEqual(result["failure_type"], "invalid_plan_patch")
        self.assertIn("指纹变化", result["error"])
        self.assertEqual(self.state["planning_draft"]["sections"], before)

    def test_lookup_is_bounded_and_empty_query_does_not_fabricate_evidence(self) -> None:
        self.assertEqual(find_material_evidence(self.material, ""), [])
        self.assertEqual(find_material_evidence(self.material, "absent_identifier"), [])
        self.assertLessEqual(len(find_material_evidence(self.material, "tool", 100)), 4)

    def test_tampered_draft_hash_cannot_be_restored(self) -> None:
        self.draft()
        saved = json.loads(Path(self.state["runtime_path"]).read_text())
        saved["runtime"]["planning_draft"]["sections"][0]["goal"] = "篡改目标"
        with self.assertRaisesRegex(ValueError, "候选指纹"):
            prep._restore_runtime(self.state, saved)

    def test_missing_structured_rejection_uses_only_existing_review_retries(self) -> None:
        claim = {"id": "s1:plan", "text": json.dumps(self.plan[0])}
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.return_value = SimpleNamespace(
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            content=[
                SimpleNamespace(
                    type="text",
                    text=json.dumps(
                        {
                            "items": [
                                {
                                    "id": claim["id"],
                                    "verdict": "partial",
                                    "reason": "不带结构化问题",
                                }
                            ]
                        }
                    ),
                )
            ],
        )
        with patch.object(evidence_review, "get_llm_client", return_value=client):
            result = evidence_review.review_claims([claim], course_mode=True, review_scope="plan")
        self.assertEqual(client.messages.create.call_count, 4)
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        self.assertEqual(result["error"], "invalid_plan_issues")

    def test_review_preserves_multiple_problems_and_requires_actual_quote(self) -> None:
        claim = {"id": "s1:plan", "text": json.dumps(self.plan[0])}
        problem = plan_issue(claim, "判分缺依据")
        item: dict[str, Any] = {
            "id": claim["id"],
            "verdict": "partial",
            "reason": "两处问题",
            "issues": [problem, {**problem, "reason": "第二处问题"}],
        }
        self.assertTrue(evidence_review._plan_issues_valid(item, claim))
        for field, value in (
            ("original_text", "并不存在的原句"),
            ("section_ids", ["s99"]),
            ("target_field", "unknown"),
            ("issue_type", "unknown"),
            ("issue_type", ["evidence_unsupported"]),
        ):
            with self.subTest(field=field):
                changed = copy.deepcopy(item)
                changed["issues"][0][field] = value
                self.assertFalse(evidence_review._plan_issues_valid(changed, claim))

    def test_incomplete_reviewer_result_cannot_unlock_planning_patch(self) -> None:
        def malformed(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            value = self.fixture.supported(claims)
            value["items"][0].update(verdict="partial", reason="没有定位信息")
            return value

        with patch.object(publication, "review_claims", side_effect=malformed):
            result = json.loads(self.dispatch["submit_plan"]({"sections": self.plan}))
        self.assertEqual(result["failure_type"], "review_unavailable")
        self.assertIn("审查未完成", self.state["halt_reason"])

    def test_repair_prompt_and_tool_schema_are_local_and_existing_turns_are_counted(self) -> None:
        calls = 0
        reviews = 0
        client = MagicMock()
        client.with_options.return_value = client

        def judge(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            nonlocal reviews
            reviews += 1
            return self.reject(claims) if reviews == 1 else self.fixture.supported(claims)

        def author(**kwargs: Any) -> SimpleNamespace:
            nonlocal calls
            calls += 1
            if calls == 1:
                return response(("submit_plan", {"sections": self.plan}))
            if calls == 2:
                schema = next(
                    tool["input_schema"]
                    for tool in kwargs["tools"]
                    if tool["name"] == "submit_plan"
                )
                self.assertNotIn("sections", schema["properties"])
                self.assertIn("expected_candidate_hash", schema["required"])
                self.assertNotIn("web_search", [tool["name"] for tool in kwargs["tools"]])
                self.assertIn("局部修订工", kwargs["messages"][0]["content"])
                return response(
                    (
                        "submit_plan",
                        self.payload(goal_check={"pass_rule": "说明操作与适用条件,并解释回填"}),
                    )
                )
            if calls == 3:
                return response(
                    (
                        "init_course",
                        {
                            "id": "test",
                            "title": "测试课",
                            "scenario": "自学",
                            "source_notes": ["fixture"],
                        },
                    )
                )
            sid = f"s{calls - 3}"
            self.assertNotIn("find_material_evidence", [tool["name"] for tool in kwargs["tools"]])
            part = self.fixture.part(sid, f"g{calls - 3}p1")
            part["blocks"][0]["text"] = self.fixture.quotes[calls - 4]
            part["blocks"].pop()
            planned = next(item for item in self.state["plan"] if item["id"] == sid)
            return response(
                (
                    "write_section",
                    {"section": part, "goal_check_ref": prep._goal_check_ref(self.state, planned)},
                )
            )

        client.messages.create.side_effect = author
        with (
            patch.object(
                prep, "_make_tools", return_value=(self.fixture.tools, self.dispatch, self.state)
            ),
            patch.object(prep, "get_llm_client", return_value=client),
            patch.object(publication, "review_claims", side_effect=judge),
        ):
            result = prep.run_prep(self.material, source="test", learning_goal="逐节说明")
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(result["stage_calls"]["plan"], 2)
        self.assertEqual(len(result["course"]["sections"]), 3)


if __name__ == "__main__":
    unittest.main()
