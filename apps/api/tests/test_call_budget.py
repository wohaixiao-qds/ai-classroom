"""真实观测包装器的父账本、fallback、并发预占和超时线程上限。"""

from __future__ import annotations

import contextlib
import io
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
from anthropic import AuthenticationError

from app.core import call_budget, deadline, llm
from app.core.call_budget import BudgetExceeded, CallBudget
from app.core.config import settings


class CallBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "budget.json"
        self.budget = CallBudget(self.path)
        self.budget.data["limits"].update(final_calls=0, final_attempts=0, final_token_units=0)
        token = call_budget._CURRENT.set(self.budget)
        self.addCleanup(call_budget._CURRENT.reset, token)
        self.raw = MagicMock()
        self.raw.with_options.return_value = self.raw
        client = patch.object(llm, "_raw_client", return_value=self.raw)
        client.start()
        self.addCleanup(client.stop)

    def invoke(self) -> Any:
        with contextlib.redirect_stdout(io.StringIO()):
            return llm._ObservedClient().messages.create(model="fixture", max_tokens=30,
                messages=[{"role": "user", "content": "fixture"}])

    def test_fallback_is_two_attempts_for_one_logical_call(self) -> None:
        error = AuthenticationError("fixture", response=httpx.Response(401,
            request=httpx.Request("POST", "https://example.invalid")), body={})
        self.raw.messages.create.side_effect = [error, SimpleNamespace(
            usage=SimpleNamespace(input_tokens=9, output_tokens=2,
                cache_read_input_tokens=4, cache_creation_input_tokens=0))]
        with (patch.object(llm, "_using_backup", False),
              patch.object(settings, "zhipu_api_key_backup", "fixture"),
              patch.object(llm, "_switch_to_backup", return_value=True)):
            self.invoke()
        saved = CallBudget(self.path).snapshot()
        self.assertEqual(len(saved["logical_calls"]), 1)
        self.assertEqual(len(saved["attempts"]), 2)
        self.assertEqual([item["fallback"] for item in saved["attempts"]], [False, True])
        self.assertFalse(saved["usage_complete"])
        self.assertEqual(saved["attempts"][1]["usage"]["cache_read_input_tokens"], 4)
        self.assertIsNone(saved["attempts"][0]["usage"]["input_tokens"])

    def test_unknown_usage_keeps_reservation_and_is_not_zero(self) -> None:
        self.raw.messages.create.return_value = SimpleNamespace()
        self.invoke()
        item = self.budget.snapshot()["attempts"][0]
        self.assertFalse(item["usage_complete"])
        self.assertIsNone(item["usage"]["output_tokens"])
        self.assertGreater(item["reserved_units"], 30)

    def test_partial_error_preserves_known_cache_usage_and_unknown_reservation(self) -> None:
        error = llm.LLMResponseError("incomplete_stream", message=SimpleNamespace(
            usage=SimpleNamespace(input_tokens=2, output_tokens=1, cache_read_input_tokens=7)))
        self.raw.messages.create.side_effect = error
        with self.assertRaises(llm.LLMResponseError):
            self.invoke()
        item = self.budget.snapshot()["attempts"][0]
        self.assertEqual(item["usage"]["cache_read_input_tokens"], 7)
        self.assertIsNone(item["usage"]["cache_creation_input_tokens"])
        self.assertFalse(item["usage_complete"])
        self.assertGreater(item["reserved_units"], 30)

    def test_persisted_budget_cannot_be_refilled_on_resume(self) -> None:
        self.budget.data["limits"]["logical_calls"] = 1
        self.raw.messages.create.return_value = SimpleNamespace(usage=SimpleNamespace(
            input_tokens=1, output_tokens=1))
        self.invoke()
        resumed = CallBudget(self.path)
        with self.assertRaises(BudgetExceeded):
            resumed.logical()
        self.assertEqual(self.raw.messages.create.call_count, 1)

    def test_concurrent_attempt_reservations_do_not_overshoot(self) -> None:
        self.budget.data["limits"]["attempts"] = 2
        logical = self.budget.logical()

        def reserve() -> bool:
            try:
                self.budget.attempt(logical, {"max_tokens": 1})
                return True
            except BudgetExceeded:
                return False

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: reserve(), range(8)))
        self.assertEqual(sum(results), 2)
        self.assertEqual(len(self.budget.snapshot()["attempts"]), 2)

    def test_review_retry_pool_survives_reload(self) -> None:
        for _ in range(3):
            self.assertTrue(self.budget.retry_review())
        self.assertFalse(CallBudget(self.path).retry_review())

    def test_nonfinal_calls_cannot_spend_final_reserve(self) -> None:
        self.budget.data["limits"].update(logical_calls=2, final_calls=1)
        self.budget.logical()
        with self.assertRaises(BudgetExceeded):
            self.budget.logical()
        token = call_budget._FINAL.set(True)
        try:
            self.budget.logical()
        finally:
            call_budget._FINAL.reset(token)


class DeadlineBoundaryTests(unittest.TestCase):
    def test_deadline_workers_are_bounded_and_receive_context(self) -> None:
        variable: ContextVar[str] = ContextVar("fixture", default="missing")
        token = variable.set("copied")
        self.addCleanup(variable.reset, token)
        release = threading.Event()
        self.addCleanup(release.set)
        started: list[str] = []
        finished = threading.Barrier(3)

        def slow() -> str:
            started.append(variable.get())
            release.wait(2)
            finished.wait(timeout=2)
            return "late"

        with patch.object(deadline, "_WORKERS", threading.BoundedSemaphore(2)):
            for _ in range(3):
                with self.assertRaises(deadline.DeadlineExceeded):
                    deadline.call_before_deadline(slow, time.perf_counter() + 0.015)
            self.assertEqual(started, ["copied", "copied"])
            release.set()
            finished.wait(timeout=2)

