"""Exercise one real offline worker through preview and revoke a live request."""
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
from app.services.course_reader import load_course, load_course_bytes


class HarnessWorkerChainTests(unittest.TestCase):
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
        self.events_path = self.root / "chain-worker-protocol.jsonl"
        environment = self.guard.allow_harness_worker(self.task_id, self.root, self.events_path)
        self.enterContext(patch.dict(os.environ, environment))
        self.inputs = {"topic": "离线纵向链路", "subtopic": "工具与终止条件",
                       "context": {"outline_topic": "离线纵向链路", "prerequisites": []}}
        self.original_plan = runtime.preview_recovery_plan(
            self.task_id, ledger_root=self.fixture.ledger_root)
        self.unreaped: set[int] = set()
        # This cleanup runs before environment/settings restoration and temp removal.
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
        return [json.loads(line) for line in self.events_path.read_bytes().splitlines(keepends=True)
                if line.endswith(b"\n")]

    def ledger_path(self) -> Path:
        paths = list(self.fixture.ledger_root.rglob("*.json"))
        self.assertEqual(len(paths), 1)
        return paths[0]

    def legacy_state(self) -> dict[str, Any]:
        """Inspect actual SQLite without initializing any legacy lifecycle tables."""
        with harness_store._read_connection() as connection:
            tables = connection.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'harness_%' AND name NOT LIKE 'sqlite_%' ORDER BY name",
            ).fetchall()
            result = {}
            for table in tables:
                name = table["name"]
                quoted = '"' + name.replace('"', '""') + '"'
                rows = connection.execute(f"SELECT * FROM {quoted}").fetchall()
                result[name] = {"schema": table["sql"],
                                "rows": sorted((tuple(row) for row in rows), key=repr)}
            return result

    def budget_state(self, budget_id: str) -> dict[str, Any]:
        with harness_store._read_connection() as connection:
            row = connection.execute(
                "SELECT * FROM harness_budget_runs WHERE budget_run_id=?", (budget_id,),
            ).fetchone()
            self.assertIsNotNone(row)
            return dict(row)

    def dispatch(self, key: str, *, fault: str = "") -> dict[str, Any]:
        with patch.dict(os.environ, {"H5_OFFLINE_WORKER_FAULT": fault}):
            result = executor.start_harness_step(self.original_plan, idempotency_key=key,
                research_inputs=self.inputs, ledger_root=self.fixture.ledger_root,
                run_to_preview=True)
        self.assertTrue(result["created"])
        pid = result["attempt"]["pid"]
        self.assertNotEqual(pid, os.getpid())
        self.assertIn(pid, self.guard._worker_pids)
        self.unreaped.add(pid)
        return result

    def wait_exit(self, result: dict[str, Any], expected_code: int) -> None:
        pid = result["attempt"]["pid"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                self.unreaped.discard(pid)
                self.assertEqual(os.waitstatus_to_exitcode(status), expected_code,
                                 Path(result["log_path"]).read_text())
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
                return
            time.sleep(0.02)
        self.fail("Real Harness chain did not exit within the isolated fixture deadline")

    def wait_request_ready(self, result: dict[str, Any]) -> None:
        pid = result["attempt"]["pid"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if any(event["event"] == "fault_ready" and event["pid"] == pid
                   and event["fault_point"] == "request_started" for event in self.records()):
                return
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                self.unreaped.discard(pid)
                self.fail(f"Worker exited before live request boundary ({status}): "
                          + Path(result["log_path"]).read_text())
            time.sleep(0.02)
        self.fail("Worker did not reach its fsynced live request boundary")

    def assert_child_isolated(self, pid: int) -> None:
        rows = self.process_fixture.child_guard_records(pid)
        self.assertTrue(any(row["event"] == "guard_installed" for row in rows))
        self.assertTrue(any(row["event"] == "sqlite_connections" for row in rows))
        self.assertTrue(all(Path(row["path"]).is_relative_to(self.root)
                            for row in rows if row["event"] == "sqlite_connections"))
        self.assertFalse(any(row["event"].endswith("attempts") for row in rows))
        events = self.records()
        self.assertEqual(sum(event["event"] == "fixture_installed" for event in events), 1)
        self.assertEqual(sum(row["event"] == "sdk_mock_transport_fixtures" for row in rows),
                         1 + sum(event["event"] == "sdk_request" for event in events))
        self.assertFalse(any(event["event"] in {"fixture_failure", "fault_timeout"}
                             for event in events))

    def test_one_child_reaches_exact_preview_and_original_dispatch_replays(self) -> None:
        legacy_before = self.legacy_state()
        process_count = self.guard.COUNTS["guarded_harness_workers"]
        result = self.dispatch("one-child-to-preview")
        self.wait_exit(result, 0)
        self.assertIn("HARNESS_RUN: ready_to_preview", Path(result["log_path"]).read_text())
        snapshot = harness_store.get_runtime_snapshot(self.task_id)
        self.assertEqual(snapshot["task"]["status"], "ready_to_preview")
        self.assertEqual(snapshot["task"]["contract_hash"], self.started["contract_hash"])
        self.assertIsNone(snapshot["task"]["owner_attempt_id"])
        self.assertIsNone(snapshot["task"]["active_revision_id"])
        self.assertEqual(len(snapshot["work_items"]), 7)
        self.assertEqual(len(snapshot["attempts"]), 7)
        attempts = {item["attempt_id"]: item for item in snapshot["attempts"]}
        pid = result["attempt"]["pid"]
        budget_id = result["attempt"]["budget_run_id"]
        self.assertEqual({item["work_item_id"] for item in attempts.values()},
                         {item["work_item_id"] for item in snapshot["work_items"]})
        self.assertEqual({item["revision_id"] for item in attempts.values()},
                         {self.started["revision_id"]})
        self.assertEqual({item["budget_run_id"] for item in attempts.values()}, {budget_id})
        self.assertEqual(snapshot["task"]["active_budget_run"]["budget_run_id"], budget_id)
        self.assertEqual(snapshot["legacy_action_ids"], [])
        self.assertEqual(snapshot["legacy_binding_ids"], [])
        for item in snapshot["work_items"]:
            self.assertEqual(item["status"], "accepted")
            self.assertEqual(item["accepted_hash"], item["candidate_hash"])
            self.assertEqual(item["accepted_ref"], item["candidate_ref"])
            self.assertTrue(item["gate_passed"])
            self.assertEqual(item["semantic_verdict"], "supported")
            self.assertTrue(item["gate_report_hash"])
            self.assertTrue(item["review_report_hash"])
            self.assertEqual(item["artifact_integrity"], "passed")
        for attempt in attempts.values():
            self.assertEqual(attempt["status"], "succeeded")
            self.assertEqual(attempt["pid"], pid)
            self.assertEqual(attempt["task_id"], self.task_id)
            self.assertEqual(attempt["revision_id"], self.started["revision_id"])
            self.assertEqual(attempt["budget_run_id"], budget_id)
            self.assertTrue(attempt["usage_complete"])

        events = self.records()
        self.assertEqual({event["pid"] for event in events}, {pid})
        self.assertEqual([event["operation"] for event in events if event["event"] == "author"],
            ["research:fetch_page"] * 6 + ["research:save_material_points"] * 2
            + ["plan:submit_plan", "section:s1", "section:s2", "section:s3"])
        reviewed = [event["claim_id"] for event in events if event["event"] == "review"]
        self.assertEqual(len({claim for claim in reviewed if claim.startswith("g")}), 24)
        self.assertIn("plan:coverage", reviewed)
        ledger_raw = self.ledger_path().read_bytes()
        ledger = json.loads(ledger_raw)
        self.assertTrue(ledger["usage_complete"])
        self.assertGreater(ledger["active_time_seconds"], 0)
        self.assertAlmostEqual(ledger["active_time_seconds"],
            snapshot["task"]["active_budget_run"]["used"]["active_time_seconds"], places=6)
        self.assertEqual(sum(entry["kind"] == "model" for entry in ledger["attempts"]),
                         sum(event["event"] == "sdk_request" for event in events))
        logicals = {entry["id"]: entry for entry in ledger["logical_calls"]}
        for entry in [*logicals.values(), *ledger["attempts"]]:
            identity = entry["execution"]
            attempt = attempts[identity["worker_attempt_id"]]
            self.assertEqual(entry["pid"], pid)
            for key in ("task_id", "revision_id", "work_item_id", "budget_run_id", "owner_epoch"):
                self.assertEqual(identity[key], attempt[key])
            self.assertRegex(identity["recovery_plan_hash"], r"^[a-f0-9]{64}$")
        roots = [entry for entry in logicals.values() if entry["operation"] == "worker_attempt"]
        self.assertEqual(len(roots), 7)
        self.assertEqual({entry["execution"]["worker_attempt_id"] for entry in roots},
                         set(attempts))
        for entry in [*ledger["tool_actions"], *ledger["phase_spans"]]:
            self.assertIn(entry["logical_call_id"], logicals)
            self.assertNotEqual(entry.get("status"), "started")
        self.assert_child_isolated(pid)
        self.assertEqual(self.legacy_state(), legacy_before)
        self.assertFalse(list(settings.courses_dir.rglob("*.csl.json")))

        final = next(item for item in snapshot["work_items"] if item["kind"] == "final_review")
        preview = next(item for item in snapshot["work_items"]
                       if item["kind"] == "publication_preview")
        self.assertEqual(preview["accepted_ref"], final["accepted_ref"])
        raw = (harness_store._ARTIFACT_ROOT / preview["accepted_ref"]).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), preview["accepted_hash"])
        confirmation = runtime.confirm_preview(task_id=self.task_id,
            expected_revision_id=self.started["revision_id"],
            expected_owner_epoch=snapshot["task"]["owner_epoch"],
            expected_candidate_hash=preview["accepted_hash"], confirmed_by="isolated-learner",
            idempotency_key="one-child-exact-confirmation")
        self.assertTrue(confirmation["created"])
        self.assertEqual(load_course_bytes(self.started["revision_id"]), raw)
        self.assertEqual(load_course(self.started["revision_id"]), json.loads(raw))
        delivered = harness_store.get_runtime_snapshot(self.task_id)
        self.assertEqual(delivered["task"]["status"], "delivered")
        self.assertEqual(delivered["task"]["active_revision_id"], self.started["revision_id"])
        replay = executor.start_harness_step(self.original_plan,
            idempotency_key="one-child-to-preview", research_inputs=self.inputs,
            ledger_root=self.fixture.ledger_root, run_to_preview=True)
        self.assertFalse(replay["created"])
        self.assertEqual(replay["attempt"], attempts[result["attempt"]["attempt_id"]])
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], process_count + 1)
        self.assertEqual(harness_store.get_runtime_snapshot(self.task_id), delivered)
        self.assertEqual(self.records(), events)
        self.assertEqual(self.ledger_path().read_bytes(), ledger_raw)
        self.assertEqual(self.legacy_state(), legacy_before)
        self.assertFalse(list(settings.courses_dir.rglob("*.csl.json")))
        self.process_fixture.record_observation("worker-chain-confirmed", delivered,
            {self.ledger_path(): ledger_raw}, events, candidate_sha256=preview["accepted_hash"],
            replay_created=replay["created"], legacy_unchanged=True)

    def test_live_cancel_revokes_before_sigterm_and_cannot_resume_or_submit(self) -> None:
        legacy_before = self.legacy_state()
        result = self.dispatch("cancel-live-chain", fault="request_started")
        self.wait_request_ready(result)
        attempt_id = result["attempt"]["attempt_id"]
        pid = result["attempt"]["pid"]
        budget_id = result["attempt"]["budget_run_id"]
        before = harness_store.get_runtime_snapshot(self.task_id)
        self.assertEqual(before["task"]["owner_attempt_id"], attempt_id)
        with harness_store._read_connection() as connection:
            owner_token = connection.execute(
                "SELECT owner_token FROM harness_attempts WHERE attempt_id=?", (attempt_id,),
            ).fetchone()[0]
        path = self.ledger_path()
        ledger_raw = path.read_bytes()
        ledger = json.loads(ledger_raw)
        model = [entry for entry in ledger["attempts"] if entry["kind"] == "model"]
        self.assertEqual(len(model), 1)
        self.assertEqual(model[0]["status"], "started")
        self.assertFalse(model[0]["usage_complete"])
        self.assertIsNone(model[0]["usage"])
        self.assertGreater(model[0]["reserved_active_seconds"], 0)
        self.assertFalse(ledger["usage_complete"])
        arguments = {"task_id": self.task_id,
                     "expected_revision_id": self.started["revision_id"],
                     "expected_owner_epoch": before["task"]["owner_epoch"]}
        original_killpg = os.killpg
        signalled = []

        def verify_revocation_then_signal(group: int, requested_signal: int) -> None:
            self.assertEqual((group, requested_signal), (pid, signal.SIGTERM))
            revoked = harness_store.get_runtime_snapshot(self.task_id)
            self.assertEqual(revoked["task"]["status"], "cancelled")
            self.assertIsNone(revoked["task"]["owner_attempt_id"])
            self.assertEqual(revoked["task"]["owner_epoch"], arguments["expected_owner_epoch"] + 1)
            self.assertEqual(harness_store.get_attempt(attempt_id)["status"], "cancelled")
            self.assertEqual(self.budget_state(budget_id)["status"], "closed")
            signalled.append(group)
            original_killpg(group, requested_signal)

        with patch.object(executor.os, "killpg", side_effect=verify_revocation_then_signal):
            cancelled = executor.cancel_harness_task(**arguments)
        self.assertTrue(cancelled["created"])
        self.assertTrue(cancelled["signal_sent"])
        self.assertEqual(cancelled["process_state"], "running")
        self.assertEqual(signalled, [pid])
        self.wait_exit(result, -signal.SIGTERM)
        after = harness_store.get_runtime_snapshot(self.task_id)
        budget_after = self.budget_state(budget_id)
        self.assertEqual(after["task"]["status"], "cancelled")
        self.assertIsNone(after["task"]["owner_attempt_id"])
        self.assertIsNone(after["task"]["active_budget_run"])
        self.assertEqual(after["attempts"][0]["status"], "cancelled")
        self.assertFalse(after["attempts"][0]["usage_complete"])
        self.assertEqual(budget_after["status"], "closed")
        self.assertEqual(path.read_bytes(), ledger_raw)
        with self.assertRaises(harness_store.HarnessOwnerLost):
            harness_store.require_attempt_owner(attempt_id=attempt_id, owner_token=owner_token)
        stale_path = harness_store._ARTIFACT_ROOT / "stale-owner-candidate.json"
        stale_path.parent.mkdir(parents=True, exist_ok=True)
        stale_raw = b'{"candidate":"late worker result"}'
        stale_path.write_bytes(stale_raw)
        with self.assertRaises(harness_store.HarnessOwnerLost):
            harness_store.save_candidate(attempt_id=attempt_id, owner_token=owner_token,
                artifact_ref=stale_path.relative_to(harness_store._ARTIFACT_ROOT).as_posix(),
                artifact_hash=hashlib.sha256(stale_raw).hexdigest())
        self.assertEqual(harness_store.get_runtime_snapshot(self.task_id), after)

        events = self.records()
        process_count = self.guard.COUNTS["guarded_harness_workers"]
        with patch.object(executor.os, "killpg", side_effect=AssertionError("duplicate signal")):
            replay = executor.cancel_harness_task(**arguments)
        self.assertFalse(replay["created"])
        self.assertFalse(replay["signal_sent"])
        self.assertEqual(harness_store.get_runtime_snapshot(self.task_id), after)
        self.assertEqual(self.budget_state(budget_id), budget_after)
        plan = runtime.preview_recovery_plan(self.task_id, ledger_root=self.fixture.ledger_root)
        self.assertNotEqual(plan["next_action"], "continue")
        with self.assertRaises(runtime.RecoveryPlanError):
            executor.start_harness_step(plan, idempotency_key="cancel-is-not-pause",
                research_inputs=self.inputs, ledger_root=self.fixture.ledger_root,
                run_to_preview=True)
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], process_count)
        self.assertEqual(harness_store.get_runtime_snapshot(self.task_id), after)
        self.assertEqual(path.read_bytes(), ledger_raw)
        self.assertEqual(self.records(), events)
        self.assertFalse(any(event["event"] == "author" for event in events))
        self.assert_child_isolated(pid)
        self.assertEqual(self.legacy_state(), legacy_before)
        self.assertFalse(list(settings.courses_dir.rglob("*.csl.json")))
        self.process_fixture.record_observation("worker-live-cancel", after,
            {path: ledger_raw}, events, budget_after=budget_after,
            replay_created=replay["created"], signal_after_revocation=True)
