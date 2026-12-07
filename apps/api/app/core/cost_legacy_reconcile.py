"""Append evidence-bound corrections to imported legacy sources.

Only the server's exact locked original ledger is observed. The API accepts no
usage, dates, arbitrary file paths or asserted provider evidence. Finite original
request estimates may be retained; absent bounds/periods stay blocked. Original
source/import receipts and their original-period charges remain immutable.
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from typing import Any, cast

from app.core import cost_legacy as legacy
from app.core import cost_store
from app.core import harness_store as store
from app.core.trace import digest

_OPERATION = "legacy_source_reconciliation"
_PREFIX = "legacy-reconcile:"
_RETAINABLE = {"model_requests", "tool_requests"}
_VALUE_PENDING = {
    "legacy_value_unknown",
    "legacy_tool_externality_unproven",
    "legacy_price_unproven",
    "legacy_activity_tail_unbounded",
    "legacy_period_unproven",
}


def _original(db: sqlite3.Connection, task_id: str, source_key: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{64}", source_key):
        raise store.HarnessValidationError("exact legacy source key required")
    original = legacy._event_payload(db, "legacy-source:" + source_key)
    if original is None or original["source"].get("task_id") != task_id:
        raise store.HarnessNotFound("imported legacy source not found for this Task")
    return original


def effective_sources(
    db: sqlite3.Connection,
    originals: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Read latest immutable correction in bounded SQL batches, without N+1 reads."""
    result = {
        key: copy.deepcopy(value) | {"evidence": {}, "latest_reconciliation_id": None}
        for key, value in originals.items()
    }
    keys = list(originals)
    for offset in range(0, len(keys), 200):
        batch = keys[offset : offset + 200]
        rows = db.execute(
            "SELECT event_key,payload_json,payload_hash FROM cost_events "
            "WHERE operation=? AND json_extract(payload_json,'$.source_key') IN ("
            + ",".join("?" for _ in batch)
            + ") ORDER BY rowid DESC",
            (_OPERATION, *batch),
        ).fetchall()
        seen: set[str] = set()
        for row in rows:
            payload = json.loads(row["payload_json"])
            if digest(payload) != row["payload_hash"]:
                raise store.HarnessValidationError("legacy reconciliation hash mismatch")
            key = payload["source_key"]
            if key in seen:
                continue
            seen.add(key)
            state = payload["state"]
            original = originals[key]
            if (
                payload["original_hash"] != digest(original)
                or payload["receipt"]["after_hash"] != digest(state)
                or any(
                    state["source"].get(name) != original["source"].get(name)
                    for name in ("source_key", "task_id", "budget_run_id", "kind", "original_id",
                                 "source_kind", "scope_key", "session_id", "request_id")
                )
            ):
                raise store.HarnessValidationError("legacy correction lost original source binding")
            result[key] = state
    return result


def _state(db: sqlite3.Connection, original: dict[str, Any]) -> dict[str, Any]:
    key = str(original["source"]["source_key"])
    return effective_sources(db, {key: original})[key]


def observation_accepted(
    original: dict[str, Any],
    state: dict[str, Any],
    observed: dict[str, Any],
    dimension: str,
) -> bool:
    # A retained original proof remains valid. Every changed observation must be
    # explicitly selected in an immutable correction; untouched dimensions do not inherit it.
    return bool(
        original["source"] == observed
        or state.get("evidence", {}).get(dimension) == digest(observed)
    )


def changed_dimensions(
    db: sqlite3.Connection,
    original: dict[str, Any],
    observed: dict[str, Any],
) -> list[str]:
    state = _state(db, original)
    return sorted(
        dimension
        for dimension in original["source"]["dimensions"].keys() | observed["dimensions"].keys()
        if not observation_accepted(original, state, observed, dimension)
    )


def pending_is_resolved(
    pending: dict[str, Any],
    *,
    original: dict[str, Any],
    state: dict[str, Any],
    observed: dict[str, Any] | None,
    dimension: str,
) -> bool:
    reason = pending["reason_code"]
    if reason == "legacy_source_changed_needs_reconciliation":
        return observed is not None and observation_accepted(original, state, observed, dimension)
    if reason in _VALUE_PENDING:
        # The canonical state/projection scan independently checks actual amount
        # and every applicable account. Do not resurrect a stale pending receipt.
        return True
    return False


def _latest_import(db: sqlite3.Connection, task_id: str) -> tuple[str, dict[str, Any]]:
    row = db.execute(
        "SELECT event_key FROM cost_events WHERE operation=? AND target=? "
        "ORDER BY rowid DESC LIMIT 1",
        (legacy._IMPORT_RECEIPT, "task:" + task_id),
    ).fetchone()
    if row is None:
        raise store.HarnessNotFound("import this Task's server legacy preview first")
    key = str(row["event_key"])
    payload = legacy._event_payload(db, key)
    if payload is None:
        raise store.HarnessNotFound("legacy import receipt missing")
    return key, payload


