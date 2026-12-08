"""Server-owned activity samples survive a failed or delayed SQLite commit.

These settlement-only files confer no content or dispatch permission. Recovery
accepts only the original request/channel/process binding, never client totals.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from app.core import artifacts, harness_store
from app.core.trace import digest

POLICY = "durable-activity-final-v1"
PARTIAL_POLICY = "durable-activity-partial-v1"


def _path(request_id: str, name: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", request_id):
        raise harness_store.HarnessValidationError("invalid activity request identity")
    return artifacts.confined_path(
        harness_store._ARTIFACT_ROOT, f"cost-activity/{request_id}/{name}.json")


def _write_once(path: Path, payload: dict[str, Any]) -> None:
    with artifacts.artifact_lock(path):
        if path.is_file():
            if json.loads(path.read_text()) != payload:
                raise harness_store.HarnessConflict("durable activity evidence changed")
            return
        artifacts.atomic_json(path, payload, binding={}, expected_hash="missing")
        # Persist the rename as well as atomic_json's fsynced file contents.
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def start(
    request_id: str, *, scope_key: str, binding: dict[str, Any], channel_id: str,
    sequence: int, owner_boot: str, started: float, renewal_from: str | None = None,
) -> None:
    _write_once(_path(request_id, "start"), {
        "policy": POLICY, "request_id": request_id, "scope_key": scope_key,
        "binding": binding, "channel_id": channel_id, "sequence": sequence,
        "owner_boot": owner_boot, "started": started,
        "renewal_from": renewal_from,
    })


def _read(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise harness_store.HarnessConflict("durable activity evidence is not an object")
    return value


def _measurement(
    initial: dict[str, Any], *, started: float, ended: float, policy: str,
) -> dict[str, Any]:
    if (not math.isfinite(started) or not math.isfinite(ended) or ended < started
            or initial["started"] != started):
        raise harness_store.HarnessConflict("activity frozen interval changed")
    return {
        "policy": policy, "start_hash": digest(initial), "ended": ended,
        "cumulative_microseconds": int((ended - started) * 1_000_000),
    }


def _validate_measurement(
    initial: dict[str, Any], value: dict[str, Any], *, policy: str,
) -> None:
    started, ended = initial.get("started"), value.get("ended")
    if (value.get("policy") != policy or value.get("start_hash") != digest(initial)
            or type(started) is not float or type(ended) is not float
            or not math.isfinite(started) or not math.isfinite(ended) or ended < started
            or type(value.get("cumulative_microseconds")) is not int
            or value["cumulative_microseconds"] != int((ended - started) * 1_000_000)):
        raise harness_store.HarnessConflict("durable activity measurement changed")


def _latest_partial(request_id: str, initial: dict[str, Any]) -> dict[str, Any] | None:
    samples: list[tuple[int, Path]] = []
    for path in _path(request_id, "start").parent.glob("partial-*.json"):
        name = re.fullmatch(r"partial-(0|[1-9][0-9]*)\.json", path.name)
        if name is None:
            raise harness_store.HarnessConflict("invalid durable activity sample name")
        samples.append((int(name[1]), _path(request_id, path.stem)))
    if not samples:
        return None
    cumulative, path = max(samples)
    latest = _read(path)
    _validate_measurement(initial, latest, policy=PARTIAL_POLICY)
    if latest["cumulative_microseconds"] != cumulative:
        raise harness_store.HarnessConflict("durable activity sample identity changed")
    return latest  # Never fall back to a lower sample when the highest is corrupt.


def partial(request_id: str, *, started: float, ended: float) -> None:
    # One request-local lock orders all samples and the final across threads.
    with artifacts.artifact_lock(_path(request_id, "measurement")):
        initial = _read(_path(request_id, "start"))
        value = _measurement(initial, started=started, ended=ended, policy=PARTIAL_POLICY)
        latest = _latest_partial(request_id, initial)
        if (_path(request_id, "final").is_file()
                or (latest is not None and ended < latest["ended"])):
            raise harness_store.HarnessConflict("activity sample follows a later measurement")
        _write_once(_path(request_id, f"partial-{value['cumulative_microseconds']}"), value)


def finish(request_id: str, *, started: float, ended: float) -> int:
    with artifacts.artifact_lock(_path(request_id, "measurement")):
        initial = _read(_path(request_id, "start"))
        value = _measurement(initial, started=started, ended=ended, policy=POLICY)
        latest = _latest_partial(request_id, initial)
        if latest is not None and ended < latest["ended"]:
            raise harness_store.HarnessConflict("activity final precedes a durable sample")
        _write_once(_path(request_id, "final"), value)
        return int(value["cumulative_microseconds"])


def _bound_start(db: sqlite3.Connection, request: sqlite3.Row) -> dict[str, Any]:
    initial = _read(_path(request["request_id"], "start"))
    route = json.loads(request["route_json"])
    started = initial.get("started")
    if (initial.get("policy") != POLICY
            or initial.get("request_id") != request["request_id"]
            or initial.get("scope_key") != request["scope_key"]
            or initial.get("binding") != json.loads(request["binding_json"])
            or initial.get("channel_id") != request["logical_id"]
            or any(initial.get(k) != route.get(k) for k in (
                "channel_id", "sequence", "owner_boot", "renewal_from"))
            or not route.get("owner_boot") or type(started) is not float
            or not math.isfinite(started) or request["kind"] != "activity"
            or not request["dispatched_at"]):
        raise harness_store.HarnessConflict("durable activity start identity changed")
    # Renewals start at their pre-COMMIT boundary, recorded in the immutable
    # renewal receipt; initial slices start only after admission has committed.
    if initial.get("renewal_from") is not None:
        renewal = db.execute(
            "SELECT payload_json,payload_hash FROM cost_events WHERE event_key=? "
            "AND operation='activity_renewal' AND target=?",
            (f"activity-renew:{initial['renewal_from']}:{initial['sequence']}",
             initial["renewal_from"]),
        ).fetchall()
        if len(renewal) != 1:
            raise harness_store.HarnessConflict("activity renewal evidence missing")
        receipt = json.loads(renewal[0]["payload_json"])
        if (digest(receipt) != renewal[0]["payload_hash"]
                or receipt["receipt"]["request_id"] != request["request_id"]
                or receipt["receipt"]["started"] != started
                or receipt["intent"]["owner_boot"] != initial["owner_boot"]):
            raise harness_store.HarnessConflict("activity renewal start changed")
    return initial


def recover(db: sqlite3.Connection, request: sqlite3.Row) -> bool:
    """Only called by the trusted stopped-worker supervisor in its transaction."""
    from app.core import cost_store

    final_path = _path(request["request_id"], "final")
    if not final_path.is_file():
        return False
    initial = _bound_start(db, request)
    final = _read(final_path)
    _validate_measurement(initial, final, policy=POLICY)
    latest = _latest_partial(request["request_id"], initial)
    if latest is not None and (
        final["ended"] < latest["ended"]
        or final["cumulative_microseconds"] < latest["cumulative_microseconds"]
    ):
        raise harness_store.HarnessConflict("activity final precedes a durable sample")
    cost_store.activity_heartbeat(
        request["request_id"], cumulative=final["cumulative_microseconds"],
        final=True, connection=db,
    )
    cost_store._event(db, "durable-activity-final:" + request["request_id"],
                      request["request_id"], "durable_activity_final", {
                          "policy": POLICY, "start_hash": digest(initial),
                          "final_hash": digest(final), "original_periods": True,
                      })
    return True


def recover_partial(db: sqlite3.Connection, request: sqlite3.Row) -> bool:
    """Restore a trusted lower bound, retaining the independently unproved tail."""
    from app.core import cost_store

    if _path(request["request_id"], "final").is_file():
        return recover(db, request)  # A lower bound cannot downgrade complete evidence.
    if not _path(request["request_id"], "start").is_file():
        return False
    initial = _bound_start(db, request)
    latest = _latest_partial(request["request_id"], initial)
    if latest is None:
        return False
    return cost_store._recover_activity_partial(
        db, request["request_id"], cumulative=latest["cumulative_microseconds"],
        evidence={"policy": PARTIAL_POLICY, "start_hash": digest(initial),
                  "partial_hash": digest(latest), "original_periods": True},
    )
