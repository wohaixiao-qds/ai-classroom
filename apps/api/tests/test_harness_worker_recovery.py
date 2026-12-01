"""Kill real isolated workers at fixed durable boundaries, then reconcile their state."""
from __future__ import annotations

import hashlib
import json
import os
import signal
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import test_harness_startup
import test_harness_worker_process

from app.core import harness_store
from app.core.config import settings
from app.services import executor
from app.services import harness_runtime as runtime


class HarnessWorkerRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.process_fixture = test_harness_worker_process.HarnessWorkerProcessTests()
        self.guard = self.process_fixture.guard()
        self.fixture = test_harness_startup.HarnessStartupTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = Path(self.fixture.temp.name)
        self.enterContext(patch.object(settings, "courses_dir", self.root / "courses"))
        self.started = self.fixture.start()
        self.task_id = self.started["task_id"]
        self.events_path = self.root / "recovery-worker-protocol.jsonl"
        environment = self.guard.allow_harness_worker(self.task_id, self.root, self.events_path)
        self.enterContext(patch.dict(os.environ, environment))
        self.unreaped: set[int] = set()
        self.addCleanup(self.cleanup_children)

    def cleanup_children(self) -> None:
        for pid in self.unreaped:
            try:
                child, _ = os.waitpid(pid, os.WNOHANG)
                if not child:
                    os.killpg(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
            except (ChildProcessError, ProcessLookupError):
                pass

    def records(self) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
        # A parent may observe an append in progress. Only inspect complete JSONL
        # records; the ready record is fsynced before its bounded pause begins.
        return [json.loads(line) for line in self.events_path.read_bytes().splitlines(keepends=True)
                if line.endswith(b"\n")]

    def dispatch(self, key: str, *, fault: str = "") -> dict[str, Any]:
        plan = runtime.preview_recovery_plan(self.task_id, ledger_root=self.fixture.ledger_root)
        with patch.dict(os.environ, {"H5_OFFLINE_WORKER_FAULT": fault}):
            result = executor.start_harness_step(plan, idempotency_key=key,
                research_inputs={"topic": "离线纵向链路", "subtopic": "工具与终止条件",
                    "context": {"outline_topic": "离线纵向链路", "prerequisites": []}},
                ledger_root=self.fixture.ledger_root)
        self.assertTrue(result["created"])
        pid = result["attempt"]["pid"]
        self.assertNotEqual(pid, os.getpid())
        self.assertIn(pid, self.guard._worker_pids)
        self.unreaped.add(pid)
        return result

    def finish(self, result: dict[str, Any]) -> dict[str, Any]:
        attempt = self.process_fixture.wait_worker(result)
        self.unreaped.discard(attempt["pid"])
        return attempt

    def wait_ready(self, result: dict[str, Any], point: str) -> dict[str, Any]:
        pid = result["attempt"]["pid"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            records = [event for event in self.records() if event["pid"] == pid]
            ready = next((event for event in records if event["event"] == "fault_ready"
                          and event["fault_point"] == point), None)
            if ready is not None:
                return ready
            child, exit_status = os.waitpid(pid, os.WNOHANG)
            if child:
                self.unreaped.discard(pid)
                self.fail(f"Worker exited before fault boundary ({exit_status}): "
                          + Path(result["log_path"]).read_text())
            time.sleep(0.02)
        self.fail(f"Worker did not reach bounded fault boundary: {point}")

    def kill(self, result: dict[str, Any]) -> None:
        pid = result["attempt"]["pid"]
        os.killpg(pid, signal.SIGKILL)
        child, exit_status = os.waitpid(pid, 0)
        self.unreaped.discard(pid)
        self.assertEqual(child, pid)
        self.assertEqual(os.waitstatus_to_exitcode(exit_status), -signal.SIGKILL)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def ledger_path(self) -> Path:
        paths = list(self.fixture.ledger_root.rglob("*.json"))
        self.assertEqual(len(paths), 1)
        return paths[0]

    def reconcile(self, result: dict[str, Any]) -> dict[str, Any]:
        attempt = result["attempt"]
        return executor.reconcile_harness_worker(self.task_id, attempt["attempt_id"],
            expected_owner_epoch=attempt["owner_epoch"], ledger_root=self.fixture.ledger_root)

    def test_closed_section_worker_reconciles_once_and_continues_without_rewriting(self) -> None:
        research = self.finish(self.dispatch("recovery-research"))
        plan = self.finish(self.dispatch("recovery-plan"))
        self.assertEqual(research["budget_run_id"], plan["budget_run_id"])
        section = self.dispatch("section-before-store-settlement", fault="root_phase_closed")
        ready = self.wait_ready(section, "root_phase_closed")
        self.assertEqual(ready["attempt_id"], section["attempt"]["attempt_id"])
        before = harness_store.get_runtime_snapshot(self.task_id)
        accepted = harness_store.get_work_item(section["attempt"]["work_item_id"])
        self.assertEqual(accepted["status"], "accepted")
        candidate_path = harness_store._ARTIFACT_ROOT / accepted["accepted_ref"]
        candidate_raw = candidate_path.read_bytes()
        ledger_path = self.ledger_path()
        ledger_raw = ledger_path.read_bytes()
        ledger = json.loads(ledger_raw)
        closed = [item for item in ledger["phase_spans"]
                  if item["logical_call_id"] == ready["root_logical_id"]]
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["status"], "finished")
        self.assertTrue(all(item["status"] != "started" for item in ledger["attempts"]))
        self.assertGreater(ledger["active_time_seconds"],
                           before["task"]["active_budget_run"]["used"]["active_time_seconds"])
        self.kill(section)
        calls_before = len(self.records())
        recovered = self.reconcile(section)
        self.assertTrue(recovered["created"])
        self.assertEqual(recovered["attempt"]["status"], "interrupted")
        after = harness_store.get_runtime_snapshot(self.task_id)
        self.assertIsNone(after["task"]["owner_attempt_id"])
        self.assertEqual(after["task"]["active_budget_run"]["budget_run_id"], plan["budget_run_id"])
        self.assertAlmostEqual(after["task"]["active_budget_run"]["used"]["active_time_seconds"],
                               ledger["active_time_seconds"], places=6)
        self.assertEqual(ledger_path.read_bytes(), ledger_raw)
        replay = self.reconcile(section)
        self.assertFalse(replay["created"])
        self.assertEqual(replay["attempt"], recovered["attempt"])
        self.assertEqual(harness_store.get_runtime_snapshot(self.task_id), after)
        self.assertEqual(ledger_path.read_bytes(), ledger_raw)
        self.assertEqual(len(self.records()), calls_before)

        for number in (2, 3):
            continued = self.finish(self.dispatch(f"continue-section-{number}"))
            self.assertEqual(continued["budget_run_id"], plan["budget_run_id"])
            self.assertEqual(harness_store.get_work_item(accepted["work_item_id"]), accepted)
            self.assertEqual(candidate_path.read_bytes(), candidate_raw)
        final = harness_store.get_runtime_snapshot(self.task_id)
        sections = [item for item in final["work_items"] if item["kind"] == "section"]
        self.assertEqual(len(sections), 3)
        self.assertTrue(all(item["status"] == "accepted" for item in sections))
        self.assertEqual([event["operation"] for event in self.records()
                          if event["event"] == "author"
                          and event["operation"].startswith("section:")],
                         ["section:s1", "section:s2", "section:s3"])
        final_ledger = json.loads(ledger_path.read_bytes())
        self.assertTrue(final_ledger["usage_complete"])
        self.assertGreater(final_ledger["active_time_seconds"], ledger["active_time_seconds"])
        self.assertAlmostEqual(final["task"]["active_budget_run"]["used"]["active_time_seconds"],
                               final_ledger["active_time_seconds"], places=6)
        self.process_fixture.record_observation("worker-closed-phase-recovery", final,
            {ledger_path: ledger_path.read_bytes()}, self.records(),
            initial_ledger_sha256=hashlib.sha256(ledger_raw).hexdigest(),
            reconciliation_replay_created=replay["created"],
            first_section_candidate_sha256=accepted["accepted_hash"])

    def test_unclosed_request_retains_owner_and_reservation_and_refuses_continuation(self) -> None:
        result = self.dispatch("request-dies-started", fault="request_started")
        self.wait_ready(result, "request_started")
        path = self.ledger_path()
        raw = path.read_bytes()
        ledger = json.loads(raw)
        models = [item for item in ledger["attempts"] if item["kind"] == "model"]
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0]["status"], "started")
        self.assertFalse(models[0]["usage_complete"])
        self.assertIsNone(models[0]["usage"])
        self.assertGreater(models[0]["reserved_active_seconds"], 0)
        self.assertFalse(ledger["usage_complete"])
        self.kill(result)
        before = harness_store.get_runtime_snapshot(self.task_id)
        self.assertEqual(before["task"]["owner_attempt_id"], result["attempt"]["attempt_id"])
        for _ in range(2):
            with self.assertRaisesRegex(runtime.RecoveryPlanError, "unclosed_worker_phase"):
                self.reconcile(result)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(harness_store.get_runtime_snapshot(self.task_id), before)
        plan = runtime.preview_recovery_plan(self.task_id, ledger_root=self.fixture.ledger_root)
        self.assertEqual(plan["status"], "inspect_required")
        self.assertEqual(plan["next_action"], "inspect")
        processes_before = self.guard.COUNTS["guarded_harness_workers"]
        with self.assertRaises(runtime.RecoveryPlanError):
            executor.start_harness_step(plan, idempotency_key="must-not-refund-or-continue",
                research_inputs={"topic": "离线纵向链路", "subtopic": "工具与终止条件",
                                 "context": {}},
                ledger_root=self.fixture.ledger_root)
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], processes_before)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(harness_store.get_runtime_snapshot(self.task_id), before)
        self.assertFalse(any(event["event"] == "author" for event in self.records()))
        self.process_fixture.record_observation("worker-unclosed-request-inspect", before,
            {path: raw}, self.records(), plan=plan,
            unchanged_after_repeated_reconciliation=True)