def _observed(snapshot: dict[str, Any], source_key: str) -> dict[str, Any] | None:
    return next(
        (source for source in snapshot["sources"] if source["source_key"] == source_key), None
    )


def _same_periods(before: dict[str, Any], observed: dict[str, Any], *, add: bool) -> bool:
    if any(observed["periods"].get(cycle) != period for cycle, period in before["periods"].items()):
        return False
    return add or observed["periods"] == before["periods"]


def _options(
    original: dict[str, Any],
    state: dict[str, Any],
    observed: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if observed is None:
        return []
    current = state["source"]
    can_observe: list[str] = []
    can_retain: list[str] = []
    if _same_periods(current, observed, add=True):
        for dimension, value in observed["dimensions"].items():
            amount, status = value["amount"], value["status"]
            before = current["dimensions"].get(dimension, {})
            prior = before.get("amount")
            if (
                amount is not None
                and (prior is None or amount >= prior)
                and not (before.get("status") == "confirmed" and status != "confirmed")
                and (
                    not observation_accepted(original, state, observed, dimension)
                    or value != before
                    or current["periods"] != observed["periods"]
                )
            ):
                can_observe.append(dimension)
    if _same_periods(current, observed, add=False):
        for dimension in _RETAINABLE & original["source"]["dimensions"].keys():
            first = original["source"]["dimensions"][dimension]
            before = current["dimensions"].get(dimension, {})
            value = observed["dimensions"].get(dimension)
            if (
                first == {"amount": 1, "status": "estimated"}
                and before == first
                and value is not None
                and (value["amount"] is None or value["amount"] <= 1)
                and not observation_accepted(original, state, observed, dimension)
            ):
                can_retain.append(dimension)
    result: list[dict[str, Any]] = []
    if can_observe:
        result.append(
            {
                "action": "server_observation",
                "dimensions": sorted(can_observe),
                "description": "采纳服务端锁定原账本重读的完整值；既有数额不降低，原周期不移动",
            }
        )
    if can_retain:
        result.append(
            {
                "action": "keep_estimate",
                "dimensions": sorted(can_retain),
                "description": "保留原先每次请求一次的保守估计；不清除无上界值或未证明的原周期",
            }
        )
    return result


def _projection_views(
    db: sqlite3.Connection,
    projections: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    ids = sorted({str(item["account_id"]) for item in projections})
    if not ids:
        return []
    accounts = {
        row["account_id"]: row
        for row in db.execute(
            "SELECT * FROM cost_accounts WHERE account_id IN (" + ",".join("?" for _ in ids) + ")",
            ids,
        )
    }
    if set(accounts) != set(ids):
        raise store.HarnessValidationError("legacy projection account missing")
    return [
        {
            **item,
            **{
                name: accounts[item["account_id"]][name]
                for name in ("level", "period_start", "period_end")
            },
        }
        for item in projections
    ]


def _version(
    state: dict[str, Any], snapshot: dict[str, Any], observed: dict[str, Any] | None
) -> str:
    return digest(
        {"state": state, "observation": observed, "preview_hash": snapshot["preview_hash"]}
    )


def _view(
    db: sqlite3.Connection,
    original: dict[str, Any],
    state: dict[str, Any],
    snapshot: dict[str, Any],
    projections: list[dict[str, Any]],
) -> dict[str, Any]:
    source = state["source"]
    key = source["source_key"]
    observed = _observed(snapshot, key)
    pending: list[dict[str, Any]] = []
    for dimension, value in source["dimensions"].items():
        if value["amount"] is None:
            pending.append(
                {
                    "source_key": key,
                    "dimension": dimension,
                    "reason_code": value.get("reason_code", "legacy_value_unknown"),
                }
            )
        if snapshot["cycle"] not in source["periods"]:
            pending.append(
                {"source_key": key, "dimension": dimension, "reason_code": "legacy_period_unproven"}
            )
    if observed is None:
        pending.append({"source_key": key, "reason_code": "legacy_current_source_unavailable"})
    else:
        changed = sorted(
            dim
            for dim in source["dimensions"].keys() | observed["dimensions"].keys()
            if not observation_accepted(original, state, observed, dim)
        )
        if changed:
            pending.append(
                {
                    "source_key": key,
                    "dimensions": changed,
                    "reason_code": "legacy_source_changed_needs_reconciliation",
                }
            )
    pending += [
        item
        for item in snapshot["blockers"]
        if (
            item.get("budget_run_id") in (None, source["budget_run_id"])
            and item.get("source_key") in (None, key)
        )
    ]
    return {
        "source_key": key,
        "version_hash": _version(state, snapshot, observed),
        "original": original["source"],
        "effective": source,
        "observed": observed,
        "projections": projections,
        "options": _options(original, state, observed),
        "blockers": pending,
        "latest_reconciliation_id": state["latest_reconciliation_id"],
    }


def sources(task_id: str, *, limit: int = 50, after_source_key: str = "") -> dict[str, Any]:
    if not 1 <= limit <= 100 or (
        after_source_key and not re.fullmatch(r"[0-9a-f]{64}", after_source_key)
    ):
        raise store.HarnessValidationError("legacy source page requires bounded limit/exact cursor")
    with store._read_connection() as db:
        _, imported = _latest_import(db, task_id)
    with (
        legacy._frozen_snapshot(task_id, imported["intent"]["cycle"]) as snapshot,
        store._read_connection() as db,
    ):
        db.execute("BEGIN")
        legacy._require_database_snapshot(db, snapshot)
        receipt_key, imported = _latest_import(db, task_id)
        if imported["intent"]["cycle"] != snapshot["cycle"]:
            raise store.HarnessConflict("legacy import cycle changed; refresh")
        rows = db.execute(
            "SELECT event_key FROM cost_events WHERE operation=? AND target=? "
            "AND json_extract(payload_json,'$.source.source_key')>? "
            "ORDER BY json_extract(payload_json,'$.source.source_key') LIMIT ?",
            (legacy._IMPORT_SOURCE, "task:" + task_id, after_source_key, limit + 1),
        ).fetchall()
        originals = {}
        for row in rows[:limit]:
            original = legacy._event_payload(db, row["event_key"])
            if original is None:
                raise store.HarnessValidationError("legacy source disappeared")
            originals[original["source"]["source_key"]] = original
        states = effective_sources(db, originals)
        projection_views = _projection_views(
            db, [p for state in states.values() for p in state["projections"]]
        )
        grouped = {
            key: projection_views[start : start + len(states[key]["projections"])]
            for key, start in _projection_offsets(states)
        }
        return {
            "task_id": task_id,
            "cycle": snapshot["cycle"],
            "preview_hash": snapshot["preview_hash"],
            "import_receipt_key": receipt_key,
            "import_receipt_hash": digest(imported),
            "items": [
                _view(db, original, states[key], snapshot, grouped[key])
                for key, original in originals.items()
            ],
            "next_source_key": list(originals)[-1] if len(rows) > limit else None,
        }


def _projection_offsets(states: dict[str, dict[str, Any]]) -> list[tuple[str, int]]:
    result = []
    offset = 0
    for key, state in states.items():
        result.append((key, offset))
        offset += len(state["projections"])
    return result


def _project(
    db: sqlite3.Connection,
    *,
    scope_key: str,
    source: dict[str, Any],
    cycle: str,
    previous: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    accounts = [
        legacy._historical_account(
            db,
            level="scope",
            subject=scope_key,
            cycle="lifetime",
            period=source["periods"]["lifetime"],
        )
    ]
    if cycle in source["periods"]:
        accounts += [
            legacy._historical_account(
                db, level=level, subject=subject, cycle=cycle, period=source["periods"][cycle]
            )
            for level, subject in (("deployment", "local"), ("user", "self"))
        ]
    desired = [
        {
            "account_id": account,
            "dimension": dimension,
            "amount": value["amount"],
            "status": value["status"],
        }
        for account in accounts
        for dimension, value in sorted(source["dimensions"].items())
        if value["amount"] is not None
    ]
    old = {(p["account_id"], p["dimension"], p["status"]): p["amount"] for p in previous}
    new = {(p["account_id"], p["dimension"], p["status"]): p["amount"] for p in desired}
    if any(account not in accounts for account, _, _ in old):
        raise store.HarnessValidationError("legacy reconciliation cannot move original periods")
    changed: set[str] = set()
    for account, dimension, status in old.keys() | new.keys():
        if status not in {"confirmed", "estimated"}:
            raise store.HarnessValidationError("invalid legacy projection status")
        key = account, dimension, status
        delta = new.get(key, 0) - old.get(key, 0)
        if not delta:
            continue
        db.execute(
            "INSERT OR IGNORE INTO cost_balances(account_id,dimension) VALUES(?,?)",
            (account, dimension),
        )
        updated = db.execute(
            f"UPDATE cost_balances SET {status}={status}+? "
            f"WHERE account_id=? AND dimension=? AND {status}+?>=0",
            (delta, account, dimension, delta),
        )
        if updated.rowcount != 1:
            raise store.HarnessConflict("legacy source projection changed before correction")
        changed.add(account)
    for account in changed:
        db.execute("UPDATE cost_accounts SET version=version+1 WHERE account_id=?", (account,))
    return desired


def _result(payload: dict[str, Any], *, created: bool) -> dict[str, Any]:
    result = cast(dict[str, Any], payload["receipt"])
    return result | {"receipt_hash": digest(result), "created": created}


def receipt(task_id: str, reconciliation_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{64}", reconciliation_id):
        raise store.HarnessValidationError("exact legacy reconciliation id required")
    with store._read_connection() as db:
        payload = legacy._event_payload(db, _PREFIX + reconciliation_id)
    if payload is None or payload["receipt"]["task_id"] != task_id:
        raise store.HarnessNotFound("legacy reconciliation receipt not found for this Task")
    return _result(payload, created=False)


def reconcile(
    task_id: str,
    source_key: str,
    *,
    expected_version_hash: str,
    expected_preview_hash: str,
    action: str,
    dimensions: list[str],
    reason: str,
    idempotency_key: str,
) -> dict[str, Any]:
    if (
        not reason.strip()
        or not idempotency_key.strip()
        or not dimensions
        or len(set(dimensions)) != len(dimensions)
        or len(dimensions) > 8
        or not set(dimensions) <= cost_store.DIMENSIONS
        or action not in {"server_observation", "keep_estimate"}
    ):
        raise store.HarnessValidationError(
            "explicit legacy correction action/dimensions/reason/key required"
        )
    selected = sorted(dimensions)
    intent = {
        "task_id": task_id,
        "source_key": source_key,
        "expected_version_hash": expected_version_hash,
        "expected_preview_hash": expected_preview_hash,
        "action": action,
        "dimensions": selected,
        "reason": reason,
        "actor": "self",
    }
    reconciliation_id = digest([task_id, source_key, idempotency_key])
    event_key = _PREFIX + reconciliation_id
    with store._read_connection() as db:
        replay = legacy._event_payload(db, event_key)
        if replay is not None:
            if replay["intent"] != intent:
                raise store.HarnessConflict("legacy correction key reused with another intent")
            return _result(replay, created=False)
        _, imported = _latest_import(db, task_id)
    with (
        legacy._frozen_snapshot(task_id, imported["intent"]["cycle"]) as snapshot,
        cost_store.transaction("legacy_source_reconciliation") as db,
    ):
        replay = legacy._event_payload(db, event_key)
        if replay is not None:
            if replay["intent"] != intent:
                raise store.HarnessConflict("legacy correction key reused with another intent")
            return _result(replay, created=False)
        legacy._require_database_snapshot(db, snapshot)
        if snapshot["preview_hash"] != expected_preview_hash:
            raise store.HarnessConflict("legacy evidence changed; refresh source list")
        if any(
            item["reason_code"]
            in {"legacy_owner_active", "legacy_worker_still_running", "legacy_upper_cycle_mismatch"}
            for item in snapshot["blockers"]
        ):
            raise store.HarnessConflict(
                "legacy source requires idle Task and compatible upper cycle"
            )
        original = _original(db, task_id, source_key)
        before = _state(db, original)
        observed = _observed(snapshot, source_key)
        if _version(before, snapshot, observed) != expected_version_hash:
            raise store.HarnessConflict("legacy source correction lost version compare-and-swap")
        options = _options(original, before, observed)
        permitted: list[str] = next(
            (item["dimensions"] for item in options if item["action"] == action), []
        )
        if observed is None or not set(selected) <= set(permitted):
            raise store.HarnessValidationError(
                "selected legacy dimensions lack server evidence/conservative bound"
            )
        after = copy.deepcopy(before)
        after["latest_reconciliation_id"] = reconciliation_id
        for dimension in selected:
            if action == "server_observation":
                after["source"]["dimensions"][dimension] = copy.deepcopy(
                    observed["dimensions"][dimension]
                )
            after["evidence"][dimension] = digest(observed)
        if action == "server_observation":
            after["source"]["periods"] = copy.deepcopy(observed["periods"])
            after["source"]["record_hash"] = observed["record_hash"]
        scope_key = "task:" + task_id
        after["projections"] = _project(
            db,
            scope_key=scope_key,
            source=after["source"],
            cycle=snapshot["cycle"],
            previous=before["projections"],
        )
        result = {
            "reconciliation_id": reconciliation_id,
            "task_id": task_id,
            "scope_key": scope_key,
            "source_key": source_key,
            "action": action,
            "dimensions": selected,
            "reason": reason,
            "actor": "self",
            "created_at": store._now(),
            "before_hash": digest(before),
            "after_hash": digest(after),
            "source": after["source"],
            "projections": _projection_views(db, after["projections"]),
        }
        cost_store._event(
            db,
            event_key,
            scope_key,
            _OPERATION,
            {
                "original_hash": digest(original),
                "source_key": source_key,
                "intent": intent,
                "state": after,
                "receipt": result,
            },
        )
        cost_store.invalidate(scope_key, db)
        return result | {"receipt_hash": digest(result), "created": True}
