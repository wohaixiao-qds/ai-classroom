from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from test_prep_recovery import (
    located_material, plan_issue, reject_goal_check, response, section, supported_review,
)

from app.agent import prep
from app.core.config import settings


class PrepBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        for name in ("data_dir", "courses_dir", "traces_dir"):
            path = Path(temporary.name) / name
            path.mkdir()
            setting = patch.object(settings, name, path)
            setting.start()
            self.addCleanup(setting.stop)
        for target, value in (("app.agent.prep._course_brief", ""),
                              ("sys.stdin.isatty", False)):
            replacement = patch(target, return_value=value)
            replacement.start()
            self.addCleanup(replacement.stop)
        judge = patch("app.services.publication.review_claims", side_effect=supported_review)
        judge.start()
        self.addCleanup(judge.stop)
        self.plan: list[dict[str, Any]] = [
                     {"id": f"s{index}", "heading": f"小节{index}", "covers": f"材料{index}",
                      "has_quiz": True, "complexity": "basic",
                      "evidence_ids": [f"g{index}p1"],
                      "complexity_reason": "单概念解释与直接应用"} for index in range(1, 4)]
        self.material = located_material()

    def init(self, plan: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        _, dispatch, state = prep._make_tools(self.material["sources"], material=self.material)
        self.dispatch = dispatch
        self.assertIn("规划通过", dispatch["submit_plan"]({"sections": plan or self.plan}))
        dispatch["init_course"]({"id": "test", "title": "测试课", "scenario": "自学",
                                 "source_notes": ["fixture.md"]})
        return state

    def run_author(self, replies: list[SimpleNamespace], resume: str | None = "test",
                   **kwargs: Any) -> tuple[dict[str, Any], MagicMock]:
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.side_effect = replies
        with patch.object(prep, "get_llm_client", return_value=client):
            result = prep.run_prep(self.material, resume_course_id=resume, source="test", **kwargs)
        return result, client

    def test_complexity_pool_is_bounded_and_reserved_before_writing(self) -> None:
        plan = [dict(item, complexity="complex") for item in self.plan]
        plan.append(dict(plan[0], id="s4", complexity="intermediate"))
        budgets = prep._allocate_sections(plan)
        self.assertEqual([budget["writes"] for budget in budgets.values()], [5, 4, 4, 3])
        self.assertEqual(sum(budget["writes"] - 3 for budget in budgets.values()), 4)
        self.assertTrue(all(3 <= budget["writes"] <= 5 for budget in budgets.values()))
        self.assertEqual(budgets["s1"]["max_tokens"], 24576)
        self.assertEqual(budgets["s4"]["max_tokens"], 20480)

    def test_basic_sections_have_room_for_model_reasoning_before_tool_output(self) -> None:
        budgets = prep._allocate_sections(self.plan)
        self.assertEqual(budgets["s1"]["max_tokens"], 16384)

    def test_nine_sections_can_use_their_budget_beyond_old_global_24_turns(self) -> None:
        self.material = located_material(9)
        plan: list[dict[str, Any]] = [dict(self.plan[0], id=f"s{index}", heading=f"小节{index}",
                     covers=f"材料{index}", evidence_ids=[f"g{index}p1"])
                     for index in range(1, 10)]
        replies = [response(("submit_plan", {"sections": []})),
                   response(("submit_plan", {"sections": []})),
                   response(("submit_plan", {"sections": plan})),
                   response(("init_course", {"id": "test", "title": "测试课", "scenario": "自学",
                                             "source_notes": ["fixture.md"]}))]
        revisions: list[SimpleNamespace] = []
        for item in plan:
            for attempt in range(2):
                invalid = section(item["id"])
                invalid["blocks"][0].update(text=f"不同的失败稿{attempt}", evidence_ids=["missing"])
                (replies if attempt == 0 else revisions).append(
                    response(("write_section", {"section": invalid})))
            revisions.append(response(("write_section", {"section": section(item["id"])})))
        replies.extend(revisions)
        result, client = self.run_author(replies, resume=None)
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(client.messages.create.call_count, 31)
        self.assertEqual(len(result["course"]["sections"]), 9)
        self.assertEqual(result["stage_calls"]["plan"], 3)
        self.assertEqual(result["stage_calls"]["section:s9"], 3)
        writes = [call.kwargs["messages"][0]["content"]
                  for call in client.messages.create.call_args_list[4:13]]
        self.assertTrue(all(f'"id": "s{index}"' in prompt
                            for index, prompt in enumerate(writes, 1)))
        self.assertTrue(all(call.kwargs["tools"] for call in client.messages.create.call_args_list))

    def test_exhausted_planning_is_persisted_before_course_creation(self) -> None:
        result, client = self.run_author([response()] * 3, resume=None)
        self.assertFalse(result["ok"])
        self.assertEqual(client.messages.create.call_count, 3)
        self.assertTrue(Path(result["draft_path"]).exists())
        resumed, second = self.run_author([], resume=None)
        second.messages.create.assert_not_called()
        self.assertEqual(resumed["stage_calls"]["plan"], 3)
        self.assertIn("规划额度耗尽", resumed["report"])

    def test_text_only_section_does_not_starve_later_sections_or_refill_on_resume(self) -> None:
        self.init()
        result, _ = self.run_author([response(),
            response(("write_section", {"section": section("s2")})),
            response(("write_section", {"section": section("s3")}))] + [response()] * 4)
        self.assertFalse(result["ok"])
        self.assertEqual([item["id"] for item in result["course"]["sections"]], ["s2", "s3"])
        self.assertIn("s1", result["report"])
        resumed, client = self.run_author([])
        client.messages.create.assert_not_called()
        self.assertEqual(resumed["stage_calls"]["section:s1"], 5)

    def test_tool_visibility_and_execution_are_restricted_to_the_section(self) -> None:
        self.init()
        result, client = self.run_author([
            response(("write_section", {"section": section("s2")})),
            response(("read_notes", {"keyword": "不应该执行"})),
            response(("write_section", {"section": section("s1")})),
            response(("write_section", {"section": section("s2")})),
            response(("write_section", {"section": section("s3")})),
        ])
        self.assertTrue(result["ok"])
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["write_attempts"], {"s1": 1, "s2": 1, "s3": 1})
        for call in client.messages.create.call_args_list:
            self.assertEqual({tool["name"] for tool in call.kwargs["tools"]},
                             {"write_section"})

    def test_complex_budget_is_shared_with_publication_revision(self) -> None:
        self.plan[0]["complexity"] = "complex"
        self.init()
        replies = []
        for attempt in range(4):
            invalid = section("s1")
            invalid["blocks"][0].update(text=f"失败稿{attempt}", evidence_ids=["missing"])
            replies.append(response(("write_section", {"section": invalid})))
        replies = [replies[0], response(("write_section", {"section": section("s2")})),
                   response(("write_section", {"section": section("s3")})), *replies[1:],
                   response(("write_section", {"section": section("s1")}))]
        result, _ = self.run_author(replies)
        self.assertTrue(result["ok"])
        revised, client = self.run_author([], revision_feedback="s1:1 缺口",
                                          revision_section_id="s1")
        self.assertFalse(revised["ok"])
        client.messages.create.assert_not_called()
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["write_attempts"]["s1"], 5)

    def test_rendered_section_preserves_original_evidence_ids(self) -> None:
        self.material.pop("evidence_version")
        self.material["groups"][1]["points"] = [{"text": "仅第二组的要点"}]
        rendered = prep._render_material(self.material, "材料2")
        self.assertIn("g2p1", rendered)
        self.assertNotIn("g1p1", rendered)
        self.assertNotIn("## 材料1", rendered)

    def test_forged_allocation_is_rejected_before_author(self) -> None:
        self.init()
        saved = json.loads(prep._plan_path("test").read_text())
        saved["runtime"]["section_budgets"]["s1"]["writes"] = 99
        prep._plan_path("test").write_text(json.dumps(saved))
        with patch.object(prep, "get_llm_client") as client:
            with self.assertRaisesRegex(ValueError, "额度损坏"):
                prep.run_prep(self.material, resume_course_id="test", source="test")
        client.assert_not_called()

    def test_complexity_cannot_be_upgraded_after_acceptance(self) -> None:
        _, dispatch, state = prep._make_tools([], material=self.material)
        dispatch["submit_plan"]({"sections": self.plan})
        budgets = copy.deepcopy(state["section_budgets"])
        changed = copy.deepcopy(self.plan)
        changed[0]["complexity"] = "complex"
        state["feedback"]["s1"] = {"failure_type": "plan_review"}
        output = dispatch["submit_plan"]({"sections": changed, "expected_revision": 1,
                                           "revision_reason": "失败后要更多额度"})
        self.assertIn("只能改变goal_check", output)
        self.assertEqual(state["section_budgets"], budgets)

    def test_missing_complexity_reason_does_not_get_more_resources(self) -> None:
        _, dispatch, state = prep._make_tools([], material=self.material)
        self.plan[0]["complexity_reason"] = " "
        self.assertIn("complexity_reason", dispatch["submit_plan"]({"sections": self.plan}))
        self.assertFalse(state["section_budgets"])

    def test_plan_repair_has_its_own_counter_and_does_not_reset_writes(self) -> None:
        self.plan[0]["goal_check"] = {"question": "写出回填步骤", "pass_rule": "旧错误字段"}
        self.init()
        reject_goal_check(self.dispatch, self.plan[0])
        corrected = copy.deepcopy(self.plan)
        corrected[0]["goal_check"]["pass_rule"] = "正确的协议字段"
        revised = section("s1")
        revised["blocks"][-1].update(corrected[0]["goal_check"])
        result, _ = self.run_author([
            response(("request_plan_revision", {"reason": "判分约定的字段错误"})),
            response(("submit_plan", {"sections": corrected, "expected_revision": 1,
                                      "revision_reason": "按原文修正字段"})),
            response(("write_section", {"section": revised})),
            response(("write_section", {"section": section("s2")})),
            response(("write_section", {"section": section("s3")})),
        ])
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(result["stage_calls"]["plan_repair"], 1)
        self.assertEqual(result["stage_calls"]["section:s1"], 2)
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["write_attempts"]["s1"], 2)
        self.assertEqual(saved["runtime"]["plan_revision"], 2)

    def test_expired_wall_budget_does_not_start_author(self) -> None:
        self.init()
        saved = json.loads(prep._plan_path("test").read_text())
        saved["runtime"]["elapsed_s"] = float(prep.MAX_PREP_SECONDS)
        prep._plan_path("test").write_text(json.dumps(saved))
        result, client = self.run_author([])
        self.assertFalse(result["ok"])
        client.messages.create.assert_not_called()
        self.assertIn("墙钟额度耗尽", result["report"])

    def test_complexity_without_quiz_still_requires_semantic_plan_review(self) -> None:
        _, dispatch, state = prep._make_tools([], material=self.material)
        self.plan[0]["has_quiz"] = False
        self.plan[0]["complexity"] = "complex"
        self.plan[0]["complexity_reason"] = "因为资料很多"
        with patch("app.services.publication.review_claims", side_effect=lambda claims, **kw: {
            **supported_review(claims, **kw),
            "items": [{"id": claim["id"], "verdict": "partial" if claim["id"] == "s1:plan"
                       else "supported", "reason": "来源数量不能作为复杂度依据",
                       "issues": [plan_issue(claim, "来源数量不能作为复杂度依据",
                                             "complexity_mismatch", "complexity_reason")]
                       if claim["id"] == "s1:plan" else []}
                      for claim in claims],
        }) as judge:
            output = dispatch["submit_plan"]({"sections": self.plan})
        self.assertEqual(json.loads(output)["failure_type"], "plan_review")
        self.assertIsNone(state["plan"])
        claim = json.loads(judge.call_args.args[0][0]["text"])
        self.assertEqual(claim["complexity_reason"], "因为资料很多")

    def test_review_service_failure_stops_all_sections_with_saved_feedback(self) -> None:
        self.init()
        with patch("app.services.publication.review_section", side_effect=lambda *args, **kw: (
            kw["feedback"].update(failure_type="review_unavailable") or ["审查服务不可用"]
        )):
            result, client = self.run_author([
                response(("write_section", {"section": section("s1")})),
            ])
        self.assertFalse(result["ok"])
        self.assertEqual(client.messages.create.call_count, 1)
        self.assertIn("review_unavailable", result["report"])
        self.assertEqual(result["feedback"]["s1"]["errors"], ["审查服务不可用"])

    def test_review_recovery_keeps_attempts_and_stage_usage(self) -> None:
        self.init()
        first = response(("write_section", {"section": section("s1")}))
        first.usage = SimpleNamespace(input_tokens=5, output_tokens=7)
        with patch("app.services.publication.review_section", side_effect=lambda *args, **kw: (
            kw["feedback"].update(failure_type="review_unavailable") or ["暂时不可用"]
        )):
            failed, _ = self.run_author([first])
        self.assertFalse(failed["ok"])
        second = response(("write_section", {"section": section("s1")}))
        second.usage = SimpleNamespace(input_tokens=2, output_tokens=3)
        recovered, _ = self.run_author([second,
            response(("write_section", {"section": section("s2")})),
            response(("write_section", {"section": section("s3")}))])
        self.assertTrue(recovered["ok"], recovered["report"])
        self.assertEqual(recovered["stage_calls"]["section:s1"], 2)
        measured = recovered["stage_usage"]["section:s1"]
        self.assertEqual((measured["input_tokens"], measured["output_tokens"]), (7, 10))
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["write_attempts"]["s1"], 2)


if __name__ == "__main__":
    unittest.main()
