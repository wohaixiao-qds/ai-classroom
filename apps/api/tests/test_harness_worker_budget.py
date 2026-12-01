"""A real worker exhausts a temporary BudgetRun before an explicit addition."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import test_harness_worker_recovery

from app.agent.prep import FINALIZE_RESERVE_SECONDS
from app.core import harness_store
from app.services import executor
from app.services import harness_runtime as runtime


class HarnessWorkerBudgetTests(unittest.TestCase):
    def test_deadline_then_explicit_budget_preserves_unknown_and_local_counters(self) -> None:
        fixture = test_harness_worker_recovery.HarnessWorkerRecoveryTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        research = fixture.finish(fixture.dispatch("budget-research"))
        # Authorize a deliberately small test run through the real Store. The
        # production initial contract remains 2700 seconds. The worker must
        # consume this second run itself; no counters/accepted states are forged.
        short = harness_store.authorize_budget_run(task_id=fixture.task_id,
            authorized_by="fixture-learner", authorization_reason="bounded deadline fixture",
            active_time_increment_seconds=1, idempotency_key="one-second-fixture")
        result = fixture.dispatch("plan-exhausts-short-budget", fault="request_late")
        pid = result["attempt"]["pid"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                fixture.unreaped.discard(pid)
                self.assertNotEqual(os.waitstatus_to_exitcode(status), 0)
                break
            time.sleep(0.02)
        else:
            self.fail("Late protocol response did not stop the bounded worker")
        snapshot = harness_store.get_runtime_snapshot(fixture.task_id)
        stopped = harness_store.get_attempt(result["attempt"]["attempt_id"])
        self.assertEqual(stopped["status"], "blocked")
        self.assertFalse(stopped["usage_complete"])
        self.assertEqual(stopped["budget_run_id"], short["budget_run_id"])
        self.assertGreaterEqual(stopped["active_time_seconds"], 1)
        self.assertIsNone(snapshot["task"]["owner_attempt_id"])
        self.assertEqual(snapshot["task"]["status"], "blocked")
        research_work = next(w for w in snapshot["work_items"] if w["kind"] == "research")
        self.assertEqual(research_work["status"], "accepted")
        old_ledgers = {path: path.read_bytes()
                       for path in fixture.fixture.ledger_root.rglob("*.json")}
        self.assertEqual(len(old_ledgers), 2)
        local_paths = list(fixture.root.rglob("*.budget.json"))
        if not local_paths:
            local_paths = [p for p in fixture.root.rglob("*.json")
                           if isinstance(v := json.loads(p.read_bytes()), dict)
                           and "harness_scope" in v and "root_run" in v]
        self.assertEqual(len(local_paths), 1)
        local_path = local_paths[0]
        local_before = json.loads(local_path.read_bytes())
        self.assertEqual(len(local_before["attempts"]), 1)
        self.assertFalse(local_before["attempts"][0]["usage_complete"])

        exhausted = runtime.preview_recovery_plan(fixture.task_id,
            ledger_root=fixture.fixture.ledger_root)
        self.assertEqual(exhausted["status"], "budget_exhausted")
        process_count = fixture.guard.COUNTS["guarded_harness_workers"]
        with self.assertRaises(runtime.RecoveryPlanError):
            executor.start_harness_step(exhausted, idempotency_key="no-implicit-addition",
                ledger_root=fixture.fixture.ledger_root, run_to_preview=True)
        self.assertEqual(fixture.guard.COUNTS["guarded_harness_workers"], process_count)
        authorization: dict[str, Any] = {"authorized_by": "fixture-learner",
            "authorization_reason": "explicit isolated addition",
            "active_time_increment_seconds": 300,
            "idempotency_key": "explicit-extra-budget", "ledger_root": fixture.fixture.ledger_root}
        added = runtime.authorize_new_budget_from_plan(exhausted, **authorization)
        replay = runtime.authorize_new_budget_from_plan(exhausted, **authorization)
        self.assertTrue(added["created"])
        self.assertFalse(replay["created"])
        self.assertEqual(added["budget_run_id"], replay["budget_run_id"])
        with self.assertRaises(harness_store.HarnessConflict):
            runtime.authorize_new_budget_from_plan(exhausted,
                **{**authorization, "active_time_increment_seconds": 301})
        self.assertEqual(json.loads(local_path.read_bytes()), local_before)
        for path, contents in old_ledgers.items():
            self.assertEqual(path.read_bytes(), contents)

        fresh = runtime.preview_recovery_plan(fixture.task_id,
            ledger_root=fixture.fixture.ledger_root)
        self.assertEqual(fresh["status"], "ready_to_continue")
        with patch.dict(os.environ, {"H5_OFFLINE_WORKER_FAULT": ""}):
            continued = executor.start_harness_step(fresh, idempotency_key="continue-with-addition",
                ledger_root=fixture.fixture.ledger_root, run_to_preview=True)
        pid = continued["attempt"]["pid"]
        fixture.unreaped.add(pid)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                fixture.unreaped.discard(pid)
                self.assertEqual(os.waitstatus_to_exitcode(status), 0,
                                 {"log": Path(continued["log_path"]).read_text(),
                                  "attempts": [{k: a.get(k) for k in
                                      ("status", "work_item_id", "terminal")}
                                      for a in harness_store.get_runtime_snapshot(
                                          fixture.task_id)["attempts"]],
                                  "local_budget": json.loads(local_path.read_bytes()),
                                  "protocol_events": fixture.records()[-8:]})
                break
            time.sleep(0.02)
        else:
            self.fail("Explicitly continued worker did not reach preview")
        final = harness_store.get_runtime_snapshot(fixture.task_id)
        self.assertEqual(final["task"]["status"], "ready_to_preview")
        self.assertTrue(all(w["status"] == "accepted" for w in final["work_items"]))
        plan_work = next(w for w in final["work_items"] if w["kind"] == "plan")
        checkpoint = harness_store.read_latest_checkpoint(plan_work["work_item_id"])
        assert checkpoint is not None
        allocations = checkpoint["envelope"]["state"]["runtime"]["section_budgets"]
        self.assertEqual(set(allocations), {"s1", "s2", "s3"})
        self.assertTrue(all(0 < item["seconds"] < FINALIZE_RESERVE_SECONDS
                            for item in allocations.values()))
        current_research = next(w for w in final["work_items"] if w["kind"] == "research")
        self.assertEqual(current_research["accepted_hash"], research_work["accepted_hash"])
        self.assertEqual(current_research["accepted_ref"], research_work["accepted_ref"])
        self.assertEqual(final["task"]["active_budget_run"]["budget_run_id"],
                         added["budget_run_id"])
        local_after = json.loads(local_path.read_bytes())
        self.assertEqual(local_after["root_run"], local_before["root_run"])
        self.assertEqual(local_after["limits"], local_before["limits"])
        self.assertEqual(local_after["attempts"][0], local_before["attempts"][0])
        self.assertGreater(len(local_after["attempts"]), len(local_before["attempts"]))
        self.assertFalse(local_after["usage_complete"])
        for path, contents in old_ledgers.items():
            self.assertEqual(path.read_bytes(), contents)
        records = fixture.records()
        self.assertEqual(sum(e["event"] == "author" and e["pid"] == pid
                             and e["operation"] == "plan:submit_plan"
                             for e in records), 1)
        self.assertEqual(sum(e["event"] == "source_fetch" for e in records), 6)
        self.assertEqual(research["revision_id"], final["task"]["current_revision_id"])
        fixture.process_fixture.record_observation("worker-explicit-budget", final,
            {path: path.read_bytes() for path in fixture.fixture.ledger_root.rglob("*.json")},
            records, old_plan=exhausted, new_budget_run_id=added["budget_run_id"],
            local_budget_before=local_before, local_budget_after=local_after,
            replay_created=replay["created"], section_allocations=allocations)
