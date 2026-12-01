"""Harness preview confirmation and active-Revision pointer isolation tests."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.agent import research as research_agent
from app.core import harness_store
from app.core.call_budget import current_harness_context
from app.core.config import settings
from app.schemas.harness import LearningContract, approve_contract, contract_digest
from app.services import harness_runtime


class HarnessPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db = root / "classroom.db"
        self.artifacts = root / "harness-artifacts"
        self.ledger = root / "harness-ledgers"
        for key in ("data_dir", "traces_dir"):
            self.enterContext(patch.object(settings, key, root / key))
        self.db_patch = patch.object(harness_store, "_DB", self.db)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.artifact_patch = patch.object(harness_store, "_ARTIFACT_ROOT", self.artifacts)
        self.artifact_patch.start()
        self.addCleanup(self.artifact_patch.stop)
        harness_store.initialize()
        fixture = json.loads(
            (Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json")
            .read_text(encoding="utf-8")
        )["positive_seeds"][0]
        draft = LearningContract.model_validate(fixture["contract_draft"])
        self.contract = approve_contract(
            draft,
            confirmed_by="preview-fixture",
            confirmed_at=datetime(2026, 11, 28, tzinfo=UTC),
        )

    def _artifact(self, ref: str, payload: object) -> str:
        path = self.artifacts.joinpath(*ref.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(payload, sort_keys=True).encode("utf-8")
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _epoch(value: object) -> int:
        assert isinstance(value, int)
        return value

    def _accept(self, execution: harness_runtime.HarnessExecution, token: str, ref: str) -> str:
        content_hash = self._artifact(ref, {"work_item": execution.identity.work_item_id})
        harness_store.save_candidate(
            attempt_id=execution.identity.attempt_id,
            owner_token=token,
            artifact_ref=ref,
            artifact_hash=content_hash,
        )
        result = harness_store.accept_candidate(
            attempt_id=execution.identity.attempt_id,
            owner_token=token,
            gate_passed=True,
            gate_report_hash="1" * 64,
            gate_candidate_hash=content_hash,
            semantic_verdict="supported",
            review_report_hash="2" * 64,
            reviewed_candidate_hash=content_hash,
        )
        self.assertEqual(result["status"], "accepted")
        return content_hash

    def _build_accepted_graph(self) -> tuple[dict[str, object], str, str]:
        started = harness_runtime.start_approved_harness_task(
            project_key="preview-project",
            contract=self.contract,
            authorized_by="preview-fixture",
            authorization_reason="explicit preview fixture",
            idempotency_key="start-preview",
        )
        by_kind = {str(item["kind"]): item for item in started["work_items"]}
        plan = harness_runtime.preview_recovery_plan(
            str(started["task_id"]), ledger_root=self.ledger
        )
        research = harness_runtime.start_planned_attempt(
            plan,
            str(by_kind["research"]["work_item_id"]),
            idempotency_key="attempt-research",
            owner_token="research-token",
            ledger_root=self.ledger,
        )
        assert isinstance(research, harness_runtime.HarnessExecution)
        with research:
            self._accept(research, "research-token", "research/accepted.json")
            research.complete("succeeded")

        plan = harness_runtime.preview_recovery_plan(
            str(started["task_id"]), ledger_root=self.ledger
        )
        plan_execution = harness_runtime.start_planned_attempt(
            plan,
            str(by_kind["plan"]["work_item_id"]),
            idempotency_key="attempt-plan",
            owner_token="plan-token",
            ledger_root=self.ledger,
        )
        assert isinstance(plan_execution, harness_runtime.HarnessExecution)
        plan_hash = self._artifact("plan/accepted.json", {"sections": ["a", "b", "c"]})
        with plan_execution:
            harness_store.save_candidate(
                attempt_id=plan_execution.identity.attempt_id,
                owner_token="plan-token",
                artifact_ref="plan/accepted.json",
                artifact_hash=plan_hash,
            )
            downstream = [
                {
                    "work_key": f"prep:section:{index}",
                    "kind": "section",
                    "input_fingerprint": hashlib.sha256(f"section-{index}".encode()).hexdigest(),
                    "depends_on": ["prep:plan"],
                }
                for index in range(3)
            ]
            downstream += [
                {
                    "work_key": "review:final",
                    "kind": "final_review",
                    "input_fingerprint": hashlib.sha256(b"final").hexdigest(),
                    "depends_on": [f"prep:section:{index}" for index in range(3)],
                },
                {
                    "work_key": "publication:preview",
                    "kind": "publication_preview",
                    "input_fingerprint": hashlib.sha256(b"preview").hexdigest(),
                    "depends_on": ["review:final"],
                },
            ]
            accepted = harness_store.accept_candidate(
                attempt_id=plan_execution.identity.attempt_id,
                owner_token="plan-token",
                gate_passed=True,
                gate_report_hash="3" * 64,
                gate_candidate_hash=plan_hash,
                semantic_verdict="supported",
                review_report_hash="4" * 64,
                reviewed_candidate_hash=plan_hash,
                downstream_work_items=downstream,
            )
            self.assertEqual(accepted["status"], "accepted")
            plan_execution.complete("succeeded")

        task_id = str(started["task_id"])
        for index in range(3):
            snapshot = harness_store.get_runtime_snapshot(task_id)
            section = next(
                item
                for item in snapshot["work_items"]
                if item["work_key"] == f"prep:section:{index}"
            )
            current_plan = harness_runtime.preview_recovery_plan(task_id, ledger_root=self.ledger)
            execution = harness_runtime.start_planned_attempt(
                current_plan,
                str(section["work_item_id"]),
                idempotency_key=f"attempt-section-{index}",
                owner_token=f"section-token-{index}",
                ledger_root=self.ledger,
            )
            assert isinstance(execution, harness_runtime.HarnessExecution)
            with execution:
                self._accept(execution, f"section-token-{index}", f"sections/{index}.json")
                execution.complete("succeeded")

        for work_key, token, ref in (
            ("review:final", "review-token", "review/final.json"),
            ("publication:preview", "preview-token", "preview/final.json"),
        ):
            snapshot = harness_store.get_runtime_snapshot(task_id)
            item = next(entry for entry in snapshot["work_items"] if entry["work_key"] == work_key)
            current_plan = harness_runtime.preview_recovery_plan(task_id, ledger_root=self.ledger)
            execution = harness_runtime.start_planned_attempt(
                current_plan,
                str(item["work_item_id"]),
                idempotency_key=f"attempt-{work_key}",
                owner_token=token,
                ledger_root=self.ledger,
            )
            assert isinstance(execution, harness_runtime.HarnessExecution)
            with execution:
                candidate_hash = self._accept(execution, token, ref)
                execution.complete("succeeded")
                if work_key == "publication:preview":
                    preview_hash = candidate_hash

        self.assertEqual(harness_store.get_task(task_id)["status"], "ready_to_preview")
        result = harness_store.mark_ready_to_preview(
            task_id=task_id,
            expected_revision_id=str(started["revision_id"]),
            expected_owner_epoch=self._epoch(harness_store.get_task(task_id)["owner_epoch"]),
            preview_candidate_hash=preview_hash,
        )
        self.assertEqual(result["status"], "ready_to_preview")
        return result, task_id, preview_hash

    def test_confirmation_switches_active_revision_and_replay_is_idempotent(self) -> None:
        ready, task_id, preview_hash = self._build_accepted_graph()
        epoch = self._epoch(ready["owner_epoch"])
        confirmed = harness_store.confirm_preview(
            task_id=task_id,
            expected_revision_id=str(ready["current_revision_id"]),
            expected_owner_epoch=epoch,
            expected_candidate_hash=preview_hash,
            confirmed_by="preview-fixture",
            idempotency_key="confirm-preview",
        )
        self.assertEqual(confirmed["active_revision_id"], ready["current_revision_id"])
        active = harness_store.get_active_revision(task_id)
        assert active is not None
        self.assertEqual(active["revision_id"], ready["current_revision_id"])
        self.assertEqual(harness_store.get_task(task_id)["status"], "delivered")
        replay = harness_store.confirm_preview(
            task_id=task_id,
            expected_revision_id=str(ready["current_revision_id"]),
            expected_owner_epoch=epoch,
            expected_candidate_hash=preview_hash,
            confirmed_by="preview-fixture",
            idempotency_key="confirm-preview",
        )
        self.assertFalse(replay["created"])

    def test_worker_adapter_binds_attempt_identity_without_scheduling_another_loop(self) -> None:
        started = harness_runtime.start_approved_harness_task(
            project_key="adapter-project",
            contract=self.contract,
            authorized_by="preview-fixture",
            authorization_reason="explicit adapter fixture",
            idempotency_key="start-adapter",
        )
        research = next(item for item in started["work_items"] if item["kind"] == "research")
        plan = harness_runtime.preview_recovery_plan(
            str(started["task_id"]), ledger_root=self.ledger
        )
        seen: dict[str, object] = {}

        def worker(
            execution: harness_runtime.HarnessExecution, owner_token: str
        ) -> harness_runtime.WorkItemResult:
            context = current_harness_context()
            assert context is not None
            assert context.identity is not None
            seen["task_id"] = context.identity.task_id
            seen["attempt_id"] = context.identity.attempt_id
            content_hash = self._artifact("adapter/research.json", {"stage": "research"})
            harness_store.save_candidate(
                attempt_id=execution.identity.attempt_id,
                owner_token=owner_token,
                artifact_ref="adapter/research.json",
                artifact_hash=content_hash,
            )
            harness_store.accept_candidate(
                attempt_id=execution.identity.attempt_id,
                owner_token=owner_token,
                gate_passed=True,
                gate_report_hash="a" * 64,
                gate_candidate_hash=content_hash,
                semantic_verdict="supported",
                review_report_hash="b" * 64,
                reviewed_candidate_hash=content_hash,
            )
            return harness_runtime.WorkItemResult(
                value={
                    "candidate_hash": content_hash,
                    "attempt_id": execution.identity.attempt_id,
                }
            )

        result = harness_runtime.run_claimed_work_item(
            plan,
            str(research["work_item_id"]),
            worker=worker,
            idempotency_key="adapter-research",
            owner_token="adapter-owner",
            ledger_root=self.ledger,
        )
        self.assertIsInstance(result, harness_runtime.WorkItemResult)
        assert isinstance(result, harness_runtime.WorkItemResult)
        self.assertEqual(seen["task_id"], started["task_id"])
        self.assertEqual(seen["attempt_id"], result.value["attempt_id"])
        snapshot = harness_store.get_runtime_snapshot(str(started["task_id"]))
        accepted = next(item for item in snapshot["work_items"] if item["kind"] == "research")
        self.assertEqual(accepted["status"], "accepted")

    def test_research_adapter_binds_contract_before_calling_existing_loop(self) -> None:
        started = harness_runtime.start_approved_harness_task(
            project_key="research-adapter-project",
            contract=self.contract,
            authorized_by="preview-fixture",
            authorization_reason="explicit research adapter fixture",
            idempotency_key="start-research-adapter",
        )
        research = next(item for item in started["work_items"] if item["kind"] == "research")
        plan = harness_runtime.preview_recovery_plan(
            str(started["task_id"]), ledger_root=self.ledger
        )
        execution = harness_runtime.start_planned_attempt(
            plan,
            str(research["work_item_id"]),
            idempotency_key="attempt-research-adapter",
            owner_token="research-adapter-owner",
            ledger_root=self.ledger,
        )
        assert isinstance(execution, harness_runtime.HarnessExecution)
        seen: dict[str, Any] = {}

        def fake_research(
            topic: str,
            subtopic: str,
            *,
            source: str,
            research_context: dict[str, Any],
            attempt_id: str,
            on_checkpoint: Any,
        ) -> dict[str, Any]:
            seen.update(topic=topic, subtopic=subtopic, source=source,
                        research_context=research_context, attempt_id=attempt_id)
            return {"fixture": True}

        def fake_accept(
            *,
            execution: harness_runtime.HarnessExecution,
            owner_token: str,
            material: dict[str, Any],
        ) -> dict[str, Any]:
            seen["attempt_id"] = execution.identity.attempt_id
            self.assertEqual(owner_token, "research-adapter-owner")
            self.assertEqual(material, {"fixture": True})
            return {"work_item": {"status": "accepted"}, "candidate_hash": "a" * 64}

        with patch("app.agent.research.research_material", side_effect=fake_research), \
                patch.object(harness_runtime, "accept_reviewed_research_material",
                             side_effect=fake_accept):
            with execution:
                result = harness_runtime.run_research_work_item(
                    execution,
                    "research-adapter-owner",
                    topic="fixture topic",
                    subtopic="fixture subtopic",
                    context={"outline_topic": "fixture"},
                )
                self.assertEqual(result.value["candidate_hash"], "a" * 64)
                execution.complete("blocked", terminal={"stop_code": "fixture_adapter"})

        self.assertEqual(seen["topic"], "fixture topic")
        self.assertEqual(seen["subtopic"], "fixture subtopic")
        self.assertEqual(seen["source"], "harness")
        self.assertEqual(seen["attempt_id"], execution.identity.attempt_id)
        bound = seen["research_context"]
        self.assertEqual(bound["learning_goal"], self.contract.goal)
        self.assertEqual(bound["harness_contract_ref"]["contract_hash"],
                         contract_digest(self.contract))

    def test_research_material_scopes_checkpoint_to_attempt_only_when_requested(self) -> None:
        isolated_data = Path(self.temp.name) / "isolated-data"
        with (
            patch.object(settings, "data_dir", isolated_data),
            patch.object(research_agent, "_require_search"),
            patch.object(research_agent, "_loop", return_value={"fixture": True}) as loop,
        ):
            research_agent.research_material(
                "fixture-topic",
                "fixture-subtopic",
                attempt_id="a1b2c3d4",
            )
            scoped = loop.call_args.kwargs["material_filename"]
            self.assertIn(".a1b2c3d4.material.json", scoped)

            research_agent.research_material("fixture-topic", "fixture-subtopic")
            legacy = loop.call_args.kwargs["material_filename"]
            self.assertEqual(
                legacy,
                "fixture-topic.fixture-subtopic.material.json",
            )

            with self.assertRaisesRegex(ValueError, "safe opaque identifier"):
                research_agent.research_material(
                    "fixture-topic",
                    "fixture-subtopic",
                    attempt_id="../escape",
                )

    def test_worker_success_without_an_accepted_candidate_is_recorded_as_blocked(self) -> None:
        started = harness_runtime.start_approved_harness_task(
            project_key="missing-candidate-project",
            contract=self.contract,
            authorized_by="preview-fixture",
            authorization_reason="explicit missing candidate fixture",
            idempotency_key="start-missing-candidate",
        )
        research = next(item for item in started["work_items"] if item["kind"] == "research")
        plan = harness_runtime.preview_recovery_plan(
            str(started["task_id"]), ledger_root=self.ledger
        )

        result = harness_runtime.run_claimed_work_item(
            plan,
            str(research["work_item_id"]),
            worker=lambda _execution, _owner_token: harness_runtime.WorkItemResult(
                value={"stage": "returned_without_candidate"}
            ),
            idempotency_key="research-without-candidate",
            ledger_root=self.ledger,
        )

        self.assertIsInstance(result, harness_runtime.WorkItemResult)
        assert isinstance(result, harness_runtime.WorkItemResult)
        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(result.terminal, {"reason_code": "candidate_artifact_missing"})
        snapshot = harness_store.get_runtime_snapshot(str(started["task_id"]))
        attempt = snapshot["attempts"][-1]
        work = next(item for item in snapshot["work_items"] if item["kind"] == "research")
        self.assertEqual(attempt["status"], "blocked")
        self.assertEqual(attempt["terminal"], {"reason_code": "candidate_artifact_missing"})
        self.assertEqual(work["status"], "blocked")
        self.assertEqual(work["block_reason"], "candidate_artifact_missing")
        self.assertEqual(snapshot["task"]["status"], "blocked")

    def test_single_step_connector_refreshes_plan_and_routes_by_work_item_kind(self) -> None:
        started = harness_runtime.start_approved_harness_task(
            project_key="step-connector-project",
            contract=self.contract,
            authorized_by="preview-fixture",
            authorization_reason="explicit step connector fixture",
            idempotency_key="start-step-connector",
        )
        seen: list[str] = []

        def accept_stage(
            execution: harness_runtime.HarnessExecution, token: str
        ) -> harness_runtime.WorkItemResult:
            kind = str(execution.attempt["work_item_kind"])
            seen.append(kind)
            artifact_ref = f"steps/{kind}.json"
            content_hash = self._artifact(artifact_ref, {"kind": kind})
            harness_store.save_candidate(
                attempt_id=execution.identity.attempt_id,
                owner_token=token,
                artifact_ref=artifact_ref,
                artifact_hash=content_hash,
            )
            harness_store.accept_candidate(
                attempt_id=execution.identity.attempt_id,
                owner_token=token,
                gate_passed=True,
                gate_report_hash="c" * 64,
                gate_candidate_hash=content_hash,
                semantic_verdict="supported",
                review_report_hash="d" * 64,
                reviewed_candidate_hash=content_hash,
            )
            return harness_runtime.WorkItemResult(value={"kind": kind})

        workers = {"research": accept_stage, "plan": accept_stage}
        first = harness_runtime.run_next_work_item(
            str(started["task_id"]),
            workers=workers,
            idempotency_key="step-research",
            ledger_root=self.ledger,
        )
        second = harness_runtime.run_next_work_item(
            str(started["task_id"]),
            workers=workers,
            idempotency_key="step-plan",
            ledger_root=self.ledger,
        )

        self.assertEqual(first.work_item["kind"], "research")
        self.assertEqual(second.work_item["kind"], "plan")
        self.assertEqual(seen, ["research", "plan"])
        self.assertNotEqual(first.plan_hash, second.plan_hash)

    def test_single_step_connector_does_not_dispatch_after_a_blocked_attempt(self) -> None:
        started = harness_runtime.start_approved_harness_task(
            project_key="step-blocked-project",
            contract=self.contract,
            authorized_by="preview-fixture",
            authorization_reason="explicit blocked step fixture",
            idempotency_key="start-step-blocked",
        )

        def stop_stage(
            _execution: harness_runtime.HarnessExecution, _token: str
        ) -> harness_runtime.WorkItemResult:
            return harness_runtime.WorkItemResult(
                value=None, outcome="blocked", terminal={"stop_code": "fixture_pause"}
            )

        first = harness_runtime.run_next_work_item(
            str(started["task_id"]),
            workers={"research": stop_stage},
            idempotency_key="step-blocked-research",
            ledger_root=self.ledger,
        )
        assert isinstance(first.result, harness_runtime.WorkItemResult)
        self.assertEqual(first.result.outcome, "blocked")
        with self.assertRaisesRegex(
            harness_runtime.RecoveryPlanError, "explicit continuation plan"
        ):
            harness_runtime.run_next_work_item(
                str(started["task_id"]),
                workers={"research": stop_stage},
                idempotency_key="step-blocked-retry",
                ledger_root=self.ledger,
            )

    def test_new_revision_keeps_old_active_revision_until_new_preview_confirmation(self) -> None:
        ready, task_id, preview_hash = self._build_accepted_graph()
        old_revision = str(ready["current_revision_id"])
        confirmed = harness_store.confirm_preview(
            task_id=task_id,
            expected_revision_id=old_revision,
            expected_owner_epoch=self._epoch(ready["owner_epoch"]),
            expected_candidate_hash=preview_hash,
            confirmed_by="preview-fixture",
            idempotency_key="confirm-first",
        )
        next_draft = self.contract.model_copy(
            update={"version": 2, "goal": "更新后的学习目标", "approval": None}
        )
        next_contract = approve_contract(
            next_draft,
            confirmed_by="preview-fixture",
            confirmed_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
        revised = harness_store.create_revision(
            task_id=task_id,
            contract=next_contract,
            expected_revision_id=old_revision,
            expected_owner_epoch=self._epoch(harness_store.get_task(task_id)["owner_epoch"]),
            authorized_by="preview-fixture",
            authorization_reason="explicit goal revision",
            idempotency_key="revision-two",
            initial_work_items=harness_runtime._initial_work_items(next_contract),
        )
        active = harness_store.get_active_revision(task_id)
        assert active is not None
        self.assertEqual(active["revision_id"], old_revision)
        self.assertEqual(
            harness_store.get_task(task_id)["current_revision_id"], revised["revision_id"]
        )
        self.assertNotEqual(confirmed["active_revision_id"], revised["revision_id"])

    def test_runtime_rebuild_after_delivery_uses_explicit_new_contract(self) -> None:
        ready, task_id, preview_hash = self._build_accepted_graph()
        old_revision = str(ready["current_revision_id"])
        harness_runtime.confirm_preview(
            task_id=task_id,
            expected_revision_id=old_revision,
            expected_owner_epoch=self._epoch(ready["owner_epoch"]),
            expected_candidate_hash=preview_hash,
            confirmed_by="preview-fixture",
            idempotency_key="confirm-for-rebuild",
        )
        plan = harness_runtime.preview_recovery_plan(task_id, ledger_root=self.ledger)
        next_draft = self.contract.model_copy(
            update={"version": 2, "goal": "明确的第二版学习目标", "approval": None}
        )
        next_contract = approve_contract(
            next_draft,
            confirmed_by="preview-fixture",
            confirmed_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
        rebuilt = harness_runtime.create_new_revision_from_plan(
            plan,
            next_contract,
            authorized_by="preview-fixture",
            authorization_reason="explicit post-delivery rebuild",
            idempotency_key="runtime-rebuild",
            ledger_root=self.ledger,
        )
        active = harness_store.get_active_revision(task_id)
        assert active is not None
        self.assertEqual(active["revision_id"], old_revision)
        self.assertEqual(
            rebuilt["revision_id"], harness_store.get_task(task_id)["current_revision_id"]
        )

    def test_rejection_preserves_active_revision_and_stale_confirmation_is_blocked(self) -> None:
        ready, task_id, preview_hash = self._build_accepted_graph()
        rejected = harness_store.reject_preview(
            task_id=task_id,
            expected_revision_id=str(ready["current_revision_id"]),
            expected_owner_epoch=self._epoch(ready["owner_epoch"]),
            expected_candidate_hash=preview_hash,
            decided_by="preview-fixture",
            reason="fixture wants another edit",
            idempotency_key="reject-preview",
        )
        self.assertEqual(rejected["decision"], "rejected")
        self.assertIsNone(harness_store.get_active_revision(task_id))
        with self.assertRaises(harness_store.HarnessConflict):
            harness_store.confirm_preview(
                task_id=task_id,
                expected_revision_id=str(ready["current_revision_id"]),
                expected_owner_epoch=self._epoch(ready["owner_epoch"]) - 1,
                expected_candidate_hash=preview_hash,
                confirmed_by="preview-fixture",
                idempotency_key="stale-confirm",
            )


if __name__ == "__main__":
    unittest.main()
