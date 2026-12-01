"""Section checkpoint/revision persistence with real isolated SQLite and artifact bytes.

These storage tests supply trusted report hashes; the actual review-to-persist
integration is covered separately by the Runtime's protocol-fixture tests.
"""
from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.agent import prep
from app.core import harness_store as store
from app.core.call_budget import HarnessExecutionIdentity
from app.core.config import settings
from app.core.trace import digest
from app.schemas.harness import LearningContract, approve_contract
from app.services import harness_plan_checkpoint as checkpoints
from app.services.harness_research_checkpoint import checkpoint_source
from app.services.research_progress import CheckpointCommitError


class HarnessSectionCheckpointTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.object(store, "_DB", self.root / "classroom.db"))
        self.enterContext(patch.object(store, "_ARTIFACT_ROOT", self.root / "artifacts"))
        self.enterContext(patch.object(settings, "data_dir", self.root / "data"))
        self.enterContext(patch.object(settings, "traces_dir", self.root / "traces"))
        store.initialize()
        seeds = Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json"
        contract = json.loads(seeds.read_bytes())["positive_seeds"][0]["contract_draft"]
        self.contract = approve_contract(
            LearningContract.model_validate(contract), confirmed_by="fixture",
            confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        self.task = store.create_task(
            project_key="section-checkpoint", contract=self.contract,
            authorized_by="fixture", authorization_reason="isolated storage fixture",
            idempotency_key="section-start")
        self.plan = self.new_work("plan", "plan")
        plan_owner = self.claim(self.plan)
        self.sections = [{"id": f"s{i}", "heading": f"Section {i}",
                          "complexity": "basic"} for i in range(1, 4)]
        plan_hash = self.artifact("plan.json", {"sections": self.sections})
        store.save_candidate(
            attempt_id=plan_owner["attempt_id"], owner_token=self.token,
            artifact_ref="plan.json", artifact_hash=plan_hash)
        store.accept_candidate(
            attempt_id=plan_owner["attempt_id"], owner_token=self.token, gate_passed=True,
            gate_report_hash="a" * 64, gate_candidate_hash=plan_hash,
            semantic_verdict="supported", review_report_hash="b" * 64,
            reviewed_candidate_hash=plan_hash)
        self.finish(plan_owner, outcome="succeeded")
        self.section = self.new_work("section", "section:s1", [self.plan["work_item_id"]])
        self.owner = self.claim(self.section)
        revision = store.get_current_revision(self.task["task_id"])
        self.context = {
            "learning_goal": self.contract.goal,
            "scope": self.contract.scope.model_dump(mode="json"),
            "harness_contract_ref": {
                "contract_id": self.contract.contract_id, "version": self.contract.version,
                "contract_hash": revision["contract_hash"]},
            "material_hash": "c" * 64, "research_candidate_hash": "d" * 64,
            "plan_candidate_hash": plan_hash, "plan_sections_hash": digest(self.sections),
            "section_id": "s1",
        }
        _, _, state = prep._make_tools([])
        state["section_budgets"] = prep._allocate_sections(self.sections,
                                                         state["allocation_seconds"])
        state["stage_calls"] = {"plan": 2, "section:s1": 2}
        state["write_attempts"] = {"s1": 1}
        state["elapsed_s"] = 5.0
        state["charged_unknown_time_s"] = 2.0
        state["call_failures"] = {"section:s1": [
            {"call": 1, "kind": "APIConnectionError", "retryable": True}]}
        state["transport_retries"] = {"section:s1": 1}
        state["protocol_retries"] = {"plan": 1}
        self.initial = {
            "course_id": None, "sections": copy.deepcopy(self.sections),
            "learning_goal": self.contract.goal, "material_hash": self.context["material_hash"],
            "runtime": {key: copy.deepcopy(state[key]) for key in prep._RUNTIME_KEYS},
            "candidate_section": None,
        }

    def new_work(
        self, kind: str, key: str, dependencies: list[str] | None = None,
    ) -> dict[str, Any]:
        return store.create_work_item(
            task_id=self.task["task_id"], revision_id=self.task["current_revision_id"],
            kind=kind, work_key=key, input_fingerprint=digest(key), dependencies=dependencies)

    def claim(self, work: dict[str, Any]) -> dict[str, Any]:
        task = store.get_task(self.task["task_id"])
        self.token = f"owner-{task['owner_epoch'] + 1}"
        return store.claim_attempt(
            task_id=task["task_id"], work_item_id=work["work_item_id"],
            budget_run_id=task["active_budget_run"]["budget_run_id"],
            expected_owner_epoch=task["owner_epoch"], owner_token=self.token,
            idempotency_key=self.token)

    def finish(self, owner: dict[str, Any], *, outcome: str = "interrupted") -> None:
        store.finish_attempt(
            attempt_id=owner["attempt_id"], owner_token=self.token, outcome=outcome,
            active_time_seconds=1.0, usage=None, usage_complete=False,
            next_task_status="running")

    def artifact(self, reference: str, value: Any) -> str:
        raw = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode()
        path = store._ARTIFACT_ROOT / reference
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def identity(self) -> HarnessExecutionIdentity:
        return HarnessExecutionIdentity(**{key: self.owner[key] for key in (
            "task_id", "revision_id", "work_item_id", "budget_run_id", "attempt_id",
            "owner_epoch")})

    def initialize(self, initial: dict[str, Any] | None = None) -> tuple[Any, Any]:
        latest = store.read_latest_checkpoint(self.section["work_item_id"])
        work_plan = {"decision": "revise", "source_hashes": {
            "input": self.section["input_fingerprint"],
            "checkpoint": checkpoint_source(latest),
            "section_policy": checkpoints.plan_policy_hash()}}
        return checkpoints.initialize_section_checkpoint(
            identity=self.identity(), owner_token=self.token, work_plan=work_plan,
            context=self.context, initial_state=self.initial if initial is None else initial)

    def latest(self) -> dict[str, Any]:
        latest = store.read_latest_checkpoint(self.section["work_item_id"])
        assert latest is not None
        return latest

    def candidate(self) -> dict[str, Any]:
        reference = f"sections/{self.owner['attempt_id']}.json"
        return store.save_candidate(
            attempt_id=self.owner["attempt_id"], owner_token=self.token,
            artifact_ref=reference,
            artifact_hash=self.artifact(reference, {"id": "s1", "blocks": []}))

    def require_revision(self, **overrides: Any) -> dict[str, Any]:
        work = store.get_work_item(self.section["work_item_id"])
        arguments = {"attempt_id": self.owner["attempt_id"], "owner_token": self.token,
                     "candidate_hash": work["candidate_hash"],
                     "gate_report_hash": "e" * 64, "review_report_hash": "f" * 64}
        return store.require_section_revision(**(arguments | overrides))

    def test_initial_state_is_copied_and_commits_registered_draft_without_acceptance(self) -> None:
        restored, commit = self.initialize()
        self.assertEqual(restored, self.initial)
        self.assertIsNot(restored, self.initial)
        restored["candidate_section"] = {"id": "s1", "blocks": []}
        commit(restored)
        self.assertIsNone(self.initial["candidate_section"])
        self.assertEqual(self.latest()["envelope"]["state"], restored)
        work = store.get_work_item(self.section["work_item_id"])
        self.assertEqual(work["status"], "running")
        self.assertIsNone(work["candidate_ref"])
        self.assertIsNone(work["accepted_ref"])
        snapshot = checkpoints.enrich_plan_snapshot(
            store.get_runtime_snapshot(self.task["task_id"]))
        section = next(item for item in snapshot["work_items"] if item["kind"] == "section")
        self.assertEqual(section["section_policy"], checkpoints.plan_policy_hash())
        self.assertIsNone(section["checkpoint_reason"])

    def test_registered_state_is_authoritative_over_initial_plan_state(self) -> None:
        restored, commit = self.initialize()
        restored["runtime"]["write_attempts"]["s1"] += 1
        commit(restored)
        self.finish(self.owner)
        self.owner = self.claim(self.section)
        recovered, _ = self.initialize({"invalid": "must never replace registered state"})
        self.assertEqual(recovered, restored)
        self.assertEqual(recovered["runtime"]["charged_unknown_time_s"], 2.0)

    def test_only_explicit_budget_transition_releases_resource_stop_without_reset(self) -> None:
        restored, commit = self.initialize()
        restored["runtime"].update(halt_reason="previous resource grant exhausted",
                                   stop_code="budget_exhausted",
                                   resume_policy="new_budget_required")
        commit(restored)
        latest = self.latest()
        path = store._ARTIFACT_ROOT / latest["artifact_ref"]
        before = path.read_bytes()
        self.finish(self.owner)
        self.owner = self.claim(self.section)
        same_budget, _ = self.initialize()
        self.assertEqual(same_budget, restored)
        self.finish(self.owner)
        store.authorize_budget_run(task_id=self.task["task_id"], authorized_by="fixture",
            authorization_reason="explicit resource continuation",
            active_time_increment_seconds=300,
            idempotency_key="checkpoint-budget-transition")
        self.owner = self.claim(self.section)
        recovered, commit = self.initialize()
        expected = copy.deepcopy(restored)
        expected["runtime"].update(halt_reason="", stop_code="",
                                    resume_policy="continue_checkpoint")
        self.assertEqual(recovered, expected)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.latest(), latest)
        commit(recovered)
        self.assertEqual(self.latest()["envelope"]["state"], expected)
        self.assertEqual(path.read_bytes(), before)

    def test_changed_context_or_corrupt_latest_refuses_initial_fallback(self) -> None:
        restored, commit = self.initialize()
        commit(restored)
        self.context["plan_candidate_hash"] = "1" * 64
        with self.assertRaises(CheckpointCommitError):
            self.initialize()
        self.context["plan_candidate_hash"] = self.latest()["envelope"]["context"][
            "plan_candidate_hash"]
        path = store._ARTIFACT_ROOT / self.latest()["artifact_ref"]
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(store.HarnessValidationError):
            self.initialize()
        section = next(item for item in checkpoints.enrich_plan_snapshot(
            store.get_runtime_snapshot(self.task["task_id"]))["work_items"]
            if item["kind"] == "section")
        self.assertEqual(section["checkpoint_reason"], "section_checkpoint_integrity_failed")

    def test_invalid_section_state_is_refused_by_callback_and_direct_store_boundary(self) -> None:
        restored, commit = self.initialize()
        commit(restored)
        valid = self.latest()
        for field, replacement in (("course_id", "legacy-course"),
                                   ("sections", [{"id": "other"}]),
                                   ("candidate_section", {"id": "s2"}),
                                   ("candidate_section", [])):
            with self.subTest(field=field, replacement=replacement):
                changed = copy.deepcopy(restored)
                changed[field] = replacement
                with self.assertRaises(CheckpointCommitError):
                    commit(changed)
                envelope = copy.deepcopy(valid["envelope"])
                envelope["state"] = changed
                reference = "invalid/state.json"
                with self.assertRaises(store.HarnessValidationError):
                    store.save_checkpoint(
                        attempt_id=self.owner["attempt_id"], owner_token=self.token,
                        artifact_ref=reference, artifact_hash=self.artifact(reference, envelope),
                        expected_latest_checkpoint_id=valid["checkpoint_id"])
        self.assertEqual(self.latest()["checkpoint_id"], valid["checkpoint_id"])

    def test_calls_writes_and_retries_cannot_decrease(self) -> None:
        restored, commit = self.initialize()
        commit(restored)
        for field, key in (("stage_calls", "section:s1"), ("write_attempts", "s1"),
                           ("transport_retries", "section:s1"), ("protocol_retries", "plan")):
            changed = copy.deepcopy(restored)
            changed["runtime"][field][key] -= 1
            with self.subTest(field=field), self.assertRaises(CheckpointCommitError):
                commit(changed)
        self.assertEqual(self.latest()["envelope"]["state"], restored)

    def test_resource_grants_cannot_be_removed(self) -> None:
        initial = copy.deepcopy(self.initial)
        counters = initial["runtime"]
        counters["stage_calls"]["plan"] = 3
        counters["protocol_retries"] = {}
        counters["planning_policy"]["reviews"] = [
            {"candidate_hash": "first", "issues": {"a": 2, "b": 2}, "progress": False},
            {"candidate_hash": "second", "issues": {"a": 2}, "progress": True}]
        counters["planning_policy"]["grants"] = [{
            "after_calls": 3, "review_hash": "second", "elapsed_s": 1.0,
            "body_seconds": 1, "reserve": {"logical_calls": 1, "attempts": 1, "token_units": 1}}]
        restored, commit = self.initialize(initial)
        commit(restored)
        restored["runtime"]["planning_policy"]["grants"] = []
        with self.assertRaises(CheckpointCommitError):
            commit(restored)

    def test_completed_call_can_release_reservation_without_refunding_settled_time(self) -> None:
        restored, commit = self.initialize()
        commit(restored)
        restored["runtime"].update(elapsed_s=45.0, reserved_time_s=40.0)
        commit(restored)
        restored["runtime"].update(elapsed_s=6.0, reserved_time_s=0.0)
        commit(restored)
        self.assertEqual(self.latest()["envelope"]["state"]["runtime"]["elapsed_s"], 6.0)
        for update in ({"elapsed_s": 4.0}, {"charged_unknown_time_s": 1.0}):
            changed = copy.deepcopy(restored)
            changed["runtime"].update(update)
            with self.subTest(update=update), self.assertRaises(CheckpointCommitError):
                commit(changed)

    def test_new_attempt_must_charge_prior_reserved_time_as_unknown(self) -> None:
        restored, commit = self.initialize()
        commit(restored)
        restored["runtime"].update(elapsed_s=45.0, reserved_time_s=40.0)
        commit(restored)
        self.finish(self.owner)
        self.owner = self.claim(self.section)
        recovered, new_commit = self.initialize()
        for update in ({"elapsed_s": 6.0, "reserved_time_s": 0.0},
                       {"reserved_time_s": 0.0}):
            changed = copy.deepcopy(recovered)
            changed["runtime"].update(update)
            with self.subTest(update=update), self.assertRaises(CheckpointCommitError):
                new_commit(changed)
        recovered["runtime"].update(reserved_time_s=0.0, charged_unknown_time_s=42.0)
        new_commit(recovered)
        self.assertEqual(self.latest()["envelope"]["state"]["runtime"][
            "charged_unknown_time_s"], 42.0)

    def test_stale_checkpoint_cas_old_owner_and_review_owner_cannot_write(self) -> None:
        restored, first = self.initialize()
        _, stale = self.initialize()
        first(restored)
        changed = copy.deepcopy(restored)
        changed["runtime"]["stage_calls"]["section:s1"] += 1
        with self.assertRaises(CheckpointCommitError):
            stale(changed)
        self.finish(self.owner)
        self.owner = self.claim(self.section)
        with self.assertRaises(CheckpointCommitError):
            first(changed)
        recovered, current = self.initialize()
        self.candidate()
        with self.assertRaises(CheckpointCommitError):
            current(recovered)

    def test_revision_is_exact_idempotent_and_new_author_preserves_old_artifacts(self) -> None:
        restored, commit = self.initialize()
        commit(restored)
        registered = self.latest()
        saved = self.candidate()
        revised = self.require_revision()
        self.assertTrue(revised["created"])
        self.assertEqual(revised["status"], "needs_revision")
        self.assertEqual(revised["candidate_ref"], saved["candidate_ref"])
        self.assertEqual(revised["candidate_hash"], saved["candidate_hash"])
        self.assertTrue(revised["gate_passed"])
        self.assertEqual(revised["semantic_verdict"], "partial")
        self.assertFalse(self.require_revision()["created"])
        for update in ({"candidate_hash": "1" * 64}, {"gate_report_hash": "1" * 64},
                       {"review_report_hash": "1" * 64}, {"reason_code": "changed"}):
            with self.subTest(update=update), self.assertRaises(store.HarnessConflict):
                self.require_revision(**update)
        old_attempt, old_token = self.owner, self.token
        self.finish(self.owner)
        self.owner = self.claim(self.section)
        with self.assertRaises(store.HarnessOwnerLost):
            self.require_revision(attempt_id=old_attempt["attempt_id"], owner_token=old_token)
        updated = self.candidate()
        self.assertNotEqual(updated["candidate_ref"], saved["candidate_ref"])
        for field in ("gate_report_hash", "gate_passed", "review_report_hash", "semantic_verdict"):
            self.assertIsNone(updated[field])
        self.assertTrue((store._ARTIFACT_ROOT / saved["candidate_ref"]).is_file())
        self.assertTrue((store._ARTIFACT_ROOT / registered["artifact_ref"]).is_file())
        self.assertEqual(store.get_work_item(self.plan["work_item_id"])["status"], "accepted")

    def test_awaiting_review_can_require_revision(self) -> None:
        self.candidate()
        with store._Transaction() as connection:
            connection.execute("UPDATE harness_work_items SET status='awaiting_review' "
                               "WHERE work_item_id=?", (self.section["work_item_id"],))
        self.assertEqual(self.require_revision()["status"], "needs_revision")

    def test_revision_rejects_wrong_kind_and_accepted_section(self) -> None:
        saved = self.candidate()
        store.accept_candidate(
            attempt_id=self.owner["attempt_id"], owner_token=self.token, gate_passed=True,
            gate_report_hash="e" * 64, gate_candidate_hash=saved["candidate_hash"],
            semantic_verdict="supported", review_report_hash="f" * 64,
            reviewed_candidate_hash=saved["candidate_hash"])
        with self.assertRaises(store.HarnessConflict):
            self.require_revision()
        self.finish(self.owner, outcome="succeeded")
        review = self.new_work("review", "other-review")
        self.owner = self.claim(review)
        other = self.candidate()
        with self.assertRaises(store.HarnessConflict):
            self.require_revision(candidate_hash=other["candidate_hash"])

    def test_revision_rechecks_dependency_bytes(self) -> None:
        self.candidate()
        plan = store.get_work_item(self.plan["work_item_id"])
        path = store._ARTIFACT_ROOT / plan["accepted_ref"]
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(store.HarnessValidationError):
            self.require_revision()
        self.assertEqual(store.get_work_item(self.section["work_item_id"])["status"],
                         "candidate_saved")

    def test_needs_revision_claim_rechecks_old_candidate_bytes(self) -> None:
        saved = self.candidate()
        self.require_revision()
        self.finish(self.owner)
        path = store._ARTIFACT_ROOT / saved["candidate_ref"]
        path.write_bytes(path.read_bytes() + b"\n")
        snapshot = store.get_runtime_snapshot(self.task["task_id"])
        section = next(item for item in snapshot["work_items"] if item["kind"] == "section")
        self.assertEqual(section["artifact_integrity"], "failed")
        with self.assertRaises(store.HarnessValidationError):
            self.claim(self.section)
        self.assertIsNone(store.get_task(self.task["task_id"])["owner_attempt_id"])

    def test_needs_revision_claim_rechecks_dependency_bytes(self) -> None:
        self.candidate()
        self.require_revision()
        self.finish(self.owner)
        plan = store.get_work_item(self.plan["work_item_id"])
        path = store._ARTIFACT_ROOT / plan["accepted_ref"]
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(store.HarnessValidationError):
            self.claim(self.section)
        self.assertIsNone(store.get_task(self.task["task_id"])["owner_attempt_id"])
