"""Real worker processes, temporary SQLite and the hash-bound offline SDK fixture."""
from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import test_harness_startup

from app.core import harness_store
from app.core.config import settings
from app.services import executor
from app.services import harness_runtime as runtime

_MISSING_ROOT_BOOTSTRAP = """import os, runpy, sys
os.environ.pop('DATA_DIR')
sys.argv = ['app.job_runner', '--harness-step', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
            'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb']
runpy.run_module('app.job_runner', run_name='__main__')
"""


class HarnessWorkerProcessTests(unittest.TestCase):
    def record_observation(
        self, label: str, snapshot: dict[str, Any], ledgers: dict[Path, bytes],
        events: list[dict[str, Any]], **details: Any,
    ) -> None:
        """Retain actual fixture identities and hashes after TemporaryDirectory cleanup."""
        observation = {
            "schema_version": 1, "label": label,
            "task": {key: snapshot["task"].get(key) for key in (
                "task_id", "current_revision_id", "active_revision_id", "contract_hash",
                "owner_epoch", "owner_attempt_id", "status", "usage", "active_budget_run")},
            "work_items": [{key: item.get(key) for key in (
                "work_item_id", "kind", "status", "dependencies", "input_fingerprint",
                "candidate_hash", "accepted_hash", "gate_report_hash", "review_report_hash")}
                for item in snapshot["work_items"]],
            "attempts": [{key: item.get(key) for key in (
                "attempt_id", "task_id", "revision_id", "work_item_id", "budget_run_id",
                "owner_epoch", "pid", "status", "active_time_seconds", "usage_complete",
                "terminal")} for item in snapshot["attempts"]],
            "ledgers": [{"filename": path.name, "sha256": hashlib.sha256(raw).hexdigest(),
                         "data": json.loads(raw)} for path, raw in ledgers.items()],
            "protocol_events": events, "details": details,
        }
        path = self.guard().ROOT / f"observed-{label}.json"
        with path.open("x", encoding="utf-8") as stream:
            json.dump(observation, stream, ensure_ascii=False, indent=2)
            stream.write("\n")

    def guard(self) -> Any:
        guard = sys.modules.get("offline_guard")
        self.assertIsNotNone(guard, "Run genuine worker tests through run_guarded_tests.py")
        self.assertTrue(getattr(guard, "_installed", False))
        return guard

    def records(self, path: Path) -> list[dict[str, Any]]:
        return [json.loads(line) for line in path.read_text().splitlines()]

    def child_guard_records(self, pid: int) -> list[dict[str, Any]]:
        guard = self.guard()
        return self.records(guard.EVIDENCE / f"guard-{guard.ROOT.name}-{pid}.jsonl")

    def wait_worker(self, result: dict[str, Any]) -> dict[str, Any]:
        pid = result["attempt"]["pid"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                child, exit_status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                self.fail("Worker was reaped before its outcome could be verified")
            if child:
                self.assertEqual(os.waitstatus_to_exitcode(exit_status), 0,
                                 Path(result["log_path"]).read_text())
                attempt = harness_store.get_attempt_by_idempotency_key(
                    result["attempt"]["task_id"], result["attempt"]["idempotency_key"])
                self.assertEqual(attempt["status"], "succeeded")
                self.assertIn("HARNESS_STEP: succeeded", Path(result["log_path"]).read_text())
                return attempt
            time.sleep(0.02)
        os.killpg(pid, signal.SIGTERM)
        os.waitpid(pid, 0)
        self.fail("Worker did not terminate within its isolated fixture deadline")

    def test_actual_children_share_identity_and_replay_without_spawn(self) -> None:
        guard = self.guard()
        fixture = test_harness_startup.HarnessStartupTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        data_root = Path(fixture.temp.name)
        self.enterContext(patch.object(settings, "courses_dir", data_root / "courses"))
        started = fixture.start()
        task_id = started["task_id"]
        event_path = data_root / "worker-protocol.jsonl"
        worker_environment = guard.allow_harness_worker(task_id, data_root, event_path)
        self.enterContext(patch.dict(os.environ, worker_environment))
        inputs = {"topic": "离线纵向链路", "subtopic": "工具与终止条件",
                  "context": {"outline_topic": "离线纵向链路", "prerequisites": []}}
        original_plan = runtime.preview_recovery_plan(task_id, ledger_root=fixture.ledger_root)
        process_count = guard.COUNTS["guarded_harness_workers"]
        research = executor.start_harness_step(original_plan, idempotency_key="child-research",
            research_inputs=inputs, ledger_root=fixture.ledger_root)
        self.assertTrue(research["created"])
        first = self.wait_worker(research)
        replay = executor.start_harness_step(original_plan, idempotency_key="child-research",
            research_inputs=inputs, ledger_root=fixture.ledger_root)
        self.assertFalse(replay["created"])
        self.assertEqual(replay["attempt"], first)
        self.assertEqual(guard.COUNTS["guarded_harness_workers"], process_count + 1)

        plan = runtime.preview_recovery_plan(task_id, ledger_root=fixture.ledger_root)
        planned = executor.start_harness_step(plan, idempotency_key="child-plan",
            ledger_root=fixture.ledger_root)
        self.assertTrue(planned["created"])
        second = self.wait_worker(planned)
        replay = executor.start_harness_step(plan, idempotency_key="child-plan",
            ledger_root=fixture.ledger_root)
        self.assertFalse(replay["created"])
        self.assertEqual(replay["attempt"], second)
        self.assertEqual(guard.COUNTS["guarded_harness_workers"], process_count + 2)

        children = {first["pid"], second["pid"]}
        self.assertEqual(len(children), 2)
        self.assertNotIn(os.getpid(), children)
        self.assertEqual({first["task_id"], second["task_id"]}, {task_id})
        self.assertEqual({first["revision_id"], second["revision_id"]}, {started["revision_id"]})
        self.assertEqual(first["budget_run_id"], second["budget_run_id"])
        snapshot = harness_store.get_runtime_snapshot(task_id)
        self.assertEqual(len(snapshot["work_items"]), 7)
        accepted = [item for item in snapshot["work_items"] if item["kind"] in {"research", "plan"}]
        self.assertEqual(len(accepted), 2)
        for item in accepted:
            self.assertEqual(item["status"], "accepted")
            self.assertEqual(item["accepted_hash"], item["candidate_hash"])
            self.assertTrue(item["gate_report_hash"])
            self.assertTrue(item["review_report_hash"])
        sections = [item for item in snapshot["work_items"] if item["kind"] == "section"]
        self.assertEqual(len(sections), 3)
        self.assertTrue(all(item["status"] == "pending" for item in sections))
        events = self.records(event_path)
        self.assertEqual({event["pid"] for event in events}, children)
        self.assertEqual([event["operation"] for event in events if event["event"] == "author"],
            ["research:fetch_page"] * 6 + ["research:save_material_points"] * 2
            + ["plan:submit_plan"])
        reviewed = [event["claim_id"] for event in events if event["event"] == "review"]
        self.assertEqual(len({claim for claim in reviewed if claim.startswith("g")}), 24)
        self.assertIn("plan:coverage", reviewed)
        ledger = json.loads(next(fixture.ledger_root.rglob("*.json")).read_bytes())
        self.assertTrue(ledger["usage_complete"])
        self.assertGreater(ledger["active_time_seconds"], 0)
        self.assertEqual(sum(item["kind"] == "model" for item in ledger["attempts"]),
                         sum(event["event"] == "sdk_request" for event in events))
        self.assertEqual({item["execution"]["worker_attempt_id"] for item in ledger["attempts"]},
                         {first["attempt_id"], second["attempt_id"]})
        for pid in children:
            records = self.child_guard_records(pid)
            self.assertTrue(any(row["event"] == "guard_installed" for row in records))
            self.assertEqual(sum(event["event"] == "fixture_installed" and event["pid"] == pid
                                 for event in events), 1)
            # H3 derives one SDK client with max_retries=0 for every request;
            # those constructors must retain the same explicit MockTransport.
            self.assertEqual(sum(row["event"] == "sdk_mock_transport_fixtures"
                                 for row in records), 1 + sum(event["event"] == "sdk_request"
                                     and event["pid"] == pid for event in events))
            self.assertTrue(any(row["event"] == "sqlite_connections" for row in records))
            self.assertTrue(all(Path(row["path"]).is_relative_to(data_root)
                                for row in records if row["event"] == "sqlite_connections"))
            self.assertFalse(any(row["event"].endswith("attempts") for row in records))
        self.assertFalse(list(settings.courses_dir.glob("*.csl.json")))

    def test_missing_go_and_missing_explicit_root_exit_before_sqlite_or_sdk(self) -> None:
        guard = self.guard()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        journal = root / "worker-protocol.jsonl"
        environment = os.environ.copy()
        environment.update(guard.allow_harness_worker("a" * 32, root, journal))
        for name, suffix in {"DATA_DIR": "", "COURSES_DIR": "courses", "TRACES_DIR": "traces",
                             "KB_DIR": "kb", "HARNESS_LEDGER_ROOT": "harness-ledgers"}.items():
            environment[name] = str(root / suffix)
        with self.assertRaisesRegex(ValueError, "canonical temporary"):
            guard.allow_harness_worker("a" * 32, root / "..", journal)
        command = [sys.executable, "-u", "-m", "app.job_runner", "--harness-step",
                   "a" * 32, "b" * 32]
        process = subprocess.Popen(command, cwd=str(guard.REPO / "apps/api"), env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = process.communicate(b"", timeout=10)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn(b"missing or oversized Harness handoff", stdout + stderr)
        children = [process.pid]

        # The fixed diagnostic script removes one explicit root after the child
        # guard starts, then executes the actual production stdlib bootstrap.
        guard.allow_diagnostic_child(_MISSING_ROOT_BOOTSTRAP)
        process = subprocess.Popen([sys.executable, "-c", _MISSING_ROOT_BOOTSTRAP],
            cwd=str(guard.REPO / "apps/api"), env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = process.communicate(b"", timeout=10)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn(b"missing or unsafe explicit Harness worker root: DATA_DIR", stdout + stderr)
        children.append(process.pid)
        for pid in children:
            records = self.child_guard_records(pid)
            self.assertTrue(any(row["event"] == "guard_installed" for row in records))
            self.assertFalse(any(row["event"] in {"sqlite_connections", "memory_sqlite_connections",
                "sdk_mock_transport_fixtures", "sdk_loopback_fixtures", "provider_sdk_attempts"}
                for row in records))
            self.assertFalse(any(row["event"].endswith("attempts") for row in records))
        self.assertFalse(journal.exists())
        self.assertFalse((root / "classroom.db").exists())
