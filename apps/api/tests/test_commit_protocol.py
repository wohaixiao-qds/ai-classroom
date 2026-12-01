"""隔离数据库、版本提交中断与执行代次边界。"""

from __future__ import annotations

import json
import selectors
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import catalog_store, job_store
from app.core.artifacts import atomic_json, file_hash
from app.core.job_progress import reset_job_context, set_job_context


class CommitProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        database = patch.object(catalog_store, "_DB", self.root / "catalog.db")
        database.start()
        self.addCleanup(database.stop)
        self.action = catalog_store.record_action("outline_prep", "fixture::lesson")
        self.binding = job_store.bind_material("outline_prep", "fixture::lesson", {})
        self.binding["action_id"] = self.action["id"]
        self.path = self.root / "lesson.plan.json"

    def test_database_failure_recovers_last_committed_plan(self) -> None:
        job_store.save_plan(self.binding, self.path, {"revision": 1})
        original = self.path.read_bytes()
        with catalog_store._conn() as connection:
            connection.execute("CREATE TRIGGER fail_plan BEFORE UPDATE OF plan_hash"
                               " ON job_bindings BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            job_store.save_plan(self.binding, self.path, {"revision": 2})
        self.assertEqual(json.loads(self.path.read_bytes())["revision"], 2)
        committed = job_store.get_binding("outline_prep", "fixture::lesson")
        assert committed is not None
        committed["action_id"] = self.action["id"]
        job_store.check_plan(committed, self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(file_hash(self.path), committed["plan_hash"])

    def test_unknown_external_change_cannot_be_reconciled(self) -> None:
        job_store.save_plan(self.binding, self.path, {"revision": 1})
        self.path.write_text('{"external":true}')
        committed = job_store.get_binding("outline_prep", "fixture::lesson")
        assert committed is not None
        with self.assertRaisesRegex(ValueError, "拒绝"):
            job_store.check_plan(committed, self.path)
        self.assertEqual(json.loads(self.path.read_bytes()), {"external": True})

    def test_first_commit_interruption_recovers_only_complete_known_version(self) -> None:
        with catalog_store._conn() as connection:
            connection.execute("CREATE TRIGGER fail_plan BEFORE UPDATE OF plan_hash"
                               " ON job_bindings BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            job_store.save_plan(self.binding, self.path, {"revision": 1})
        with catalog_store._conn() as connection:
            connection.execute("DROP TRIGGER fail_plan")
        binding = job_store.get_binding("outline_prep", "fixture::lesson")
        assert binding is not None
        binding["action_id"] = self.action["id"]
        self.assertIsNone(binding["plan_hash"])
        job_store.check_plan(binding, self.path)
        self.assertEqual(binding["plan_hash"], file_hash(self.path))
        self.path.write_text('{"external":true}')
        with self.assertRaisesRegex(ValueError, "拒绝"):
            job_store.check_plan(binding, self.path)

    def test_cancelled_and_superseded_actions_cannot_commit(self) -> None:
        atomic_json(self.path, {"revision": 1}, binding=self.binding)
        original = self.path.read_bytes()
        catalog_store.set_status("fixture::lesson", "cancelled", action_id=self.action["id"])
        for supersede in (False, True):
            if supersede:
                catalog_store.record_action("outline_prep", "fixture::lesson")
            with self.assertRaisesRegex(RuntimeError, "取消"):
                atomic_json(self.path, {"revision": 2}, binding=self.binding)
            self.assertEqual(self.path.read_bytes(), original)

    def test_context_guard_is_used_in_copied_worker(self) -> None:
        from contextvars import copy_context

        token = set_job_context("outline_prep", "fixture::lesson", self.action["id"])
        self.addCleanup(reset_job_context, token)
        context = copy_context()
        catalog_store.set_status("fixture::lesson", "cancelled", action_id=self.action["id"])
        errors = []

        def worker() -> None:
            try:
                atomic_json(self.path, {"revision": 2})
            except RuntimeError as error:
                errors.append(str(error))

        thread = threading.Thread(target=context.run, args=(worker,))
        thread.start()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertFalse(self.path.exists())

    def test_compare_and_swap_refuses_late_review(self) -> None:
        atomic_json(self.path, {"revision": 1})
        expected = file_hash(self.path)
        atomic_json(self.path, {"revision": 2})
        with self.assertRaisesRegex(ValueError, "版本冲突"):
            atomic_json(self.path, {"revision": "late"}, binding=self.binding,
                        expected_hash=expected)
        self.assertEqual(json.loads(self.path.read_bytes())["revision"], 2)

    def test_corrupt_immutable_version_is_not_overwritten(self) -> None:
        job_store.save_plan(self.binding, self.path, {"revision": 1})
        version = job_store._version_path(self.path, file_hash(self.path))
        version.write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "不可变"):
            job_store.save_plan(self.binding, self.path, {"revision": 2})
        self.assertEqual(json.loads(self.path.read_bytes())["revision"], 1)

    def test_sigterm_between_file_and_database_commit_is_recoverable(self) -> None:
        job_store.save_plan(self.binding, self.path, {"revision": 1})
        original = self.path.read_bytes()
        binding_path = self.root / "binding.json"
        binding_path.write_text(json.dumps(self.binding))
        script = """
import json, signal, sys
from pathlib import Path
from unittest.mock import patch
from app.core import artifacts, catalog_store, job_store
catalog_store._DB = Path(sys.argv[1])
binding = json.loads(Path(sys.argv[2]).read_bytes())
path = Path(sys.argv[3])
original = artifacts.atomic_bytes
def interrupted(target, data, **kwargs):
    original(target, data, **kwargs)
    if target == path:
        print('COMMIT_WINDOW', flush=True)
        signal.pause()
with patch.object(artifacts, 'atomic_bytes', side_effect=interrupted):
    job_store.save_plan(binding, path, {'revision': 2})
"""
        process = subprocess.Popen([sys.executable, "-c", script,
            str(self.root / "catalog.db"), str(binding_path), str(self.path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout=5), "子进程未到达提交窗口")
            self.assertEqual(process.stdout.readline().strip(), "COMMIT_WINDOW")
        process.terminate()
        process.communicate(timeout=3)
        self.assertEqual(process.returncode, -15)
        committed = job_store.get_binding("outline_prep", "fixture::lesson")
        assert committed is not None
        job_store.check_plan(committed, self.path)
        self.assertEqual(self.path.read_bytes(), original)
