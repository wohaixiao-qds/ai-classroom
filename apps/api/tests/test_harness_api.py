"""H6 HTTP behavior against real temporary Store, workers and SDK protocol fixtures."""
from __future__ import annotations

import hashlib
import json
import os
import signal
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

import test_harness_startup
import test_harness_worker_process
import test_harness_worker_recovery
from fastapi.testclient import TestClient

from app.core import harness_store, trace
from app.core.config import settings
from app.core.trace import digest
from app.main import app
from app.services.course_reader import load_course_bytes

PREFIX = "/api/v1/harness"


class HarnessAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_harness_startup.HarnessStartupTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = Path(self.fixture.temp.name)
        self.enterContext(patch.object(settings, "courses_dir", self.root / "courses"))
        self.process_fixture = test_harness_worker_process.HarnessWorkerProcessTests()
        self.guard = self.process_fixture.guard()
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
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

    def confirmation(self, *, contract: dict[str, Any] | None = None,
                     key: str = "http-contract-start") -> dict[str, Any]:
        draft = contract or self.fixture.contract.model_dump(mode="json")
        reviewed = self.client.post(f"{PREFIX}/contracts/preview", json=draft)
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertIsNone(reviewed.json()["contract"]["approval"])
        return {"contract": reviewed.json()["contract"],
                "expected_contract_hash": reviewed.json()["contract_hash"],
                "confirmed": True, "confirmed_by": "http-fixture-learner",
                "reason": "explicit isolated HTTP contract confirmation",
                "idempotency_key": key}

    def test_partial_research_trace_is_readable_without_inventing_zero_cost(self) -> None:
        with patch.object(settings, "traces_dir", self.root / "partial-traces"):
            run = trace.TraceRun("research", topic="HTTP incremental trace fixture")
            partial = {"generation_s": 1.2, "tool_s": 0.3,
                       "generation_usage": {"input_tokens": 21, "output_tokens": 27}}
            run.update(research_cost=partial)
            running = self.client.get("/api/v1/eval/traces")
            self.assertEqual(running.status_code, 200, running.text)
            cost = running.json()["research"][0]["research_cost"]
            self.assertEqual(cost["generation_usage"], partial["generation_usage"])
            for field in ("review_s", "review_usage", "total_usage"):
                self.assertIsNone(cost[field])
            run.finish("failed", error="bounded fixture interruption")
            failed = self.client.get("/api/v1/eval/traces")
            self.assertEqual(failed.status_code, 200, failed.text)
            self.assertEqual(failed.json()["research"][0]["research_cost"], cost)
            complete = partial | {"review_s": 0.5,
                                  "review_usage": {"input_tokens": 10, "output_tokens": 5},
                                  "total_usage": {"input_tokens": 31, "output_tokens": 32}}
            trace.TraceRun("research").finish("succeeded", research_cost=complete)
            response = self.client.get("/api/v1/eval/traces")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["research"][0]["research_cost"], complete)

    def create(self) -> tuple[str, dict[str, Any]]:
        request = self.confirmation() | {"project_key": "http-fixture-project"}
        response = self.client.post(f"{PREFIX}/tasks", json=request)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["created"])
        return response.json()["task_id"], request

    def detail(self, task_id: str) -> dict[str, Any]:
        response = self.client.get(f"{PREFIX}/tasks/{task_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def register(self, task_id: str) -> Path:
        events = self.root / f"api-worker-{task_id}.jsonl"
        environment = self.guard.allow_harness_worker(task_id, self.root, events)
        self.enterContext(patch.dict(os.environ, environment))
        return events

    def js_roundtrip(self, value: Any) -> Any:
        """Mirror JSON.parse/stringify: JavaScript serializes 0.0 as 0."""
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, dict):
            return {key: self.js_roundtrip(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.js_roundtrip(item) for item in value]
        return value

    def dispatch(self, task_id: str, *, key: str = "http-continue",
                 fault: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
        request = {"plan": self.js_roundtrip(self.detail(task_id)["plan"]), "idempotency_key": key}
        with patch.dict(os.environ, {"H5_OFFLINE_WORKER_FAULT": fault}):
            response = self.client.post(f"{PREFIX}/tasks/{task_id}/continue", json=request)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["created"])
        snapshot = harness_store.get_runtime_snapshot(task_id)
        attempts = [row for row in snapshot["attempts"] if row["pid"] is not None
                    and row["revision_id"] == snapshot["task"]["current_revision_id"]]
        self.assertTrue(attempts)
        attempt = attempts[0]
        self.unreaped.add(attempt["pid"])
        return request, attempt

    def wait_exit(self, attempt: dict[str, Any], *, successful: bool = True) -> None:
        pid = attempt["pid"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                self.unreaped.discard(pid)
                code = os.waitstatus_to_exitcode(status)
                if successful:
                    log = settings.data_dir / "harness-logs" / attempt["task_id"]
                    self.assertEqual(code, 0, [p.read_text() for p in log.glob("*.log")])
                else:
                    self.assertNotEqual(code, 0)
                return
            time.sleep(0.02)
        self.fail("HTTP-dispatched worker did not exit within the bounded fixture deadline")

    def wait_ready(self, events: Path, attempt: dict[str, Any]) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            records = [json.loads(row) for row in events.read_bytes().splitlines(keepends=True)
                       if row.endswith(b"\n")] if events.exists() else []
            if any(row["event"] == "fault_ready" and row["pid"] == attempt["pid"]
                   for row in records):
                return
            time.sleep(0.02)
        self.fail("HTTP worker did not reach its durable protocol fault boundary")

    def assert_error(self, response: Any, code: int, stable: str | None = None) -> None:
        self.assertEqual(response.status_code, code, response.text)
        if stable:
            self.assertEqual(response.json()["detail"]["code"], stable)
        for forbidden in ("owner_token", "Traceback", "offline-no-credential", "harness-artifacts"):
            self.assertNotIn(forbidden, response.text)

    def test_contract_validation_idempotency_and_side_effect_free_views(self) -> None:
        self.assertEqual(self.client.get(f"{PREFIX}/tasks").json(), [])
        request = self.confirmation() | {"project_key": "http-fixture-project"}
        for field, value in (("confirmed", False), ("confirmed_by", "")):
            self.assert_error(self.client.post(f"{PREFIX}/tasks",
                                              json=request | {field: value}), 422)
        missing = {key: value for key, value in request.items() if key != "confirmed"}
        self.assert_error(self.client.post(f"{PREFIX}/tasks", json=missing), 422)
        self.assert_error(self.client.post(f"{PREFIX}/tasks",
                                          json=request | {"confirmed": "true"}), 422)
        self.assert_error(self.client.post(f"{PREFIX}/tasks", json=request | {
            "expected_contract_hash": "0" * 64}), 409, "contract_hash_mismatch")
        self.assertEqual(self.client.get(f"{PREFIX}/tasks").json(), [])
        created = self.client.post(f"{PREFIX}/tasks", json=request)
        self.assertEqual(created.status_code, 200, created.text)
        task_id = created.json()["task_id"]
        replay = self.client.post(f"{PREFIX}/tasks", json=request)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertFalse(replay.json()["created"])
        self.assertEqual(replay.json()["task_id"], task_id)
        changed = request | {"reason": "different authorization cannot reuse original key"}
        self.assert_error(self.client.post(f"{PREFIX}/tasks", json=changed), 409, "state_conflict")
        before = self.fixture.db_path.read_bytes()
        count = self.guard.COUNTS["guarded_harness_workers"]
        detail = self.detail(task_id)
        listed = self.client.get(f"{PREFIX}/tasks").json()
        plan = self.client.get(f"{PREFIX}/tasks/{task_id}/recovery-plan").json()
        self.assertEqual(plan, detail["plan"])
        self.assertEqual(plan["plan_hash"], digest({k: v for k, v in plan.items()
                                                   if k != "plan_hash"}))
        self.assertEqual(listed[0]["task_id"], task_id)
        self.assertIn("continue", detail["capabilities"])
        self.assertEqual(detail["resources"]["task_authorized_seconds"], 2700)
        self.assertEqual(detail["resources"]["remaining_active_seconds"], 2700)
        self.assertIsNone(detail["preview"])
        self.assertIsNone(detail["task"]["active_revision_id"])
        for forbidden in ("owner_token", "owner_attempt_id", "log_path", "envelope",
                          "contract_json", "source_snapshots", "harness-artifacts"):
            self.assertNotIn(forbidden, json.dumps(detail))
        self.assertEqual(self.fixture.db_path.read_bytes(), before)
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], count)
        self.assert_error(self.client.get(f"{PREFIX}/tasks/{task_id}/preview"), 409)
        self.assert_error(self.client.get(f"{PREFIX}/tasks/missing"), 404, "harness_not_found")
        self.assert_error(self.client.get(f"{PREFIX}/tasks?limit=201"), 422)

    def test_uninitialized_database_reads_do_not_migrate_or_create_files(self) -> None:
        empty_db = self.root / "uninitialized.db"
        with patch.object(harness_store, "_DB", empty_db):
            self.assertEqual(self.client.get(f"{PREFIX}/tasks").json(), [])
            self.assertFalse(empty_db.exists())
            self.assert_error(self.client.get(f"{PREFIX}/tasks/missing"), 404)
            self.assertFalse(empty_db.exists())
        with sqlite3.connect(empty_db) as connection:
            connection.execute("CREATE TABLE sentinel (value INTEGER)")
            connection.execute("INSERT INTO sentinel VALUES (7)")
        before = empty_db.read_bytes()
        with patch.object(harness_store, "_DB", empty_db):
            self.assertEqual(self.client.get(f"{PREFIX}/tasks").json(), [])
            self.assert_error(self.client.get(f"{PREFIX}/tasks/missing"), 404)
            request = self.confirmation() | {"project_key": "http-fixture-project"}
            self.assert_error(self.client.post(f"{PREFIX}/tasks", json=request), 404)
        self.assertEqual(empty_db.read_bytes(), before)

    def test_concurrent_task_creation_uses_one_authorization_and_no_worker(self) -> None:
        request = self.confirmation() | {"project_key": "http-concurrent-project"}
        count = self.guard.COUNTS["guarded_harness_workers"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: self.client.post(f"{PREFIX}/tasks", json=request),
                                      range(2)))
        self.assertEqual([row.status_code for row in responses], [200, 200])
        self.assertEqual(sum(row.json()["created"] for row in responses), 1)
        self.assertEqual(len({row.json()["task_id"] for row in responses}), 1)
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], count)
        self.assertEqual(len(self.client.get(f"{PREFIX}/tasks").json()), 1)

    def test_new_revision_requires_new_complete_contract_and_stale_plan_blocks(self) -> None:
        task_id, request = self.create()
        original = self.detail(task_id)
        unchanged = {key: value for key, value in request.items() if key != "project_key"}
        unchanged.update({"plan": original["plan"], "idempotency_key": "same-contract-revision"})
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/new-revision",
                                          json=unchanged), 409)
        draft = dict(request["contract"])
        draft.update({"version": 2, "goal": request["contract"]["goal"] + " 并解释恢复边界"})
        revised = self.confirmation(contract=draft, key="explicit-new-revision")
        revised["plan"] = self.js_roundtrip(original["plan"])
        response = self.client.post(f"{PREFIX}/tasks/{task_id}/new-revision", json=revised)
        self.assertEqual(response.status_code, 200, response.text)
        replay = self.client.post(f"{PREFIX}/tasks/{task_id}/new-revision", json=revised)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertFalse(replay.json()["created"])
        current = self.detail(task_id)
        self.assertEqual(current["task"]["revision_no"], 2)
        self.assertEqual(current["contract"]["version"], 2)
        self.assertNotEqual(current["task"]["revision_id"], original["task"]["revision_id"])
        count = self.guard.COUNTS["guarded_harness_workers"]
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/continue", json={
            "plan": original["plan"], "idempotency_key": "stale-continuation"}), 409, "stale_plan")
        wrong_task = dict(current["plan"]) | {"task_id": "different-task"}
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/continue", json={
            "plan": wrong_task, "idempotency_key": "wrong-task"}), 409, "task_plan_mismatch")
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], count)
        with harness_store._read_connection() as connection:
            revisions = connection.execute("SELECT COUNT(*) FROM harness_revisions").fetchone()[0]
            work_items = connection.execute("SELECT COUNT(*) FROM harness_work_items").fetchone()[0]
            self.assertEqual(revisions, 2)
            self.assertEqual(work_items, 4)

    def test_actual_http_worker_preview_rejection_confirmation_and_active_isolation(self) -> None:
        task_id, request = self.create()
        events = self.register(task_id)
        count = self.guard.COUNTS["guarded_harness_workers"]
        dispatch, attempt = self.dispatch(task_id)
        self.wait_exit(attempt)
        preview_detail = self.detail(task_id)
        self.assertEqual(preview_detail["task"]["status"], "ready_to_preview")
        self.assertEqual(len(preview_detail["work_items"]), 7)
        self.assertTrue(all(row["status"] == "accepted" for row in preview_detail["work_items"]))
        replay = self.client.post(f"{PREFIX}/tasks/{task_id}/continue", json=dispatch)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertFalse(replay.json()["created"])
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], count + 1)
        raw = self.client.get(preview_detail["preview"]["url"])
        self.assertEqual(raw.status_code, 200, raw.text)
        self.assertEqual(raw.headers["cache-control"], "no-store")
        candidate_hash = hashlib.sha256(raw.content).hexdigest()
        self.assertEqual(candidate_hash, preview_detail["preview"]["candidate_hash"])
        self.assertEqual(raw.json()["id"], preview_detail["task"]["revision_id"])
        self.assertIsNone(preview_detail["task"]["active_revision_id"])
        before_events = events.read_bytes()
        decision = {"expected_revision_id": preview_detail["preview"]["revision_id"],
            "expected_owner_epoch": preview_detail["preview"]["owner_epoch"],
            "expected_candidate_hash": candidate_hash, "decided_by": "http-fixture-learner",
            "reason": "explicit preview decision", "idempotency_key": "reject-exact-preview",
            "decision": "rejected"}
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/preview-decision", json={
            **decision, "expected_candidate_hash": "0" * 64}), 409)
        rejected = self.client.post(f"{PREFIX}/tasks/{task_id}/preview-decision", json=decision)
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertIsNone(self.detail(task_id)["task"]["active_revision_id"])
        replay = self.client.post(f"{PREFIX}/tasks/{task_id}/preview-decision", json=decision)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertFalse(replay.json()["created"])
        confirm = decision | {"decision": "confirmed", "idempotency_key": "confirm-exact-preview"}
        confirmed = self.client.post(f"{PREFIX}/tasks/{task_id}/preview-decision", json=confirm)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        repeated = self.client.post(f"{PREFIX}/tasks/{task_id}/preview-decision", json=confirm)
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertFalse(repeated.json()["created"])
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/preview-decision", json={
            **confirm, "reason": "different confirmation audit reason"}), 409)
        with harness_store._read_connection() as connection:
            recorded = connection.execute(
                "SELECT reason FROM harness_preview_decisions "
                "WHERE task_id=? AND idempotency_key=?",
                (task_id, confirm["idempotency_key"]),
            ).fetchone()
        self.assertEqual(recorded["reason"], confirm["reason"])
        delivered = self.detail(task_id)
        self.assertEqual(delivered["task"]["status"], "delivered")
        active_id = delivered["task"]["active_revision_id"]
        self.assertEqual(active_id, raw.json()["id"])
        self.assertEqual(load_course_bytes(active_id), raw.content)
        self.assertEqual(self.client.get(f"/api/v1/courses/{active_id}").content, raw.content)
        self.assertEqual(events.read_bytes(), before_events)
        draft = dict(request["contract"]) | {"version": 2,
            "goal": request["contract"]["goal"] + " 并比较恢复限制"}
        revision = self.confirmation(contract=draft, key="after-delivery-revision")
        revision["plan"] = delivered["plan"]
        response = self.client.post(f"{PREFIX}/tasks/{task_id}/new-revision", json=revision)
        self.assertEqual(response.status_code, 200, response.text)
        preparing = self.detail(task_id)
        self.assertEqual(preparing["task"]["active_revision_id"], active_id)
        self.assertNotEqual(preparing["task"]["revision_id"], active_id)
        self.assertIsNone(preparing["preview"])
        self.assertEqual(load_course_bytes(active_id), raw.content)
        self.assertEqual(self.client.get(f"/api/v1/courses/{active_id}").content, raw.content)
        _second_dispatch, second_attempt = self.dispatch(task_id, key="second-http-revision")
        self.wait_exit(second_attempt)
        second = self.detail(task_id)
        second_candidate = self.client.get(second["preview"]["url"])
        self.assertEqual(second_candidate.status_code, 200, second_candidate.text)
        self.assertEqual(second["task"]["active_revision_id"], active_id)
        second_rejection = decision | {
            "expected_revision_id": second["preview"]["revision_id"],
            "expected_owner_epoch": second["preview"]["owner_epoch"],
            "expected_candidate_hash": second["preview"]["candidate_hash"],
            "idempotency_key": "reject-second-http-revision"}
        rejected = self.client.post(f"{PREFIX}/tasks/{task_id}/preview-decision",
                                    json=second_rejection)
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(self.detail(task_id)["task"]["active_revision_id"], active_id)
        self.assertEqual(self.client.get(f"/api/v1/courses/{active_id}").content, raw.content)
        self.assert_error(self.client.get(
            f"/api/v1/courses/{second['task']['revision_id']}"), 409)

    def test_concurrent_continue_live_cancel_and_replay_do_not_double_spawn(self) -> None:
        task_id, _ = self.create()
        events = self.register(task_id)
        request = {"plan": self.detail(task_id)["plan"], "idempotency_key": "parallel-continue"}
        count = self.guard.COUNTS["guarded_harness_workers"]
        with patch.dict(os.environ, {"H5_OFFLINE_WORKER_FAULT": "request_started"}):
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(lambda _: self.client.post(
                    f"{PREFIX}/tasks/{task_id}/continue", json=request), range(2)))
        self.assertTrue(all(row.status_code in {200, 409} for row in responses),
                        [row.text for row in responses])
        self.assertEqual(sum(row.status_code == 200 and row.json()["created"]
                             for row in responses), 1)
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], count + 1)
        attempt = harness_store.get_runtime_snapshot(task_id)["attempts"][0]
        self.unreaped.add(attempt["pid"])
        self.wait_ready(events, attempt)
        running = self.detail(task_id)
        self.assertEqual(running["task"]["status"], "running")
        self.assertNotIn("continue", running["capabilities"])
        self.assertNotIn("new_budget", running["capabilities"])
        self.assertNotIn("new_revision", running["capabilities"])
        replay = self.client.post(f"{PREFIX}/tasks/{task_id}/continue", json=request)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertFalse(replay.json()["created"])
        cancel = {"expected_revision_id": running["task"]["revision_id"],
                  "expected_owner_epoch": running["plan"]["expected_owner_epoch"]}
        cancelled = self.client.post(f"{PREFIX}/tasks/{task_id}/cancel", json=cancel)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.wait_exit(attempt, successful=False)
        repeated = self.client.post(f"{PREFIX}/tasks/{task_id}/cancel", json=cancel)
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertFalse(repeated.json()["created"])
        stopped = self.detail(task_id)
        self.assertEqual(stopped["task"]["status"], "cancelled")
        self.assertEqual(stopped["stop_code"], "user_cancelled")
        self.assertNotIn("continue", stopped["capabilities"])
        self.assertNotIn("new_budget", stopped["capabilities"])
        self.assertTrue(stopped["resources"]["usage_unknown"])
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], count + 1)

    def test_killed_unclosed_phase_stays_inspect_and_cannot_buy_past_unknown(self) -> None:
        task_id, request = self.create()
        events = self.register(task_id)
        _dispatch, attempt = self.dispatch(task_id, fault="request_started")
        self.wait_ready(events, attempt)
        os.killpg(attempt["pid"], signal.SIGKILL)
        self.wait_exit(attempt, successful=False)
        before = harness_store.get_runtime_snapshot(task_id)
        ledgers = {path: path.read_bytes() for path in self.fixture.ledger_root.rglob("*.json")}
        detail = self.detail(task_id)
        self.assertEqual(detail["plan"]["status"], "inspect_required")
        self.assertTrue(detail["resources"]["usage_unknown"])
        self.assertFalse(detail["resources"]["balance_verified"])
        self.assertGreater(detail["resources"]["reserved_active_seconds"], 0)
        for operation in ("continue", "new_budget", "new_revision"):
            self.assertNotIn(operation, detail["capabilities"])
        reconcile = {"attempt_id": attempt["attempt_id"],
                     "expected_owner_epoch": attempt["owner_epoch"]}
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/reconcile",
                                          json=reconcile), 409)
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/continue", json={
            "plan": detail["plan"], "idempotency_key": "cannot-continue-unknown"}), 409)
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/new-budget", json={
            "plan": detail["plan"], "idempotency_key": "cannot-add-around-unknown",
            "confirmed": True, "authorized_by": "http-fixture-learner", "reason": "not authorized",
            "active_time_increment_seconds": 300}), 409)
        draft = dict(request["contract"]) | {"version": 2,
            "goal": request["contract"]["goal"] + " 增加说明"}
        revision = self.confirmation(contract=draft, key="cannot-rebuild-around-unknown")
        revision["plan"] = detail["plan"]
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{task_id}/new-revision",
                                          json=revision), 409)
        self.assertEqual(harness_store.get_runtime_snapshot(task_id), before)
        for path, raw in ledgers.items():
            self.assertEqual(path.read_bytes(), raw)

    def test_closed_phase_reconciliation_is_explicit_and_keeps_accepted_section(self) -> None:
        recovery = test_harness_worker_recovery.HarnessWorkerRecoveryTests()
        self.addCleanup(recovery.doCleanups)
        recovery.setUp()
        recovery.finish(recovery.dispatch("http-reconcile-research"))
        recovery.finish(recovery.dispatch("http-reconcile-plan"))
        result = recovery.dispatch("http-closed-section", fault="root_phase_closed")
        recovery.wait_ready(result, "root_phase_closed")
        work = harness_store.get_work_item(result["attempt"]["work_item_id"])
        self.assertEqual(work["status"], "accepted")
        candidate = harness_store._ARTIFACT_ROOT / work["accepted_ref"]
        candidate_raw = candidate.read_bytes()
        recovery.kill(result)
        task_id = recovery.task_id
        before = harness_store.get_runtime_snapshot(task_id)
        ledger_path = recovery.ledger_path()
        ledger_raw = ledger_path.read_bytes()
        view = self.detail(task_id)
        self.assertIn("reconcile", view["capabilities"])
        self.assertNotIn("continue", view["capabilities"])
        self.assertEqual(harness_store.get_runtime_snapshot(task_id), before)
        request = view["reconcile_attempt"]
        response = self.client.post(f"{PREFIX}/tasks/{task_id}/reconcile", json=request)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["created"])
        after = harness_store.get_runtime_snapshot(task_id)
        repeated = self.client.post(f"{PREFIX}/tasks/{task_id}/reconcile", json=request)
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertFalse(repeated.json()["created"])
        self.assertEqual(harness_store.get_runtime_snapshot(task_id), after)
        self.assertEqual(ledger_path.read_bytes(), ledger_raw)
        self.assertEqual(candidate.read_bytes(), candidate_raw)
        self.assertEqual(harness_store.get_work_item(work["work_item_id"]), work)
        current = self.detail(task_id)
        self.assertIn("continue", current["capabilities"])
        self.assertEqual(current["resources"]["current_budget_run_id"],
                         before["task"]["active_budget_run"]["budget_run_id"])
        self.assertGreater(current["resources"]["task_used_seconds"],
                           view["resources"]["task_used_seconds"])

    def test_exhausted_worker_budget_can_only_add_explicit_increment_without_reset(self) -> None:
        # Reuse the H5 real research/late-response fixture to reach actual
        # exhaustion; only this test's explicit temporary authorization is 1s.
        recovery = test_harness_worker_recovery.HarnessWorkerRecoveryTests()
        self.addCleanup(recovery.doCleanups)
        recovery.setUp()
        recovery.finish(recovery.dispatch("http-budget-research"))
        harness_store.authorize_budget_run(task_id=recovery.task_id,
            authorized_by="fixture-learner", authorization_reason="bounded HTTP fixture",
            active_time_increment_seconds=1, idempotency_key="http-budget-one-second")
        late = recovery.dispatch("http-budget-plan-late", fault="request_late")
        self.unreaped.add(late["attempt"]["pid"])
        self.wait_exit(late["attempt"], successful=False)
        recovery.unreaped.discard(late["attempt"]["pid"])
        detail = self.detail(recovery.task_id)
        self.assertEqual(detail["plan"]["status"], "budget_exhausted")
        self.assertIn("new_budget", detail["capabilities"])
        self.assertNotIn("continue", detail["capabilities"])
        old_raw = {path: path.read_bytes() for path in recovery.fixture.ledger_root.rglob("*.json")}
        locals_before = {path: path.read_bytes() for path in recovery.root.rglob("*.json")
                         if b'"harness_scope"' in path.read_bytes()}
        self.assertTrue(locals_before)
        body = {"plan": self.js_roundtrip(detail["plan"]),
            "idempotency_key": "http-explicit-budget",
            "authorized_by": "http-fixture-learner", "reason": "explicit extra active seconds",
            "confirmed": True, "active_time_increment_seconds": 300}
        count = self.guard.COUNTS["guarded_harness_workers"]
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{recovery.task_id}/continue", json={
            "plan": detail["plan"], "idempotency_key": "cannot-implicitly-add"}), 409)
        added = self.client.post(f"{PREFIX}/tasks/{recovery.task_id}/new-budget", json=body)
        self.assertEqual(added.status_code, 200, added.text)
        replay = self.client.post(f"{PREFIX}/tasks/{recovery.task_id}/new-budget", json=body)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertFalse(replay.json()["created"])
        self.assert_error(self.client.post(f"{PREFIX}/tasks/{recovery.task_id}/new-budget", json={
            **body, "active_time_increment_seconds": 301}), 409)
        current = self.detail(recovery.task_id)
        self.assertEqual(current["resources"]["task_authorized_seconds"], 3001)
        self.assertEqual(current["resources"]["task_used_seconds"],
                         detail["resources"]["task_used_seconds"])
        self.assertEqual(len(current["resources"]["budgets"]), 3)
        self.assertTrue(current["resources"]["usage_unknown"])
        self.assertIn("continue", current["capabilities"])
        self.assertEqual(self.guard.COUNTS["guarded_harness_workers"], count)
        for path, raw in {**old_raw, **locals_before}.items():
            self.assertEqual(path.read_bytes(), raw)

