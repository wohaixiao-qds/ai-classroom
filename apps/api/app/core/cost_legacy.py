"""Import immutable legacy consumption and explicitly hand off resource policy.

The existing cost_events table stores source observations and handoff receipts.
Original Run authorization and artifacts remain unchanged; import and handoff
never grant allowance, enable accounts, start workers, or invoke providers.
Activity uses one original Run aggregate without invented fragments or timestamps.
Unproven original periods and controlled unknown dimensions remain blocking until
an explicit, evidence-bound reconciliation resolves them.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.core import cost_store
from app.core import harness_store as store
from app.core.artifacts import artifact_lock
from app.core.config import settings
from app.core.harness_resources import COST_CONTROL
from app.core.trace import digest

_IMPORT_SOURCE = "legacy_import_source"
_IMPORT_RECEIPT = "legacy_import_receipt"
_HANDOFF = "resource_policy_handoff"
_USAGE = {
    "input_tokens": "input_tokens", "output_tokens": "output_tokens",
    "cache_read_input_tokens": "cache_read_tokens",
    "cache_creation_input_tokens": "cache_write_tokens",
}


def _stamp(value: Any) -> datetime | None:
    try:
        if isinstance(value, str):
            result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return result.astimezone(UTC) if result.tzinfo else None
        if type(value) in (int, float) and math.isfinite(value) and value > 0:
            return datetime.fromtimestamp(value, UTC)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _micros(value: Any) -> int | None:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    try:
        return int((Decimal(str(value)) * 1_000_000).to_integral_value(
            rounding=ROUND_CEILING))
    except (InvalidOperation, OverflowError):
        return None


def _worker_end(value: Any) -> tuple[datetime | None, bool]:
    """Return the stored end's upper bound and whether that bound is inclusive."""
    end = _stamp(value)
    if end is not None and isinstance(value, str) and re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})", value
    ):
        # Harness _now truncates to seconds: 12:00:00 denotes [00, 01),
        # rather than proof that a precise source at 00.7 happened too late.
        return end + timedelta(seconds=1), False
    return end, True


def _periods(start: datetime | None, end: datetime | None, cycle: str, *,
             end_inclusive: bool = True) -> dict[str, Any]:
    periods = {"lifetime": list(cost_store.period("lifetime"))}
    if start is not None and end is not None and end >= start:
        first = cost_store.period(cycle, start)
        boundary = datetime.fromisoformat(first[1])
        if (end < boundary if end_inclusive else start < end <= boundary):
            periods[cycle] = list(first)
    return periods


def _path(task_id: str, run_id: str) -> Path:
    if not all(re.fullmatch(r"[0-9a-f]{32}", value) for value in (task_id, run_id)):
        raise store.HarnessValidationError("legacy source requires exact Task/Run ids")
    root = settings.data_dir / "harness-ledgers"
    path = root / task_id / f"{run_id}.json"
    # Reject symlinks in all existing ancestors below the trusted data root.
    for component in (root, root / task_id, path):
        if component.is_symlink():
            raise store.HarnessValidationError("legacy ledger symlink is forbidden")
    if not path.resolve().is_relative_to(root.resolve()):
        raise store.HarnessValidationError("legacy ledger escaped its server-owned root")
    return path


