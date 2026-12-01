"""H5 recovery plans and explicit worker binding, isolated from project data."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.core import harness_store
from app.core.call_budget import (
    HarnessExecutionIdentity,
    HarnessLedger,
    harness_budget_context,
)
from app.schemas.harness import LearningContract, approve_contract
from app.services import harness_runtime


class HarnessRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_path = root / "classroom.db"
        self.artifact_root = root / "harness-artifacts"
        self.ledger_root = root / "harness-ledgers"
        self.data_root = root / "data"
        self.patchers = [
            patch.object(harness_store, "_DB", self.db_path),
            patch.object(harness_store, "_ARTIFACT_ROOT", self.artifact_root),
            patch.object(harness_runtime.settings, "data_dir", self.data_root),
            patch.object(harness_runtime.settings, "traces_dir", root / "traces"),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        harness_store.initialize()
        seed_path = (
            Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json"
        )
        seed = json.loads(seed_path.read_text(encoding="utf-8"))["positive_seeds"][0]
        draft = LearningContract.model_validate(seed["contract_draft"])
        self.contract = approve_contract(
            draft,
            confirmed_by="fixture-learner",
            confirmed_at=datetime(2026, 11, 27, tzinfo=UTC),
        )
        self.task = harness_store.create_task(
            project_key="h5-fixture",
            contract=self.contract,
            authorized_by="fixture-learner",
            authorization_reason="isolated H5 recovery fixture",
            idempotency_key="h5-start",
            legacy_refs=[
                {"ref_type": "action", "external_id": "41"},
                {"ref_type": "binding", "external_id": "binding-1"},
            ],
        )
        self.work = harness_store.create_work_item(
            task_id=self.task["task_id"],
            revision_id=self.task["current_revision_id"],
            work_key="research:course-a",
            kind="research",
            input_fingerprint=hashlib.sha256(b"fixed research input").hexdigest(),
        )

    def preview(self) -> dict[str, object]:
        return harness_runtime.preview_recovery_plan(
            str(self.task["task_id"]), ledger_root=self.ledger_root
        )

    def start(self, plan: dict[str, object], *, key: str = "attempt-1"):
        return harness_runtime.start_planned_attempt(
            plan,
            str(self.work["work_item_id"]),
            idempotency_key=key,
            trace_run_id=f"trace-{key}",
            ledger_root=self.ledger_root,
        )

    def accept_candidate(self, attempt: dict[str, object], owner_token: str) -> str:
        content = b"fixed candidate bytes"
        path = self.artifact_root / "isolated" / "research.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        candidate_hash = hashlib.sha256(content).hexdigest()
        harness_store.save_candidate(
            attempt_id=str(attempt["attempt_id"]),
            owner_token=owner_token,
            artifact_ref="isolated/research.json",
            artifact_hash=candidate_hash,
        )
        harness_store.accept_candidate(
            attempt_id=str(attempt["attempt_id"]),
            owner_token=owner_token,
            gate_passed=True,
            gate_report_hash="1" * 64,
            gate_candidate_hash=candidate_hash,
            semantic_verdict="supported",
            review_report_hash="2" * 64,
            reviewed_candidate_hash=candidate_hash,
        )
        return candidate_hash

    def test_preview_is_read_only_and_produces_stable_plan(self) -> None:
        before = self.db_path.read_bytes()
        first = self.preview()
        second = self.preview()
        self.assertEqual(first["plan_hash"], second["plan_hash"])
        self.assertEqual(first["status"], "ready_to_continue")
        self.assertEqual(first["work_items"][0]["decision"], "revise")
        self.assertEqual(self.db_path.read_bytes(), before)
        self.assertFalse(self.ledger_root.exists())

    def test_shared_budget_context_rejects_mismatched_worker_identity(self) -> None:
        ledger = HarnessLedger(
            self.ledger_root / "context-task" / "context-budget.json",
            task_id="context-task",
            budget_run_id="context-budget",
        )
        identity = HarnessExecutionIdentity(
            task_id="wrong-task",
            revision_id="revision-1",
            work_item_id="work-1",
            budget_run_id="context-budget",
            attempt_id="attempt-1",
            owner_epoch=1,
        )
        with self.assertRaisesRegex(ValueError, "Task/BudgetRun"):
            with harness_budget_context(ledger, identity=identity):
                self.fail("mismatched identity must not enter the shared context")
        with self.assertRaisesRegex(ValueError, "owner_epoch"):
            HarnessExecutionIdentity(
                task_id="task-1",
                revision_id="revision-1",
                work_item_id="work-1",
                budget_run_id="budget-1",
                attempt_id="attempt-1",
                owner_epoch=0,
            )

    def test_stale_plan_is_rejected_before_owner_claim(self) -> None:
        plan = self.preview()
        harness_store.map_legacy_ref(
            task_id=str(self.task["task_id"]),
            ref_type="action",
            external_id="42",
            note="explicit H5 continuation action",
        )
        with self.assertRaisesRegex(harness_runtime.RecoveryPlanError, "stale"):
            self.start(plan)
        current = harness_store.get_task(str(self.task["task_id"]))
        self.assertIsNone(current["owner_attempt_id"])
        self.assertEqual(current["owner_epoch"], 0)

    def test_claim_binds_work_item_to_shared_ledger_and_exact_reports(self) -> None:
        plan = self.preview()
        execution = self.start(plan)
        self.assertIsInstance(execution, harness_runtime.HarnessExecution)
        assert isinstance(execution, harness_runtime.HarnessExecution)
        with execution:
            logical_id = execution.ledger.logical(stage="research", operation="fixture_model")
            request_id = execution.ledger.attempt(
                logical_id,
                {"model": "fixture", "max_tokens": 8},
                reserved_active_seconds=10,
            )
            response = SimpleNamespace(usage=SimpleNamespace(
                input_tokens=13,
                output_tokens=5,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            ))
            execution.ledger.finish(request_id, response=response, active_time_seconds=0.01)
            self.accept_candidate(execution.attempt, execution._owner_token)
            execution.complete()
        attempt = harness_store.get_attempt(str(execution.attempt["attempt_id"]))
        self.assertEqual(attempt["status"], "succeeded")
        self.assertTrue(attempt["usage_complete"])
        self.assertEqual(attempt["usage"]["input_tokens"], 13)
        self.assertEqual(attempt["usage"]["request_attempts"], 1)
        ledger = HarnessLedger(
            execution.ledger.path,
            task_id=str(self.task["task_id"]),
            budget_run_id=str(plan["budget_run_id"]),
        ).snapshot()
        self.assertEqual(
            ledger["attempts"][0]["execution"]["worker_attempt_id"],
            attempt["attempt_id"],
        )
        self.assertEqual(ledger["attempts"][0]["execution"]["recovery_plan_hash"],
                         plan["plan_hash"])
        next_plan = self.preview()
        self.assertEqual(next_plan["status"], "ready_to_preview")
        self.assertEqual(next_plan["work_items"][0]["decision"], "reuse")

    def test_failed_attempt_remains_unknown_and_explicit_continue_uses_new_epoch(self) -> None:
        plan = self.preview()
        execution = self.start(plan)
        assert isinstance(execution, harness_runtime.HarnessExecution)
        with execution:
            logical_id = execution.ledger.logical(stage="research", operation="fixture_model")
            request_id = execution.ledger.attempt(logical_id, {"max_tokens": 8})
            execution.ledger.finish(
                request_id,
                error=RuntimeError("fixture transport failure"),
                active_time_seconds=0.02,
            )
            execution.complete("failed", terminal={"stop_code": "transport_failed"})
        saved = harness_store.get_attempt(str(execution.attempt["attempt_id"]))
        self.assertFalse(saved["usage_complete"])
        self.assertIsNone(saved["usage"]["input_tokens"])
        current = self.preview()
        self.assertEqual(current["status"], "ready_to_continue")
        self.assertGreater(current["remaining_active_seconds"], 0)
        second = self.start(current, key="attempt-2")
        self.assertIsInstance(second, harness_runtime.HarnessExecution)
        assert isinstance(second, harness_runtime.HarnessExecution)
        self.assertEqual(second.attempt["owner_epoch"], 2)

    def test_replayed_attempt_key_never_starts_a_second_worker(self) -> None:
        plan = self.preview()
        first = self.start(plan, key="same-key")
        self.assertIsInstance(first, harness_runtime.HarnessExecution)
        active_plan = self.preview()
        self.assertEqual(active_plan["status"], "inspect_required")
        self.assertEqual(active_plan["reason_code"], "task_has_active_owner")
        replay = self.start(plan, key="same-key")
        self.assertIsInstance(replay, harness_runtime.ExistingAttempt)
        self.assertEqual(replay.attempt["attempt_id"], first.attempt["attempt_id"])
        self.assertEqual(harness_store.get_task(str(self.task["task_id"]))["owner_epoch"], 1)

    def test_wrong_or_unresolved_ledger_blocks_continuation(self) -> None:
        plan = self.preview()
        execution = self.start(plan)
        assert isinstance(execution, harness_runtime.HarnessExecution)
        with execution:
            execution.complete("failed")
        logical_id = execution.ledger.logical(stage="research")
        execution.ledger.attempt(logical_id, {"max_tokens": 8}, reserved_active_seconds=1)
        next_plan = self.preview()
        self.assertEqual(next_plan["status"], "inspect_required")
        self.assertEqual(
            next_plan["reason_code"], "ledger_has_unresolved_request_reservation"
        )
        self.assertEqual(execution.ledger.snapshot()["attempts"][-1]["status"], "started")

    def test_saved_candidate_is_scheduled_for_review_without_reauthoring(self) -> None:
        plan = self.preview()
        execution = self.start(plan)
        assert isinstance(execution, harness_runtime.HarnessExecution)
        with execution:
            path = self.artifact_root / "isolated" / "candidate.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            content = b"saved candidate awaiting reports"
            path.write_bytes(content)
            harness_store.save_candidate(
                attempt_id=str(execution.attempt["attempt_id"]),
                owner_token=execution._owner_token,
                artifact_ref="isolated/candidate.json",
                artifact_hash=hashlib.sha256(content).hexdigest(),
            )
            execution.complete("failed", terminal={"stop_code": "review_pending"})
        plan = self.preview()
        self.assertEqual(plan["status"], "ready_to_continue")
        self.assertEqual(plan["work_items"][0]["decision"], "review_only")
        review = self.start(plan, key="attempt-review-only")
        assert isinstance(review, harness_runtime.HarnessExecution)
        with review:
            self.assertEqual(review.attempt["work_item_id"], self.work["work_item_id"])
            current_work = harness_store.get_work_item(str(self.work["work_item_id"]))
            self.assertEqual(current_work["status"], "candidate_saved")
            self.assertEqual(current_work["candidate_hash"], hashlib.sha256(content).hexdigest())
            harness_store.accept_candidate(
                attempt_id=str(review.attempt["attempt_id"]),
                owner_token=review._owner_token,
                gate_passed=True,
                gate_report_hash="3" * 64,
                gate_candidate_hash=hashlib.sha256(content).hexdigest(),
                semantic_verdict="supported",
                review_report_hash="4" * 64,
                reviewed_candidate_hash=hashlib.sha256(content).hexdigest(),
            )
            review.complete()
        accepted = harness_store.get_work_item(str(self.work["work_item_id"]))
        self.assertEqual(accepted["status"], "accepted")
        self.assertEqual(accepted["candidate_hash"], hashlib.sha256(content).hexdigest())
        self.assertEqual(review.ledger.snapshot()["attempts"], [])

    def test_unregistered_attempt_staging_file_does_not_block_retry(self) -> None:
        first = self.start(self.preview(), key="staging-orphan-1")
        self.assertIsInstance(first, harness_runtime.HarnessExecution)
        assert isinstance(first, harness_runtime.HarnessExecution)
        first_ref = harness_runtime._attempt_artifact_ref(first.identity)
        first_path = self.artifact_root / first_ref
        first_path.parent.mkdir(parents=True, exist_ok=True)
        first_path.write_bytes(b"orphan from a crashed owner")
        with first:
            first.complete("failed", terminal={"stop_code": "fixture_crash"})

        second = self.start(self.preview(), key="staging-orphan-2")
        self.assertIsInstance(second, harness_runtime.HarnessExecution)
        assert isinstance(second, harness_runtime.HarnessExecution)
        second_ref = harness_runtime._attempt_artifact_ref(second.identity)
        self.assertNotEqual(first_ref, second_ref)
        second_path = self.artifact_root / second_ref
        second_path.parent.mkdir(parents=True, exist_ok=True)
        second_bytes = b"replacement candidate bytes"
        second_path.write_bytes(second_bytes)
        with second:
            saved = harness_store.save_candidate(
                attempt_id=str(second.attempt["attempt_id"]),
                owner_token=second._owner_token,
                artifact_ref=second_ref,
                artifact_hash=hashlib.sha256(second_bytes).hexdigest(),
            )
            self.assertTrue(saved["created"])
            second.complete("failed", terminal={"stop_code": "review_pending"})

    def test_work_item_block_reason_is_redacted_in_recovery_plan(self) -> None:
        task_id = str(self.task["task_id"])
        work_id = str(self.work["work_item_id"])
        claimed = harness_store.claim_attempt(
            task_id=task_id,
            work_item_id=work_id,
            budget_run_id=str(self.task["active_budget_run"]["budget_run_id"]),
            expected_owner_epoch=0,
            owner_token="owner-redaction",
            idempotency_key="attempt-redaction",
            action_id=41,
        )
        content = b"blocked candidate"
        path = self.artifact_root / "isolated" / "blocked.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        candidate_hash = hashlib.sha256(content).hexdigest()
        harness_store.save_candidate(
            attempt_id=str(claimed["attempt_id"]),
            owner_token="owner-redaction",
            artifact_ref="isolated/blocked.json",
            artifact_hash=candidate_hash,
        )
        harness_store.accept_candidate(
            attempt_id=str(claimed["attempt_id"]),
            owner_token="owner-redaction",
            gate_passed=False,
            gate_report_hash="1" * 64,
            gate_candidate_hash=candidate_hash,
            semantic_verdict="supported",
            review_report_hash="2" * 64,
            reviewed_candidate_hash=candidate_hash,
            block_reason="private dynamic reason that must not appear",
        )
        harness_store.finish_attempt(
            attempt_id=str(claimed["attempt_id"]),
            owner_token="owner-redaction",
            outcome="blocked",
            active_time_seconds=0.1,
            usage=None,
            usage_complete=False,
        )
        plan = self.preview()
        self.assertEqual(plan["work_items"][0]["reason_code"], "work_item_blocked")
        serialized = json.dumps(plan, ensure_ascii=False)
        self.assertNotIn("private dynamic reason", serialized)
        self.assertNotIn("research:course-a", serialized)

    def test_user_approved_new_contract_creates_new_revision_and_stales_old_plan(self) -> None:
        plan = self.preview()
        draft = self.contract.model_copy(update={
            "version": self.contract.version + 1,
            "goal": "新的已确认学习目标，用于验证独立 Revision 生命周期。",
            "approval": None,
        })
        revised = approve_contract(
            draft,
            confirmed_by="fixture-learner",
            confirmed_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
        result = harness_runtime.create_new_revision_from_plan(
            plan,
            revised,
            authorized_by="fixture-learner",
            authorization_reason="explicitly confirmed scope revision",
            idempotency_key="h5-revision-2",
        )
        self.assertTrue(result["created"])
        self.assertEqual(result["revision_no"], 2)
        task = harness_store.get_task(str(self.task["task_id"]))
        self.assertEqual(task["current_revision_id"], result["revision_id"])
        self.assertEqual(task["owner_epoch"], 1)
        self.assertEqual(
            {item["kind"] for item in result["work_items"]},
            {"research", "plan"},
        )
        revised_plan = harness_runtime.preview_recovery_plan(
            str(self.task["task_id"]), ledger_root=self.ledger_root
        )
        self.assertEqual(revised_plan["status"], "ready_to_continue")
        with self.assertRaisesRegex(harness_store.HarnessConflict, "different input"):
            harness_store.create_revision(
                task_id=str(self.task["task_id"]),
                contract=revised,
                expected_revision_id=str(self.task["current_revision_id"]),
                expected_owner_epoch=0,
                authorized_by="fixture-learner",
                authorization_reason="explicitly confirmed scope revision",
                idempotency_key="h5-revision-2",
                initial_work_items=[{
                    "work_key": "research:changed",
                    "kind": "research",
                    "input_fingerprint": "f" * 64,
                    "depends_on": [],
                }],
            )
        with self.assertRaisesRegex(harness_runtime.RecoveryPlanError, "stale"):
            self.start(plan, key="attempt-old-revision")

    def test_exhaustion_requires_new_budget_and_does_not_reset_prior_ledger(self) -> None:
        task_id = str(self.task["task_id"])
        work_id = str(self.work["work_item_id"])
        budget_id = str(self.task["active_budget_run"]["budget_run_id"])
        claimed = harness_store.claim_attempt(
            task_id=task_id,
            work_item_id=work_id,
            budget_run_id=budget_id,
            expected_owner_epoch=0,
            owner_token="owner-exhausted",
            idempotency_key="attempt-exhausted",
            action_id=41,
        )
        harness_store.finish_attempt(
            attempt_id=str(claimed["attempt_id"]),
            owner_token="owner-exhausted",
            outcome="blocked",
            active_time_seconds=2700,
            usage=None,
            usage_complete=False,
        )
        ledger = HarnessLedger(
            self.ledger_root / task_id / f"{budget_id}.json",
            task_id=task_id,
            budget_run_id=budget_id,
            active_time_limit_seconds=2700,
        )
        logical_id = ledger.logical(stage="research")
        inner_attempt = ledger.attempt(
            logical_id, {"max_tokens": 8}, reserved_active_seconds=2700
        )
        ledger.finish(
            inner_attempt,
            error=RuntimeError("fixture usage unknown"),
            active_time_seconds=2700,
        )
        old_plan = self.preview()
        self.assertEqual(old_plan["status"], "budget_exhausted")
        self.assertEqual(old_plan["next_action"], "new_budget_required")
        new_budget = harness_runtime.authorize_new_budget_from_plan(
            old_plan,
            authorized_by="fixture-learner",
            authorization_reason="explicit H5 continuation resource grant",
            active_time_increment_seconds=300,
            idempotency_key="h5-budget-2",
            ledger_root=self.ledger_root,
        )
        self.assertTrue(new_budget["created"])
        with self.assertRaisesRegex(harness_runtime.RecoveryPlanError, "stale"):
            harness_runtime.authorize_new_budget_from_plan(
                old_plan,
                authorized_by="fixture-learner",
                authorization_reason="stale retry must not allocate twice",
                active_time_increment_seconds=300,
                idempotency_key="h5-budget-3-stale",
                ledger_root=self.ledger_root,
            )
        harness_store.map_legacy_ref(
            task_id=task_id,
            ref_type="action",
            external_id="42",
            note="new-budget continuation action",
        )
        new_plan = self.preview()
        self.assertEqual(new_plan["budget_run_id"], new_budget["budget_run_id"])
        self.assertEqual(new_plan["budget_time_used_seconds"], 0)
        self.assertEqual(new_plan["status"], "ready_to_continue")
        self.assertEqual(new_plan["remaining_active_seconds"], 300)
        with harness_store._read_connection() as connection:
            old_run = connection.execute(
                "SELECT used_json FROM harness_budget_runs WHERE budget_run_id=?",
                (budget_id,),
            ).fetchone()
        self.assertEqual(json.loads(old_run["used_json"])["active_time_seconds"], 2700)

    def test_new_action_mapping_is_monotonic_and_uses_latest_action_id(self) -> None:
        harness_store.map_legacy_ref(
            task_id=str(self.task["task_id"]),
            ref_type="action",
            external_id="42",
            note="explicit retry action",
        )
        plan = self.preview()
        self.assertEqual(plan["legacy_action_id"], 42)
        execution = self.start(plan, key="attempt-new-action")
        self.assertIsInstance(execution, harness_runtime.HarnessExecution)
        assert isinstance(execution, harness_runtime.HarnessExecution)
        self.assertEqual(execution.attempt["action_id"], 42)

    def test_cancel_revokes_owner_epoch_and_keeps_inflight_usage_unknown(self) -> None:
        plan = self.preview()
        execution = self.start(plan)
        assert isinstance(execution, harness_runtime.HarnessExecution)
        logical_id = execution.ledger.logical(stage="research")
        execution.ledger.attempt(
            logical_id,
            {"max_tokens": 8},
            reserved_active_seconds=30,
        )
        attempt_id = str(execution.attempt["attempt_id"])
        result = harness_runtime.cancel_harness_attempt(
            task_id=str(self.task["task_id"]),
            attempt_id=attempt_id,
            expected_owner_epoch=1,
        )
        self.assertTrue(result["created"])
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(result["usage_complete"])
        self.assertIsNone(result["active_time_seconds"])
        replay = harness_runtime.cancel_harness_attempt(
            task_id=str(self.task["task_id"]),
            attempt_id=attempt_id,
            expected_owner_epoch=1,
        )
        self.assertFalse(replay["created"])
        task = harness_store.get_task(str(self.task["task_id"]))
        self.assertEqual(task["status"], "cancelled")
        self.assertEqual(task["owner_epoch"], 2)
        self.assertIsNone(task["owner_attempt_id"])
        with self.assertRaises(harness_store.HarnessOwnerLost):
            harness_store.finish_attempt(
                attempt_id=attempt_id,
                owner_token=execution._owner_token,
                outcome="succeeded",
                active_time_seconds=20,
                usage={"input_tokens": 99},
                usage_complete=True,
            )


if __name__ == "__main__":
    unittest.main()
