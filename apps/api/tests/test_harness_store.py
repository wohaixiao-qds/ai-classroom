"""H2 additive Harness index with isolated SQLite and no legacy backfill."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from app.core import harness_store as store
from app.schemas.harness import LearningContract, approve_contract


class HarnessStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / "classroom.db"
        patcher = patch.object(store, "_DB", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.artifact_root = Path(self.temp.name) / "harness-artifacts"
        artifact_patcher = patch.object(store, "_ARTIFACT_ROOT", self.artifact_root)
        artifact_patcher.start()
        self.addCleanup(artifact_patcher.stop)
        store.initialize()
        manifest_path = Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json"
        seed = json.loads(manifest_path.read_text(encoding="utf-8"))["positive_seeds"][0]
        draft = LearningContract.model_validate(seed["contract_draft"])
        self.contract = approve_contract(
            draft,
            confirmed_by="fixture-learner",
            confirmed_at=datetime(2026, 11, 27, tzinfo=UTC),
        )

    def write_candidate(self, artifact_ref: str, content: bytes = b"candidate") -> str:
        path = self.artifact_root.joinpath(*artifact_ref.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return hashlib.sha256(content).hexdigest()

    def create_task(
        self, project: str = "project-a", *, legacy_refs: list[dict[str, str]] | None = None
    ):
        return store.create_task(
            project_key=project,
            contract=self.contract,
            authorized_by="fixture-learner",
            authorization_reason="isolated unit fixture",
            idempotency_key=f"start-{project}",
            legacy_refs=legacy_refs,
        )

    def create_work(self, task: dict[str, object], work_key: str = "research") -> dict[str, object]:
        return store.create_work_item(
            task_id=str(task["task_id"]),
            revision_id=str(task["current_revision_id"]),
            work_key=work_key,
            kind="research",
            input_fingerprint=hashlib.sha256(work_key.encode()).hexdigest(),
        )

    def claim(
        self,
        task: dict[str, object],
        work: dict[str, object],
        *,
        key: str = "attempt-1",
        token: str = "owner-1",
        expected_epoch: int = 0,
    ) -> dict[str, object]:
        budget = task["active_budget_run"]
        assert isinstance(budget, dict)
        return store.claim_attempt(
            task_id=str(task["task_id"]),
            work_item_id=str(work["work_item_id"]),
            budget_run_id=str(budget["budget_run_id"]),
            expected_owner_epoch=expected_epoch,
            owner_token=token,
            idempotency_key=key,
            action_id=41,
            trace_run_id=f"trace-{key}",
        )

    def test_migration_is_additive_and_does_not_backfill_legacy_actions(self) -> None:
        legacy_db = Path(self.temp.name) / "legacy.db"
        with sqlite3.connect(legacy_db) as connection:
            connection.execute("CREATE TABLE catalog_actions(id INTEGER PRIMARY KEY, target TEXT)")
            connection.execute("INSERT INTO catalog_actions VALUES(1,'old-course')")
        with patch.object(store, "_DB", legacy_db):
            store.initialize()
            with sqlite3.connect(legacy_db) as connection:
                self.assertEqual(
                    connection.execute("SELECT * FROM catalog_actions").fetchall(),
                    [(1, "old-course")],
                )
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM harness_tasks").fetchone()[0], 0
                )
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM harness_legacy_refs").fetchone()[0], 0
                )

    def test_task_requires_approved_contract_and_creates_one_revision_and_budget(self) -> None:
        draft = self.contract.model_copy(update={"approval": None})
        with self.assertRaisesRegex(ValueError, "not been confirmed"):
            store.create_task(
                project_key="unapproved",
                contract=draft,
                authorized_by="learner",
                authorization_reason="fixture",
                idempotency_key="unapproved-start",
            )
        task = self.create_task(legacy_refs=[{"ref_type": "action", "external_id": "41"}])
        self.assertTrue(task["created"])
        self.assertEqual(task["status"], "ready")
        self.assertEqual(task["owner_epoch"], 0)
        self.assertEqual(task["usage"]["active_time_seconds"], 0)
        self.assertEqual(task["active_budget_run"]["active_time_limit_seconds"], 2700)
        self.assertIsNone(task["active_budget_run"]["authorization"]["limits"]["logical_calls"])
        self.assertEqual(task["legacy_refs"][0]["mapping_state"], "mapped")
        self.assertEqual(store.get_current_revision(task["task_id"])["revision_no"], 1)

    def test_task_creation_idempotency_and_project_single_owner(self) -> None:
        task = self.create_task()
        replay = self.create_task()
        self.assertFalse(replay["created"])
        self.assertEqual(replay["task_id"], task["task_id"])
        with self.assertRaises(store.HarnessConflict):
            store.create_task(
                project_key="project-a",
                contract=self.contract,
                authorized_by="fixture-learner",
                authorization_reason="new request",
                idempotency_key="second-start",
            )

    def test_legacy_references_are_explicit_or_inspect_required(self) -> None:
        ref = store.record_unmapped_legacy_ref(
            ref_type="action", external_id="old-41", note="no contract or epoch evidence"
        )
        self.assertEqual(ref["mapping_state"], "inspect_required")
        self.assertIsNone(ref["task_id"])
        self.assertFalse(
            store.record_unmapped_legacy_ref(
                ref_type="action", external_id="old-41", note="no contract or epoch evidence"
            )["created"]
        )

    def test_revision_change_is_immutable_and_idempotent(self) -> None:
        task = self.create_task()
        prior = store.get_current_revision(task["task_id"])
        revised_draft = self.contract.model_copy(
            update={
                "version": 2,
                "goal": "能够解释模型边界，并审查一项范围变更。",
                "approval": None,
            }
        )
        revised = approve_contract(
            revised_draft,
            confirmed_by="fixture-learner",
            confirmed_at=datetime(2026, 11, 27, tzinfo=UTC),
        )
        result = store.create_revision(
            task_id=task["task_id"],
            contract=revised,
            expected_revision_id=prior["revision_id"],
            expected_owner_epoch=0,
            authorized_by="fixture-learner",
            authorization_reason="confirmed goal change",
            idempotency_key="revision-2",
        )
        self.assertTrue(result["created"])
        self.assertEqual(result["revision_no"], 2)
        old_after = store._read_connection
        with old_after() as connection:
            old = connection.execute(
                "SELECT * FROM harness_revisions WHERE revision_id=?", (prior["revision_id"],)
            ).fetchone()
            self.assertEqual(old["manifest_hash"], prior["manifest_hash"])
            self.assertEqual(old["status"], "superseded")
        replay = store.create_revision(
            task_id=task["task_id"],
            contract=revised,
            expected_revision_id=prior["revision_id"],
            expected_owner_epoch=0,
            authorized_by="fixture-learner",
            authorization_reason="confirmed goal change",
            idempotency_key="revision-2",
        )
        self.assertFalse(replay["created"])
        current = store.get_task(task["task_id"])
        self.assertEqual(current["current_revision_id"], result["revision_id"])
        self.assertEqual(current["owner_epoch"], 1)

    def test_work_item_is_bound_to_revision_input_and_dependencies(self) -> None:
        task = self.create_task()
        first = self.create_work(task, "research")
        replay = self.create_work(task, "research")
        self.assertFalse(replay["created"])
        self.assertEqual(replay["work_item_id"], first["work_item_id"])
        dependent = store.create_work_item(
            task_id=task["task_id"],
            revision_id=task["current_revision_id"],
            work_key="plan",
            kind="plan",
            input_fingerprint=hashlib.sha256(b"plan").hexdigest(),
            dependencies=[first["work_item_id"]],
        )
        self.assertEqual(dependent["dependencies"], [first["work_item_id"]])
        with self.assertRaisesRegex(store.HarnessConflict, "dependencies are not all accepted"):
            self.claim(task, dependent, key="plan-before-research")
        research_attempt = self.claim(task, first, key="research-accepted")
        research_hash = self.write_candidate("isolated/research.json", b"accepted-research")
        store.save_candidate(
            attempt_id=str(research_attempt["attempt_id"]),
            owner_token="owner-1",
            artifact_ref="isolated/research.json",
            artifact_hash=research_hash,
        )
        store.accept_candidate(
            attempt_id=str(research_attempt["attempt_id"]),
            owner_token="owner-1",
            gate_passed=True,
            gate_report_hash="1" * 64,
            gate_candidate_hash=research_hash,
            semantic_verdict="supported",
            review_report_hash="2" * 64,
            reviewed_candidate_hash=research_hash,
        )
        store.finish_attempt(
            attempt_id=str(research_attempt["attempt_id"]),
            owner_token="owner-1",
            outcome="succeeded",
            active_time_seconds=1,
            usage={"input_tokens": 2},
            usage_complete=True,
        )
        (self.artifact_root / "isolated/research.json").write_bytes(b"tampered")
        with self.assertRaisesRegex(store.HarnessValidationError, "hash does not match"):
            store.get_work_item(str(first["work_item_id"]))
        with self.assertRaisesRegex(store.HarnessValidationError, "hash does not match"):
            self.claim(task, dependent, key="plan-on-tampered-research", expected_epoch=1)
        (self.artifact_root / "isolated/research.json").write_bytes(b"accepted-research")
        claimed_dependent = self.claim(
            task, dependent, key="plan-after-research", token="owner-2", expected_epoch=1
        )
        self.assertEqual(claimed_dependent["status"], "running")
        with self.assertRaises(store.HarnessConflict):
            store.create_work_item(
                task_id=task["task_id"],
                revision_id=task["current_revision_id"],
                work_key="research",
                kind="research",
                input_fingerprint=hashlib.sha256(b"changed").hexdigest(),
            )

    def test_acceptance_and_replay_recheck_dependency_and_candidate_integrity(self) -> None:
        task = self.create_task()
        research = self.create_work(task)
        plan = store.create_work_item(
            task_id=task["task_id"],
            revision_id=task["current_revision_id"],
            work_key="plan",
            kind="plan",
            input_fingerprint="a" * 64,
            dependencies=[research["work_item_id"]],
        )
        research_attempt = self.claim(task, research)
        research_ref = "isolated/research.json"
        research_hash = self.write_candidate(research_ref, b"accepted-research")
        store.save_candidate(
            attempt_id=str(research_attempt["attempt_id"]),
            owner_token="owner-1",
            artifact_ref=research_ref,
            artifact_hash=research_hash,
        )
        store.accept_candidate(
            attempt_id=str(research_attempt["attempt_id"]),
            owner_token="owner-1",
            gate_passed=True,
            gate_report_hash="1" * 64,
            gate_candidate_hash=research_hash,
            semantic_verdict="supported",
            review_report_hash="2" * 64,
            reviewed_candidate_hash=research_hash,
        )
        store.finish_attempt(
            attempt_id=str(research_attempt["attempt_id"]),
            owner_token="owner-1",
            outcome="succeeded",
            active_time_seconds=1,
            usage={},
            usage_complete=True,
        )
        attempt = self.claim(task, plan, key="plan", token="plan-owner", expected_epoch=1)
        plan_ref = "isolated/plan.json"
        plan_hash = self.write_candidate(plan_ref, b"accepted-plan")
        store.save_candidate(
            attempt_id=str(attempt["attempt_id"]),
            owner_token="plan-owner",
            artifact_ref=plan_ref,
            artifact_hash=plan_hash,
        )

        def accept(*, expand: bool = True):
            return store.accept_candidate(
                attempt_id=str(attempt["attempt_id"]),
                owner_token="plan-owner",
                gate_passed=True,
                gate_report_hash="3" * 64,
                gate_candidate_hash=plan_hash,
                semantic_verdict="supported",
                review_report_hash="4" * 64,
                reviewed_candidate_hash=plan_hash,
                downstream_work_items=[{
                    "work_key": "section:one",
                    "kind": "section",
                    "input_fingerprint": "b" * 64,
                    "depends_on": ["plan"],
                }] if expand else None,
            )

        def assert_unexpanded(expected_status: str) -> None:
            with store._read_connection() as connection:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM harness_work_items").fetchone()[0],
                    2,
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT status FROM harness_work_items WHERE work_item_id=?",
                        (plan["work_item_id"],),
                    ).fetchone()[0],
                    expected_status,
                )

        for accepted in (False, True):
            if accepted:
                self.assertEqual(accept(expand=False)["status"], "accepted")
            for changed in ("bytes", "accepted_hash", "status", "plan_bytes"):
                with self.subTest(accepted=accepted, changed=changed):
                    with store._read_connection() as connection:
                        original = connection.execute(
                            "SELECT * FROM harness_work_items WHERE work_item_id=?",
                            (research["work_item_id"],),
                        ).fetchone()
                    try:
                        if changed in ("bytes", "plan_bytes"):
                            ref = research_ref if changed == "bytes" else plan_ref
                            (self.artifact_root / ref).write_bytes(b"tampered")
                        else:
                            with sqlite3.connect(self.db_path) as connection:
                                connection.execute(
                                    f"UPDATE harness_work_items SET {changed}=? "
                                    "WHERE work_item_id=?",
                                    ("f" * 64 if changed == "accepted_hash" else "blocked",
                                     research["work_item_id"]),
                                )
                        with self.assertRaises((
                            store.HarnessValidationError, store.HarnessConflict,
                        )):
                            accept()
                        assert_unexpanded("accepted" if accepted else "candidate_saved")
                    finally:
                        self.write_candidate(research_ref, b"accepted-research")
                        self.write_candidate(plan_ref, b"accepted-plan")
                        with sqlite3.connect(self.db_path) as connection:
                            connection.execute(
                                "UPDATE harness_work_items SET accepted_hash=?,status=? "
                                "WHERE work_item_id=?",
                                (
                                    original["accepted_hash"], original["status"],
                                    research["work_item_id"],
                                ),
                            )
        replay = accept()
        self.assertFalse(replay["created"])
        snapshot = store.get_runtime_snapshot(task["task_id"])
        self.assertEqual(len(snapshot["work_items"]), 3)

    def test_concurrent_claims_have_one_owner_and_use_epoch_cas(self) -> None:
        task = self.create_task()
        work = self.create_work(task)
        barrier = threading.Barrier(2)

        def attempt(index: int) -> str:
            barrier.wait()
            try:
                result = self.claim(task, work, key=f"parallel-{index}", token=f"owner-{index}")
                return f"won:{result['attempt_id']}"
            except store.HarnessConflict:
                return "lost"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt, (1, 2)))
        self.assertEqual(sum(result.startswith("won:") for result in results), 1)
        current = store.get_task(task["task_id"])
        self.assertIsNotNone(current["owner_attempt_id"])
        self.assertEqual(current["owner_epoch"], 1)

    def test_owner_epoch_fences_late_result_and_keeps_unknown_usage(self) -> None:
        task = self.create_task()
        work = self.create_work(task)
        first = self.claim(task, work, key="first", token="token-first")
        store.finish_attempt(
            attempt_id=first["attempt_id"],
            owner_token="token-first",
            outcome="failed",
            active_time_seconds=2.5,
            usage={"input_tokens": None, "output_tokens": None},
            usage_complete=False,
            next_task_status="running",
        )
        second = self.claim(task, work, key="second", token="token-second", expected_epoch=1)
        with self.assertRaises(store.HarnessOwnerLost):
            store.finish_attempt(
                attempt_id=first["attempt_id"],
                owner_token="token-first",
                outcome="succeeded",
                active_time_seconds=100,
                usage={"input_tokens": 999},
                usage_complete=True,
            )
        candidate_hash = self.write_candidate("isolated/candidate.json")
        store.save_candidate(
            attempt_id=second["attempt_id"],
            owner_token="token-second",
            artifact_ref="isolated/candidate.json",
            artifact_hash=candidate_hash,
        )
        accepted = store.accept_candidate(
            attempt_id=second["attempt_id"],
            owner_token="token-second",
            gate_passed=True,
            gate_report_hash="1" * 64,
            gate_candidate_hash=candidate_hash,
            semantic_verdict="supported",
            review_report_hash="2" * 64,
            reviewed_candidate_hash=candidate_hash,
        )
        self.assertEqual(accepted["status"], "accepted")
        finished = store.finish_attempt(
            attempt_id=second["attempt_id"],
            owner_token="token-second",
            outcome="succeeded",
            active_time_seconds=1.0,
            usage={"input_tokens": 17, "output_tokens": 3},
            usage_complete=True,
        )
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(store.get_attempt(first["attempt_id"])["status"], "failed")
        current = store.get_task(task["task_id"])
        self.assertEqual(current["usage"]["worker_attempts"], 2)
        self.assertEqual(current["usage"]["usage_unknown_worker_attempts"], 1)
        self.assertEqual(current["usage"]["active_time_seconds"], 3.5)
        self.assertNotIn("owner_token", store.get_attempt(first["attempt_id"]))
        active_budget = current["active_budget_run"]
        self.assertEqual(active_budget["used"]["worker_attempts"], 2)

    def test_deterministic_gate_failure_cannot_be_overridden_by_supported_review(self) -> None:
        task = self.create_task()
        work = self.create_work(task)
        attempt = self.claim(task, work)
        candidate_hash = self.write_candidate("isolated/candidate.json")
        store.save_candidate(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            artifact_ref="isolated/candidate.json",
            artifact_hash=candidate_hash,
        )
        result = store.accept_candidate(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            gate_passed=False,
            gate_report_hash="a" * 64,
            gate_candidate_hash=candidate_hash,
            semantic_verdict="supported",
            review_report_hash="b" * 64,
            reviewed_candidate_hash=candidate_hash,
        )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["block_reason"], "deterministic_gate_failed")
        self.assertIsNone(result["accepted_hash"])
        store.finish_attempt(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            outcome="blocked",
            active_time_seconds=1,
            usage=None,
            usage_complete=False,
        )

    def test_deterministic_gate_failure_blocks_without_requesting_semantic_review(self) -> None:
        task = self.create_task()
        work = self.create_work(task)
        attempt = self.claim(task, work)
        candidate_hash = self.write_candidate("isolated/candidate.json")
        store.save_candidate(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            artifact_ref="isolated/candidate.json",
            artifact_hash=candidate_hash,
        )
        result = store.accept_candidate(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            gate_passed=False,
            gate_report_hash="a" * 64,
            gate_candidate_hash=candidate_hash,
        )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["block_reason"], "deterministic_gate_failed")
        self.assertIsNone(result["semantic_verdict"])
        store.finish_attempt(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            outcome="blocked",
            active_time_seconds=1,
            usage=None,
            usage_complete=False,
        )

    def test_succeeded_attempt_requires_accepted_work_item(self) -> None:
        task = self.create_task()
        work = self.create_work(task)
        attempt = self.claim(task, work)
        candidate_hash = self.write_candidate("isolated/candidate.json")
        store.save_candidate(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            artifact_ref="isolated/candidate.json",
            artifact_hash=candidate_hash,
        )
        result = store.finish_attempt(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            outcome="succeeded",
            active_time_seconds=1,
            usage={"input_tokens": 1},
            usage_complete=True,
        )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["terminal"], {"reason_code": "candidate_not_accepted"})
        self.assertEqual(store.get_work_item(work["work_item_id"])["status"], "blocked")
        self.assertEqual(
            store.get_work_item(work["work_item_id"])["block_reason"], "candidate_not_accepted"
        )

    def test_candidate_path_bytes_and_acceptance_hash_are_verified(self) -> None:
        task = self.create_task()
        work = self.create_work(task)
        attempt = self.claim(task, work)
        valid_hash = self.write_candidate("isolated/candidate.json")
        with self.assertRaisesRegex(store.HarnessValidationError, "escapes"):
            store.save_candidate(
                attempt_id=attempt["attempt_id"],
                owner_token="owner-1",
                artifact_ref="../outside.json",
                artifact_hash=valid_hash,
            )
        with self.assertRaisesRegex(store.HarnessValidationError, "hash does not match"):
            store.save_candidate(
                attempt_id=attempt["attempt_id"],
                owner_token="owner-1",
                artifact_ref="isolated/candidate.json",
                artifact_hash="0" * 64,
            )

        outside = Path(self.temp.name) / "outside.json"
        outside.write_bytes(b"candidate")
        link = self.artifact_root / "isolated" / "linked.json"
        link.symlink_to(outside)
        with self.assertRaisesRegex(store.HarnessValidationError, "symbolic links"):
            store.save_candidate(
                attempt_id=attempt["attempt_id"],
                owner_token="owner-1",
                artifact_ref="isolated/linked.json",
                artifact_hash=valid_hash,
            )

        store.save_candidate(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            artifact_ref="isolated/candidate.json",
            artifact_hash=valid_hash,
        )
        (self.artifact_root / "isolated/candidate.json").write_bytes(b"tampered")
        with self.assertRaisesRegex(store.HarnessValidationError, "hash does not match"):
            store.accept_candidate(
                attempt_id=attempt["attempt_id"],
                owner_token="owner-1",
                gate_passed=True,
                gate_report_hash="1" * 64,
                gate_candidate_hash=valid_hash,
                semantic_verdict="supported",
                review_report_hash="2" * 64,
                reviewed_candidate_hash=valid_hash,
            )

    def test_new_budget_run_is_separate_and_does_not_reset_task_usage(self) -> None:
        task = self.create_task()
        work = self.create_work(task)
        attempt = self.claim(task, work)
        store.finish_attempt(
            attempt_id=attempt["attempt_id"],
            owner_token="owner-1",
            outcome="failed",
            active_time_seconds=8,
            usage=None,
            usage_complete=False,
        )
        new_budget = store.authorize_budget_run(
            task_id=task["task_id"],
            authorized_by="fixture-learner",
            authorization_reason="explicit additional active-time authorization",
            active_time_increment_seconds=300,
            idempotency_key="budget-2",
        )
        self.assertTrue(new_budget["created"])
        self.assertEqual(new_budget["used"]["active_time_seconds"], 0)
        replay = store.authorize_budget_run(
            task_id=task["task_id"],
            authorized_by="fixture-learner",
            authorization_reason="explicit additional active-time authorization",
            active_time_increment_seconds=300,
            idempotency_key="budget-2",
        )
        self.assertFalse(replay["created"])
        current = store.get_task(task["task_id"])
        self.assertEqual(current["usage"]["active_time_seconds"], 8)
        self.assertEqual(current["usage"]["usage_unknown_worker_attempts"], 1)
        self.assertEqual(current["active_budget_run"]["ordinal"], 2)


if __name__ == "__main__":
    unittest.main()
