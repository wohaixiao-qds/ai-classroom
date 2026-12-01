"""Deferred worker PID binding and read-only attachment with real temporary SQLite."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from app.core import harness_store as store
from app.schemas.harness import LearningContract, approve_contract


class HarnessWorkerStoreTests(unittest.TestCase):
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
        contract = approve_contract(
            LearningContract.model_validate(draft), confirmed_by="worker-fixture",
            confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        self.task = store.create_task(
            project_key="worker-fixture", contract=contract,
            authorized_by="worker-fixture", authorization_reason="isolated worker boundary",
            idempotency_key="worker-start")
        self.work = store.create_work_item(
            task_id=self.task["task_id"], revision_id=self.task["current_revision_id"],
            work_key="research:worker", kind="research",
            input_fingerprint=hashlib.sha256(b"worker-input").hexdigest())
        self.token = "worker-owner-capability"
        self.attempt = self.claim()

    def claim(
        self, *, pid: int | None = None, key: str = "worker-claim", allow_blocked: bool = False,
    ) -> dict[str, Any]:
        task = store.get_task(self.task["task_id"])
        return store.claim_attempt(
            task_id=task["task_id"], work_item_id=self.work["work_item_id"],
            budget_run_id=task["active_budget_run"]["budget_run_id"],
            expected_owner_epoch=task["owner_epoch"], owner_token=self.token,
            idempotency_key=key, trace_run_id="worker-trace", pid=pid,
            allow_blocked=allow_blocked)

    def bind(self, pid: int | None = None, *, token: str | None = None) -> dict[str, Any]:
        return store.bind_attempt_pid(
            attempt_id=self.attempt["attempt_id"],
            owner_token=self.token if token is None else token,
            pid=os.getpid() if pid is None else pid)

    def attach(self, pid: int | None = None, *, token: str | None = None) -> dict[str, Any]:
        return store.require_attached_attempt(
            attempt_id=self.attempt["attempt_id"],
            owner_token=self.token if token is None else token,
            pid=os.getpid() if pid is None else pid)

    def mutate(self, sql: str, parameters: tuple[Any, ...] = ()) -> None:
        with sqlite3.connect(self.db) as connection:
            connection.execute(sql, parameters)

    def save(self) -> tuple[str, str]:
        reference = f"{self.attempt['attempt_id']}/candidate.json"
        path = self.artifacts / reference
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = b'{"candidate":"saved-before-review"}'
        path.write_bytes(raw)
        artifact_hash = hashlib.sha256(raw).hexdigest()
        store.save_candidate(
            attempt_id=self.attempt["attempt_id"], owner_token=self.token,
            artifact_ref=reference, artifact_hash=artifact_hash)
        return reference, artifact_hash

    def test_bind_then_attach_preserves_claim_identity_budget_and_work_state(self) -> None:
        before = store.get_runtime_snapshot(self.task["task_id"])
        bound = self.bind()
        attached = self.attach()
        after = store.get_runtime_snapshot(self.task["task_id"])
        self.assertEqual(bound, attached)
        self.assertEqual(attached["pid"], os.getpid())
        self.assertNotIn("owner_token", attached)
        for key in ("attempt_id", "task_id", "revision_id", "work_item_id", "budget_run_id",
                    "owner_epoch", "idempotency_key", "trace_run_id", "started_at", "status"):
            with self.subTest(key=key):
                self.assertEqual(attached[key], self.attempt[key])
        self.assertEqual(before["task"], after["task"])
        self.assertEqual(before["work_items"], after["work_items"])
        self.assertEqual(len(after["attempts"]), 1)

    def test_bind_is_one_shot_even_for_same_pid_or_owner_capability(self) -> None:
        self.bind()
        for pid in (os.getpid(), os.getpid() + 1):
            with self.subTest(pid=pid), self.assertRaisesRegex(
                    store.HarnessConflict, "already registered"):
                self.bind(pid)
        self.assertEqual(store.get_attempt(self.attempt["attempt_id"])["pid"], os.getpid())

    def test_concurrent_bind_has_exactly_one_winner(self) -> None:
        def compete(pid: int) -> str:
            try:
                self.bind(pid)
            except store.HarnessConflict:
                return "conflict"
            return "bound"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, (os.getpid(), os.getpid() + 1)))
        self.assertCountEqual(results, ["bound", "conflict"])
        self.assertIn(store.get_attempt(self.attempt["attempt_id"])["pid"],
                      (os.getpid(), os.getpid() + 1))

    def test_claim_with_existing_pid_cannot_be_transferred(self) -> None:
        store.finish_attempt(
            attempt_id=self.attempt["attempt_id"], owner_token=self.token, outcome="failed",
            active_time_seconds=0, usage={}, usage_complete=True)
        self.attempt = self.claim(pid=os.getpid(), key="registered-claim", allow_blocked=True)
        with self.assertRaisesRegex(store.HarnessConflict, "already registered"):
            self.bind(os.getpid() + 1)

    def test_pid_validation_rejects_bool_noninteger_and_system_pids(self) -> None:
        for value in (True, False, 0, 1, -1, 1.5, "2", None):
            for method in (store.bind_attempt_pid, store.require_attached_attempt):
                with self.subTest(value=value, method=method), self.assertRaises(
                        store.HarnessValidationError):
                    method(attempt_id=self.attempt["attempt_id"], owner_token=self.token,
                           pid=cast(int, value))
        self.assertIsNone(store.get_attempt(self.attempt["attempt_id"])["pid"])

    def test_wrong_token_cannot_bind_or_attach_and_cannot_modify_claim(self) -> None:
        with self.assertRaises(store.HarnessOwnerLost):
            self.bind(token="different-capability")
        self.assertIsNone(store.get_attempt(self.attempt["attempt_id"])["pid"])
        self.bind()
        before = self.db.read_bytes()
        with self.assertRaises(store.HarnessOwnerLost):
            self.attach(token="different-capability")
        self.assertEqual(self.db.read_bytes(), before)

    def test_attach_requires_registered_pid_and_current_process(self) -> None:
        with self.assertRaisesRegex(store.HarnessOwnerLost, "pid does not match"):
            self.attach()
        other_pid = os.getpid() + 1
        self.bind(other_pid)
        with self.assertRaisesRegex(store.HarnessOwnerLost, "pid does not match"):
            self.attach()
        with self.assertRaisesRegex(store.HarnessOwnerLost, "registered process"):
            self.attach(other_pid)

    def test_revoked_or_stale_epoch_owner_cannot_bind_or_attach(self) -> None:
        self.bind()
        self.mutate("UPDATE harness_tasks SET owner_epoch=owner_epoch+1 WHERE task_id=?",
                    (self.task["task_id"],))
        for operation in (self.bind, self.attach):
            with self.subTest(operation=operation), self.assertRaises(store.HarnessOwnerLost):
                operation()

    def test_cancelled_attempt_cannot_attach_or_later_register_a_pid(self) -> None:
        store.revoke_current_owner(
            task_id=self.task["task_id"], attempt_id=self.attempt["attempt_id"],
            expected_owner_epoch=self.attempt["owner_epoch"])
        for operation in (self.bind, self.attach):
            with self.subTest(operation=operation), self.assertRaises(store.HarnessOwnerLost):
                operation()
        self.assertIsNone(store.get_attempt(self.attempt["attempt_id"])["pid"])

    def test_saved_review_or_revision_attach_does_not_grant_author_permissions(self) -> None:
        reference, artifact_hash = self.save()
        self.bind()
        for status in ("candidate_saved", "awaiting_review", "needs_revision"):
            self.mutate("UPDATE harness_work_items SET status=? WHERE work_item_id=?",
                        (status, self.work["work_item_id"]))
            with self.subTest(status=status):
                self.assertEqual(self.attach()["attempt_id"], self.attempt["attempt_id"])
                work = store.get_work_item(self.work["work_item_id"])
                self.assertEqual(work["status"], status)
                self.assertEqual(work["candidate_hash"], artifact_hash)
                self.assertEqual(work["candidate_ref"], reference)
                with self.assertRaises(store.HarnessOwnerLost):
                    store.require_attempt_owner(
                        attempt_id=self.attempt["attempt_id"], owner_token=self.token)

    def test_attach_rejects_terminal_work_or_a_different_current_revision(self) -> None:
        self.bind()
        for status in ("pending", "accepted", "blocked", "invalidated", "retry_wait"):
            self.mutate("UPDATE harness_work_items SET status=? WHERE work_item_id=?",
                        (status, self.work["work_item_id"]))
            with self.subTest(status=status), self.assertRaises(store.HarnessOwnerLost):
                self.attach()
        self.mutate("UPDATE harness_work_items SET status='running' WHERE work_item_id=?",
                    (self.work["work_item_id"],))
        self.mutate("UPDATE harness_tasks SET current_revision_id='other' WHERE task_id=?",
                    (self.task["task_id"],))
        with self.assertRaises(store.HarnessOwnerLost):
            self.attach()

    def test_attach_rechecks_saved_candidate_exact_bytes(self) -> None:
        reference, _artifact_hash = self.save()
        self.bind()
        (self.artifacts / reference).write_bytes(b"changed-after-pid-binding")
        with self.assertRaises(store.HarnessValidationError):
            self.attach()

    def test_attach_uses_one_read_only_transaction_and_makes_no_changes(self) -> None:
        self.bind()
        original_connect = sqlite3.connect
        connections: list[tuple[str, dict[str, Any]]] = []

        def track(database: str, **kwargs: Any) -> sqlite3.Connection:
            connections.append((database, kwargs))
            return original_connect(database, **kwargs)

        before = self.db.read_bytes()
        with patch("sqlite3.connect", side_effect=track):
            self.attach()
        self.assertEqual(len(connections), 1)
        self.assertTrue(connections[0][0].endswith("?mode=ro"))
        self.assertTrue(connections[0][1]["uri"])
        self.assertEqual(self.db.read_bytes(), before)
