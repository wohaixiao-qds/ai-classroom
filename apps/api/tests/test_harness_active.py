"""Read confirmed exact bytes with isolated SQLite, independently of the working graph.

This fixture exercises the Store's trusted persistence API; actual publication
review and course-consumer integration have their own protocol-fixture tests.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.core import harness_store as store
from app.core.trace import digest
from app.schemas.harness import LearningContract, approve_contract


class HarnessActiveTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "classroom.db"
        self.enterContext(patch.object(store, "_DB", self.db))
        self.enterContext(patch.object(store, "_ARTIFACT_ROOT", self.root / "artifacts"))
        store.initialize()
        seeds = Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json"
        contract = json.loads(seeds.read_bytes())["positive_seeds"][0]["contract_draft"]
        self.contract = approve_contract(
            LearningContract.model_validate(contract), confirmed_by="active-fixture",
            confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        self.task = store.create_task(
            project_key="active-course", contract=self.contract,
            authorized_by="active-fixture", authorization_reason="isolated read fixture",
            idempotency_key="active-start")
        self.preview, self.raw = self.build_preview()

    def build_preview(self) -> tuple[dict[str, Any], bytes]:
        task = store.get_task(self.task["task_id"])
        dependency = store.create_work_item(
            task_id=task["task_id"], revision_id=task["current_revision_id"],
            work_key="research:fixture", kind="research", input_fingerprint=digest("research"))
        self.accept(dependency, b'{"stage":"frozen-dependency"}')
        preview = store.create_work_item(
            task_id=task["task_id"], revision_id=task["current_revision_id"],
            work_key="publication:preview", kind="publication_preview",
            input_fingerprint=digest("preview"), dependencies=[dependency["work_item_id"]])
        raw = json.dumps({"id": task["current_revision_id"], "meta": {
            "harness_task_id": task["task_id"],
            "harness_revision_id": task["current_revision_id"]}, "sections": []},
            ensure_ascii=False, indent=2).encode()
        self.accept(preview, raw)
        return store.get_work_item(preview["work_item_id"]), raw

    def accept(self, work: dict[str, Any], raw: bytes) -> None:
        task = store.get_task(self.task["task_id"])
        owner = f"owner-{task['owner_epoch'] + 1}"
        attempt = store.claim_attempt(
            task_id=task["task_id"], work_item_id=work["work_item_id"],
            budget_run_id=task["active_budget_run"]["budget_run_id"],
            expected_owner_epoch=task["owner_epoch"], owner_token=owner,
            idempotency_key=owner)
        reference = f"{task['current_revision_id']}/{work['work_item_id']}.json"
        path = store._ARTIFACT_ROOT / reference
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        artifact_hash = hashlib.sha256(raw).hexdigest()
        store.save_candidate(attempt_id=attempt["attempt_id"], owner_token=owner,
                             artifact_ref=reference, artifact_hash=artifact_hash)
        store.accept_candidate(
            attempt_id=attempt["attempt_id"], owner_token=owner, gate_passed=True,
            gate_report_hash="a" * 64, gate_candidate_hash=artifact_hash,
            semantic_verdict="supported", review_report_hash="b" * 64,
            reviewed_candidate_hash=artifact_hash)
        store.finish_attempt(
            attempt_id=attempt["attempt_id"], owner_token=owner, outcome="succeeded",
            active_time_seconds=0.1, usage={}, usage_complete=True)

    def confirm(self, *, key: str = "confirm") -> dict[str, Any]:
        task = store.get_task(self.task["task_id"])
        return store.confirm_preview(
            task_id=task["task_id"], expected_revision_id=task["current_revision_id"],
            expected_owner_epoch=task["owner_epoch"],
            expected_candidate_hash=self.preview["candidate_hash"],
            confirmed_by="active-fixture", idempotency_key=key)

    def new_revision(self) -> dict[str, Any]:
        task = store.get_task(self.task["task_id"])
        contract = approve_contract(self.contract.model_copy(update={
            "version": self.contract.version + 1, "goal": "明确的新版本目标", "approval": None}),
            confirmed_by="active-fixture", confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        return store.create_revision(
            task_id=task["task_id"], contract=contract,
            expected_revision_id=task["current_revision_id"],
            expected_owner_epoch=task["owner_epoch"], authorized_by="active-fixture",
            authorization_reason="explicit next-version fixture", idempotency_key="revision-two")

    def read(self) -> tuple[dict[str, Any], bytes]:
        result = store.read_active_preview_candidate(self.task["task_id"])
        assert result is not None
        return result

    def mutate(self, sql: str, parameters: tuple[Any, ...] = ()) -> None:
        with sqlite3.connect(self.db) as connection:
            connection.execute(sql, parameters)

    def test_exact_confirmed_bytes_and_selection_agree_across_all_read_interfaces(self) -> None:
        confirmation = self.confirm()
        selection, raw = self.read()
        self.assertEqual(raw, self.raw)
        self.assertEqual(selection["artifact_hash"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(selection["candidate_ref"], selection["artifact_ref"])
        self.assertEqual(selection["candidate_hash"], selection["artifact_hash"])
        self.assertEqual(selection["decision_id"], confirmation["decision_id"])
        self.assertEqual(selection["revision_id"], self.task["current_revision_id"])
        self.assertEqual(selection["task_id"], self.task["task_id"])
        self.assertEqual(selection["work_item_id"], self.preview["work_item_id"])
        self.assertEqual(selection["revision"]["contract_hash"], selection["contract_hash"])
        self.assertEqual(store.read_confirmed_course_by_revision(selection["revision_id"]),
                         (selection, raw))
        self.assertEqual(store.list_active_preview_candidates(), [(selection, raw)])

    def test_repeated_confirmation_keeps_one_decision_and_same_read_bytes(self) -> None:
        epoch = store.get_task(self.task["task_id"])["owner_epoch"]
        confirmed = self.confirm()
        replay = store.confirm_preview(
            task_id=self.task["task_id"], expected_revision_id=self.task["current_revision_id"],
            expected_owner_epoch=epoch, expected_candidate_hash=self.preview["candidate_hash"],
            confirmed_by="active-fixture", idempotency_key="confirm")
        self.assertFalse(replay["created"])
        self.assertEqual(replay["decision_id"], confirmed["decision_id"])
        self.assertEqual(self.read()[1], self.raw)
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM harness_preview_decisions").fetchone()[0], 1)

    def test_confirmation_after_historical_rejection_reads_the_confirmed_candidate(self) -> None:
        task = store.get_task(self.task["task_id"])
        with patch.object(store, "_now", return_value="2026-11-29T10:00:00+00:00"):
            rejection = store.reject_preview(
                task_id=task["task_id"], expected_revision_id=task["current_revision_id"],
                expected_owner_epoch=task["owner_epoch"],
                expected_candidate_hash=self.preview["candidate_hash"],
                decided_by="active-fixture", reason="确认前复核", idempotency_key="reject-first")
            confirmation = self.confirm()
        selection, raw = self.read()
        self.assertNotEqual(selection["decision_id"], rejection["decision_id"])
        self.assertEqual(selection["decision_id"], confirmation["decision_id"])
        self.assertEqual(raw, self.raw)
        self.assertEqual(store.list_active_preview_candidates(), [(selection, raw)])

    def test_active_confirmation_uses_exact_timestamp_among_confirmed_history(self) -> None:
        confirmation = self.confirm()
        self.mutate(
            "INSERT INTO harness_preview_decisions(decision_id,task_id,idempotency_key,"
            "request_hash,revision_id,work_item_id,candidate_hash,decision,decided_by,reason,"
            "created_at) "
            "SELECT 'historical',task_id,'historical-key',request_hash,revision_id,work_item_id,"
            "?,decision,decided_by,reason,'historical-time' "
            "FROM harness_preview_decisions WHERE decision_id=?",
            ("c" * 64, confirmation["decision_id"]))
        selection, raw = self.read()
        self.assertEqual(selection["decision_id"], confirmation["decision_id"])
        self.assertEqual(raw, self.raw)
        self.mutate("UPDATE harness_tasks SET active_revision_confirmed_at='unknown-time' "
                    "WHERE task_id=?", (self.task["task_id"],))
        with self.assertRaisesRegex(store.HarnessValidationError, "confirmation binding"):
            self.read()

    def test_duplicate_confirmed_records_at_active_timestamp_are_refused(self) -> None:
        confirmation = self.confirm()
        self.mutate(
            "INSERT INTO harness_preview_decisions(decision_id,task_id,idempotency_key,"
            "request_hash,revision_id,work_item_id,candidate_hash,decision,decided_by,reason,"
            "created_at) "
            "SELECT 'duplicate',task_id,'duplicate-key',request_hash,revision_id,work_item_id,"
            "candidate_hash,decision,decided_by,reason,created_at "
            "FROM harness_preview_decisions WHERE decision_id=?",
            (confirmation["decision_id"],))
        with self.assertRaisesRegex(store.HarnessValidationError, "confirmation binding"):
            self.read()

    def test_old_active_does_not_require_current_contract_or_graph_checks(self) -> None:
        self.confirm()
        old_selection, old_raw = self.read()
        revised = self.new_revision()
        self.assertNotEqual(revised["revision_id"], old_selection["revision_id"])
        # Old admitted dependencies need not be rerun under a newer policy.
        dependency = store.get_work_item(self.preview["dependencies"][0])
        (store._ARTIFACT_ROOT / dependency["accepted_ref"]).unlink()
        selection, raw = self.read()
        self.assertEqual(raw, old_raw)
        self.assertEqual(selection["revision_id"], old_selection["revision_id"])
        self.assertEqual(selection["revision"]["status"], "superseded")
        self.assertEqual(selection["revision"]["manifest"]["contract"]["goal"], self.contract.goal)
        self.assertEqual(store.list_active_preview_candidates(), [(selection, raw)])
        with self.assertRaises(store.HarnessConflict):
            store.read_confirmed_course_by_revision(revised["revision_id"])

    def test_rejected_new_preview_preserves_old_active(self) -> None:
        self.confirm()
        before = self.read()
        self.new_revision()
        self.preview, self.raw = self.build_preview()
        task = store.get_task(self.task["task_id"])
        store.reject_preview(
            task_id=task["task_id"], expected_revision_id=task["current_revision_id"],
            expected_owner_epoch=task["owner_epoch"],
            expected_candidate_hash=self.preview["candidate_hash"], decided_by="active-fixture",
            reason="需要修改第二版", idempotency_key="reject-second")
        after = self.read()
        self.assertEqual(after[0]["revision_id"], before[0]["revision_id"])
        self.assertEqual(after[1], before[1])
        with self.assertRaises(store.HarnessConflict):
            store.read_confirmed_course_by_revision(task["current_revision_id"])

    def test_new_confirmation_switches_reader_and_old_known_id_cannot_fall_back(self) -> None:
        self.confirm()
        old_revision = self.read()[0]["revision_id"]
        revised = self.new_revision()
        self.preview, self.raw = self.build_preview()
        self.confirm(key="confirm-second")
        self.assertEqual(self.read()[0]["revision_id"], revised["revision_id"])
        self.assertEqual(self.read()[1], self.raw)
        with self.assertRaises(store.HarnessConflict):
            store.read_confirmed_course_by_revision(old_revision)

    def test_unknown_legacy_id_is_distinct_from_known_unconfirmed_revision(self) -> None:
        self.assertIsNone(store.read_confirmed_course_by_revision("legacy-course"))
        self.assertEqual(store.list_active_preview_candidates(), [])
        with self.assertRaises(store.HarnessConflict):
            self.read()
        with self.assertRaises(store.HarnessConflict):
            store.read_confirmed_course_by_revision(self.task["current_revision_id"])

    def test_active_pointer_without_confirmation_is_refused(self) -> None:
        self.mutate("UPDATE harness_tasks SET active_revision_id=current_revision_id,"
                    "active_revision_confirmed_at='forged' WHERE task_id=?",
                    (self.task["task_id"],))
        with self.assertRaisesRegex(store.HarnessConflict, "confirmation"):
            self.read()
        with self.assertRaises(store.HarnessConflict):
            store.list_active_preview_candidates()

    def test_rejected_candidate_cannot_be_selected_by_forged_active_pointer(self) -> None:
        task = store.get_task(self.task["task_id"])
        store.reject_preview(
            task_id=task["task_id"], expected_revision_id=task["current_revision_id"],
            expected_owner_epoch=task["owner_epoch"],
            expected_candidate_hash=self.preview["candidate_hash"], decided_by="active-fixture",
            reason="拒绝首版", idempotency_key="reject-first")
        self.mutate("UPDATE harness_tasks SET active_revision_id=current_revision_id "
                    "WHERE task_id=?", (task["task_id"],))
        with self.assertRaisesRegex(store.HarnessConflict, "confirmation"):
            self.read()

    def test_candidate_exact_byte_tamper_is_refused_by_single_and_list_reads(self) -> None:
        self.confirm()
        path = store._ARTIFACT_ROOT / self.preview["accepted_ref"]
        path.write_bytes(path.read_bytes() + b"\n")
        for reader in (self.read, store.list_active_preview_candidates,
                       lambda: store.read_confirmed_course_by_revision(
                           self.task["current_revision_id"])):
            with self.subTest(reader=reader), self.assertRaises(store.HarnessValidationError):
                reader()

    def test_candidate_ref_or_admission_tamper_is_refused(self) -> None:
        self.confirm()
        for field, value in (("accepted_ref", "other.json"), ("candidate_hash", "c" * 64),
                             ("gate_report_hash", None), ("semantic_verdict", "partial"),
                             ("status", "awaiting_review")):
            original = store.get_work_item(self.preview["work_item_id"])[field]
            self.mutate(f"UPDATE harness_work_items SET {field}=? WHERE work_item_id=?",
                        (value, self.preview["work_item_id"]))
            with self.subTest(field=field), self.assertRaises(store.HarnessValidationError):
                self.read()
            self.mutate(f"UPDATE harness_work_items SET {field}=? WHERE work_item_id=?",
                        (original, self.preview["work_item_id"]))

    def test_confirmation_hash_identity_timestamp_and_request_tamper_are_refused(self) -> None:
        self.confirm()
        for field, value in (("candidate_hash", "c" * 64), ("work_item_id", "other"),
                             ("task_id", "other"), ("request_hash", "d" * 64),
                             ("created_at", "other"), ("reason", "injected")):
            with sqlite3.connect(self.db) as connection:
                original = connection.execute(
                    f"SELECT {field} FROM harness_preview_decisions").fetchone()[0]
            self.mutate(f"UPDATE harness_preview_decisions SET {field}=?", (value,))
            with self.subTest(field=field), self.assertRaises(store.HarnessValidationError):
                self.read()
            self.mutate(f"UPDATE harness_preview_decisions SET {field}=?", (original,))

    def test_missing_or_duplicate_publication_preview_is_refused(self) -> None:
        self.confirm()
        self.mutate("UPDATE harness_work_items SET kind='review' WHERE work_item_id=?",
                    (self.preview["work_item_id"],))
        with self.assertRaises(store.HarnessValidationError):
            self.read()
        self.mutate("UPDATE harness_work_items SET kind='publication_preview' "
                    "WHERE revision_id=?", (self.task["current_revision_id"],))
        with self.assertRaises(store.HarnessValidationError):
            self.read()

    def test_active_revision_ownership_and_manifest_hash_are_checked(self) -> None:
        self.confirm()
        self.mutate("UPDATE harness_revisions SET task_id='other' WHERE revision_id=?",
                    (self.task["current_revision_id"],))
        with self.assertRaises(store.HarnessValidationError):
            self.read()
        self.mutate("UPDATE harness_revisions SET task_id=?,manifest_hash=? WHERE revision_id=?",
                    (self.task["task_id"], "e" * 64, self.task["current_revision_id"]))
        with self.assertRaises(store.HarnessValidationError):
            self.read()

    def test_read_uses_one_read_only_connection_and_makes_no_sqlite_changes(self) -> None:
        self.confirm()
        original_connect = sqlite3.connect
        connections: list[tuple[str, dict[str, Any], sqlite3.Connection]] = []

        def track(database: str, **kwargs: Any) -> sqlite3.Connection:
            connection = original_connect(database, **kwargs)
            connections.append((database, kwargs, connection))
            return connection

        before = self.db.read_bytes()
        with patch("sqlite3.connect", side_effect=track):
            self.read()
        self.assertEqual(len(connections), 1)
        self.assertTrue(connections[0][0].endswith("?mode=ro"))
        self.assertTrue(connections[0][1]["uri"])
        self.assertEqual(self.db.read_bytes(), before)

    def test_absent_database_or_harness_schema_stays_read_only_and_legacy_compatible(self) -> None:
        absent = self.root / "does-not-exist" / "classroom.db"
        with patch.object(store, "_DB", absent):
            self.assertIsNone(store.read_confirmed_course_by_revision("legacy"))
            self.assertIsNone(store.read_active_preview_candidate("unknown"))
            self.assertEqual(store.list_active_preview_candidates(), [])
        self.assertFalse(absent.parent.exists())
        legacy = self.root / "legacy.db"
        with sqlite3.connect(legacy) as connection:
            connection.execute("CREATE TABLE legacy_courses(id TEXT PRIMARY KEY)")
            connection.execute("INSERT INTO legacy_courses VALUES('legacy')")
        before = legacy.read_bytes()
        with patch.object(store, "_DB", legacy):
            self.assertIsNone(store.read_confirmed_course_by_revision("legacy"))
            self.assertEqual(store.list_active_preview_candidates(), [])
        self.assertEqual(legacy.read_bytes(), before)

    def test_incomplete_identified_harness_schema_cannot_fall_back_to_legacy(self) -> None:
        partial = self.root / "partial.db"
        with sqlite3.connect(partial) as connection:
            connection.execute("CREATE TABLE harness_revisions(revision_id TEXT)")
            connection.execute("INSERT INTO harness_revisions VALUES('known')")
        with patch.object(store, "_DB", partial):
            for reader in (lambda: store.read_confirmed_course_by_revision("known"),
                           lambda: store.read_active_preview_candidate("unknown"),
                           store.list_active_preview_candidates):
                with self.assertRaises(store.HarnessValidationError):
                    reader()
