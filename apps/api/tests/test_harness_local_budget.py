"""Prep 局部策略按 Harness Task/Revision 隔离，恢复不重置用量。"""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.core import call_budget
from app.core.call_budget import (
    BudgetExceeded,
    CallBudget,
    HarnessExecutionIdentity,
    HarnessLedger,
    budgeted,
    current_budget,
    harness_budget_context,
)
from app.core.config import settings
from app.core.trace import digest


class HarnessLocalBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        data_patch = patch.object(settings, "data_dir", self.root)
        data_patch.start()
        self.addCleanup(data_patch.stop)
        current_token = call_budget._CURRENT.set(None)
        self.addCleanup(call_budget._CURRENT.reset, current_token)
        harness_token = call_budget._HARNESS.set(None)
        self.addCleanup(call_budget._HARNESS.reset, harness_token)
        self.executed = 0

    @contextmanager
    def execution(self, *, task: str = "task-a", revision: str = "revision-a",
                  budget_run: str = "budget-a", attempt: str = "attempt-a",
                  work_item: str = "plan-a") -> Iterator[HarnessLedger]:
        ledger = HarnessLedger(
            self.root / "ledgers" / f"{task}-{budget_run}.json",
            task_id=task, revision_id=revision, budget_run_id=budget_run,
            work_item_id=work_item,
        )
        identity = HarnessExecutionIdentity(
            task_id=task, revision_id=revision, budget_run_id=budget_run,
            attempt_id=attempt, work_item_id=work_item, owner_epoch=1,
        )
        with harness_budget_context(ledger, identity=identity):
            yield ledger

    def inspect(self, **kwargs: Any) -> dict[str, Any]:
        @budgeted()
        def run(**inputs: Any) -> dict[str, Any]:
            self.executed += 1
            budget = current_budget()
            assert budget is not None
            return {"path": budget.path, "root_run": budget.snapshot()["root_run"]}

        return run(material={"topic": "same"}, learning_goal="same goal", **kwargs)

    def test_equal_material_in_distinct_tasks_uses_distinct_local_budgets(self) -> None:
        with self.execution():
            first = self.inspect()
        with self.execution(task="task-b"):
            second = self.inspect()
        self.assertNotEqual(first["path"], second["path"])
        self.assertNotEqual(first["root_run"], second["root_run"])
        self.assertEqual(first["budget"]["harness_scope"], {
            "policy": "harness-prep-local-v1", "task_id": "task-a",
            "revision_id": "revision-a",
        })
        self.assertEqual(second["budget"]["harness_scope"]["task_id"], "task-b")
        self.assertEqual(first["path"].parent, self.root / "research/budgets/harness")

    def test_new_revision_has_a_distinct_local_scope(self) -> None:
        with self.execution():
            first = self.inspect()
        with self.execution(revision="revision-b", attempt="attempt-b"):
            second = self.inspect()
        self.assertNotEqual(first["path"], second["path"])
        self.assertNotEqual(first["root_run"], second["root_run"])
        self.assertEqual(second["budget"]["harness_scope"]["revision_id"], "revision-b")

    def test_new_budget_and_attempt_preserve_local_counters_and_unknown(self) -> None:
        @budgeted()
        def reserve() -> dict[str, Any]:
            budget = current_budget()
            assert budget is not None
            budget.data["limits"].update(logical_calls=2, final_calls=1)
            logical = budget.logical()
            budget.attempt(logical, {"max_tokens": 30})
            budget.retry_review()
            return {"path": budget.path}

        with self.execution():
            before = reserve()
        original_bytes = before["path"].read_bytes()
        for budget_run, attempt, work_item in (
            ("budget-a", "attempt-b", "section-1"),
            ("budget-b", "attempt-c", "section-2"),
        ):
            with self.subTest(budget_run=budget_run):
                with self.execution(budget_run=budget_run, attempt=attempt, work_item=work_item):
                    after = self.inspect()

                    @budgeted()
                    def exceed() -> dict[str, Any]:
                        budget = current_budget()
                        assert budget is not None
                        budget.logical()
                        return {}

                    with self.assertRaises(BudgetExceeded):
                        exceed()
                self.assertEqual(after["path"], before["path"])
                self.assertEqual(after["budget"], before["budget"])
                self.assertEqual(before["path"].read_bytes(), original_bytes)
        self.assertFalse(before["budget"]["usage_complete"])
        self.assertEqual(before["budget"]["review_retries"], 1)
        self.assertEqual(before["budget"]["attempts"][0]["status"], "started")
        self.assertGreater(before["budget"]["attempts"][0]["reserved_units"], 30)

    def test_plan_section_and_final_share_scope_and_keep_final_reservation(self) -> None:
        @budgeted()
        def author() -> dict[str, Any]:
            budget = current_budget()
            assert budget is not None
            budget.data["limits"].update(logical_calls=2, final_calls=1)
            budget.logical()
            return {"path": budget.path}

        @budgeted(final=True)
        def final() -> dict[str, Any]:
            budget = current_budget()
            assert budget is not None
            budget.logical()
            return {"path": budget.path, "budget": budget.snapshot()}

        with self.execution():
            plan = author()
        with self.execution(work_item="section-1", attempt="attempt-b"):
            with self.assertRaises(BudgetExceeded):
                author()
        with self.execution(work_item="final", attempt="attempt-c"):
            reviewed = final()
        self.assertEqual(plan["path"], reviewed["path"])
        self.assertEqual([item["stage"] for item in reviewed["budget"]["logical_calls"]],
                         ["author", "final_review"])

    def test_missing_or_changed_persisted_scope_blocks_before_body(self) -> None:
        with self.execution():
            first = self.inspect()
        original = json.loads(first["path"].read_bytes())
        invalid_scopes: tuple[Any, ...] = (
            None, [], "task-a", {},
            {**original["harness_scope"], "task_id": "task-b"},
            {**original["harness_scope"], "revision_id": "revision-b"},
            {**original["harness_scope"], "policy": "other-policy"},
        )
        for invalid in invalid_scopes:
            with self.subTest(scope=invalid):
                value = {**original, "harness_scope": invalid}
                if invalid is None:
                    value.pop("harness_scope")
                tampered = json.dumps(value).encode()
                first["path"].write_bytes(tampered)
                with self.execution():
                    with self.assertRaisesRegex(ValueError, "Task/Revision"):
                        self.inspect()
                self.assertEqual(self.executed, 1)
                self.assertEqual(first["path"].read_bytes(), tampered)

    def test_inherited_budget_rejects_different_task_revision_and_legacy_scope(self) -> None:
        for inherited_scope in (None, ("task-b", "revision-a"), ("task-a", "revision-b")):
            with self.subTest(scope=inherited_scope):
                inherited = CallBudget(self.root / "inherited.json", harness_scope=inherited_scope)
                token = call_budget._CURRENT.set(inherited)
                try:
                    with self.execution():
                        with self.assertRaisesRegex(ValueError, "Task/Revision"):
                            self.inspect()
                    self.assertIs(current_budget(), inherited)
                    self.assertFalse(inherited.path.exists())
                finally:
                    call_budget._CURRENT.reset(token)
        self.assertEqual(self.executed, 0)

    def test_matching_inherited_scope_reuses_budget_and_detects_modified_scope(self) -> None:
        inherited = CallBudget(self.root / "inherited.json",
                               harness_scope=("task-a", "revision-a"))
        token = call_budget._CURRENT.set(inherited)
        try:
            with self.execution():
                first = self.inspect()
                self.assertIs(current_budget(), inherited)
                self.assertEqual(first["path"], inherited.path)
                before = inherited.path.read_bytes()
                inherited.data["harness_scope"]["task_id"] = "task-b"
                with self.assertRaisesRegex(ValueError, "Task/Revision"):
                    self.inspect()
                with self.assertRaisesRegex(ValueError, "Task/Revision"):
                    inherited.save()
                self.assertEqual(inherited.path.read_bytes(), before)
            self.assertIs(current_budget(), inherited)
        finally:
            call_budget._CURRENT.reset(token)
        self.assertEqual(self.executed, 1)

    def test_harness_without_execution_identity_cannot_start_local_policy(self) -> None:
        ledger = HarnessLedger(self.root / "ledger.json", task_id="task-a", budget_run_id="a")
        with harness_budget_context(ledger):
            with self.assertRaisesRegex(ValueError, "完整执行身份"):
                self.inspect()
        self.assertEqual(self.executed, 0)
        self.assertFalse((self.root / "research").exists())

    def test_legacy_material_path_stays_unchanged_and_is_not_imported_by_harness(self) -> None:
        legacy = self.inspect()
        identity = digest([{"topic": "same"}, "same goal"])
        expected = self.root / "research/budgets" / f"prep-{identity}.json"
        self.assertEqual(legacy["path"], expected)
        self.assertNotIn("harness_scope", legacy["budget"])
        before = expected.read_bytes()
        with self.execution():
            current = self.inspect()
        self.assertNotEqual(current["path"], expected)
        self.assertEqual(expected.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "Task/Revision"):
            CallBudget(current["path"])

    def test_legacy_binding_path_remains_stable(self) -> None:
        legacy = self.inspect(job_binding={"id": "legacy-binding"})
        self.assertEqual(legacy["path"],
                         self.root / "research/budgets/prep-legacy-binding.json")
        self.assertNotIn("harness_scope", legacy["budget"])

    def test_harness_budget_cannot_be_inherited_into_legacy_entry(self) -> None:
        inherited = CallBudget(self.root / "scoped.json",
                               harness_scope=("task-a", "revision-a"))
        token = call_budget._CURRENT.set(inherited)
        try:
            with self.assertRaisesRegex(ValueError, "Task/Revision"):
                self.inspect()
            self.assertIs(current_budget(), inherited)
        finally:
            call_budget._CURRENT.reset(token)
        self.assertEqual(self.executed, 0)


if __name__ == "__main__":
    unittest.main()
