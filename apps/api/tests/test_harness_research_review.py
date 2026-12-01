"""Saved Research candidates are re-admitted without authoring or budget resets."""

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
from app.services.evidence import locate_material, material_evidence
from app.services.evidence_review import material_review_policy_binding
from app.services.research_progress import CheckpointCommitError


class HarnessResearchReviewTests(unittest.TestCase):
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

    def new_work(self) -> None:
        self.counter += 1
        self.task = store.create_task(
            project_key=f"research-review-{self.counter}", contract=self.contract,
            authorized_by="fixture-learner", authorization_reason="isolated review fixture",
            idempotency_key=f"start-{self.counter}",
        )
        self.work = store.create_work_item(
            task_id=self.task["task_id"], revision_id=self.task["current_revision_id"],
            work_key="research", kind="research", input_fingerprint=digest("research"),
        )

    def material(self) -> dict[str, Any]:
        context = runtime.bind_research_context_to_contract(self.contract, {})
        quote = "A sufficiently detailed source quotation supports this material point."
        sources = [{"id": index, "title": f"Source {index}",
                    "url": f"https://example.test/source-{index}"} for index in range(1, 7)]
        candidate = {
            "topic": "离线复核恢复", "sources": sources,
            "groups": [{"heading": "Scope and evidence", "points": [
                {"text": f"supported point {index}", "source_id": (index % 6) + 1,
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
        items = []
        for evidence in material["evidence"]:
            evidence.update(support="supported", reviewer=policy["reviewer"],
                            reason="fixture supports the point")
            items.append({"id": evidence["id"], "verdict": "supported",
                          "reason": "fixture supports the point"})
        material["evidence_review"] = {
            "reviewer": policy["reviewer"], "input_hash": digest(claims),
            "prompt_hash": policy["prompt_hash"], "items": items,
        }
        material["research_coverage_review"] = {
            "schema_version": 1, **research._coverage_review_binding(material, context),
            "status": "passed", "decision_count": 0, "decisions_hash": digest([]),
        }
        return material

    def start(self, key: str) -> runtime.HarnessExecution:
        plan = runtime.preview_recovery_plan(self.task["task_id"], ledger_root=self.ledger_root)
        execution = runtime.start_planned_attempt(
            plan, self.work["work_item_id"], idempotency_key=key, ledger_root=self.ledger_root,
        )
        self.assertIsInstance(execution, runtime.HarnessExecution)
        assert isinstance(execution, runtime.HarnessExecution)
        return execution

    def saved(
        self, raw: bytes | None = None, *, status: str = "candidate_saved",
        author_key: str = "author",
    ) -> Any:
        first = self.start(author_key)
        if raw is None:
            # Noncanonical whitespace proves recovery never serializes replacement bytes.
            raw = ("\n " + json.dumps(self.material(), ensure_ascii=False) + "\n").encode()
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

    def review(self, execution: runtime.HarnessExecution, *, token: str | None = None) -> Any:
        return runtime.run_research_work_item(
            execution, token if token is not None else execution.owner_token,
            topic="", subtopic="", context={},
        ).value

    def test_saved_and_awaiting_review_reuse_exact_candidate_and_budget(self) -> None:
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
                    patch.object(research, "research_material") as author,
                    patch.object(runtime, "initialize_research_checkpoint") as checkpoint,
                    patch.object(store, "save_candidate") as save,
                    patch.object(runtime, "accept_reviewed_research_material") as restage,
                    second,
                ):
                    result = self.review(second)
                    self.assertTrue(result["created"])
                    self.assertEqual(result["work_item"]["status"], "accepted")
                    self.assertEqual(result["work_item"]["accepted_ref"],
                                     path.relative_to(self.artifact_root).as_posix())
                    self.assertEqual(result["candidate_hash"], hashlib.sha256(raw).hexdigest())
                    self.assertTrue(Path(result["admission_report_path"]).is_file())
                    with self.assertRaisesRegex(runtime.RecoveryPlanError, "already started"):
                        self.review(second)
                    second.complete()
                for callback in (author, checkpoint, save, restage):
                    callback.assert_not_called()
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(second.settlement["status"], "succeeded")
                logicals = [
                    item for item in second.ledger.snapshot()["logical_calls"]
                    if item.get("execution", {}).get("worker_attempt_id")
                    == second.identity.attempt_id
                ]
                self.assertEqual([item["operation"] for item in logicals], ["worker_attempt"])
                self.assertEqual(second.settlement["usage"]["logical_calls"], 1)
                self.assertEqual(second.settlement["usage"]["request_attempts"], 0)
                self.assertEqual(second.settlement["usage"]["model_request_attempts"], 0)
                self.assertEqual(second.settlement["usage"]["tool_request_attempts"], 0)
                for key in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                            "cache_creation_input_tokens"):
                    self.assertEqual(second.settlement["usage"][key], 0)

    def test_tampered_candidate_blocks_before_claim(self) -> None:
        _, path, _ = self.saved()
        path.write_bytes(b"changed")
        plan = runtime.preview_recovery_plan(self.task["task_id"], ledger_root=self.ledger_root)
        self.assertNotEqual(plan["work_items"][0]["decision"], "review_only")
        with self.assertRaises(runtime.RecoveryPlanError):
            self.start("review")
        self.assertIsNone(store.get_task(self.task["task_id"])["owner_attempt_id"])

    def test_tampered_candidate_after_claim_is_rejected_before_admission(self) -> None:
        _, path, _ = self.saved()
        second = self.start("review")
        path.write_bytes(b"changed")
        with patch.object(research, "require_reviewed_material") as admission:
            with self.assertRaises(store.HarnessValidationError):
                self.review(second)
            admission.assert_not_called()

    def test_review_requires_current_owner_token_and_epoch(self) -> None:
        first, _, _ = self.saved()
        second = self.start("review")
        with self.assertRaises(store.HarnessOwnerLost):
            self.review(second, token=first.owner_token)
        runtime.cancel_harness_attempt(
            task_id=self.task["task_id"], attempt_id=second.identity.attempt_id,
            expected_owner_epoch=second.identity.owner_epoch,
        )
        with self.assertRaises(store.HarnessOwnerLost):
            store.read_review_candidate(
                attempt_id=second.identity.attempt_id, owner_token=second.owner_token,
                expected_kind="research",
            )

    def test_invalid_encoding_json_and_non_object_candidates_are_rejected(self) -> None:
        for index, raw in enumerate((b"\xff", b"{broken", b"[]", b"null")):
            with self.subTest(raw=raw):
                if index:
                    self.new_work()
                self.saved(raw)
                second = self.start("review")
                with patch.object(research, "require_reviewed_material") as admission:
                    with self.assertRaises(runtime.RecoveryPlanError):
                        self.review(second)
                    admission.assert_not_called()
                self.assertEqual(store.get_work_item(self.work["work_item_id"])["status"],
                                 "candidate_saved")

    def test_missing_stale_and_invalid_review_receipts_stay_unaccepted(self) -> None:
        for index, variant in enumerate(("missing", "coverage", "evidence", "partial")):
            with self.subTest(variant=variant):
                if index:
                    self.new_work()
                material = self.material()
                if variant == "missing":
                    material.pop("research_coverage_review")
                elif variant == "coverage":
                    material["research_coverage_review"]["request_hash"] = digest("stale")
                elif variant == "evidence":
                    material["evidence_review"]["prompt_hash"] = digest("stale")
                else:
                    material["evidence"][0]["support"] = "partial"
                    material["evidence_review"]["items"][0]["verdict"] = "partial"
                self.saved(json.dumps(material).encode())
                second = self.start("review")
                with patch.object(research, "research_material") as author, second:
                    with self.assertRaisesRegex(RuntimeError, "research.admission.blocked"):
                        self.review(second)
                    second.complete("blocked", terminal={"stop_code": "fixture_invalid_receipt"})
                author.assert_not_called()
                self.assertIsNone(store.get_work_item(self.work["work_item_id"])["accepted_ref"])
                self.assertEqual(second.settlement["status"], "blocked")

    def test_candidate_context_must_match_current_contract(self) -> None:
        material = self.material()
        material["research_context"]["learning_goal"] = "another goal"
        material["research_context_hash"] = digest(material["research_context"])
        self.saved(json.dumps(material).encode())
        second = self.start("review")
        with patch.object(research, "require_reviewed_material") as admission:
            with self.assertRaisesRegex(runtime.RecoveryPlanError, "LearningContract"):
                self.review(second)
            admission.assert_not_called()

    def test_candidate_and_input_substitution_after_claim_are_rejected(self) -> None:
        for index, field in enumerate(("candidate_hash", "input_fingerprint")):
            with self.subTest(field=field):
                if index:
                    self.new_work()
                _, path, raw = self.saved()
                second = self.start("review")
                if field == "candidate_hash":
                    raw += b"\n"
                    path.write_bytes(raw)
                    value = hashlib.sha256(raw).hexdigest()
                else:
                    value = digest("changed input")
                self.update_work(**{field: value})
                with patch.object(research, "require_reviewed_material") as admission:
                    with self.assertRaises(runtime.RecoveryPlanError):
                        self.review(second)
                    admission.assert_not_called()

    def test_candidate_mutation_during_admission_blocks_final_acceptance(self) -> None:
        _, path, raw = self.saved()
        second = self.start("review")
        original = research.require_reviewed_material

        def mutate(material: dict[str, Any]) -> Any:
            result = original(material)
            path.write_bytes(raw + b"\n")
            return result

        with patch.object(research, "require_reviewed_material", side_effect=mutate):
            with self.assertRaises(store.HarnessValidationError):
                self.review(second)
        with sqlite3.connect(store._DB) as connection:
            row = connection.execute(
                "SELECT status,accepted_hash FROM harness_work_items WHERE work_item_id=?",
                (self.work["work_item_id"],),
            ).fetchone()
        self.assertEqual(row, ("candidate_saved", None))

    def test_review_rechecks_dependency_bytes_after_claim(self) -> None:
        first, path, raw = self.saved()
        admitted = self.start("dependency-review")
        store.accept_candidate(
            attempt_id=admitted.identity.attempt_id, owner_token=admitted.owner_token,
            gate_passed=True, gate_report_hash=digest("gate"),
            gate_candidate_hash=hashlib.sha256(raw).hexdigest(), semantic_verdict="supported",
            review_report_hash=digest("semantic"),
            reviewed_candidate_hash=hashlib.sha256(raw).hexdigest(),
        )
        with admitted:
            admitted.complete()
        dependency = self.work["work_item_id"]
        self.work = store.create_work_item(
            task_id=self.task["task_id"], revision_id=first.identity.revision_id,
            work_key="dependent-research", kind="research", input_fingerprint=digest("next"),
            dependencies=[dependency],
        )
        self.saved(author_key="dependent-author")
        second = self.start("dependent-review")
        path.write_bytes(raw + b"\n")
        with patch.object(research, "require_reviewed_material") as admission:
            with self.assertRaises(store.HarnessValidationError):
                self.review(second)
            admission.assert_not_called()

    def test_review_owner_cannot_use_author_checkpoint_or_restage(self) -> None:
        self.saved()
        second = self.start("review")
        with self.assertRaises(store.HarnessOwnerLost):
            store.require_attempt_owner(
                attempt_id=second.identity.attempt_id, owner_token=second.owner_token,
            )
        with self.assertRaises(CheckpointCommitError):
            runtime.initialize_research_checkpoint(
                identity=second.identity, owner_token=second.owner_token,
                work_plan=second.work_plan, topic="topic", subtopic="course", context={},
            )
        with self.assertRaises(store.HarnessOwnerLost):
            runtime.accept_reviewed_research_material(
                execution=second, owner_token=second.owner_token, material=self.material(),
            )


if __name__ == "__main__":
    unittest.main()
