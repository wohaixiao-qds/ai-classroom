from __future__ import annotations

import copy
import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import test_plan_evidence
from test_prep_recovery import plan_issue, response

from app.agent import prep
from app.core import call_budget
from app.core.call_budget import BudgetExceeded, CallBudget, protect_budget
from app.core.config import settings
from app.core.trace import digest
from app.services import publication


class PlanningPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.state = self.fixture.state
        self.plan = copy.deepcopy(self.fixture.plan)
        self.material = self.fixture.material
        self.budget = CallBudget(settings.data_dir / "policy-budget.json")
        self.enterContext(patch.object(prep, "current_budget", return_value=self.budget))
        self.state.update(deadline=time.perf_counter() + 1600, elapsed_s=10.0,
                          elapsed_before=0.0, clock_started=time.perf_counter() - 10,
                          active_deadline=time.perf_counter() + 1600)

    @staticmethod
    def checked(*targets: tuple[str, str], verdict: str = "partial") -> dict[str, Any]:
        return {"failure_type": "plan_review", "errors": ["需定点修正"] if targets else [],
                "issues": [{"section_ids": [sid], "target_field": field,
                            "failure_type": "evidence_unsupported", "verdict": verdict}
                           for sid, field in targets]}

    def reviewed(self, checked: dict[str, Any], revision: int) -> None:
        sections = copy.deepcopy(self.plan)
        sections[0]["goal_check"]["pass_rule"] += str(revision)
        self.state["planning_draft"] = {
            "sections": sections, "candidate_hash": digest(sections),
            "issues": checked["issues"], "baseline": self.plan,
        }
        prep._record_plan_progress(self.state, sections, checked)

    def improving(self) -> None:
        self.reviewed(self.checked(("s1", "goal_check.pass_rule"),
                                   ("s2", "goal_check.question"), ("s3", "goal")), 1)
        self.reviewed(self.checked(("s1", "goal_check.pass_rule"),
                                   ("s2", "goal_check.question")), 2)
        self.state["stage_calls"]["plan"] = 3

    def saved(self) -> dict[str, Any]:
        return {"sections": [], "material_hash": self.state["material_hash"],
                "runtime": {key: copy.deepcopy(self.state[key]) for key in prep._RUNTIME_KEYS}}

    def test_schema_context_and_execution_share_per_section_permissions(self) -> None:
        self.reviewed(self.checked(("s1", "goal_check.pass_rule"), ("s2", "goal")), 1)
        draft = self.state["planning_draft"]
        schema = prep._plan_tool(self.state, self.fixture.tools[0])["input_schema"]
        variants = {item["properties"]["id"]["const"]: item["properties"]
                    for item in schema["properties"]["patches"]["items"]["oneOf"]}
        self.assertEqual(set(variants), {"s1", "s2"})
        self.assertEqual(set(variants["s1"]), {"id", "goal_check", "evidence_ids"})
        self.assertEqual(set(variants["s1"]["goal_check"]["properties"]), {"pass_rule"})
        self.assertNotIn("complexity", variants["s2"])
        context = prep._plan_repair_context(self.state, self.material)
        self.assertEqual(context["allowed_patch_fields"], prep._plan_patch_fields(draft))
        self.assertEqual(variants["s1"]["evidence_ids"]["items"]["enum"],
                         self.state["frozen_evidence_ids"])
        with self.assertRaisesRegex(ValueError, "未被审查"):
            prep._merge_plan_patches(draft, [{"id": "s2", "complexity": "complex"}],
                                     draft["candidate_hash"])

    def test_explicit_complexity_issue_exposes_level_and_reason_only_where_authorized(self) -> None:
        self.reviewed(self.checked(("s1", "goal_check.pass_rule")), 1)
        self.state["planning_draft"]["issues"].append({"section_ids": ["s2"],
            "target_field": "complexity", "failure_type": "complexity_mismatch"})
        fields = prep._plan_patch_fields(self.state["planning_draft"])
        self.assertEqual(set(fields["s2"]), {"complexity", "complexity_reason", "evidence_ids"})
        self.assertNotIn("complexity", fields["s1"])

    def test_duplicate_revision_checks_are_not_counted_as_separate_progress(self) -> None:
        issue = self.checked(("s1", "goal_check.pass_rule"))
        issue["issues"].append(copy.deepcopy(issue["issues"][0]))
        self.reviewed(issue, 1)
        self.reviewed(self.checked(("s1", "goal_check.pass_rule")), 2)
        reviews = self.state["planning_policy"]["reviews"]
        self.assertEqual(len(reviews[0]["issues"]), 1)
        self.assertFalse(reviews[1]["progress"])

    def test_new_or_worse_problem_does_not_qualify_as_progress(self) -> None:
        self.improving()
        self.reviewed(self.checked(("s1", "goal_check.pass_rule"), verdict="unsupported"), 3)
        self.assertFalse(self.state["planning_policy"]["reviews"][-1]["progress"])
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))

    def test_two_ineffective_revisions_stop_before_any_extra_call(self) -> None:
        for revision in range(3):
            self.reviewed(self.checked(("s1", "goal_check.pass_rule")), revision)
        self.assertEqual(self.state["stop_code"], "quality_rejected")
        self.assertEqual(self.state["planning_policy"]["grants"], [])

    def test_same_candidate_or_incomplete_review_cannot_create_progress(self) -> None:
        self.improving()
        history = copy.deepcopy(self.state["planning_policy"]["reviews"])
        prep._record_plan_progress(self.state, self.state["planning_draft"]["sections"],
                                   self.checked())
        self.assertEqual(self.state["planning_policy"]["reviews"], history)
        checked = self.checked(("s1", "goal_check.pass_rule"))
        checked["failure_type"] = "review_unavailable"
        self.reviewed(checked, 3)
        self.assertEqual(self.state["planning_policy"]["reviews"], history)
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))

    def test_grant_requires_progress_at_limit_and_each_review_unlocks_only_one_call(self) -> None:
        self.improving()
        self.state["stage_calls"]["plan"] = 2
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))
        self.state["stage_calls"]["plan"] = 3
        self.assertTrue(prep._grant_plan_turn(self.state, self.material))
        self.assertEqual(prep._plan_call_limit(self.state), 4)
        self.state["stage_calls"]["plan"] = 4
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))
        self.reviewed(self.checked(("s1", "goal_check.pass_rule")), 3)
        self.assertTrue(prep._grant_plan_turn(self.state, self.material))
        self.assertEqual(prep._plan_call_limit(self.state), 5)
        self.state["stage_calls"]["plan"] = 5
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))

    def test_no_progress_or_missing_required_material_denies_extension(self) -> None:
        self.reviewed(self.checked(("s1", "goal_check.pass_rule")), 1)
        self.state["stage_calls"]["plan"] = 3
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))
        self.improving()
        self.state["planning_draft"]["issues"][0]["failure_type"] = "missing_evidence"
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))

    def test_calls_attempts_and_units_are_checked_after_body_and_final_reserves(self) -> None:
        self.improving()
        reserve, _ = prep._planning_body_reserve(self.plan, self.material)
        original = copy.deepcopy(self.budget.data["limits"])
        for total, final in (("logical_calls", "final_calls"), ("attempts", "final_attempts"),
                             ("token_units", "final_token_units")):
            with self.subTest(resource=total):
                self.budget.data["limits"] = copy.deepcopy(original)
                self.budget.data["limits"][total] = original[final] + reserve[total]
                self.assertFalse(prep._grant_plan_turn(self.state, self.material))
                self.assertIn("保留正文与终审后资源不足", self.state["planning_policy"]["decision"])
        self.budget.data["limits"] = original
        self.assertTrue(prep._grant_plan_turn(self.state, self.material))

    def test_time_reserve_rejects_extension_without_extending_global_deadline(self) -> None:
        self.improving()
        self.state["deadline"] = time.perf_counter() + 300
        previous = self.state["deadline"]
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))
        self.assertEqual(self.state["deadline"], previous)
        self.assertIn("时间不足", self.state["planning_policy"]["decision"])

    def test_restore_preserves_grants_and_does_not_give_legacy_tasks_new_credit(self) -> None:
        self.improving()
        self.assertTrue(prep._grant_plan_turn(self.state, self.material))
        saved = self.saved()
        prep._restore_runtime(self.state, saved)
        self.assertEqual(prep._plan_call_limit(self.state), 4)
        self.assertEqual(len(self.state["planning_policy"]["grants"]), 1)
        del saved["runtime"]["planning_policy"]
        prep._restore_runtime(self.state, saved)
        self.assertEqual(self.state["planning_policy"]["version"], 0)
        self.assertEqual(prep._plan_call_limit(self.state), 3)
        self.assertFalse(prep._grant_plan_turn(self.state, self.material))

    def test_invalid_grant_policy_fails_closed(self) -> None:
        saved = self.saved()
        saved["runtime"]["planning_policy"]["max_extra_calls"] = 20
        with self.assertRaisesRegex(ValueError, "追加额度策略损坏"):
            prep._restore_runtime(self.state, saved)

    def test_forged_progress_or_grant_call_count_is_rejected(self) -> None:
        self.improving()
        saved = self.saved()
        saved["runtime"]["planning_policy"]["reviews"][0]["progress"] = True
        with self.assertRaisesRegex(ValueError, "复审进展记录损坏"):
            prep._restore_runtime(self.state, saved)
        self.state["planning_policy"] = prep._planning_policy()
        self.improving()
        self.assertTrue(prep._grant_plan_turn(self.state, self.material))
        saved = self.saved()
        saved["runtime"]["stage_calls"]["plan"] = 2
        with self.assertRaisesRegex(ValueError, "追加额度与调用记录不一致"):
            prep._restore_runtime(self.state, saved)

    def test_extension_deadline_and_resource_floor_survive_resume(self) -> None:
        self.improving()
        self.assertTrue(prep._grant_plan_turn(self.state, self.material))
        grant = self.state["planning_policy"]["grants"][0]
        self.state["elapsed_before"] = grant["elapsed_s"] + 200
        self.state["clock_started"] = time.perf_counter()
        previous = self.state["active_deadline"]
        with prep._planning_resources(self.state, self.material):
            self.assertLessEqual(self.state["active_deadline"], time.perf_counter() + 40)
            self.assertGreater((call_budget._RESERVE.get() or {})["logical_calls"], 0)
        self.assertEqual(self.state["active_deadline"], previous)
        self.assertIsNone(call_budget._RESERVE.get())

    def exercise_loop(self, complete: bool) -> None:
        client = MagicMock()
        client.with_options.return_value = client
        problems = [("s1", "question"), ("s1", "pass_rule"), ("s2", "question"),
                    ("s2", "pass_rule"), ("s3", "pass_rule")]
        if complete:
            problems.pop()
        captured: dict[str, Any] = {}
        original = prep._make_tools
        review_count = 0
        author_count = 0

        def make(*args: Any, **kwargs: Any) -> Any:
            result = original(*args, **kwargs)
            captured["state"] = result[2]
            return result

        def judge(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            nonlocal review_count
            items = self.fixture.supported(claims)
            if kwargs.get("review_scope") != "plan":
                return items
            for sid, field in problems[review_count:]:
                claim = next(item for item in claims if item["id"] == sid + ":plan")
                target = next(item for item in items["items"] if item["id"] == claim["id"])
                target.update(verdict="partial", reason="考核字段需修订")
                target.setdefault("issues", []).append(plan_issue(
                    claim, "考核字段需修订", field="goal_check." + field))
            review_count += 1
            return items

        def author(**kwargs: Any) -> SimpleNamespace:
            nonlocal author_count
            author_count += 1
            if author_count == 1:
                return response(("submit_plan", {"sections": self.plan}))
            if author_count == 6:
                return response(("init_course", {"id": "test", "title": "测试课",
                    "scenario": "自学", "source_notes": ["fixture"]}))
            if author_count > 6:
                number = author_count - 6
                planned = captured["state"]["plan"][number - 1]
                part = self.fixture.part(planned["id"], f"g{number}p1")
                part["blocks"][0]["text"] = self.fixture.quotes[number - 1]
                part["blocks"].pop()
                return response(("write_section", {"section": part, "goal_check_ref":
                    prep._goal_check_ref(captured["state"], planned)}))
            draft = captured["state"]["planning_draft"]
            sid, field = problems[author_count - 2]
            return response(("submit_plan", {"expected_candidate_hash": draft["candidate_hash"],
                "patches": [{"id": sid, "goal_check": {field: f"说明正确操作{author_count}"}}]}))

        client.messages.create.side_effect = author
        with (patch.object(prep, "_make_tools", side_effect=make),
              patch.object(prep, "get_llm_client", return_value=client),
              patch.object(publication, "review_claims", side_effect=judge)):
            result = prep.run_prep(self.material, learning_goal="逐节说明", source="test")
            self.assertEqual(result["stage_calls"]["plan"], 5)
            policy = captured["state"]["planning_policy"]
            self.assertEqual(len(policy["grants"]), 2)
            if complete:
                self.assertTrue(result["ok"], result["report"])
                self.assertEqual(len(result["course"]["sections"]), 3)
                self.assertEqual(result["stage_calls"]["init"], 1)
                self.assertEqual(author_count, 9)
                return
            self.assertEqual(result["stop_code"], "budget_exhausted")
            self.assertIsNone(captured["state"]["plan"])
            saved = json.loads(Path(result["draft_path"]).read_text())
            self.assertEqual(saved["runtime"]["planning_policy"], policy)
            client.messages.create.reset_mock()
            resumed = prep.run_prep(self.material, learning_goal="逐节说明", source="test")
            client.messages.create.assert_not_called()
            self.assertEqual(resumed["stage_calls"]["plan"], 5)

    def test_real_loop_stops_at_five_content_calls_and_resume_does_not_refill(self) -> None:
        self.exercise_loop(complete=False)

    def test_real_loop_can_enter_and_finish_sections_after_two_extra_calls(self) -> None:
        self.exercise_loop(complete=True)


class ProtectedBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "policy-budget.json"

    def test_logical_calls_remain_for_body_after_extra_planning_hits_floor(self) -> None:
        budget = CallBudget(self.path)
        budget.data["limits"].update(logical_calls=5, final_calls=1)
        with patch.object(budget, "save"):
            with protect_budget({"logical_calls": 2}):
                budget.logical()
                budget.logical()
                with self.assertRaises(BudgetExceeded):
                    budget.logical()
            budget.logical()
            budget.logical()
            with self.assertRaises(BudgetExceeded):
                budget.logical()

    def test_attempt_and_token_floors_protect_body_even_when_calls_are_available(self) -> None:
        for resource in ("attempts", "token_units"):
            with self.subTest(resource=resource):
                budget = CallBudget(self.path)
                budget.data["limits"].update(attempts=4, final_attempts=1, token_units=100,
                                             final_token_units=10)
                with patch.object(budget, "save"):
                    identity = budget.logical()
                    request = {"max_tokens": 1}
                    floor = {resource: 2 if resource == "attempts" else 60}
                    with protect_budget(floor):
                        budget.attempt(identity, request)
                        with self.assertRaises(BudgetExceeded):
                            budget.attempt(identity, request)
                    budget.attempt(identity, request)

    def test_nested_protection_cannot_reduce_existing_reserve(self) -> None:
        with protect_budget({"logical_calls": 5, "token_units": 10}):
            with protect_budget({"logical_calls": 1, "attempts": 2}):
                self.assertEqual(call_budget._RESERVE.get(), {
                    "logical_calls": 5, "attempts": 2, "token_units": 10})
        self.assertIsNone(call_budget._RESERVE.get())

    def test_concurrent_review_workers_share_protected_floor(self) -> None:
        budget = CallBudget(self.path)
        budget.data["limits"].update(logical_calls=10, final_calls=1)

        def invoke() -> bool:
            try:
                budget.logical()
            except BudgetExceeded:
                return False
            return True

        with patch.object(budget, "save"), protect_budget({"logical_calls": 5}):
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(copy_context().run, invoke) for _ in range(8)]
                self.assertEqual(sum(future.result() for future in futures), 4)
        self.assertEqual(len(budget.snapshot()["logical_calls"]), 4)


if __name__ == "__main__":
    unittest.main()
