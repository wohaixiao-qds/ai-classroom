"""Research checkpoint indexing uses isolated SQLite and exact artifact bytes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlparse

from app.core import harness_store as store
from app.core import llm
from app.core.config import settings
from app.core.trace import digest
from app.schemas.harness import LearningContract, approve_contract


class HarnessCheckpointStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.db_path = self.root / "data" / "classroom.db"
        self.artifact_root = self.root / "artifacts"
        self.enterContext(patch.object(store, "_DB", self.db_path))
        self.enterContext(patch.object(store, "_ARTIFACT_ROOT", self.artifact_root))
        for key in ("data_dir", "traces_dir"):
            self.enterContext(patch.object(settings, key, self.root / key))
        self.boundaries: list[Mock] = []
        for target in ("socket.create_connection", "socket.socket.connect",
                       "socket.socket.connect_ex"):
            self.boundaries.append(self.enterContext(patch(
                target, side_effect=AssertionError("禁止真实网络访问"))))
        self.boundaries.append(self.enterContext(patch.object(
            llm, "Anthropic", side_effect=AssertionError("禁止构建供应商 SDK"))))
        original_connect = sqlite3.connect
        self.database_paths: list[Path] = []

        def isolated_connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
            value = str(database)
            path = Path(unquote(urlparse(value).path)) if value.startswith("file:") else Path(value)
            resolved = path.resolve()
            if not resolved.is_relative_to(self.root):
                raise AssertionError("禁止访问临时目录外的 SQLite")
            self.database_paths.append(resolved)
            return cast(sqlite3.Connection, original_connect(database, *args, **kwargs))

        self.enterContext(patch("sqlite3.connect", side_effect=isolated_connect))
        store.initialize()
        manifest = Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json"
        seed = json.loads(manifest.read_text(encoding="utf-8"))["positive_seeds"][0]
        self.contract = approve_contract(
            LearningContract.model_validate(seed["contract_draft"]),
            confirmed_by="fixture-learner",
            confirmed_at=datetime(2026, 11, 27, tzinfo=UTC),
        )
        self.task = store.create_task(
            project_key="checkpoint-project", contract=self.contract,
            authorized_by="fixture-learner", authorization_reason="isolated checkpoint fixture",
            idempotency_key="checkpoint-start",
        )
        self.work = store.create_work_item(
            task_id=self.task["task_id"], revision_id=self.task["current_revision_id"],
            work_key="research", kind="research",
            input_fingerprint=hashlib.sha256(b"research").hexdigest(),
        )
        self.attempt = self.claim()

    def tearDown(self) -> None:
        for boundary in self.boundaries:
            boundary.assert_not_called()
        self.assertTrue(self.database_paths)
        self.assertTrue(all(path.is_relative_to(self.root) for path in self.database_paths))

    def claim(self, *, number: int = 1) -> dict[str, Any]:
        return store.claim_attempt(
            task_id=self.task["task_id"], work_item_id=self.work["work_item_id"],
            budget_run_id=self.task["active_budget_run"]["budget_run_id"],
            expected_owner_epoch=number - 1, owner_token=f"owner-{number}",
            idempotency_key=f"attempt-{number}", action_id=None,
            trace_run_id=f"trace-attempt-{number}",
        )

    def envelope(self, sequence: int, *, attempt: dict[str, Any] | None = None) -> dict[str, Any]:
        attempt = self.attempt if attempt is None else attempt
        revision = store.get_current_revision(self.task["task_id"])
        context = {
            "learning_goal": self.contract.goal,
            "scope": self.contract.scope.model_dump(mode="json"),
            "harness_contract_ref": {
                "contract_id": revision["manifest"]["contract_id"],
                "version": revision["manifest"]["contract_version"],
                "contract_hash": revision["contract_hash"],
            },
        }
        return {
            "schema_version": 1, "kind": "research", "context": context,
            "binding": {
                "task_id": self.task["task_id"], "revision_id": revision["revision_id"],
                "work_item_id": self.work["work_item_id"], "attempt_id": attempt["attempt_id"],
                "budget_run_id": attempt["budget_run_id"], "owner_epoch": attempt["owner_epoch"],
                "input_fingerprint": self.work["input_fingerprint"],
                "contract_hash": revision["contract_hash"], "context_hash": digest(context),
                "policy_hash": "a" * 64, "topic": "fixture-topic", "subtopic": "fixture-course",
            },
            "state": {"research_context_hash": digest(context), "sequence": sequence},
        }

    def artifact(self, reference: str, envelope: dict[str, Any]) -> str:
        raw = json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        path = self.artifact_root / reference
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def save(self, sequence: int, expected: int | None = None) -> dict[str, Any]:
        reference = f"checkpoints/{sequence}.json"
        return store.save_checkpoint(
            attempt_id=self.attempt["attempt_id"], owner_token="owner-1", artifact_ref=reference,
            artifact_hash=self.artifact(reference, self.envelope(sequence)),
            expected_latest_checkpoint_id=expected,
        )

    def count(self) -> int:
        with sqlite3.connect(self.db_path) as connection:
            return int(connection.execute("SELECT COUNT(*) FROM harness_checkpoints").fetchone()[0])

    def test_schema_two_upgrade_preserves_old_rows_and_is_idempotent(self) -> None:
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("CREATE TABLE catalog_actions(id INTEGER PRIMARY KEY,target TEXT)")
            connection.execute("INSERT INTO catalog_actions VALUES(41,'legacy-course')")
            connection.execute("DROP TABLE harness_checkpoints")
            connection.execute("DELETE FROM harness_schema_migrations WHERE version=3")
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence' "
                "ORDER BY name")]
            before = {name: connection.execute(f'SELECT * FROM "{name}"').fetchall()
                      for name in tables}
            self.assertEqual(connection.execute(
                "SELECT MAX(version) FROM harness_schema_migrations").fetchone()[0], 2)
        store.initialize()
        store.initialize()
        with sqlite3.connect(self.db_path) as connection:
            for name, rows in before.items():
                with self.subTest(table=name):
                    current = connection.execute(f'SELECT * FROM "{name}"').fetchall()
                    if name == "harness_schema_migrations":
                        self.assertEqual([row for row in current if row[0] <= 2], rows)
                    else:
                        self.assertEqual(current, rows)
            self.assertEqual(connection.execute(
                "SELECT version FROM harness_schema_migrations ORDER BY version").fetchall(),
                [(1,), (2,), (3,)])
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM harness_checkpoints").fetchone()[0], 0)
        self.assertEqual(store.get_work_item(self.work["work_item_id"])["status"], "running")

    def test_save_and_latest_preserve_binding_without_accepting_candidate(self) -> None:
        self.assertIsNone(store.read_latest_checkpoint(self.work["work_item_id"]))
        saved = self.save(1)
        latest = store.read_latest_checkpoint(self.work["work_item_id"])
        assert latest is not None
        self.assertTrue(saved["created"])
        self.assertEqual(latest["checkpoint_id"], saved["checkpoint_id"])
        self.assertEqual(latest["envelope"], self.envelope(1))
        self.assertEqual(latest["input_fingerprint"], self.work["input_fingerprint"])
        current = store.get_work_item(self.work["work_item_id"])
        self.assertEqual(current["status"], "running")
        for key in ("candidate_ref", "candidate_hash", "accepted_ref", "accepted_hash"):
            self.assertIsNone(current[key])
        checkpoint = store.get_runtime_snapshot(self.task["task_id"])["work_items"][0]["checkpoint"]
        self.assertEqual(checkpoint["integrity"], "passed")
        self.assertEqual(checkpoint["policy_hash"], "a" * 64)

    def test_latest_identity_cas_rejects_stale_or_noninteger_expectation(self) -> None:
        first = self.save(1)
        for expected in (None, first["checkpoint_id"] + 1):
            with self.subTest(expected=expected), self.assertRaises(store.HarnessConflict):
                self.save(2, expected)
        for expected in (True, "1", 1.0):
            with self.subTest(expected=expected), self.assertRaises(store.HarnessValidationError):
                self.save(2, expected)  # type: ignore[arg-type]
        self.assertEqual(self.count(), 1)
        second = self.save(2, first["checkpoint_id"])
        self.assertGreater(second["checkpoint_id"], first["checkpoint_id"])
        with self.assertRaises(store.HarnessConflict):
            self.save(3, first["checkpoint_id"])
        latest = store.read_latest_checkpoint(self.work["work_item_id"])
        assert latest is not None
        self.assertEqual(latest["checkpoint_id"], second["checkpoint_id"])
        self.assertEqual(self.count(), 2)

    def test_replay_is_idempotent_only_for_latest_exact_reference(self) -> None:
        first = self.save(1)
        replay = self.save(1)
        self.assertFalse(replay["created"])
        self.assertEqual(replay["checkpoint_id"], first["checkpoint_id"])
        alternate = "checkpoints/alternate.json"
        with self.assertRaises(store.HarnessConflict):
            store.save_checkpoint(
                attempt_id=self.attempt["attempt_id"], owner_token="owner-1",
                artifact_ref=alternate,
                artifact_hash=self.artifact(alternate, self.envelope(1)),
                expected_latest_checkpoint_id=first["checkpoint_id"],
            )
        self.save(2, first["checkpoint_id"])
        with self.assertRaises(store.HarnessConflict):
            self.save(1)
        self.assertEqual(self.count(), 2)

    def test_replaced_owner_cannot_append_or_replay_checkpoint(self) -> None:
        first = self.save(1)
        store.finish_attempt(
            attempt_id=self.attempt["attempt_id"], owner_token="owner-1", outcome="failed",
            active_time_seconds=2.5, usage=None, usage_complete=False, next_task_status="running",
        )
        replacement = self.claim(number=2)
        for sequence in (1, 2):
            with self.subTest(sequence=sequence), self.assertRaises(store.HarnessOwnerLost):
                self.save(sequence, first["checkpoint_id"])
        reference = "checkpoints/replacement.json"
        second = store.save_checkpoint(
            attempt_id=replacement["attempt_id"], owner_token="owner-2", artifact_ref=reference,
            artifact_hash=self.artifact(reference, self.envelope(3, attempt=replacement)),
            expected_latest_checkpoint_id=first["checkpoint_id"],
        )
        latest = store.read_latest_checkpoint(self.work["work_item_id"])
        assert latest is not None
        self.assertEqual(latest["checkpoint_id"], second["checkpoint_id"])
        self.assertEqual(latest["attempt_id"], replacement["attempt_id"])
        self.assertEqual(self.count(), 2)

    def test_corrupt_latest_exact_bytes_blocks_without_fallback(self) -> None:
        first = self.save(1)
        second = self.save(2, first["checkpoint_id"])
        path = self.artifact_root / second["artifact_ref"]
        original = path.read_bytes()
        path.write_bytes(original + b"\n")
        self.assertEqual(json.loads(path.read_bytes()), json.loads(original))
        with self.assertRaisesRegex(store.HarnessValidationError, "hash.*bytes"):
            store.read_latest_checkpoint(self.work["work_item_id"])
        snapshot = store.get_runtime_snapshot(self.task["task_id"])
        checkpoint = snapshot["work_items"][0]["checkpoint"]
        self.assertEqual(checkpoint["checkpoint_id"], second["checkpoint_id"])
        self.assertEqual(checkpoint["integrity"], "failed")
        self.assertEqual(hashlib.sha256(
            (self.artifact_root / first["artifact_ref"]).read_bytes()).hexdigest(),
            first["artifact_hash"])
        self.assertEqual(self.count(), 2)
        path.write_bytes(original)
        latest = store.read_latest_checkpoint(self.work["work_item_id"])
        assert latest is not None
        self.assertEqual(latest["checkpoint_id"], second["checkpoint_id"])

    def test_invalid_identity_or_artifact_hash_is_never_registered(self) -> None:
        for field, value in (("attempt_id", "other-attempt"), ("owner_epoch", True),
                             ("budget_run_id", "other-budget"), ("contract_hash", "b" * 64),
                             ("input_fingerprint", "c" * 64)):
            with self.subTest(field=field):
                envelope = self.envelope(1)
                envelope["binding"][field] = value
                reference = f"checkpoints/invalid-{field}.json"
                with self.assertRaises(store.HarnessValidationError):
                    store.save_checkpoint(
                        attempt_id=self.attempt["attempt_id"], owner_token="owner-1",
                        artifact_ref=reference, artifact_hash=self.artifact(reference, envelope),
                        expected_latest_checkpoint_id=None,
                    )
        reference = "checkpoints/wrong-hash.json"
        self.artifact(reference, self.envelope(1))
        with self.assertRaisesRegex(store.HarnessValidationError, "hash.*bytes"):
            store.save_checkpoint(
                attempt_id=self.attempt["attempt_id"], owner_token="owner-1",
                artifact_ref=reference,
                artifact_hash="d" * 64, expected_latest_checkpoint_id=None,
            )
        self.assertEqual(self.count(), 0)
        self.assertIsNone(store.read_latest_checkpoint(self.work["work_item_id"]))
