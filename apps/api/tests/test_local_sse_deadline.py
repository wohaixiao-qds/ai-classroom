"""本机慢HTTP/SSE真实SDK验证,不连接任何模型服务。"""

from __future__ import annotations

import contextlib
import io
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx
from anthropic import Anthropic

from app.core import call_budget, deadline, llm
from app.core.call_budget import CallBudget


class LocalSSEDeadlineTests(unittest.TestCase):
    def check_slow_stream(self, late_headers: bool) -> None:
        release = threading.Event()
        served = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                if late_headers:
                    release.wait(1)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.flush()
                    release.wait(1)
                    self.wfile.write(b"event: message_stop\ndata: {\"type\":\"message_stop\"}\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    served.set()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server_thread = threading.Thread(target=server.serve_forever,
                                         kwargs={"poll_interval": 0.01}, daemon=True)
        server_thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(release.set)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        budget = CallBudget(Path(temporary.name) / "ledger.json")
        token = call_budget._CURRENT.set(budget)
        self.addCleanup(call_budget._CURRENT.reset, token)
        client = Anthropic(api_key="fixture", base_url=f"http://127.0.0.1:{server.server_port}",
                           max_retries=0, http_client=httpx.Client(trust_env=False, timeout=2.0))
        self.addCleanup(client.close)
        workers = threading.BoundedSemaphore(1)
        with (patch.object(llm, "_raw_client", return_value=client),
              patch.object(deadline, "_WORKERS", workers),
              contextlib.redirect_stdout(io.StringIO())):
            started = time.perf_counter()
            with self.assertRaises(deadline.DeadlineExceeded):
                llm._ObservedClient().messages.create(model="fixture", max_tokens=16,
                    messages=[{"role": "user", "content": "fixture"}], collect_stream=True,
                    deadline=time.perf_counter() + 0.06)
            self.assertLess(time.perf_counter() - started, 0.6)
            release.set()
            self.assertTrue(served.wait(2))
            self.assertTrue(workers.acquire(timeout=2), "迟到连接未释放工作线程")
            workers.release()
        saved = CallBudget(budget.path).snapshot()
        self.assertEqual(len(saved["logical_calls"]), 1)
        self.assertEqual(len(saved["attempts"]), 1)
        self.assertEqual(saved["attempts"][0]["status"], "failed")
        self.assertFalse(saved["usage_complete"])
        self.assertIsNone(saved["attempts"][0]["usage"]["output_tokens"])

    def test_stalled_open_stream_is_closed_without_accepting_late_response(self) -> None:
        self.check_slow_stream(False)

    def test_stream_opened_after_deadline_is_closed_before_reading(self) -> None:
        self.check_slow_stream(True)
