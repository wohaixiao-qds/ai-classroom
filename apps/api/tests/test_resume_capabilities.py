"""恢复能力由有效检查点和剩余额度决定,不通过按钮重发预算。"""

from __future__ import annotations

import json
import time
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

import test_plan_evidence
import test_publication

from app import job_runner
from app.agent import prep
from app.core import catalog_store, job_store
from app.core.artifacts import atomic_json
from app.core.call_budget import CallBudget
from app.core.config import settings
from app.core.job_progress import reset_job_context, set_job_context
from app.core.prep_state import capability, save_state
from app.services import job_lifecycle, publication


class ResumeCapabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        database = patch.object(catalog_store, "_DB", settings.data_dir / "catalog.db")
        database.start()
        self.addCleanup(database.stop)
        self.action = catalog_store.record_action("outline_prep", "fixture::lesson")
        self.binding = job_store.bind_material("outline_prep", "fixture::lesson",
                                              self.fixture.material)
        self.binding["action_id"] = self.action["id"]
        self.path = settings.data_dir / "research" / f"{self.binding['course_id']}.plan.json"
        self.budget = CallBudget(settings.data_dir / "research/budgets"
                                 / f"prep-{self.binding['id']}.json", self.binding)
        self.budget.save()
        self.checkpoint()

    def checkpoint(self, phase: str = "stopped", code: str = "review_unavailable",
                   seconds: float = 500.0) -> None:
        policy = "retry_review" if code == "review_unavailable" else "continue_checkpoint"
        job_store.save_plan(self.binding, self.path, {
            "course_id": self.binding["course_id"], "material_hash": self.binding["material_hash"],
            "runtime": {"schema_version": 2, "stop_code": code, "resume_policy": policy,
                        "elapsed_s": 1800 - seconds}})
        save_state(self.binding, {
            "phase": phase, "stop_code": code, "resume_policy": policy, "issues": ["待审s2"],
            "remaining_budget": {"seconds": seconds},
            "artifact_locations": {"checkpoint": str(self.path)}})

    def test_pending_review_is_resumable_and_inspection_does_not_spend_calls(self) -> None:
        self.budget.logical()
        before = self.budget.path.read_bytes()
        recovered = capability(self.binding)
        self.assertEqual(recovered["resume_policy"], "retry_review")
        self.assertEqual(recovered["issues"], ["待审s2"])
        catalog_store.set_status("fixture::lesson", "failed", action_id=self.action["id"])
        row = catalog_store.latest_job("outline_prep", "fixture::lesson")
        assert row is not None
        self.assertTrue(job_lifecycle.summary(row)["can_resume"])
        self.assertEqual(self.budget.path.read_bytes(), before)

    def test_exhausted_budget_blocks_summary_and_backend_resume(self) -> None:
        self.budget.data["limits"].update(logical_calls=12, final_calls=12)
        self.budget.save()
        self.assertEqual(capability(self.binding)["stop_code"], "budget_exhausted")
        catalog_store.set_status("fixture::lesson", "failed", action_id=self.action["id"])
        row = catalog_store.latest_job("outline_prep", "fixture::lesson")
        assert row is not None
        self.assertFalse(job_lifecycle.summary(row)["can_resume"])
        with (patch.object(job_lifecycle, "reconcile_job"),
              patch.object(job_lifecycle, "process_alive", return_value=False),
              patch.object(job_lifecycle, "start_job") as start):
            with self.assertRaisesRegex(ValueError, "new_budget_required"):
                job_lifecycle.resume_job("outline_prep", "fixture::lesson")
        start.assert_not_called()

    def test_changed_checkpoint_or_material_is_inspection_only(self) -> None:
        original = self.path.read_bytes()
        self.path.write_text('{"runtime":{}}')
        self.assertEqual(capability(self.binding)["resume_policy"], "inspect_artifacts")
        self.path.write_bytes(original)
        changed = {**self.binding, "material_hash": "changed"}
        self.assertEqual(capability(changed)["resume_policy"], "inspect_artifacts")

    def test_missing_or_invalid_ledger_never_grants_a_new_budget(self) -> None:
        self.budget.path.unlink()
        self.assertEqual(capability(self.binding)["stop_code"], "failed_integrity")
        atomic_json(self.budget.path, {"schema_version": 1, "limits": {}})
        self.assertEqual(capability(self.binding)["stop_code"], "failed_integrity")

    def test_publish_done_replay_needs_no_author_or_remaining_model_budget(self) -> None:
        self.checkpoint("ready_to_publish", "", 0)
        self.budget.data["limits"].update(logical_calls=0, final_calls=0)
        self.budget.save()
        course = {"id": self.binding["course_id"], "meta": {
            "job_binding_id": self.binding["id"]}, "sections": [{"id": "s1"}]}
        atomic_json(settings.courses_dir / f"{course['id']}.csl.json", course)
        self.assertEqual(capability(self.binding)["resume_policy"], "continue_checkpoint")
        with (patch.object(job_runner, "_action_id", return_value=self.action["id"]),
              patch.object(publication, "assert_publishable") as checked,
              patch("app.agent.prep.run_prep") as author):
            result = job_runner._bound_prep("outline_prep", "fixture::lesson",
                                            self.fixture.material)
        self.assertTrue(result["already_reviewed"])
        checked.assert_called_once_with(course)
        author.assert_not_called()

    def test_finished_body_can_use_final_reserve_without_restarting_author(self) -> None:
        self.checkpoint("ready_for_final_review", "", 100)
        self.budget.data["limits"].update(logical_calls=12, final_calls=12)
        self.budget.save()
        course = {"id": self.binding["course_id"], "meta": {}, "sections": [{"id": "s1"}]}
        atomic_json(settings.courses_dir / f"{course['id']}.csl.json", course)
        self.assertEqual(capability(self.binding)["stop_code"], "")
        with (patch.object(job_runner, "_action_id", return_value=self.action["id"]),
              patch("app.agent.prep.run_prep") as author):
            recovered = job_runner._bound_prep("outline_prep", "fixture::lesson",
                                               self.fixture.material)
        author.assert_not_called()
        self.assertTrue(recovered["ok"])
        self.assertGreater(recovered["deadline"], time.perf_counter())

    def test_cancelled_author_keeps_unknown_time_reservation_on_restore(self) -> None:
        client = MagicMock()
        client.with_options.return_value = client

        def cancelled(**kwargs: Any) -> None:
            catalog_store.set_status("fixture::lesson", "cancelled", action_id=self.action["id"])
            raise SystemExit("injected SIGTERM")

        client.messages.create.side_effect = cancelled
        with patch.object(prep, "get_llm_client", return_value=client):
            with self.assertRaisesRegex(RuntimeError, "取消"):
                prep.run_prep(self.fixture.material, source="test", job_binding=self.binding)
        path = next((settings.data_dir / "research").glob("prep-*.runtime.json"))
        saved = json.loads(path.read_bytes())
        self.assertGreaterEqual(saved["runtime"]["elapsed_s"], 240)
        _, _, state = prep._make_tools([], material=self.fixture.material)
        prep._restore_runtime(state, saved)
        self.assertEqual(state["reserved_time_s"], 0)
        self.assertEqual(state["charged_unknown_time_s"], 240)
        self.assertGreaterEqual(state["stage_usage"]["plan"]["author_seconds"], 240)

    def test_cancelled_final_review_cannot_restore_its_reserved_time_as_free(self) -> None:
        self.checkpoint("ready_for_final_review", "", 500)
        course = {"id": self.binding["course_id"]}

        def cancelled(*args: Any, **kwargs: Any) -> None:
            catalog_store.set_status("fixture::lesson", "cancelled", action_id=self.action["id"])
            raise SystemExit("injected SIGTERM")

        with patch.object(publication, "review_course", side_effect=cancelled):
            with self.assertRaisesRegex(RuntimeError, "取消"):
                publication.ensure_publication(course, self.fixture.material,
                    job_binding=self.binding, deadline=time.perf_counter() + 500)
        current = job_store.get_binding("outline_prep", "fixture::lesson")
        assert current is not None
        state = capability(current)
        self.assertEqual(state["resume_policy"], "new_budget_required")
        self.assertEqual(state["remaining_budget"]["usable_seconds"], 0)


class LateReviewCommitTests(unittest.TestCase):
    def test_cancelled_review_cannot_commit_source_report_or_checkpoint(self) -> None:
        fixture = test_publication.PublicationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with patch.object(catalog_store, "_DB", settings.data_dir / "catalog.db"):
            action = catalog_store.record_action("outline_prep", "fixture::lesson")
            job_store.bind_material("outline_prep", "fixture::lesson", fixture.material,
                                    legacy_course_id="sample")
            token = set_job_context("outline_prep", "fixture::lesson", action["id"])
            original = fixture.path.read_bytes()

            def late(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
                catalog_store.set_status("fixture::lesson", "cancelled", action_id=action["id"])
                return fixture.approve(claims, **kwargs)

            try:
                with patch.object(publication, "review_claims", side_effect=late):
                    with self.assertRaisesRegex(RuntimeError, "取消"):
                        publication.review_course(fixture.course, fixture.material)
            finally:
                reset_job_context(token)
            self.assertEqual(fixture.path.read_bytes(), original)
            self.assertFalse(publication.report_path("sample").exists())
            checkpoint = publication.report_path("sample").with_suffix(".checkpoint.json")
            self.assertFalse(checkpoint.exists())
