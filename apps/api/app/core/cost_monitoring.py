"""Bounded process-local SQLite observations; alerts are initial, uncalibrated limits.

Observe the shared writer, including callers passing an existing connection to cost
operations. No metric write takes another SQLite lock. Restart resets observations;
the ledger and unknown-review state remain durable.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

LOGGER = logging.getLogger(__name__)
WINDOW_SECONDS = 300
_LOCK = threading.Lock()
_STARTED = datetime.now(UTC).isoformat()


@dataclass
class _Window:
    ordinal: int
    transactions: int = 0
    busy: int = 0
    failed: int = 0
    wait_above_100: int = 0
    wait_buckets: Counter[int] = field(default_factory=Counter)
    activity_slices: int = 0
    activity_heartbeats: int = 0

    def degraded(self) -> bool:
        return self.transactions >= 100 and (
            self.wait_above_100 / self.transactions > 0.05
            or self.busy / self.transactions > 0.01
        )

    def view(self, *, complete: bool) -> dict[str, Any]:
        target = math.ceil(self.transactions * 0.95)
        cumulative = 0
        p95 = None
        for bucket, count in sorted(self.wait_buckets.items()):
            cumulative += count
            if cumulative >= target:
                p95 = bucket
                break
        return {
            "window": self.ordinal,
            "complete": complete,
            "transactions": self.transactions,
            "busy": self.busy,
            "failed": self.failed,
            "busy_ratio": self.busy / self.transactions if self.transactions else None,
            "wait_p95_ms": p95,
            "wait_p95_censored": p95 == 10_001,
            "activity_slices": self.activity_slices,
            "activity_heartbeats": self.activity_heartbeats,
            "activity_writes_per_second": (
                (self.activity_slices + self.activity_heartbeats) / WINDOW_SECONDS
                if complete else None
            ),
            "degraded": self.degraded(),
        }


_CURRENT = _Window(int(time.monotonic() // WINDOW_SECONDS))
_COMPLETED: list[_Window] = []
_ALERT = False


def _advance() -> None:
    global _CURRENT, _ALERT
    ordinal = int(time.monotonic() // WINDOW_SECONDS)
    if ordinal == _CURRENT.ordinal:
        return
    gap = ordinal - _CURRENT.ordinal
    if gap == 1:
        _COMPLETED.append(_CURRENT)
    else:
        # No traffic in the omitted windows; they break consecutive-window alerts.
        _COMPLETED[:] = [_Window(ordinal - 2), _Window(ordinal - 1)]
    del _COMPLETED[:-2]
    _CURRENT = _Window(ordinal)
    alert = len(_COMPLETED) == 2 and all(window.degraded() for window in _COMPLETED)
    if alert and not _ALERT:
        LOGGER.warning("cost_sqlite_alert initial_uncalibrated=true windows=%s", [
            window.view(complete=True) for window in _COMPLETED
        ])
    _ALERT = alert


def observe_transaction(*, wait_ms: float, hold_ms: float, outcome: str) -> None:
    with _LOCK:
        _advance()
        _CURRENT.transactions += 1
        _CURRENT.busy += outcome == "busy"
        _CURRENT.failed += outcome not in {"ok", "busy"}
        _CURRENT.wait_above_100 += wait_ms > 100
        _CURRENT.wait_buckets[min(10_001, math.ceil(max(0, wait_ms)))] += 1
    if outcome != "ok":
        LOGGER.warning(
            "cost_sqlite_transaction outcome=%s wait_ms=%.3f hold_ms=%.3f retries=0",
            outcome, wait_ms, hold_ms,
        )


def observe_activity(*, heartbeat: bool = False) -> None:
    with _LOCK:
        _advance()
        if heartbeat:
            _CURRENT.activity_heartbeats += 1
        else:
            _CURRENT.activity_slices += 1


def snapshot() -> dict[str, Any]:
    with _LOCK:
        _advance()
        return {
            "source": "shared_writer_since_process_start",
            "started_at": _STARTED,
            "threshold_status": "initial_uncalibrated",
            "window_seconds": WINDOW_SECONDS,
            "minimum_transactions": 100,
            "wait_p95_threshold_ms": 100,
            "busy_ratio_threshold": 0.01,
            "consecutive_windows": 2,
            "alert": _ALERT,
            "windows": [window.view(complete=True) for window in _COMPLETED]
            + [_CURRENT.view(complete=False)],
        }
