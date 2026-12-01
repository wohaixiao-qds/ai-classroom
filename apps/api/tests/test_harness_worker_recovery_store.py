"""Crash settlement, cancellation and authorization replay with temporary SQLite."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock, patch

from app.core import harness_store as store
from app.schemas.harness import LearningContract, approve_contract


class HarnessWorkerRecoveryStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "classroom.db"
        self.artifacts = self.root / "artifacts"
        self.enterContext(patch.object(store, "_DB", self.db))
        self.enterContext(patch.object(store, "_ARTIFACT_ROOT", self.artifacts))
        store.initialize()
        seeds = Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json"
        draft = json.loads(seeds.read_bytes())["positive_seeds"][0]["contract_draft"]
        self.contract = approve_contract(
            LearningContract.model_validate(draft), confirmed_by="worker-fixture",
            confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        self.task = store.create_task(
            project_key="worker-recovery-fixture", contract=self.contract,
            authorized_by="worker-fixture", authorization_reason="isolated worker recovery",
            idempotency_key="recovery-start")
        self.work = store.create_work_item(
            task_id=self.task["task_id"], revision_id=self.task["current_revision_id"],
            work_key="research:worker-recovery", kind="research",
            input_fingerprint=hashlib.sha256(b"worker-recovery-input").hexdigest())
        self.token = "worker-recovery-owner-capability"
        self.source_hash = hashlib.sha256(b"verified-closed-worker-phase").hexdigest()
        self.usage = {"input_tokens": 11, "output_tokens": 7}

    def claim(self, *, key: str = "recovery-claim") -> dict[str, Any]:
        task = store.get_task(self.task["task_id"])
        return store.claim_attempt(
            task_id=task["task_id"], work_item_id=self.work["work_item_id"],
            budget_run_id=task["active_budget_run"]["budget_run_id"],
            expected_owner_epoch=task["owner_epoch"], owner_token=self.token,
            idempotency_key=key, pid=7654321, allow_blocked=True)

    def settle(self, attempt: dict[str, Any], **changes: Any) -> dict[str, Any]:
        request: dict[str, Any] = {
            "task_id": self.task["task_id"], "attempt_id": attempt["attempt_id"],
            "expected_owner_epoch": attempt["owner_epoch"], "expected_pid": attempt["pid"],
            "active_time_seconds": 3.25, "usage": self.usage, "usage_complete": True,
            "source_hash": self.source_hash, "before_commit": lambda: None,
        }
        return store.settle_interrupted_attempt(**(request | changes))

    def mutate(self, sql: str, parameters: tuple[Any, ...] = ()) -> None:
        with sqlite3.connect(self.db) as connection:
            connection.execute(sql, parameters)

    def save(self, attempt: dict[str, Any], *, accepted: bool = False) -> None:
        reference = f"{attempt['attempt_id']}/candidate.json"
        path = self.artifacts / reference
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = b'{"saved":"candidate"}'
        path.write_bytes(raw)
        artifact_hash = hashlib.sha256(raw).hexdigest()
        store.save_candidate(
            attempt_id=attempt["attempt_id"], owner_token=self.token,
            artifact_ref=reference, artifact_hash=artifact_hash)
        if accepted:
            store.accept_candidate(
                attempt_id=attempt["attempt_id"], owner_token=self.token, gate_passed=True,
                gate_report_hash=hashlib.sha256(b"gate").hexdigest(),
                gate_candidate_hash=artifact_hash, semantic_verdict="supported",
                review_report_hash=hashlib.sha256(b"review").hexdigest(),
                reviewed_candidate_hash=artifact_hash)

    def cancel(self, **changes: Any) -> dict[str, Any]:
        request: dict[str, Any] = {
            "task_id": self.task["task_id"],
            "expected_revision_id": self.task["current_revision_id"],
            "expected_owner_epoch": self.task["owner_epoch"],
        }
        return store.cancel_harness_task(**(request | changes))

    def authorize(self, **changes: Any) -> dict[str, Any]:
        request: dict[str, Any] = {
            "task_id": self.task["task_id"], "authorized_by": "worker-fixture",
            "authorization_reason": "approved extension", "active_time_increment_seconds": 60,
            "idempotency_key": "explicit-extension", "expected_owner_epoch": 0,
            "expected_budget_run_id": self.task["active_budget_run"]["budget_run_id"],
        }
        return store.authorize_budget_run(**(request | changes))

    def test_interruption_settles_once_advances_epoch_and_preserves_active_budget(self) -> None:
        attempt = self.claim()
        recheck = Mock()
        result = self.settle(attempt, before_commit=recheck)
        recheck.assert_called_once_with()
        self.assertTrue(result["created"])
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["terminal"], {
            "stop_code": "worker_interrupted", "reconciliation_hash": self.source_hash})
        self.assertEqual(result["usage"], self.usage)
        self.assertNotIn("owner_token", result)
        task = store.get_task(self.task["task_id"])
        self.assertEqual(task["status"], "blocked")
        self.assertIsNone(task["owner_attempt_id"])
        self.assertEqual(task["owner_epoch"], attempt["owner_epoch"] + 1)
        self.assertEqual(task["usage"], {
            "active_time_seconds": 3.25, "worker_attempts": 1,
            "usage_unknown_worker_attempts": 0})
        budget = task["active_budget_run"]
        self.assertEqual(budget["budget_run_id"], attempt["budget_run_id"])
        self.assertEqual(budget["status"], "active")
        self.assertEqual(budget["used"], task["usage"])
        self.assertEqual(store.get_work_item(self.work["work_item_id"])["status"], "retry_wait")
        with self.assertRaises(store.HarnessOwnerLost):
            store.require_attempt_owner(attempt_id=attempt["attempt_id"], owner_token=self.token)

    def test_interruption_recheck_failure_rolls_back_all_sql(self) -> None:
        attempt = self.claim()
        before = store.get_runtime_snapshot(self.task["task_id"])

        def changed_proof() -> None:
            raise RuntimeError("ledger or process proof changed")

        with self.assertRaisesRegex(RuntimeError, "proof changed"):
            self.settle(attempt, before_commit=changed_proof)
        self.assertEqual(store.get_runtime_snapshot(self.task["task_id"]), before)
        self.assertTrue(self.settle(attempt)["created"])

    def test_exact_interruption_replay_survives_later_budget_without_recheck_or_debit(self) -> None:
        attempt = self.claim()
        initial = self.settle(attempt)
        self.authorize(expected_owner_epoch=attempt["owner_epoch"] + 1)
        before = store.get_runtime_snapshot(self.task["task_id"])
        replay = self.settle(attempt, before_commit=Mock(side_effect=AssertionError("not called")))
        self.assertEqual(replay, initial | {"created": False})
        self.assertEqual(store.get_runtime_snapshot(self.task["task_id"]), before)

    def test_interruption_replay_rejects_changed_source_identity_or_settlement(self) -> None:
        attempt = self.claim()
        self.settle(attempt)
        for changes in (
            {"task_id": "another-task"}, {"expected_owner_epoch": attempt["owner_epoch"] + 1},
            {"expected_pid": attempt["pid"] + 1},
            {"source_hash": hashlib.sha256(b"other-proof").hexdigest()},
            {"active_time_seconds": 4.25}, {"usage": {"input_tokens": 12, "output_tokens": 7}},
            {"usage_complete": False},
        ):
            with self.subTest(changes=changes), self.assertRaises(store.HarnessConflict):
                self.settle(attempt, **changes)
        self.assertEqual(store.get_task(self.task["task_id"])["usage"]["worker_attempts"], 1)

    def test_concurrent_interruption_settlement_has_one_proof_recheck_and_one_charge(self) -> None:
        attempt = self.claim()
        recheck = Mock()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda _: self.settle(attempt, before_commit=recheck), range(2)))
        self.assertCountEqual([result["created"] for result in results], [True, False])
        recheck.assert_called_once_with()
        self.assertEqual(store.get_task(self.task["task_id"])["usage"]["active_time_seconds"], 3.25)

    def test_unknown_usage_remains_unknown_and_is_charged_once(self) -> None:
        attempt = self.claim()
        result = self.settle(attempt, usage=None, usage_complete=False)
        self.assertIsNone(result["usage"])
        self.assertFalse(result["usage_complete"])
        self.settle(attempt, usage=None, usage_complete=False)
        task = store.get_task(self.task["task_id"])
        self.assertEqual(task["usage"]["usage_unknown_worker_attempts"], 1)
        self.assertEqual(task["active_budget_run"]["used"], task["usage"])

    def test_interruption_preserves_saved_review_and_accepted_work(self) -> None:
        for status in ("candidate_saved", "awaiting_review", "accepted", "needs_revision"):
            with self.subTest(status=status):
                self.work = store.create_work_item(
                    task_id=self.task["task_id"], revision_id=self.task["current_revision_id"],
                    work_key=f"research:{status}",
                    kind="section" if status == "needs_revision" else "research",
                    input_fingerprint=hashlib.sha256(status.encode()).hexdigest())
                attempt = self.claim(key=f"claim-{status}")
                self.save(attempt, accepted=status == "accepted")
                if status in ("awaiting_review", "needs_revision"):
                    self.mutate("UPDATE harness_work_items SET status=? WHERE work_item_id=?",
                                (status, self.work["work_item_id"]))
                before = store.get_work_item(self.work["work_item_id"])
                self.settle(attempt)
                self.assertEqual(store.get_work_item(self.work["work_item_id"]), before)

    def test_interruption_rejects_stale_owner_revision_budget_or_process(self) -> None:
        attempt = self.claim()
        mutations = (
            ("UPDATE harness_tasks SET owner_epoch=owner_epoch+1 WHERE task_id=?",
             (self.task["task_id"],), "UPDATE harness_tasks SET owner_epoch=? WHERE task_id=?",
             (attempt["owner_epoch"], self.task["task_id"])),
            ("UPDATE harness_tasks SET current_revision_id='changed' WHERE task_id=?",
             (self.task["task_id"],),
             "UPDATE harness_tasks SET current_revision_id=? WHERE task_id=?",
             (attempt["revision_id"], self.task["task_id"])),
            ("UPDATE harness_budget_runs SET status='closed' WHERE budget_run_id=?",
             (attempt["budget_run_id"],),
             "UPDATE harness_budget_runs SET status='active' WHERE budget_run_id=?",
             (attempt["budget_run_id"],)),
            ("UPDATE harness_attempts SET pid=NULL WHERE attempt_id=?", (attempt["attempt_id"],),
             "UPDATE harness_attempts SET pid=? WHERE attempt_id=?",
             (attempt["pid"], attempt["attempt_id"])),
        )
        for sql, parameters, restore, restore_parameters in mutations:
            with self.subTest(sql=sql):
                self.mutate(sql, parameters)
                with self.assertRaises(store.HarnessConflict):
                    self.settle(attempt)
                self.mutate(restore, restore_parameters)
        self.assertTrue(self.settle(attempt)["created"])

    def test_cancelled_owner_cannot_be_reconciled_as_an_interruption(self) -> None:
        attempt = self.claim()
        self.cancel(expected_owner_epoch=attempt["owner_epoch"])
        before = store.get_runtime_snapshot(self.task["task_id"])
        with self.assertRaises(store.HarnessOwnerLost):
            self.settle(attempt)
        self.assertEqual(store.get_runtime_snapshot(self.task["task_id"]), before)

    def test_interruption_requires_valid_identity_finite_time_and_recheck(self) -> None:
        attempt = self.claim()
        invalid_cases: tuple[dict[str, Any], ...] = (
            {"expected_pid": True}, {"expected_pid": 1}, {"expected_owner_epoch": True},
            {"expected_owner_epoch": 0}, {"active_time_seconds": float("nan")},
            {"active_time_seconds": float("inf")}, {"active_time_seconds": -1},
            {"active_time_seconds": True}, {"usage_complete": 1},
            {"usage": None}, {"usage": []}, {"source_hash": "bad"},
            {"before_commit": cast(Callable[[], None], None)},
        )
        for changes in invalid_cases:
            with self.subTest(changes=changes), self.assertRaises(store.HarnessValidationError):
                self.settle(attempt, **changes)
        self.assertEqual(store.get_attempt(attempt["attempt_id"])["status"], "running")

    def test_cancel_without_owner_closes_budget_without_fabricating_usage_or_attempt(self) -> None:
        initial_usage = store.get_task(self.task["task_id"])["usage"]
        result = self.cancel()
        self.assertTrue(result["created"])
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["owner_epoch"], 1)
        self.assertEqual(result["usage"], initial_usage)
        self.assertIsNone(result["active_budget_run"])
        self.assertEqual(store.get_runtime_snapshot(self.task["task_id"])["attempts"], [])
        budget = store.get_budget_run_by_idempotency_key(self.task["task_id"], "recovery-start")
        assert budget is not None
        self.assertEqual(budget["status"], "closed")
        self.assertEqual(budget["used"], initial_usage)
        self.assertEqual(self.cancel(), result | {"created": False})

    def test_cancel_without_owner_preserves_prior_unknown_usage(self) -> None:
        attempt = self.claim()
        self.settle(attempt, usage=None, usage_complete=False)
        before = store.get_runtime_snapshot(self.task["task_id"])
        self.cancel(expected_owner_epoch=attempt["owner_epoch"] + 1)
        after = store.get_runtime_snapshot(self.task["task_id"])
        self.assertEqual(after["attempts"], before["attempts"])
        self.assertEqual(after["task"]["usage"], before["task"]["usage"])
        self.assertIsNone(after["task"]["active_budget_run"])

    def test_owner_cancel_uses_one_transaction_and_preserves_unknown_usage(self) -> None:
        attempt = self.claim()
        original_connect = sqlite3.connect
        connections: list[object] = []

        def track(database: str | Path, **kwargs: Any) -> sqlite3.Connection:
            connections.append(database)
            return cast(sqlite3.Connection, original_connect(database, **kwargs))

        with patch("sqlite3.connect", side_effect=track):
            result = self.cancel(expected_owner_epoch=attempt["owner_epoch"])
        self.assertEqual(len(connections), 1)
        self.assertEqual(result["owner_epoch"], attempt["owner_epoch"] + 1)
        self.assertEqual(result["usage"]["usage_unknown_worker_attempts"], 1)
        cancelled = store.get_attempt(attempt["attempt_id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNone(cancelled["active_time_seconds"])
        self.assertFalse(cancelled["usage_complete"])
        self.assertEqual(cancelled["terminal"]["stop_code"], "user_cancelled")
        self.assertIsNone(result["active_budget_run"])
        self.assertFalse(self.cancel(expected_owner_epoch=attempt["owner_epoch"])["created"])
        self.assertEqual(store.get_attempt(attempt["attempt_id"]), cancelled)

    def test_cancel_requires_exact_revision_and_original_epoch_for_replay(self) -> None:
        for changes in ({"expected_revision_id": "other"}, {"expected_owner_epoch": 1}):
            with self.subTest(changes=changes), self.assertRaises(store.HarnessConflict):
                self.cancel(**changes)
        self.cancel()
        for changes in ({"expected_revision_id": "other"}, {"expected_owner_epoch": 1},
                        {"expected_owner_epoch": 2}):
            with self.subTest(changes=changes), self.assertRaises(store.HarnessConflict):
                self.cancel(**changes)

    def test_delivered_task_cannot_be_cancelled(self) -> None:
        self.mutate("UPDATE harness_tasks SET status='delivered' WHERE task_id=?",
                    (self.task["task_id"],))
        before = store.get_runtime_snapshot(self.task["task_id"])
        with self.assertRaises(store.HarnessConflict):
            self.cancel()
        self.assertEqual(store.get_runtime_snapshot(self.task["task_id"]), before)

    def test_budget_authorization_without_recovery_basis_retains_legacy_hash(self) -> None:
        result = self.authorize(recovery_plan_hash=None)
        self.assertEqual(result["authorization_hash"],
                         "e8e7285fa5cfb4dd7156d1c70b1e8141c456d9601399f3ca34e2eeac827618ea")
        self.assertNotIn("recovery_basis", result["authorization"])
        self.assertEqual(self.authorize(), result | {"created": False})

    def test_budget_recovery_authorization_replays_original_basis_after_state_advance(self) -> None:
        result = self.authorize(recovery_plan_hash=self.source_hash)
        self.assertEqual(result["authorization"]["recovery_basis"], {
            "plan_hash": self.source_hash,
            "budget_run_id": self.task["active_budget_run"]["budget_run_id"], "owner_epoch": 0})
        attempt = self.claim()
        before = store.get_runtime_snapshot(self.task["task_id"])
        self.assertEqual(self.authorize(recovery_plan_hash=self.source_hash),
                         result | {"created": False})
        self.assertEqual(store.get_runtime_snapshot(self.task["task_id"]), before)
        self.assertEqual(before["task"]["owner_attempt_id"], attempt["attempt_id"])

    def test_budget_replay_rejects_changed_recovery_basis_or_authorization(self) -> None:
        self.authorize(recovery_plan_hash=self.source_hash)
        for changes in (
            {"recovery_plan_hash": hashlib.sha256(b"other-plan").hexdigest()},
            {"expected_budget_run_id": "different-budget"}, {"expected_owner_epoch": 1},
            {"recovery_plan_hash": None}, {"authorization_reason": "different reason"},
            {"active_time_increment_seconds": 61},
        ):
            with self.subTest(changes=changes), self.assertRaises(store.HarnessConflict):
                self.authorize(**({"recovery_plan_hash": self.source_hash} | changes))

    def test_recovery_basis_requires_valid_plan_budget_and_epoch(self) -> None:
        for changes in (
            {"recovery_plan_hash": "bad"}, {"expected_budget_run_id": None},
            {"expected_budget_run_id": ""}, {"expected_owner_epoch": None},
            {"expected_owner_epoch": -1}, {"expected_owner_epoch": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(store.HarnessValidationError):
                self.authorize(**({"recovery_plan_hash": self.source_hash} | changes))

    def test_budget_lookup_is_read_only_scoped_and_token_free(self) -> None:
        result = self.authorize(recovery_plan_hash=self.source_hash)
        before = self.db.read_bytes()
        self.assertEqual(store.get_budget_run_by_idempotency_key(
            self.task["task_id"], "explicit-extension"), {k: v for k, v in result.items()
                                                        if k != "created"})
        self.assertIsNone(store.get_budget_run_by_idempotency_key("other", "explicit-extension"))
        self.assertIsNone(store.get_budget_run_by_idempotency_key(self.task["task_id"], "missing"))
        self.assertNotIn("owner_token", result)
        self.assertEqual(self.db.read_bytes(), before)

    def test_revision_lookup_returns_immutable_binding_for_original_request_replay(self) -> None:
        contract = approve_contract(self.contract.model_copy(update={
            "version": 2, "goal": "能够解释恢复边界并核查一次版本变更。", "approval": None}),
            confirmed_by="worker-fixture", confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        request: dict[str, Any] = {
            "task_id": self.task["task_id"], "contract": contract,
            "expected_revision_id": self.task["current_revision_id"], "expected_owner_epoch": 0,
            "authorized_by": "worker-fixture", "authorization_reason": "approved new goal",
            "idempotency_key": "revision-replay",
        }
        result = store.create_revision(**request)
        before = self.db.read_bytes()
        prior = store.get_revision_by_idempotency_key(self.task["task_id"], "revision-replay")
        assert prior is not None
        self.assertEqual(set(prior), {"request_hash", "revision_id"})
        self.assertEqual(prior["revision_id"], result["revision_id"])
        self.assertIsNone(store.get_revision_by_idempotency_key("other", "revision-replay"))
        self.assertIsNone(store.get_revision_by_idempotency_key(self.task["task_id"], "missing"))
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(store.create_revision(**request),
                         {k: v for k, v in result.items() if k != "work_items"}
                         | {"created": False})
        with self.assertRaises(store.HarnessConflict):
            store.create_revision(**(request | {"expected_owner_epoch": 1}))