def _event_payload(db: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = db.execute("SELECT * FROM cost_events WHERE event_key=?", (key,)).fetchone()
    if row is None:
        return None
    payload: dict[str, Any] = json.loads(row["payload_json"])
    if digest(payload) != row["payload_hash"]:
        raise store.HarnessValidationError("immutable cost evidence failed its hash")
    return payload


def _task(db: sqlite3.Connection, task_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    row = db.execute("SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)).fetchone()
    if row is None:
        raise store.HarnessNotFound("Task not found")
    task = dict(row)
    revision = store._revision_record(db, task["current_revision_id"])
    if revision["manifest_hash"] != digest(revision["manifest"]):
        raise store.HarnessValidationError("original manifest hash mismatch")
    return task, revision


def _source(task_id: str, run_id: str, kind: str, identity: str, *,
            raw: dict[str, Any], dimensions: dict[str, Any], periods: dict[str, Any]
            ) -> dict[str, Any]:
    return {
        "source_key": digest(["legacy-harness-v1", task_id, run_id, kind, identity]),
        "task_id": task_id, "budget_run_id": run_id, "kind": kind,
        "original_id": identity, "record_hash": digest(raw),
        "dimensions": dimensions, "periods": periods,
    }


def _dimension(amount: int | None, *, status: str = "confirmed",
               reason: str = "legacy_value_unknown") -> dict[str, Any]:
    return ({"status": status, "amount": amount} if amount is not None
            else {"status": "unknown", "amount": None, "reason_code": reason})


def _database_state(db: sqlite3.Connection, task_id: str, cycle: str) -> dict[str, Any]:
    """DB-only concurrency evidence. Safe to recompute under the SQLite writer."""
    task, revision = _task(db, task_id)
    runs = [dict(row) for row in db.execute(
        "SELECT * FROM harness_budget_runs WHERE task_id=? ORDER BY ordinal", (task_id,))]
    workers = {run["budget_run_id"]: [dict(row) for row in db.execute(
        "SELECT * FROM harness_attempts WHERE budget_run_id=? ORDER BY started_at,attempt_id",
        (run["budget_run_id"],))] for run in runs}
    mismatches = [dict(row) for row in db.execute(
        "SELECT account_id,cycle FROM cost_accounts WHERE level IN ('user','deployment') "
        "AND subject IN ('self','local') AND cycle!=? ORDER BY account_id", (cycle,))]
    works = [dict(row) for row in db.execute(
        "SELECT * FROM harness_work_items WHERE revision_id=? ORDER BY work_item_id",
        (revision["revision_id"],))]
    checkpoints = [dict(row) for row in db.execute(
        "SELECT c.* FROM harness_checkpoints c JOIN harness_work_items w "
        "ON c.work_item_id=w.work_item_id WHERE w.revision_id=? ORDER BY c.checkpoint_id",
        (revision["revision_id"],))]
    return {"task": task, "revision": {name: revision[name] for name in
            ("task_id", "revision_id", "manifest_hash", "manifest", "status")},
            "runs": runs, "workers": workers, "cycle_mismatches": mismatches,
            "work_items": works, "checkpoints": checkpoints}


def _require_database_snapshot(db: sqlite3.Connection, snapshot: dict[str, Any]) -> None:
    if digest(_database_state(db, snapshot["task_id"], snapshot["cycle"])) != snapshot[
            "database_version_hash"]:
        raise store.HarnessConflict("legacy DB evidence changed; refresh server preview")


@contextmanager
def _frozen_snapshot(task_id: str, cycle: str) -> Iterator[dict[str, Any]]:
    # Acquire existing artifact locks BEFORE any SQLite writer. Every legacy save
    # already uses atomic_json -> artifact_lock. Run creation races fail DB CAS.
    with store._read_connection() as db:
        runs = [row[0] for row in db.execute(
            "SELECT budget_run_id FROM harness_budget_runs WHERE task_id=? ORDER BY ordinal",
            (task_id,))]
    with ExitStack() as stack:
        for run_id in sorted(runs):
            stack.enter_context(artifact_lock(_path(task_id, run_id)))
        with store._read_connection() as db:
            db.execute("BEGIN")
            snapshot = _preview(db, task_id, cycle)
        yield snapshot


def assert_legacy_ledger_writable(path: Path, task_id: str, run_id: str) -> None:
    """Call as atomic_json(before_commit=...) while its artifact lock is held."""
    root = (settings.data_dir / "harness-ledgers").absolute()
    if not path.absolute().is_relative_to(root):
        return  # New COST audit paths never overwrite the imported source.
    if path.absolute() != _path(task_id, run_id).absolute():
        raise store.HarnessValidationError("legacy ledger path does not match Task/Run")
    with store._read_connection() as db:
        row = db.execute("SELECT 1 FROM cost_events WHERE operation=? AND "
                         "json_extract(payload_json,'$.task_id')=? LIMIT 1",
                         (_HANDOFF, task_id)).fetchone()
        if row:
            raise store.HarnessOwnerLost("legacy ledger frozen by immutable cost handoff")


def _preview(db: sqlite3.Connection, task_id: str, cycle: str) -> dict[str, Any]:
    if cycle not in {"day", "month"}:
        raise store.HarnessValidationError("upper account cycle must be day or month")
    database = _database_state(db, task_id, cycle)
    task, revision = database["task"], database["revision"]
    sources: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    if task["owner_attempt_id"] is not None:
        blockers.append({"reason_code": "legacy_owner_active"})
    for incompatible in database["cycle_mismatches"]:
        blockers.append({"reason_code": "legacy_upper_cycle_mismatch",
                         "account_id": incompatible["account_id"]})
    from app.core.cost_history import legacy_runs

    for run, workers in legacy_runs(db, task_id):
        run_id = run["budget_run_id"]
        if any(worker["status"] == "running" for worker in workers):
            blockers.append({"reason_code": "legacy_worker_still_running",
                             "budget_run_id": run_id})
        path = _path(task_id, run_id)
        try:
            raw_bytes = path.read_bytes()
            ledger = json.loads(raw_bytes)
        except (OSError, ValueError, UnicodeError):
            blockers.append({"reason_code": "legacy_ledger_missing_or_unreadable",
                             "budget_run_id": run_id})
            continue
        # Whole file evidence is deliberately outside stable per-source payloads.
        import hashlib
        observations.append({"budget_run_id": run_id, "bytes": len(raw_bytes),
                             "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                             "workers_hash": digest([dict(w) for w in workers]),
                             "authorization_hash": run["authorization_hash"],
                             "used_hash": digest(json.loads(run["used_json"]))})
        if (not isinstance(ledger, dict) or ledger.get("schema_version") != 1
                or not isinstance(ledger.get("identity"), dict)
                or ledger["identity"].get("task_id") != task_id
                or ledger["identity"].get("budget_run_id") != run_id
                or any(not isinstance(ledger.get(key), list) for key in
                       ("attempts", "logical_calls", "tool_actions", "phase_spans"))):
            blockers.append({"reason_code": "legacy_ledger_identity_invalid",
                             "budget_run_id": run_id})
            continue
        attempts = ledger["attempts"]
        logicals = ledger["logical_calls"]
        if (any(not isinstance(a, dict) or not isinstance(a.get("id"), str)
                for a in attempts + logicals)
                or len({a["id"] for a in attempts}) != len(attempts)
                or len({a["id"] for a in logicals}) != len(logicals)
                or any(a.get("logical_call_id") not in {v["id"] for v in logicals}
                       for a in attempts)):
            blockers.append({"reason_code": "legacy_source_identity_invalid",
                             "budget_run_id": run_id})
            continue
        worker_by_id = {w["attempt_id"]: w for w in workers}
        activity_lineage_complete = True
        for item in attempts:
            identity = item.get("execution")
            worker = worker_by_id.get((identity.get("worker_attempt_id")
                or identity.get("attempt_id")) if isinstance(identity, dict) else None)
            if identity is None:
                # The bound ledger still proves Task/Run; worker interval does not
                # prove the original aggregate's wall-clock window without lineage.
                activity_lineage_complete = False
            elif (not isinstance(identity, dict) or worker is None
                    or identity.get("task_id") != task_id
                    or identity.get("budget_run_id") != run_id
                    or any(identity.get(name) != worker[name] for name in
                           ("revision_id", "work_item_id", "owner_epoch"))):
                activity_lineage_complete = False
                blockers.append({"reason_code": "legacy_attempt_owner_unproven",
                                 "budget_run_id": run_id, "source_id": item["id"]})
                continue
            started = _stamp(item.get("started_at"))
            periods = _periods(started, started, cycle)
            dims: dict[str, Any] = {}
            if item.get("kind") in {"model", "tool_http"}:
                dimension = ("model_requests" if item["kind"] == "model"
                             else "tool_requests")
                # Legacy admission precedes send: successful response is exact;
                # other attempts retain conservative estimated 1, never a refund.
                dims[dimension] = _dimension(1, status=(
                    "confirmed" if item.get("status") == "finished" else "estimated"))
            elif item.get("kind") == "tool":
                dims["tool_requests"] = _dimension(None,
                    reason="legacy_tool_externality_unproven")
            if item.get("kind") == "model":
                usage = item.get("usage") or {}
                if not isinstance(usage, dict):
                    usage = {}
                for old, new in _USAGE.items():
                    value = usage.get(old)
                    dims[new] = _dimension(value if type(value) is int and value >= 0 else None)
                dims["cash_micros"] = _dimension(None, reason="legacy_price_unproven")
            if dims:
                sources.append(_source(task_id, run_id, "provider_attempt", item["id"],
                    raw=item, dimensions=dims, periods=periods))
        # A single aggregate avoids charging raw attempts + enclosing tool/phase spans.
        # DB worker bounds are genuine evidence; no synthetic end=start+elapsed.
        bounds = [(_stamp(w["started_at"]), *_worker_end(w["ended_at"])) for w in workers]
        all_closed = activity_lineage_complete and bool(bounds) and all(
            a is not None and b is not None and (b > a or b == a and inclusive)
            for a, b, inclusive in bounds)
        low = min((a for a, _, _ in bounds if a is not None), default=None)
        high = max((b for _, b, _ in bounds if b is not None), default=None)
        high_inclusive = any(b == high and inclusive for _, b, inclusive in bounds)
        if low is not None and high is not None:
            source_times = [_stamp(v.get("started_at")) for v in logicals + attempts]
            source_times += [_stamp(v.get("ended_at")) for v in attempts
                             if v.get("status") != "started"]
            if any(t is None or t < low or t > high or t == high and not high_inclusive
                   for t in source_times):
                all_closed = False
        if not all_closed:
            low = high = None
        active = _micros(ledger.get("active_time_seconds"))
        activity = {"active_microseconds": _dimension(active)}
        if any(item.get("status") == "started"
               for key in ("attempts", "tool_actions") for item in ledger[key]):
            # The confirmed aggregate stays importable; the missing tail is separate.
            sources.append(_source(task_id, run_id, "unresolved_activity", "tail",
                raw={"pending": [v for key in ("attempts", "tool_actions")
                                 for v in ledger[key] if v.get("status") == "started"]},
                dimensions={"active_microseconds": _dimension(None,
                    reason="legacy_activity_tail_unbounded")},
                periods={"lifetime": list(cost_store.period("lifetime"))}))
        sources.append(_source(task_id, run_id, "historical_aggregate", "active",
            raw={"active_time_seconds": ledger.get("active_time_seconds"),
                 "workers": [dict(w) for w in workers]},
            dimensions=activity, periods=_periods(low, high, cycle,
                                                end_inclusive=high_inclusive)))
    from app.core.cost_checkpoint import snapshot as checkpoint_snapshot
    checkpoints = checkpoint_snapshot(db, database)
    result = {"version": "legacy-import-v1", "task_id": task_id,
              "revision_id": revision["revision_id"],
              "manifest_hash": revision["manifest_hash"],
              "expected_owner_epoch": task["owner_epoch"], "cycle": cycle,
              "database_version_hash": digest(database),
              "observations": observations, "sources": sources, "blockers": blockers,
              **checkpoints}
    return result | {"preview_hash": digest(result)}


def preview(task_id: str, *, cycle: str) -> dict[str, Any]:
    with store._read_connection() as db:
        db.execute("BEGIN")
        return _preview(db, task_id, cycle)


def _historical_account(db: sqlite3.Connection, *, level: str, subject: str,
                        cycle: str, period: list[str]) -> str:
    start, end = period
    key = digest([level, subject, cycle, start])
    db.execute(
        "INSERT OR IGNORE INTO cost_accounts(account_id,level,subject,cycle,period_start,"
        "period_end,timezone,policy_version) VALUES(?,?,?,?,?,?,?,?)",
        (key, level, subject, cycle, start, end, "Asia/Shanghai", cost_store.POLICY_VERSION))
    return key


def import_sources(db: sqlite3.Connection, *, scope_key: str, cycle: str,
                   sources: list[dict[str, Any]], pending: list[dict[str, Any]]) -> list[str]:
    """Project an observed source once, irrespective of its business storage format."""
    from app.core import cost_epoch

    if cost_epoch.receipt(db) is not None:
        raise store.HarnessConflict("本部署已固定旧费用不结转边界；旧账仅供只读审计，不能导入新账")
    imported: list[str] = []
    for source in sources:
        event_key = "legacy-source:" + source["source_key"]
        existing = _event_payload(db, event_key)
        if existing is not None:
            from app.core.cost_legacy_reconcile import changed_dimensions

            changed = changed_dimensions(db, existing, source)
            if changed:
                pending.append({"reason_code": "legacy_source_changed_needs_reconciliation",
                                "source_key": source["source_key"],
                                "dimensions": changed, "periods": source["periods"]})
            continue
        account_ids = [_historical_account(db, level="scope", subject=scope_key,
            cycle="lifetime", period=source["periods"]["lifetime"])]
        if cycle in source["periods"]:
            account_ids += [_historical_account(db, level=level, subject=subject,
                cycle=cycle, period=source["periods"][cycle])
                for level, subject in (("deployment", "local"), ("user", "self"))]
        projections: list[dict[str, Any]] = []
        for dimension, value in source["dimensions"].items():
            amount, status = value["amount"], value["status"]
            if amount is None:
                pending.append({"reason_code": value["reason_code"],
                                "source_key": source["source_key"], "dimension": dimension})
                continue
            if status not in {"confirmed", "estimated"}:
                raise store.HarnessValidationError("invalid legacy projection status")
            if cycle not in source["periods"]:
                pending.append({"reason_code": "legacy_period_unproven",
                                "source_key": source["source_key"], "dimension": dimension})
            for account_id in account_ids:
                db.execute("INSERT OR IGNORE INTO cost_balances(account_id,dimension) "
                           "VALUES(?,?)", (account_id, dimension))
                db.execute(f"UPDATE cost_balances SET {status}={status}+? "
                           "WHERE account_id=? AND dimension=?", (amount, account_id, dimension))
                db.execute("UPDATE cost_accounts SET version=version+1 WHERE account_id=?",
                           (account_id,))
                projections.append({"account_id": account_id, "dimension": dimension,
                                    "amount": amount, "status": status})
        cost_store._event(db, event_key, scope_key, _IMPORT_SOURCE,
                          {"source": source, "projections": projections})
        imported.append(source["source_key"])
    return imported


def import_known(task_id: str, *, cycle: str, expected_preview_hash: str,
                 reason: str, idempotency_key: str) -> dict[str, Any]:
    if not reason.strip() or not idempotency_key.strip():
        raise store.HarnessValidationError("explicit legacy import reason/key required")
    intent = {"task_id": task_id, "cycle": cycle, "preview_hash": expected_preview_hash,
              "reason": reason, "actor": "self"}
    receipt_key = "legacy-import:" + digest([task_id, idempotency_key])
    with store._read_connection() as db:
        replay = _event_payload(db, receipt_key)
    if replay is not None:
        if replay["intent"] != intent:
            raise store.HarnessConflict("legacy import key reused with another intent")
        return replay | {"receipt_key": receipt_key, "receipt_hash": digest(replay),
                         "created": False}
    with _frozen_snapshot(task_id, cycle) as current, cost_store.transaction("legacy_import") as db:
        replay = _event_payload(db, receipt_key)
        if replay is not None:
            if replay["intent"] != intent:
                raise store.HarnessConflict("legacy import key reused with another intent")
            return replay | {"receipt_key": receipt_key, "receipt_hash": digest(replay),
                             "created": False}
        _require_database_snapshot(db, current)
        if current["preview_hash"] != expected_preview_hash:
            raise store.HarnessConflict("legacy evidence changed; refresh preview")
        if any(b["reason_code"] in {"legacy_owner_active", "legacy_worker_still_running",
                                      "legacy_upper_cycle_mismatch"}
               for b in current["blockers"]):
            raise store.HarnessConflict("legacy Task/upper account policy is not importable")
        scope_key = cost_store.register_scope(kind="task", scope_id=task_id, connection=db)
        pending = list(current["blockers"])
        imported = import_sources(db, scope_key=scope_key, cycle=cycle,
                                  sources=current["sources"], pending=pending)
        for item in current["observations"]:
            cost_store.create_run(run_key=item["budget_run_id"], scope_key=scope_key,
                                  connection=db)
        cost_store.invalidate(scope_key, db)
        result = {"intent": intent, "scope_key": scope_key,
                  "snapshot": current, "imported_source_keys": imported,
                  "pending": pending, "grants": {}, "enabled": False,
                  "created_at": store._now()}
        cost_store._event(db, receipt_key, scope_key, _IMPORT_RECEIPT, result)
        return result | {"receipt_key": receipt_key, "receipt_hash": digest(result),
                         "created": True}


def controlled_dimensions(db: sqlite3.Connection, scope_key: str) -> set[str]:
    accounts = cost_store._accounts(db, cost_store._scope(db, scope_key))
    return {str(row[0]) for account in accounts for row in db.execute(
        "SELECT dimension FROM cost_balances WHERE account_id=? AND allowance IS NOT NULL",
        (account["account_id"],))}


def unresolved_blockers(db: sqlite3.Connection, scope_key: str,
                        dimensions: set[str]) -> list[dict[str, Any]]:
    """Shared, unbounded/period-unproven debt is explicit; never encode it as numeric 0."""
    scope = cost_store._scope(db, scope_key)
    accounts = cost_store._accounts(db, scope)
    rows = db.execute(
        "SELECT e.operation,e.target,e.payload_json,e.payload_hash FROM cost_events e "
        "JOIN cost_scopes s ON e.target=s.scope_key WHERE e.operation IN (?,?) "
        "AND (s.scope_key=? OR s.actor=? OR s.deployment=?) ORDER BY e.rowid DESC",
        (_IMPORT_SOURCE, _IMPORT_RECEIPT, scope_key,
         scope["actor"], scope["deployment"])).fetchall()
    sources: dict[str, Any] = {}
    receipts: dict[str, Any] = {}
    for row in rows:
        item = json.loads(row["payload_json"])
        if digest(item) != row["payload_hash"]:
            raise store.HarnessValidationError("legacy source marker hash mismatch")
        if row["operation"] == _IMPORT_SOURCE:
            sources[item["source"]["source_key"]] = item
        else:
            # Keep the latest server observation for each Task.
            receipts.setdefault(row["target"], item)
    from app.core.cost_legacy_reconcile import effective_sources, pending_is_resolved

    originals = sources
    sources = effective_sources(db, originals)
    blockers: dict[str, dict[str, Any]] = {}

    def add(reason: str, *, source_key: str | None, dimension: str,
            account: sqlite3.Row) -> None:
        value = {"reason_code": reason, "source_key": source_key,
                 "dimension": dimension, "account_id": account["account_id"],
                 "period_start": account["period_start"], "period_end": account["period_end"],
                 "resolution": "旧账证据未闭合；保留原周期占用并通过受控核账补足，不自动归零"}
        blockers[digest(value)] = value

    def applicable(account: sqlite3.Row, *, own: bool, periods: dict[str, Any]) -> bool:
        if account["level"] == "scope" and not own:
            return False
        period = periods.get(account["cycle"])
        # Unknown original period remains applicable to every potentially affected
        # current upper period. Known different periods do not charge the new one.
        return period is None or period == [account["period_start"], account["period_end"]]

    for item in sources.values():
        source, projections = item["source"], item["projections"]
        own = source.get("scope_key", "task:" + source.get("task_id", "")) == scope_key
        for dimension in dimensions & source["dimensions"].keys():
            value = source["dimensions"][dimension]
            for account in accounts:
                if not applicable(account, own=own, periods=source["periods"]):
                    continue
                projected = any(p["account_id"] == account["account_id"]
                                and p["dimension"] == dimension for p in projections)
                if value["amount"] is None or not projected:
                    add(value.get("reason_code", "legacy_period_unproven"),
                        source_key=source["source_key"], dimension=dimension, account=account)
    for receipt in receipts.values():
        own = receipt["scope_key"] == scope_key
        observations = {source["source_key"]: source
                        for source in receipt["snapshot"]["sources"]}
        for pending in receipt["pending"]:
            source_key = pending.get("source_key")
            original = sources.get(source_key, {}).get("source", {})
            periods = pending.get("periods", original.get("periods", {}))
            affected = set(pending.get("dimensions", []))
            if pending.get("dimension"):
                affected.add(pending["dimension"])
            if not affected:
                affected = dimensions  # missing or invalid file has unbounded dimensions
            for dimension in dimensions & affected:
                if source_key in sources and pending_is_resolved(
                    pending, original=originals[source_key], state=sources[source_key],
                    observed=observations.get(source_key), dimension=dimension,
                ):
                    continue
                for account in accounts:
                    if applicable(account, own=own, periods=periods):
                        add(pending["reason_code"], source_key=source_key,
                            dimension=dimension, account=account)
    from app.core.cost_history import discovery_blockers

    return list(blockers.values()) + discovery_blockers(db, scope, accounts, dimensions)


def effective_policy(revision: dict[str, Any], db: sqlite3.Connection) -> dict[str, Any]:
    """Return a separate projection. Never alter original manifest or its hash."""
    key = "cost-handoff:" + revision["task_id"] + ":" + revision["revision_id"]
    handoff = _event_payload(db, key)
    manifest = revision["manifest"]
    if digest(manifest) != revision["manifest_hash"]:
        raise store.HarnessValidationError("original manifest hash mismatch")
    if handoff is None:
        policy = manifest.get("resource_policy")
        return {"resource_policy": policy, "resource_policy_hash": digest(policy),
                "handoff_hash": None, "original_manifest_hash": revision["manifest_hash"]}
    if (handoff["manifest_hash"] != revision["manifest_hash"]
            or handoff["task_id"] != revision["task_id"]
            or handoff["revision_id"] != revision["revision_id"]
            or handoff["to_resource_policy"] != COST_CONTROL
            or handoff["preserved"] != {name: digest(manifest.get(name)) for name in
                ("model_policy", "execution_policy", "outline_course_handoff", "contract_hash")}):
        raise store.HarnessValidationError("cost handoff no longer binds this immutable Revision")
    return {"resource_policy": dict(COST_CONTROL), "resource_policy_hash": digest(COST_CONTROL),
            "handoff_hash": digest(handoff), "original_manifest_hash": revision["manifest_hash"]}


def handoff(task_id: str, *, import_receipt_key: str, expected_receipt_hash: str,
            expected_owner_epoch: int, expected_manifest_hash: str,
            expected_behavior_hash: str, behavior_hash: str,
            reason: str, idempotency_key: str) -> dict[str, Any]:
    """Explicit policy-only action; does not enable, grant, continue or change content."""
    if not reason.strip() or not idempotency_key.strip() or not re.fullmatch(
            r"[0-9a-f]{64}", behavior_hash):
        raise store.HarnessValidationError("handoff needs explicit reason and server behavior hash")
    intent = {"task_id": task_id, "import_receipt_key": import_receipt_key,
              "import_receipt_hash": expected_receipt_hash,
              "expected_owner_epoch": expected_owner_epoch,
              "manifest_hash": expected_manifest_hash, "behavior_hash": expected_behavior_hash,
              "reason": reason, "idempotency_key": idempotency_key, "actor": "self"}
    request_key = "cost-handoff-request:" + digest([task_id, idempotency_key])
    with store._read_connection() as db:
        replay = _event_payload(db, request_key)
        imported = _event_payload(db, import_receipt_key)
    if replay is not None:
        if replay["intent"] != intent:
            raise store.HarnessConflict("handoff idempotency key reused with another intent")
        return dict(replay["receipt"]) | {"receipt_key": replay["receipt_key"],
            "receipt_hash": digest(replay["receipt"]), "created": False}
    if expected_behavior_hash != behavior_hash:
        raise store.HarnessConflict("execution behavior changed; review the handoff again")
    if (imported is None or digest(imported) != expected_receipt_hash
            or imported["intent"]["task_id"] != task_id):
        raise store.HarnessConflict("exact server import receipt required")
    with _frozen_snapshot(task_id, imported["intent"]["cycle"]) as fresh, \
            cost_store.transaction("resource_policy_handoff") as db:
        replay = _event_payload(db, request_key)
        if replay is not None:
            if replay["intent"] != intent:
                raise store.HarnessConflict("handoff idempotency key reused with another intent")
            return dict(replay["receipt"]) | {"receipt_key": replay["receipt_key"],
                "receipt_hash": digest(replay["receipt"]), "created": False}
        task, revision = _task(db, task_id)
        key = "cost-handoff:" + task_id + ":" + revision["revision_id"]
        prior = _event_payload(db, key)
        if prior is not None:
            if prior["intent"] != intent:
                raise store.HarnessConflict("Revision already has another resource handoff")
            return prior | {"receipt_key": key, "receipt_hash": digest(prior), "created": False}
        from app.core.harness_archive import require_live

        require_live(db, task_id)
        if (task["owner_attempt_id"] is not None or task["owner_epoch"] != expected_owner_epoch
                or revision["manifest_hash"] != expected_manifest_hash):
            raise store.HarnessConflict("Task/owner/Revision changed before handoff")
        imported = _event_payload(db, import_receipt_key)
        if (imported is None or digest(imported) != expected_receipt_hash
                or imported["intent"]["task_id"] != task_id):
            raise store.HarnessConflict("exact server import receipt required")
        _require_database_snapshot(db, fresh)
        if fresh["behavior_hash"] != behavior_hash:
            raise store.HarnessConflict("resource handoff target behavior changed")
        if fresh != imported["snapshot"]:
            raise store.HarnessConflict("legacy evidence changed after import")
        scope_key = imported["scope_key"]
        accounts = cost_store._accounts(db, cost_store._scope(db, scope_key))
        controlled = {r[0] for a in accounts for r in db.execute(
            "SELECT dimension FROM cost_balances WHERE account_id=? AND allowance IS NOT NULL",
            (a["account_id"],))} | {"model_requests", "active_microseconds"}
        blockers = list(fresh["blockers"]) + unresolved_blockers(db, scope_key, controlled)
        # unresolved_blockers evaluates the latest immutable source correction
        # against each receipt observation, including this exact import snapshot.
        if blockers:
            raise store.HarnessConflict("legacy_handoff_blocked:" + store._json(blockers))
        budget = db.execute("SELECT budget_run_id FROM harness_budget_runs WHERE task_id=? "
                            "AND status='active'", (task_id,)).fetchone()
        if budget is None:
            raise store.HarnessConflict("handoff requires the existing active BudgetRun")
        manifest = revision["manifest"]
        receipt = {"intent": intent, "task_id": task_id,
            "revision_id": revision["revision_id"], "budget_run_id": budget["budget_run_id"],
            "manifest_hash": revision["manifest_hash"],
            "behavior_hash": fresh["behavior_hash"],
            "checkpoint_roots": fresh["checkpoint_roots"],
            "checkpoint_roots_hash": fresh["checkpoint_roots_hash"],
            "from_resource_policy": manifest.get("resource_policy"),
            "to_resource_policy": dict(COST_CONTROL),
            "preserved": {name: digest(manifest.get(name)) for name in
                ("model_policy", "execution_policy", "outline_course_handoff", "contract_hash")},
            "scope_key": scope_key, "owner_epoch_before": expected_owner_epoch,
            "owner_epoch_after": expected_owner_epoch + 1, "grants": {},
            "enabled": False, "created_at": store._now()}
        cost_store._event(db, key, revision["revision_id"], _HANDOFF, receipt)
        cost_store._event(db, request_key, task_id, "resource_policy_handoff_request",
                          {"intent": intent, "receipt_key": key, "receipt": receipt})
        updated = db.execute("UPDATE harness_tasks SET owner_epoch=owner_epoch+1,updated_at=? "
                   "WHERE task_id=? AND owner_epoch=? AND owner_attempt_id IS NULL",
                   (store._now(), task_id, expected_owner_epoch))
        if updated.rowcount != 1:
            raise store.HarnessConflict("cost handoff lost Task owner compare-and-swap")
        cost_store.invalidate(scope_key, db)
        return receipt | {"receipt_key": key, "receipt_hash": digest(receipt), "created": True}



def policy_binding(revision: dict[str, Any]) -> dict[str, Any]:
    projection = revision["resource_execution_policy"]
    return {"resource_policy_hash": projection["resource_policy_hash"],
            "cost_policy_handoff_hash": projection["handoff_hash"]}


def require_binding(revision: dict[str, Any], binding: dict[str, Any]) -> None:
    projection = revision["resource_execution_policy"]
    expected = policy_binding(revision)
    if projection["resource_policy"] == COST_CONTROL or any(
        binding.get(key) is not None for key in expected
    ):
        if any(binding.get(key) != value for key, value in expected.items()):
            raise store.HarnessOwnerLost("resource policy/handoff changed after planning or claim")


def bind_attempt(db: sqlite3.Connection, attempt_id: str,
                 revision: dict[str, Any], binding: dict[str, Any]) -> None:
    require_binding(revision, binding)
    cost_store._event(db, "attempt-cost-binding:" + attempt_id, attempt_id,
                      "attempt_cost_binding", policy_binding(revision))


def require_attempt_binding(db: sqlite3.Connection, attempt_id: str,
                            binding: dict[str, Any]) -> None:
    recorded = _event_payload(db, "attempt-cost-binding:" + attempt_id)
    expected = {name: binding.get(name) for name in
                ("resource_policy_hash", "cost_policy_handoff_hash")}
    if recorded is None:
        if any(value is not None for value in expected.values()):
            raise store.HarnessConflict("prior Attempt has another resource-policy input")
    elif recorded != expected:
        raise store.HarnessConflict("Attempt key reused with another resource-policy input")


def require_replay_binding(attempt_id: str, binding: dict[str, Any]) -> None:
    with store._read_connection() as db:
        require_attempt_binding(db, attempt_id, binding)
