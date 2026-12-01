"""当前规划协议、候选修复授权与稳定恢复状态的隔离回归。"""

from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import test_plan_evidence
from test_prep_recovery import plan_issue, response

from app.agent import prep
from app.core.trace import digest
from app.services import evidence_review, publication


class PrepProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_initial_and_candidate_schemas_are_disjoint(self) -> None:
        tool = self.fixture.tools[0]
        schema = tool["input_schema"]
        self.assertEqual(set(schema["properties"]), {"sections"})
        self.assertEqual(schema["properties"]["sections"]["minItems"], 3)
        self.assertEqual(schema["properties"]["sections"]["maxItems"], 9)
        self.assertFalse(schema["additionalProperties"])
        self.fixture.state["planning_draft"] = {
            "sections": self.fixture.plan, "candidate_hash": digest(self.fixture.plan)}
        repaired = prep._plan_tool(self.fixture.state, tool)["input_schema"]
        self.assertEqual(set(repaired["properties"]), {"patches", "expected_candidate_hash"})
        self.assertNotIn("sections", repaired["properties"])

    def test_rejected_candidate_complexity_has_legal_repair(self) -> None:
        plan = copy.deepcopy(self.fixture.plan)
        plan[0].update(complexity="complex", complexity_reason="单概念解释")
        issue = {"section_ids": ["s1"], "failure_type": "complexity_mismatch",
                 "target_field": "complexity"}
        draft: dict[str, Any] = {"sections": plan, "candidate_hash": digest(plan),
                                 "issues": [issue]}
        changed = prep._merge_plan_patches(draft, [{"id": "s1", "complexity": "basic",
            "complexity_reason": "只解释参数概念"}], draft["candidate_hash"])
        self.assertEqual(changed[0]["complexity"], "basic")
        self.assertEqual(changed[1:], plan[1:])
        self.assertEqual(changed[0]["goal_check"], plan[0]["goal_check"])

    def test_goal_patch_requires_specific_field_authorization(self) -> None:
        plan = copy.deepcopy(self.fixture.plan)
        draft: dict[str, Any] = {"sections": plan, "candidate_hash": digest(plan), "issues": [{
            "section_ids": ["s1"], "failure_type": "goal_mismatch", "target_field": "goal"}]}
        changed = prep._merge_plan_patches(draft, [{"id": "s1", "goal": "说明回填关联条件"}],
                                          draft["candidate_hash"])
        self.assertEqual(changed[0]["goal"], "说明回填关联条件")
        with self.assertRaisesRegex(ValueError, "未被审查"):
            prep._merge_plan_patches(draft, [{"id": "s1", "complexity": "basic"}],
                                     draft["candidate_hash"])

    def test_known_claim_alias_is_bound_once_without_model_retry(self) -> None:
        claim = {"id": "s1:plan", "claim_id": "s1:plan", "section_id": "s1",
                 "text": json.dumps({"goal": "说明回填条件"})}
        issue = plan_issue(claim, "未对齐目标", "goal_mismatch", "goal")
        issue["section_ids"] = ["s1:plan"]
        item: dict[str, Any] = {"id": claim["id"], "verdict": "partial", "reason": "目标需修订",
                "issues": [issue]}
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.return_value = SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps({"items": [item]}))],
            usage=SimpleNamespace(), stop_reason="end_turn")
        with patch.object(evidence_review, "get_llm_client", return_value=client):
            actual = evidence_review.review_claims([claim], course_mode=True, review_scope="plan")
        self.assertEqual(client.messages.create.call_count, 1)
        self.assertEqual(actual["items"][0]["verdict"], "partial")
        bound = actual["items"][0]["issues"][0]
        self.assertEqual(bound["section_ids"], ["s1"])
        self.assertEqual(bound["location_binding"]["supplied"], ["s1:plan"])
        item["issues"][0]["section_ids"] = ["unknown:plan"]
        invalid = evidence_review._bind_plan_issue_ids(item, claim)
        self.assertTrue(evidence_review._plan_issue_errors(invalid, claim))

    def test_review_unavailable_resume_reviews_candidate_before_author(self) -> None:
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.return_value = response(("submit_plan", {
            "sections": self.fixture.plan}))
        def pending(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            return {"items": [{"id": claim["id"], "verdict": "unreviewed", "reason": "服务中断"}
                              for claim in claims]}
        with (patch.object(prep, "get_llm_client", return_value=client),
              patch.object(publication, "review_claims", side_effect=pending)):
            first = prep.run_prep(self.fixture.material, learning_goal="逐节说明", source="test")
        self.assertEqual(first["stop_code"], "review_unavailable")
        self.assertEqual(first["resume_policy"], "retry_review")
        self.assertEqual(client.messages.create.call_count, 1)
        client.messages.create.reset_mock()

        def stop_after_recovery(**kwargs: Any) -> SimpleNamespace:
            self.assertEqual({tool["name"] for tool in kwargs["tools"]}, {"init_course"})
            return response()

        client.messages.create.side_effect = stop_after_recovery
        with (patch.object(prep, "get_llm_client", return_value=client),
              patch.object(publication, "review_claims", side_effect=self.fixture.supported)):
            second = prep.run_prep(self.fixture.material, learning_goal="逐节说明", source="test")
        self.assertEqual(second["stage_calls"]["plan"], 1)
        self.assertEqual(second["stop_code"], "budget_exhausted")
