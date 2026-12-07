"""Observe pre-cost outline requests without inventing a Harness Task or timestamps.

Only the recorded SDK intervals are known. A separate request-level unknown keeps
unmeasured context/parse/commit work visible under the unified activity policy.
Import is an explicit, hash-bound accounting action; it never grants or enables.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core import cost_legacy as legacy
from app.core import cost_store
from app.core import harness_store as store
from app.core.trace import digest

VERSION = "native-outline-import-v1"


def _utc_second(value: Any) -> datetime | None:
    # These two columns are SQLite CURRENT_TIMESTAMP, whose documented clock is UTC.
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value
    ):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def _closed_request(request: dict[str, Any]) -> bool:
    return (request["status"] == "succeeded" and not request["pending"]
        and [a["number"] for a in request["attempts"]] in ([1], [1, 2])
        and all(a["payload"].get("status") == "finished"
                and legacy._micros(a["payload"].get("active_seconds")) is not None
                for a in request["attempts"]))


def requests(db: sqlite3.Connection, cycle: str, *, session_id: str | None = None
             ) -> list[dict[str, Any]]:
    """DB-only discovery, also safe inside the admission writer transaction."""
    query = (
        "SELECT m.request_id,m.session_id,m.status,s.created_at,s.pending,c.confirmed_at,"
        "a.number,a.payload FROM outline_intent_messages m "
        "JOIN outline_intent_sessions s ON s.session_id=m.session_id "
        "LEFT JOIN outline_intent_attempts a ON a.request_id=m.request_id "
        "LEFT JOIN outline_intent_confirmations c ON c.session_id=s.session_id "
        "WHERE NOT EXISTS(SELECT 1 FROM cost_operations o "
        "WHERE o.scope_key='conversation:outline:'||s.session_id "
        "AND o.invocation_key=m.request_id AND o.operation='outline_positioning')"
    )
    values: tuple[str, ...] = ()
    if session_id is not None:
        query += " AND m.session_id=?"
        values = (session_id,)
    query += " ORDER BY m.session_id,m.request_id,a.number"
    result: dict[str, dict[str, Any]] = {}
    for row in db.execute(query, values):
        request = result.get(row["request_id"])
        if request is None:
            request = {"session_id": row["session_id"], "request_id": row["request_id"],
                       "scope_key": "conversation:outline:" + row["session_id"],
                       "status": row["status"], "pending": row["pending"] == row["request_id"],
                       "created_at": row["created_at"], "confirmed_at": row["confirmed_at"],
                       "attempts": []}
            result[row["request_id"]] = request
        if row["number"] is None:
            continue  # Local work may have failed before any provider attempt.
        payload = json.loads(row["payload"])
        if not isinstance(payload, dict) or payload.get("number") != row["number"]:
            raise store.HarnessValidationError("native legacy attempt identity mismatch")
        request["attempts"].append({"number": row["number"], "payload": payload})
    for request in result.values():
        start, end = _utc_second(request["created_at"]), _utc_second(request["confirmed_at"])
        # Evidence identity is independent of the importing account's cycle.
        # Day imports must also satisfy the scope's lifetime coverage guard;
        # the preview separately binds the original-period proof and cycle.
        request["evidence_hash"] = digest(request)
        # Confirmation freezes messages, but cancellation/deadline can leave a
        # background tail. Only a normally closed request gets its session bound.
        request["periods"] = legacy._periods(
            start, end + timedelta(seconds=1) if end and _closed_request(request) else None,
            cycle, end_inclusive=False)
    return list(result.values())


def _source(request: dict[str, Any], kind: str, identity: str,
            dimensions: dict[str, Any], raw: Any) -> dict[str, Any]:
    return {"source_key": digest([VERSION, request["session_id"], request["request_id"],
                                  kind, identity]),
            "source_kind": "outline_positioning", "scope_key": request["scope_key"],
            "session_id": request["session_id"], "request_id": request["request_id"],
            "kind": kind, "original_id": identity, "record_hash": digest(raw),
            "dimensions": dimensions, "periods": request["periods"]}


def _sources(request: dict[str, Any]) -> list[dict[str, Any]]:
    sources = []
    for attempt in request["attempts"]:
        payload = attempt["payload"]
        finished = payload.get("status") == "finished"
        policy = payload.get("policy", {})
        one_send = (isinstance(policy, dict) and policy.get("sdk_retries") == 0
                    and policy.get("application_backup") == "disabled"
                    and policy.get("cross_channel_fallback") == "disabled")
        dimensions = {"model_requests": legacy._dimension(
            1 if one_send else None, status="confirmed" if finished else "estimated",
            reason="legacy_provider_attempt_bound_unproven"),
            "active_microseconds": legacy._dimension(
                legacy._micros(payload.get("active_seconds"))
                if payload.get("status") in {"finished", "failed"} else None,
                reason="legacy_activity_tail_unbounded"),
            "cash_micros": legacy._dimension(None, reason="legacy_price_unproven")}
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        for old, new in legacy._USAGE.items():
            amount = usage.get(old)
            dimensions[new] = legacy._dimension(
                amount if type(amount) is int and amount >= 0 else None)
        sources.append(_source(request, "provider_attempt", str(attempt["number"]),
                               dimensions, payload))
    # Exactly one remainder per original request, regardless of attempt count.
    sources.append(_source(request, "unmeasured_operation_activity", "remainder",
        {"active_microseconds": legacy._dimension(
            None, reason="legacy_operation_activity_unmeasured")},
        {"activity_coverage": "sdk_call_intervals_only",
         "request_evidence_hash": request["evidence_hash"]}))
    return sources


def _activity_envelope(db: sqlite3.Connection, session_id: str,
                       observed: list[dict[str, Any]], recorded: int) -> dict[str, Any]:
    """Offer a group bound, never a measured value or automatic reconciliation.

    A normal confirmed session serializes its requests and has no business tail
    after finish. Cancel/restart/deadline paths do not provide this guarantee.
    The whole wall interval is used once for the session, not once per request.
    """
    messages = [dict(row) for row in db.execute(
        "SELECT request_id,status,error FROM outline_intent_messages "
        "WHERE session_id=? ORDER BY request_id", (session_id,))]
    session = db.execute(
        "SELECT s.created_at,s.pending,c.confirmed_at FROM outline_intent_sessions s "
        "LEFT JOIN outline_intent_confirmations c ON c.session_id=s.session_id "
        "WHERE s.session_id=?", (session_id,)).fetchone()
    start, end = _utc_second(session["created_at"]), _utc_second(session["confirmed_at"])
    exclusive_end = end + timedelta(seconds=1) if end else None
    complete = (bool(messages) and session["pending"] is None
        and {m["request_id"] for m in messages} == {r["request_id"] for r in observed}
        and all(m["status"] == "succeeded" and m["error"] is None for m in messages)
        and all(_closed_request(r) for r in observed))
    upper = (int((exclusive_end - start).total_seconds()) * 1_000_000
             if start and exclusive_end and exclusive_end >= start and complete else None)
    if upper is not None and upper < recorded:
        upper = None  # Inconsistent evidence cannot support a bound.
    return {"basis": "confirmed_serial_session_wall_envelope",
        "available": upper is not None, "approved": False, "includes_human_wait": True,
        "request_ids": [m["request_id"] for m in messages],
        "started_at_lower_bound": start.isoformat() if start else None,
        "ended_at_exclusive_upper_bound": exclusive_end.isoformat() if exclusive_end else None,
        "total_activity_microseconds_upper_bound": upper,
        "unmeasured_activity_microseconds_upper_bound": upper - recorded
            if upper is not None else None,
        "reason_code": "explicit_group_estimate_required" if upper is not None
            else "legacy_session_envelope_unproven",
        "evidence_hash": digest({"messages": messages, "session": dict(session),
                                  "requests": observed})}


def _preview(db: sqlite3.Connection, session_id: str, cycle: str) -> dict[str, Any]:
    if cycle not in {"day", "month"}:
        raise store.HarnessValidationError("upper account cycle must be day or month")
    if not db.execute("SELECT 1 FROM outline_intent_sessions WHERE session_id=?",
                      (session_id,)).fetchone():
        raise store.HarnessNotFound("outline positioning session not found")
    observed = requests(db, cycle, session_id=session_id)
    sources = [source for request in observed for source in _sources(request)]
    blockers = []
    for request in observed:
        if request["pending"] or request["status"] in {
            "running", "correcting"
        }:
            blockers.append({"reason_code": "legacy_native_request_still_running",
                             "source_id": request["request_id"]})
    recorded = [source["dimensions"]["active_microseconds"]["amount"]
                for source in sources if source["kind"] == "provider_attempt"]
    lower = sum(v for v in recorded if v is not None)
    result = {"version": VERSION, "session_id": session_id,
        "scope_key": "conversation:outline:" + session_id, "cycle": cycle,
        "observations": [{key: value for key, value in request.items() if key != "attempts"}
                         for request in observed],
        "sources": sources, "blockers": blockers,
        "activity_coverage": "sdk_call_intervals_only", "activity_complete": False,
        "recorded_activity_microseconds_lower_bound": lower,
        "unmeasured_operation_activity_microseconds": None,
        "activity_envelope": _activity_envelope(db, session_id, observed, lower)}
    return result | {"preview_hash": digest(result)}


def preview(session_id: str, *, cycle: str) -> dict[str, Any]:
    with store._read_connection() as db:
        db.execute("BEGIN")
        return _preview(db, session_id, cycle)


def import_known(session_id: str, *, cycle: str, expected_preview_hash: str,
                 reason: str, idempotency_key: str) -> dict[str, Any]:
    if not reason.strip() or not idempotency_key.strip():
        raise store.HarnessValidationError("explicit native legacy import reason/key required")
    intent = {"session_id": session_id, "cycle": cycle, "preview_hash": expected_preview_hash,
              "reason": reason, "actor": "self"}
    key = "native-legacy-import:" + digest([session_id, idempotency_key])
    with cost_store.transaction("native_legacy_import") as db:
        replay = legacy._event_payload(db, key)
        if replay is not None:
            if replay["intent"] != intent:
                raise store.HarnessConflict("native legacy import key reused with another intent")
            return replay | {"receipt_key": key, "receipt_hash": digest(replay), "created": False}
        current = _preview(db, session_id, cycle)
        if current["preview_hash"] != expected_preview_hash:
            raise store.HarnessConflict("native legacy evidence changed; refresh preview")
        if current["blockers"]:
            raise store.HarnessConflict("native legacy request is still running")
        if db.execute("SELECT 1 FROM cost_accounts WHERE level IN ('deployment','user') "
                      "AND subject IN ('local','self') AND cycle!=? LIMIT 1", (cycle,)).fetchone():
            raise store.HarnessConflict("legacy upper account cycle mismatch")
        scope_key = cost_store.register_scope(kind="conversation", scope_id="outline:" + session_id,
                                               connection=db)
        pending: list[dict[str, Any]] = []
        imported = legacy.import_sources(db, scope_key=scope_key, cycle=cycle,
                                          sources=current["sources"], pending=pending)
        cost_store.invalidate(scope_key, db)
        result = {"intent": intent, "scope_key": scope_key, "snapshot": current,
                  "imported_source_keys": imported, "pending": pending, "grants": {},
                  "enabled": False, "created_at": store._now()}
        cost_store._event(db, key, scope_key, legacy._IMPORT_RECEIPT, result)
        return result | {"receipt_key": key, "receipt_hash": digest(result), "created": True}
