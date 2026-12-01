"""Research resumes only registered snapshots without resetting local or shared budgets."""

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

from app.agent.research import material_filename
from app.core import harness_store as store
from app.core import llm
from app.core.call_budget import HarnessExecutionIdentity, HarnessLedger
from app.core.config import settings
from app.core.trace import digest
from app.schemas.harness import LearningContract, approve_contract
from app.services import harness_runtime as runtime
from app.services.harness_research_checkpoint import initialize_research_checkpoint
from app.services.research_progress import CheckpointCommitError, MaterialProgress


class HarnessCheckpointRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.db_path = self.root / "data" / "classroom.db"
        self.artifact_root = self.root / "artifacts"
        self.ledger_root = self.root / "ledgers"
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
            project_key="checkpoint-recovery", contract=self.contract,
            authorized_by="fixture-learner", authorization_reason="isolated recovery fixture",
            idempotency_key="checkpoint-recovery-start",
        )
        self.work = store.create_work_item(
            task_id=self.task["task_id"], revision_id=self.task["current_revision_id"],
            work_key="research", kind="research",
            input_fingerprint=hashlib.sha256(b"research").hexdigest(),
        )
        revision = store.get_current_revision(self.task["task_id"])
        self.context = {
            "learning_goal": self.contract.goal,
            "scope": self.contract.scope.model_dump(mode="json"),
            "harness_contract_ref": {
                "contract_id": revision["manifest"]["contract_id"],
                "version": revision["manifest"]["contract_version"],
                "contract_hash": revision["contract_hash"],
            },
        }

    def tearDown(self) -> None:
        for boundary in self.boundaries:
            boundary.assert_not_called()
        self.assertTrue(self.database_paths)
        self.assertTrue(all(path.is_relative_to(self.root) for path in self.database_paths))

    def preview(self) -> dict[str, Any]:
        return runtime.preview_recovery_plan(self.task["task_id"], ledger_root=self.ledger_root)

    def start(self, key: str) -> runtime.HarnessExecution:
        execution = runtime.start_planned_attempt(
            self.preview(), self.work["work_item_id"], idempotency_key=key,
            trace_run_id=f"trace-{key}", ledger_root=self.ledger_root,
        )
        self.assertIsInstance(execution, runtime.HarnessExecution)
        assert isinstance(execution, runtime.HarnessExecution)
        return execution

    def initialize(self, identity: HarnessExecutionIdentity, owner: str,
                   work_plan: dict[str, Any]) -> MaterialProgress:
        callback = initialize_research_checkpoint(
            identity=identity, owner_token=owner, work_plan=work_plan,
            topic="fixture-topic", subtopic="fixture-course", context=self.context,
        )
        filename = material_filename("fixture-topic", "fixture-course",
                                     attempt_id=identity.attempt_id)
        path = settings.data_dir / "research" / (
            filename.removesuffix(".json") + ".checkpoint.json")
        return MaterialProgress(path, "fixture-topic", "fixture-course", self.context,
                                on_checkpoint=callback)

    def progress(self, execution: runtime.HarnessExecution) -> MaterialProgress:
        return self.initialize(execution.identity, execution.owner_token, execution.work_plan)

    def seed(self, progress: MaterialProgress) -> None:
        self.assertEqual(progress.stage_limit("main", 8), 8)
        progress.begin_turn("main", 4)
        for query in ("fixture initial", "fixture followup"):
            self.assertIsNone(progress.claim_tool("web_search", {"query": query},
                                                  saving_only=False))
        url = "https://example.org/source"
        quote = "A harness executes tools and evaluates termination conditions."
        self.assertIsNone(progress.claim_tool("fetch_page", {"url": url}, saving_only=False))
        progress.add_page(url, f"[Source | {url}]\n{quote}")
        self.assertIsNone(progress.claim_tool("read_snapshot", {"url": url}, saving_only=False))
        progress.read_excerpts(url)
        identifier = next(iter(progress.state["excerpts"]))
        result = progress.save_points({"points": [{
            "heading": "机制", "text": "Harness 执行工具并判断终止条件", "excerpt_id": identifier,
        }]})
        self.assertTrue(result["ok"])
        progress.state["phase"] = "diagnose"
        progress.record_turn(digest(progress.material()))

    def latest(self) -> dict[str, Any]:
        checkpoint = store.read_latest_checkpoint(self.work["work_item_id"])
        assert checkpoint is not None
        return checkpoint

    def test_new_attempt_restores_registered_state_and_stable_ids_only(self) -> None:
        first = self.start("attempt-1")
        with first:
            original = self.progress(first)
            self.seed(original)
            original.remember_search("候选原文 https://example.org/unfetched")
            first.complete("failed", terminal={"stop_code": "transport_failed"})
        checkpoint = self.latest()
        registered = checkpoint["envelope"]["state"]
        artifact_path = self.artifact_root / checkpoint["artifact_ref"]
        artifact_bytes = artifact_path.read_bytes()
        assert original.path is not None
        original.path.write_text('{"unregistered": "ignored"}', encoding="utf-8")

        second = self.start("attempt-2")
        with second:
            restored = self.progress(second)
            self.assertNotEqual(restored.path, original.path)
            self.assertEqual(restored.state, registered)
            self.assertEqual(restored.pages, original.pages)
            self.assertEqual(restored.state["source_candidates"],
                             original.state["source_candidates"])
            self.assertNotIn("https://example.org/unfetched", restored.pages)
            self.assertEqual(restored.budget["rounds"], {"main": 4})
            self.assertEqual(restored.budget["no_progress_turns"], 1)
            self.assertEqual(restored.state["phase"], "diagnose")
            self.assertEqual(restored.stage_limit("main", 16), 8)
            point = registered["points"][0]
            duplicate = {key: point[key] for key in ("heading", "text", "url", "quote")}
            saved = restored.save_points({"points": [duplicate]})
            self.assertEqual(saved["saved_ids"], [point["id"]])
            self.assertEqual(restored.state["points"], registered["points"])
            self.assertEqual(restored.budget, registered["budget"])
            restored.begin_turn("main", 5)
            second.complete("failed", terminal={"stop_code": "fixture_pause"})
        latest = self.latest()
        self.assertNotEqual(latest["attempt_id"], checkpoint["attempt_id"])
        self.assertEqual(latest["envelope"]["state"]["budget"]["rounds"], {"main": 5})
        self.assertEqual(artifact_path.read_bytes(), artifact_bytes)
        self.assertNotIn("candidate", latest["envelope"]["state"])
        work = store.get_work_item(self.work["work_item_id"])
        for key in ("candidate_ref", "candidate_hash", "accepted_ref", "accepted_hash"):
            self.assertIsNone(work[key])

    def test_explicit_new_budget_preserves_local_counters_and_old_ledger_bytes(self) -> None:
        plan = self.preview()
        task_id, work_id = self.task["task_id"], self.work["work_item_id"]
        budget_id = self.task["active_budget_run"]["budget_run_id"]
        claimed = store.claim_attempt(
            task_id=task_id, work_item_id=work_id, budget_run_id=budget_id,
            expected_owner_epoch=0, owner_token="owner-exhausted",
            idempotency_key="attempt-exhausted", action_id=None,
        )
        identity = HarnessExecutionIdentity(
            task_id=task_id, revision_id=claimed["revision_id"], work_item_id=work_id,
            budget_run_id=budget_id, attempt_id=claimed["attempt_id"],
            owner_epoch=claimed["owner_epoch"], recovery_plan_hash=plan["plan_hash"],
        )
        original = self.initialize(identity, "owner-exhausted", plan["work_items"][0])
        self.seed(original)
        registered = self.latest()["envelope"]["state"]
        store.finish_attempt(
            attempt_id=claimed["attempt_id"], owner_token="owner-exhausted", outcome="blocked",
            active_time_seconds=2700, usage=None, usage_complete=False,
        )
        ledger_path = self.ledger_root / task_id / f"{budget_id}.json"
        ledger = HarnessLedger(ledger_path, task_id=task_id, budget_run_id=budget_id,
                               active_time_limit_seconds=2700)
        logical = ledger.logical(stage="research")
        request = ledger.attempt(logical, {"max_tokens": 8}, reserved_active_seconds=2700)
        ledger.finish(request, error=RuntimeError("fixture usage unknown"),
                      active_time_seconds=2700)
        old_bytes = ledger_path.read_bytes()
        exhausted = self.preview()
        self.assertEqual(exhausted["status"], "budget_exhausted")
        self.assertEqual(exhausted["next_action"], "new_budget_required")
        new_budget = runtime.authorize_new_budget_from_plan(
            exhausted, authorized_by="fixture-learner",
            authorization_reason="explicit fixture resource grant",
            active_time_increment_seconds=300, idempotency_key="budget-2",
            ledger_root=self.ledger_root,
        )
        renewed = self.preview()
        self.assertEqual(renewed["budget_run_id"], new_budget["budget_run_id"])
        self.assertEqual(renewed["budget_time_used_seconds"], 0)
        self.assertEqual(renewed["remaining_active_seconds"], 300)
        second = self.start("attempt-new-budget")
        with second:
            restored = self.progress(second)
            self.assertEqual(restored.state, registered)
            self.assertEqual(restored.stage_limit("main", 16), 8)
            restored.persist()
            second.complete("failed", terminal={"stop_code": "fixture_pause"})
        latest = self.latest()
        self.assertEqual(latest["envelope"]["binding"]["budget_run_id"],
                         new_budget["budget_run_id"])
        self.assertEqual(latest["envelope"]["state"]["budget"], registered["budget"])
        self.assertEqual(ledger_path.read_bytes(), old_bytes)
        with sqlite3.connect(self.db_path) as connection:
            used = connection.execute(
                "SELECT used_json FROM harness_budget_runs WHERE budget_run_id=?", (budget_id,),
            ).fetchone()
        self.assertEqual(json.loads(used[0])["active_time_seconds"], 2700)
        self.assertFalse(json.loads(old_bytes)["attempts"][0]["usage_complete"])

    def test_old_callback_cannot_register_after_replacement_owner_claims(self) -> None:
        first = self.start("attempt-old-owner")
        with first:
            original = self.progress(first)
            self.seed(original)
            first.complete("failed", terminal={"stop_code": "transport_failed"})
        second = self.start("attempt-current-owner")
        with second:
            restored = self.progress(second)
            restored.persist()
            current = self.latest()
            path = self.artifact_root / current["artifact_ref"]
            before = path.read_bytes()
            with self.assertRaises(CheckpointCommitError) as raised:
                original.persist()
            self.assertIsInstance(raised.exception.__cause__, store.HarnessOwnerLost)
            self.assertEqual(self.latest()["checkpoint_id"], current["checkpoint_id"])
            self.assertEqual(path.read_bytes(), before)
            second.complete("failed", terminal={"stop_code": "fixture_pause"})

    def test_corrupt_latest_blocks_runtime_without_fallback_or_new_attempt(self) -> None:
        execution = self.start("attempt-corrupt-latest")
        with execution:
            progress = self.progress(execution)
            progress.persist()
            earlier = self.latest()
            self.seed(progress)
            execution.complete("failed", terminal={"stop_code": "transport_failed"})
        latest = self.latest()
        self.assertGreater(latest["checkpoint_id"], earlier["checkpoint_id"])
        earlier_path = self.artifact_root / earlier["artifact_ref"]
        earlier_bytes = earlier_path.read_bytes()
        latest_path = self.artifact_root / latest["artifact_ref"]
        latest_path.write_bytes(latest_path.read_bytes() + b"\n")
        before = store.get_task(self.task["task_id"])["owner_epoch"]
        plan = self.preview()
        self.assertEqual(plan["status"], "blocked")
        self.assertEqual(plan["next_action"], "inspect")
        self.assertEqual(plan["reason_code"], "no_dispatchable_work_item")
        self.assertEqual(plan["work_items"][0]["decision"], "inspect")
        self.assertEqual(plan["work_items"][0]["reason_code"],
                         "research_checkpoint_integrity_failed")
        with self.assertRaises(runtime.RecoveryPlanError):
            runtime.start_planned_attempt(
                plan, self.work["work_item_id"], idempotency_key="must-not-claim",
                ledger_root=self.ledger_root,
            )
        self.assertEqual(store.get_task(self.task["task_id"])["owner_epoch"], before)
        self.assertEqual(earlier_path.read_bytes(), earlier_bytes)
        with self.assertRaises(store.HarnessValidationError):
            self.latest()
        with sqlite3.connect(self.db_path) as connection:
            count = connection.execute("SELECT COUNT(*) FROM harness_attempts").fetchone()[0]
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
