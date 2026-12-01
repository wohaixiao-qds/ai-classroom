"""Saved Plan recovery reuses exact bytes and only existing valid H4 credentials."""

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

from app.agent import research
from app.core import harness_store as store
from app.core import llm
from app.core.config import settings
from app.core.trace import digest
from app.schemas.harness import LearningContract, approve_contract
from app.services import harness_runtime as runtime
from app.services import publication
from app.services.evidence import locate_material, material_evidence
from app.services.evidence_review import material_review_policy_binding, plan_review_policy_binding


class HarnessPlanReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.artifact_root = self.root / "artifacts"
        self.ledger_root = self.root / "ledgers"
        self.enterContext(patch.object(store, "_DB", self.root / "classroom.db"))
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

        def isolated_connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
            value = str(database)
            path = Path(unquote(urlparse(value).path)) if value.startswith("file:") else Path(value)
            if not path.resolve().is_relative_to(self.root):
                raise AssertionError("禁止访问临时目录外的 SQLite")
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
        self.counter = 0
        self.new_work()

    def tearDown(self) -> None:
        for boundary in self.boundaries:
            boundary.assert_not_called()

    def material(self) -> dict[str, Any]:
        context = runtime.bind_research_context_to_contract(self.contract, {})
        quote = "A sufficiently detailed source quotation supports this material point."
        sources = [{"id": index, "title": f"Source {index}",
                    "url": f"https://example.test/run-{self.counter}/source-{index}"}
                   for index in range(1, 7)]
        candidate = {
            "topic": "Plan recovery", "sources": sources,
            "groups": [{"heading": "Scope and evidence", "points": [
                {"text": f"supported point {self.counter}-{index}", "source_id": (index % 6) + 1,
                 "quote": quote} for index in range(24)
            ]}],
            "research_context": context, "research_context_hash": digest(context),
        }
        material, errors = locate_material(
            candidate, {source["url"]: " ".join([quote] * 30) for source in sources},
        )
        self.assertEqual(errors, [])
        claims = [{"id": item["id"], "text": item["point"], "quote": item["quote"],
                   "context": item["context"]} for item in material_evidence(material)]
        policy = material_review_policy_binding()
        for evidence in material["evidence"]:
            evidence.update(support="supported", reviewer=policy["reviewer"], reason="fixture")
        material["evidence_review"] = {
            **policy, "input_hash": digest(claims), "items": [
                {"id": item["id"], "verdict": "supported", "reason": "fixture"} for item in claims
            ],
        }
        material["research_coverage_review"] = {
            "schema_version": 1, **research._coverage_review_binding(material, context),
            "status": "passed", "decision_count": 0, "decisions_hash": digest([]),
        }
        return material

    def start(self, key: str, *, kind: str = "plan") -> runtime.HarnessExecution:
        plan = runtime.preview_recovery_plan(self.task["task_id"], ledger_root=self.ledger_root)
        work = self.research_work if kind == "research" else self.work
        execution = runtime.start_planned_attempt(
            plan, work["work_item_id"], idempotency_key=key, ledger_root=self.ledger_root,
        )
        self.assertIsInstance(execution, runtime.HarnessExecution)
        assert isinstance(execution, runtime.HarnessExecution)
        return execution

    def new_work(self) -> None:
        self.counter += 1
        self.task = runtime.start_approved_harness_task(
            project_key=f"plan-review-{self.counter}", contract=self.contract,
            authorized_by="fixture-learner", authorization_reason="isolated Plan review",
            idempotency_key=f"start-{self.counter}",
        )
        self.research_work = next(w for w in self.task["work_items"] if w["kind"] == "research")
        self.work = next(w for w in self.task["work_items"] if w["kind"] == "plan")
        self.research_material = self.material()
        research_execution = self.start("research", kind="research")
        with research_execution:
            accepted = runtime.accept_reviewed_research_material(
                execution=research_execution, owner_token=research_execution.owner_token,
                material=self.research_material,
            )
            research_execution.complete()
        self.research_path = self.artifact_root / accepted["work_item"]["accepted_ref"]
        self.research_report_path = Path(accepted["admission_report_path"])
        evidence_ids = [item["id"] for item in material_evidence(self.research_material)]
        sections = [{
            "id": f"section-{index}", "heading": f"Section {index}", "has_quiz": True,
            "evidence_ids": [evidence_ids[index - 1]],
            "goal_check": {"question": f"Apply the operation for section {index}.",
                           "pass_rule": "Explain the operation and its supported boundary."},
        } for index in range(1, 4)]

        def supported(claims: list[dict[str, Any]], **_kwargs: Any) -> dict[str, Any]:
            return {**plan_review_policy_binding(), "input_hash": digest(claims), "items": [
                {"id": item["id"], "verdict": "supported", "reason": "fixture", "issues": []}
                for item in claims
            ]}

        self.audit_path = settings.data_dir / "research" / "plan-reviews" / f"{self.counter}.json"
        with patch.object(publication, "review_claims", side_effect=supported):
            checked = publication.review_plan(
                sections, self.research_material, self.contract.goal, audit_path=self.audit_path,
            )
        self.assertEqual(checked["errors"], [])
        self.audit = json.loads(self.audit_path.read_text(encoding="utf-8"))
        self.sections = self.audit["resolved_sections"]
        self.plan_report_path = Path(checked["stage_report_path"])

    def saved(self, raw: bytes | None = None, *, status: str = "candidate_saved") -> Any:
        first = self.start("author")
        if raw is None:
            raw = ("\n " + json.dumps(
                {"learning_goal": self.contract.goal, "sections": self.sections},
                ensure_ascii=False,
            ) + "\n").encode()
        ref = f"saved/{first.identity.attempt_id}.json"
        path = self.artifact_root / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        with first:
            store.save_candidate(
                attempt_id=first.identity.attempt_id, owner_token=first.owner_token,
                artifact_ref=ref, artifact_hash=hashlib.sha256(raw).hexdigest(),
            )
            first.complete("failed", terminal={"stop_code": "fixture_pause"})
        if status != "candidate_saved":
            self.update_work(status=status)
        return first, path, raw

    def update_work(self, **values: str) -> None:
        allowed = {"status", "candidate_ref", "candidate_hash", "input_fingerprint"}
        assert values and values.keys() <= allowed
        with sqlite3.connect(store._DB) as connection:
            assignments = ",".join(f"{key}=?" for key in values)
            connection.execute(
                f"UPDATE harness_work_items SET {assignments} WHERE work_item_id=?",
                (*values.values(), self.work["work_item_id"]),
            )

    def review(self, execution: runtime.HarnessExecution, *, token: str | None = None,
               audit_path: Path | None = None) -> dict[str, Any]:
        return runtime.review_saved_plan_candidate(
            execution=execution, owner_token=execution.owner_token if token is None else token,
            review_audit_path=self.audit_path if audit_path is None else audit_path,
        )

    def assert_unaccepted(self) -> None:
        snapshot = store.get_runtime_snapshot(self.task["task_id"])
        current = next(item for item in snapshot["work_items"]
                       if item["work_item_id"] == self.work["work_item_id"])
        self.assertIn(current["status"], ("candidate_saved", "awaiting_review"))
        self.assertIsNone(current["accepted_ref"])
        self.assertEqual(len(snapshot["work_items"]), 2)

    def reject(self, execution: runtime.HarnessExecution, **kwargs: Any) -> None:
        with self.assertRaises((runtime.RecoveryPlanError, store.HarnessStoreError)):
            self.review(execution, **kwargs)
        self.assert_unaccepted()

    def test_saved_statuses_reuse_exact_bytes_reference_and_budget_without_authoring(self) -> None:
        for status in ("candidate_saved", "awaiting_review"):
            with self.subTest(status=status):
                if status == "awaiting_review":
                    self.new_work()
                first, path, raw = self.saved(status=status)
                second = self.start("review")
                self.assertEqual(second.work_plan["decision"], "review_only")
                self.assertNotEqual(first.identity.attempt_id, second.identity.attempt_id)
                self.assertGreater(second.identity.owner_epoch, first.identity.owner_epoch)
                self.assertEqual(first.identity.budget_run_id, second.identity.budget_run_id)
                with (
                    patch.object(publication, "review_plan") as author,
                    patch.object(publication, "review_claims") as reviewer,
                    patch.object(publication, "persist_stage_admission_report") as persist,
                    patch.object(runtime, "initialize_research_checkpoint") as checkpoint,
                    patch.object(research, "require_reviewed_material") as repair,
                    patch.object(store, "save_candidate") as save,
                    patch.object(runtime, "accept_reviewed_plan_candidate") as restage,
                    second,
                ):
                    result = self.review(second)
                    self.assertTrue(result["created"])
                    self.assertEqual(result["work_item"]["status"], "accepted")
                    self.assertEqual(result["work_item"]["accepted_ref"],
                                     path.relative_to(self.artifact_root).as_posix())
                    self.assertEqual(result["candidate_hash"], hashlib.sha256(raw).hexdigest())
                    self.assertEqual(result["plan_candidate_hash"],
                                     self.audit["stage_admission_report"]["candidate_hash"])
                    self.assertEqual(len(result["work_items"]), 7)
                    with self.assertRaises(store.HarnessOwnerLost):
                        self.review(second)
                    second.complete()
                for callback in (author, reviewer, persist, checkpoint, repair, save, restage):
                    callback.assert_not_called()
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(second.settlement["status"], "succeeded")
                logicals = [item for item in second.ledger.snapshot()["logical_calls"]
                            if item.get("execution", {}).get("worker_attempt_id")
                            == second.identity.attempt_id]
                self.assertEqual([item["operation"] for item in logicals], ["worker_attempt"])
                usage = second.settlement["usage"]
                self.assertEqual(usage["logical_calls"], 1)
                for key in ("request_attempts", "model_request_attempts", "tool_request_attempts",
                            "input_tokens", "output_tokens", "cache_read_input_tokens",
                            "cache_creation_input_tokens"):
                    self.assertEqual(usage[key], 0)

    def test_graph_insertion_failure_rolls_back_acceptance_and_all_downstream_rows(self) -> None:
        _, path, raw = self.saved()
        second = self.start("review")
        original = store._insert_work_item_graph

        def fail_after_insert(*args: Any, **kwargs: Any) -> Any:
            original(*args, **kwargs)
            raise RuntimeError("injected DAG transaction failure")

        with patch.object(store, "_insert_work_item_graph", side_effect=fail_after_insert):
            with self.assertRaisesRegex(RuntimeError, "injected DAG"):
                self.review(second)
        self.assert_unaccepted()
        current = store.get_work_item(self.work["work_item_id"])
        self.assertIsNone(current["gate_report_hash"])
        self.assertIsNone(current["review_report_hash"])
        self.assertEqual(path.read_bytes(), raw)
        with second:
            self.assertTrue(self.review(second)["created"])
            second.complete()

    def test_missing_corrupt_and_tampered_credentials_block_without_repair(self) -> None:
        for index, (kind, mutation) in enumerate(
            (kind, mutation) for kind in ("audit", "plan_report", "research_report")
            for mutation in ("missing", "corrupt", "tampered")
        ):
            with self.subTest(kind=kind, mutation=mutation):
                if index:
                    self.new_work()
                self.saved()
                second = self.start("review")
                path = {"audit": self.audit_path, "plan_report": self.plan_report_path,
                        "research_report": self.research_report_path}[kind]
                if mutation == "missing":
                    path.unlink()
                elif mutation == "corrupt":
                    path.write_bytes(b"{broken")
                else:
                    value = json.loads(path.read_bytes())
                    value["status" if kind == "audit" else "report_hash"] = "tampered"
                    path.write_text(json.dumps(value), encoding="utf-8")
                before = path.read_bytes() if path.exists() else None
                with (
                    patch.object(research, "require_reviewed_material") as repair,
                    patch.object(publication, "persist_stage_admission_report") as persist,
                    patch.object(publication, "review_claims") as reviewer,
                ):
                    self.reject(second)
                for callback in (repair, persist, reviewer):
                    callback.assert_not_called()
                self.assertEqual(path.read_bytes() if path.exists() else None, before)

    def test_semantic_receipt_requires_current_policy_complete_ids_and_valid_issues(self) -> None:
        variants = ("reviewer", "prompt", "input", "missing_id", "duplicate_id", "unknown_id",
                    "partial", "invalid_verdict", "invalid_issues", "nonempty_issues")
        for index, variant in enumerate(variants):
            with self.subTest(variant=variant):
                if index:
                    self.new_work()
                self.saved()
                second = self.start("review")
                audit = json.loads(self.audit_path.read_bytes())
                review = audit["review"]
                if variant in ("reviewer", "prompt", "input"):
                    key = {"reviewer": "reviewer", "prompt": "prompt_hash",
                           "input": "input_hash"}[variant]
                    review[key] = "stale-policy"
                elif variant == "missing_id":
                    review["items"].pop()
                elif variant == "duplicate_id":
                    review["items"].append(dict(review["items"][0]))
                elif variant == "unknown_id":
                    review["items"][0]["id"] = "unknown-id"
                elif variant in ("partial", "invalid_verdict"):
                    review["items"][0]["verdict"] = "partial" if variant == "partial" else []
                else:
                    review["items"][0]["issues"] = {} if variant == "invalid_issues" else [{}]
                self.audit_path.write_text(json.dumps(audit), encoding="utf-8")
                self.reject(second)

    def test_current_model_or_prompt_policy_change_invalidates_saved_plan_audit(self) -> None:
        self.saved()
        second = self.start("review")
        for key in ("reviewer", "prompt_hash"):
            with self.subTest(key=key):
                changed = plan_review_policy_binding() | {key: "changed-policy"}
                with patch.object(publication, "plan_review_policy_binding", return_value=changed):
                    self.reject(second)
        with patch.object(settings, "evidence_review_model", "changed-model"):
            with self.assertRaisesRegex(ValueError, "semantic review"):
                publication.verify_plan_review_audit(
                    self.audit_path, sections=self.sections, material=self.research_material,
                    learning_goal=self.contract.goal,
                )

    def test_audit_candidate_material_goal_claims_and_contract_mismatch_block(self) -> None:
        for index, variant in enumerate(("resolved_sections", "material_hash", "learning_goal",
                                         "claims", "baseline", "deadline_expired", "contract")):
            with self.subTest(variant=variant):
                if index:
                    self.new_work()
                self.saved()
                second = self.start("review")
                if variant == "contract":
                    with sqlite3.connect(store._DB) as connection:
                        connection.execute(
                            "UPDATE harness_tasks SET contract_hash=? WHERE task_id=?",
                            ("0" * 64, self.task["task_id"]),
                        )
                else:
                    audit = json.loads(self.audit_path.read_bytes())
                    audit[variant] = True if variant == "deadline_expired" else "mismatch"
                    self.audit_path.write_text(json.dumps(audit), encoding="utf-8")
                self.reject(second)

    def test_saved_goal_must_match_approved_contract(self) -> None:
        self.saved(json.dumps(
            {"learning_goal": "another goal", "sections": self.sections},
        ).encode())
        second = self.start("review")
        with patch.object(publication, "verify_plan_review_audit") as admission:
            self.reject(second)
        admission.assert_not_called()

    def test_invalid_encoding_json_and_candidate_shape_block_before_audit(self) -> None:
        values = (b"\xff", b"{broken", b"[]", b"null", b"{}",
                  b'{"learning_goal":0,"sections":[]}',
                  b'{"learning_goal":"goal","sections":[1]}',
                  b'{"learning_goal":"goal","sections":[],"extra":true}')
        for index, raw in enumerate(values):
            with self.subTest(raw=raw):
                if index:
                    self.new_work()
                self.saved(raw)
                second = self.start("review")
                with patch.object(publication, "verify_plan_review_audit") as admission:
                    self.reject(second)
                admission.assert_not_called()

    def test_stale_plan_owner_token_and_cancelled_epoch_cannot_review(self) -> None:
        first, _, _ = self.saved()
        stale = runtime.preview_recovery_plan(self.task["task_id"], ledger_root=self.ledger_root)
        second = self.start("review")
        with self.assertRaises(runtime.RecoveryPlanError):
            runtime.start_planned_attempt(
                stale, self.work["work_item_id"], idempotency_key="stale",
                ledger_root=self.ledger_root,
            )
        self.reject(second, token=first.owner_token)
        runtime.cancel_harness_attempt(
            task_id=self.task["task_id"], attempt_id=second.identity.attempt_id,
            expected_owner_epoch=second.identity.owner_epoch,
        )
        with self.assertRaises(store.HarnessOwnerLost):
            self.review(second)
        self.assertIsNone(store.get_work_item(self.work["work_item_id"])["accepted_ref"])

    def test_review_owner_cannot_use_author_acceptance(self) -> None:
        self.saved()
        second = self.start("review")
        with patch.object(publication, "verify_plan_review_audit") as admission:
            with self.assertRaises(store.HarnessOwnerLost):
                runtime.accept_reviewed_plan_candidate(
                    execution=second, owner_token=second.owner_token,
                    sections=self.sections, review_audit_path=self.audit_path,
                )
        admission.assert_not_called()
        self.assert_unaccepted()

    def test_candidate_and_dependency_bytes_changed_before_claim_block_claim(self) -> None:
        for index, variant in enumerate(("candidate", "dependency")):
            with self.subTest(variant=variant):
                if index:
                    self.new_work()
                _, path, _ = self.saved()
                target = path if variant == "candidate" else self.research_path
                target.write_bytes(target.read_bytes() + b" ")
                with self.assertRaises((runtime.RecoveryPlanError, store.HarnessStoreError)):
                    self.start("review")
                self.assertIsNone(store.get_task(self.task["task_id"])["owner_attempt_id"])

    def test_claimed_candidate_and_inputs_cannot_be_substituted(self) -> None:
        for index, variant in enumerate(("bytes", "candidate_hash", "input_fingerprint")):
            with self.subTest(variant=variant):
                if index:
                    self.new_work()
                _, path, _ = self.saved()
                second = self.start("review")
                if variant == "bytes":
                    path.write_bytes(path.read_bytes() + b" ")
                else:
                    self.update_work(**{variant: "f" * 64})
                with patch.object(publication, "verify_plan_review_audit") as admission:
                    self.reject(second)
                admission.assert_not_called()

    def test_dependency_bytes_changed_after_claim_are_rejected_before_plan_audit(self) -> None:
        self.saved()
        second = self.start("review")
        self.research_path.write_bytes(self.research_path.read_bytes() + b" ")
        with patch.object(publication, "verify_plan_review_audit") as admission:
            self.reject(second)
        admission.assert_not_called()

    def test_acceptance_rechecks_candidate_and_dependency_after_admission(self) -> None:
        for index, variant in enumerate(("candidate", "dependency")):
            with self.subTest(variant=variant):
                if index:
                    self.new_work()
                _, path, _ = self.saved()
                second = self.start("review")
                original = publication.verify_plan_review_audit

                def mutate_after_review(
                    *args: Any, review: Any = original,
                    target: Path = path if variant == "candidate" else self.research_path,
                    **kwargs: Any,
                ) -> dict[str, Any]:
                    report = review(*args, **kwargs)
                    target.write_bytes(target.read_bytes() + b" ")
                    return report

                with patch.object(publication, "verify_plan_review_audit",
                                  side_effect=mutate_after_review):
                    self.reject(second)

    def test_symlink_candidate_audit_and_report_paths_block(self) -> None:
        for index, kind in enumerate(("candidate", "audit", "plan_report", "research_report")):
            with self.subTest(kind=kind):
                if index:
                    self.new_work()
                _, path, _ = self.saved()
                second = self.start("review")
                target = {"candidate": path, "audit": self.audit_path,
                          "plan_report": self.plan_report_path,
                          "research_report": self.research_report_path}[kind]
                backing = self.root / f"backing-{kind}.json"
                target.rename(backing)
                target.symlink_to(backing)
                self.reject(second)

    def test_intermediate_audit_directory_alias_is_rejected(self) -> None:
        self.saved()
        second = self.start("review")
        alias = self.root / "review-alias"
        alias.symlink_to(self.audit_path.parent.parent, target_is_directory=True)
        self.reject(second, audit_path=alias / "plan-reviews" / self.audit_path.name)

    def test_structure_gate_failure_precedes_semantic_validation(self) -> None:
        sections = json.loads(json.dumps(self.sections))
        sections[0]["heading"] = ""
        audit = json.loads(self.audit_path.read_bytes())
        audit.update(sections=sections, resolved_sections=sections)
        self.audit_path.write_text(json.dumps(audit), encoding="utf-8")
        with patch.object(publication, "_normalize_model_review") as semantic:
            with self.assertRaisesRegex(ValueError, "structure/schema Gate"):
                publication.verify_plan_review_audit(
                    self.audit_path, sections=sections, material=self.research_material,
                    learning_goal=self.contract.goal,
                )
        semantic.assert_not_called()
