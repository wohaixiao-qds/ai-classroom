"""One SQLite cost authority, sharing Harness transactions and original-period evidence.

No limits are minted by schema, scope, execution or cycle creation. Only an explicit,
trusted authorize_increment transaction changes an account's lifetime allowance.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

from app.core import harness_archive
from app.core import harness_store as store
from app.core.trace import digest
from app.schemas import cost as cost_schema
from app.schemas.cost import CostScopeView

POLICY_VERSION = "cost-control-v1"
DIMENSIONS = {
    "model_requests",
    "tool_requests",
    "active_microseconds",
    "cash_micros",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
}
LOGGER = logging.getLogger(__name__)
PROCESS_BOOT = uuid.uuid4().hex


def migrate(connection: sqlite3.Connection) -> None:
    """Called inside the normal additive migration, before its commit."""
    statements = (
        """CREATE TABLE cost_scopes (
            scope_key TEXT PRIMARY KEY, kind TEXT NOT NULL, scope_id TEXT NOT NULL,
            actor TEXT NOT NULL, deployment TEXT NOT NULL, policy_version TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0, work_version INTEGER NOT NULL DEFAULT 0,
            plan_version INTEGER NOT NULL DEFAULT 0, plan_valid INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, UNIQUE(kind,scope_id))""",
        """CREATE TABLE cost_accounts (
            account_id TEXT PRIMARY KEY, level TEXT NOT NULL, subject TEXT NOT NULL,
            cycle TEXT NOT NULL, period_start TEXT NOT NULL, period_end TEXT NOT NULL,
            timezone TEXT NOT NULL, currency TEXT, policy_version TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 0, obligation_version INTEGER NOT NULL DEFAULT 0,
            protection_version INTEGER NOT NULL DEFAULT -1,
            UNIQUE(level,subject,cycle,period_start))""",
        """CREATE TABLE cost_balances (
            account_id TEXT NOT NULL REFERENCES cost_accounts(account_id),
            dimension TEXT NOT NULL, allowance INTEGER,
            confirmed INTEGER NOT NULL DEFAULT 0, estimated INTEGER NOT NULL DEFAULT 0,
            inflight INTEGER NOT NULL DEFAULT 0, unknown INTEGER NOT NULL DEFAULT 0,
            protected INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(account_id,dimension))""",
        """CREATE TABLE cost_authorizations (
            authorization_id TEXT PRIMARY KEY, account_id TEXT NOT NULL
                REFERENCES cost_accounts(account_id), idempotency_key TEXT NOT NULL,
            payload_hash TEXT NOT NULL, receipt_json TEXT NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(account_id,idempotency_key))""",
        """CREATE TABLE cost_runs (
            run_key TEXT PRIMARY KEY, scope_key TEXT NOT NULL REFERENCES cost_scopes(scope_key),
            authorization_id TEXT REFERENCES cost_authorizations(authorization_id),
            created_at TEXT NOT NULL)""",
        """CREATE TABLE cost_requests (
            request_id TEXT PRIMARY KEY, scope_key TEXT NOT NULL REFERENCES cost_scopes(scope_key),
            idempotency_key TEXT NOT NULL, payload_hash TEXT NOT NULL, logical_id TEXT NOT NULL,
            kind TEXT NOT NULL, route_json TEXT NOT NULL, binding_json TEXT NOT NULL,
            state TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, dispatched_at TEXT, settled_at TEXT,
            review_at TEXT, review_due_at TEXT, review_count INTEGER NOT NULL DEFAULT 0,
            evidence_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE(scope_key,idempotency_key))""",
        """CREATE TABLE cost_request_dimensions (
            request_id TEXT NOT NULL REFERENCES cost_requests(request_id),
            dimension TEXT NOT NULL, reserved INTEGER NOT NULL,
            confirmed INTEGER NOT NULL DEFAULT 0, estimated INTEGER NOT NULL DEFAULT 0,
            unknown INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'reserved',
            PRIMARY KEY(request_id,dimension))""",
        """CREATE TABLE cost_request_accounts (
            request_id TEXT NOT NULL REFERENCES cost_requests(request_id),
            account_id TEXT NOT NULL REFERENCES cost_accounts(account_id),
            PRIMARY KEY(request_id,account_id))""",
        """CREATE TABLE cost_completion_plans (
            scope_key TEXT PRIMARY KEY REFERENCES cost_scopes(scope_key),
            version INTEGER NOT NULL, work_version INTEGER NOT NULL,
            payload_hash TEXT NOT NULL, plan_json TEXT NOT NULL, updated_at TEXT NOT NULL)""",
        """CREATE TABLE cost_obligations (
            scope_key TEXT NOT NULL REFERENCES cost_scopes(scope_key),
            step_key TEXT NOT NULL, work_key TEXT NOT NULL, dimension TEXT NOT NULL,
            amount INTEGER NOT NULL, converted INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL, PRIMARY KEY(scope_key,step_key,dimension))""",
        """CREATE TABLE cost_conversions (
            request_id TEXT NOT NULL REFERENCES cost_requests(request_id),
            scope_key TEXT NOT NULL, step_key TEXT NOT NULL, dimension TEXT NOT NULL,
            amount INTEGER NOT NULL, PRIMARY KEY(request_id,step_key,dimension))""",
        """CREATE TABLE cost_events (
            event_key TEXT PRIMARY KEY, target TEXT NOT NULL, operation TEXT NOT NULL,
            payload_hash TEXT NOT NULL, payload_json TEXT NOT NULL, created_at TEXT NOT NULL)""",
        """CREATE TABLE cost_prices (
            price_id TEXT PRIMARY KEY, route_hash TEXT NOT NULL, currency TEXT NOT NULL,
            contract_json TEXT NOT NULL, evidence_json TEXT NOT NULL,
            effective_start TEXT NOT NULL, effective_end TEXT NOT NULL,
            created_at TEXT NOT NULL)""",
        "CREATE INDEX cost_pending ON cost_requests(state,review_at,request_id)",
        "CREATE INDEX cost_scope_accounts ON cost_accounts(level,subject,period_start)",
        "CREATE INDEX cost_scopes_actor ON cost_scopes(deployment,actor,enabled,plan_valid)",
    )
    for statement in statements:
        connection.execute(statement)
    for table in ("cost_authorizations", "cost_events", "cost_prices"):
        for operation in ("UPDATE", "DELETE"):
            connection.execute(
                f"CREATE TRIGGER {table}_no_{operation.lower()} BEFORE {operation} "
                f"ON {table} BEGIN SELECT RAISE(ABORT,'immutable cost evidence'); END"
            )


def migrate_read_indexes(connection: sqlite3.Connection) -> None:
    """Keep per-request evidence reads bounded inside consistent account snapshots."""
    connection.execute(
        "CREATE INDEX cost_events_target_operation "
        "ON cost_events(target,operation,created_at DESC,event_key)"
    )


@contextmanager
def transaction(operation: str) -> Iterator[sqlite3.Connection]:
    """Busy timeout is part of the bounded total, with no unbounded outer retry."""
    started = time.perf_counter()
    acquired: float | None = None
    body_ended: float | None = None
    outcome = "ok"
    try:
        with store._Transaction() as connection:
            acquired = time.perf_counter()
            try:
                yield connection
            finally:
                body_ended = time.perf_counter()
    except sqlite3.OperationalError as error:
        outcome = "busy" if "locked" in str(error) or "busy" in str(error) else "failed"
        raise
    except BaseException:
        outcome = "failed"
        raise
    finally:
        ended = time.perf_counter()
        # Harness workers use the default WARNING threshold. Keep slow successful
        # writers visible too, so a queued renewal can be diagnosed from its log.
        log = LOGGER.warning if ended - started > 0.1 else LOGGER.info
        log(
            "cost_transaction operation=%s wait_ms=%.3f hold_ms=%.3f "
            "body_ms=%.3f exit_ms=%.3f total_ms=%.3f "
            "outcome=%s retries=0",
            operation,
            ((acquired or ended) - started) * 1000,
            (ended - (acquired or ended)) * 1000,
            ((body_ended or acquired or ended) - (acquired or ended)) * 1000,
            (ended - (body_ended or ended)) * 1000,
            (ended - started) * 1000,
            outcome,
        )


@contextmanager
def _write(operation: str, connection: sqlite3.Connection | None) -> Iterator[sqlite3.Connection]:
    if connection is not None:
        yield connection
    else:
        with transaction(operation) as db:
            yield db


def _event(
    connection: sqlite3.Connection, key: str, target: str, operation: str, payload: dict[str, Any]
) -> bool:
    existing = connection.execute(
        "SELECT payload_hash,target,operation FROM cost_events WHERE event_key=?", (key,)
    ).fetchone()
    hashed = digest(payload)
    if existing:
        if (
            existing["payload_hash"] != hashed
            or existing["target"] != target
            or existing["operation"] != operation
        ):
            raise store.HarnessConflict("cost event key reused with different evidence")
        return False
    connection.execute(
        "INSERT INTO cost_events VALUES(?,?,?,?,?,?)",
        (key, target, operation, hashed, store._json(payload), store._now()),
    )
    return True


def _amounts(values: dict[str, int]) -> None:
    if not values or any(
        key not in DIMENSIONS or type(value) is not int or value < 0
        for key, value in values.items()
    ):
        raise store.HarnessValidationError(
            "cost amounts require known dimensions/nonnegative integers"
        )


def register_scope(
    *,
    kind: str,
    scope_id: str,
    actor: str = "self",
    deployment: str = "local",
    connection: sqlite3.Connection | None = None,
) -> str:
    if kind not in {"task", "conversation", "job"} or not scope_id or actor != "self":
        raise store.HarnessValidationError("untrusted or missing cost identity")
    key = f"{kind}:{scope_id}"

    def write(db: sqlite3.Connection) -> None:
        existing = db.execute("SELECT * FROM cost_scopes WHERE scope_key=?", (key,)).fetchone()
        if existing and (existing["actor"] != actor or existing["deployment"] != deployment):
            raise store.HarnessConflict("cost identity cannot be reassigned")
        db.execute(
            "INSERT OR IGNORE INTO cost_scopes(scope_key,kind,scope_id,actor,deployment,"
            "policy_version,created_at) VALUES(?,?,?,?,?,?,?)",
            (key, kind, scope_id, actor, deployment, POLICY_VERSION, store._now()),
        )

    if connection is not None:
        write(connection)
    else:
        with transaction("register_scope") as db:
            write(db)
    return key


def period(cycle: str, at: datetime | None = None) -> tuple[str, str]:
    now = (at or datetime.now(UTC)).astimezone(ZoneInfo("Asia/Shanghai"))
    if cycle == "lifetime":
        return "0001-01-01T00:00:00+00:00", "9999-12-31T00:00:00+00:00"
    if cycle == "day":
        from datetime import timedelta

        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
    elif cycle == "month":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (
            start.replace(year=start.year + 1, month=1)
            if start.month == 12
            else (start.replace(month=start.month + 1))
        )
    else:
        raise store.HarnessValidationError("unknown cost cycle")
    return start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat()


def create_account(
    *,
    level: str,
    subject: str,
    cycle: str,
    currency: str | None = None,
    connection: sqlite3.Connection | None = None,
) -> str:
    if level not in {"deployment", "user", "scope"} or not subject:
        raise store.HarnessValidationError("invalid cost account")
    if (level == "scope") != (cycle == "lifetime"):
        raise store.HarnessValidationError("scope uses lifetime, upper accounts use fixed cycles")
    start, end = period(cycle)
    key = digest([level, subject, cycle, start])

    def write(db: sqlite3.Connection) -> None:
        existing = db.execute(
            "SELECT currency FROM cost_accounts WHERE account_id=?", (key,)
        ).fetchone()
        if existing is not None and currency is not None and existing["currency"] != currency:
            raise store.HarnessConflict(
                "account currency differs; use an explicit versioned currency migration"
            )
        db.execute(
            "INSERT OR IGNORE INTO cost_accounts(account_id,level,subject,cycle,"
            "period_start,period_end,timezone,currency,policy_version) VALUES(?,?,?,?,?,?,?,?,?)",
            (key, level, subject, cycle, start, end, "Asia/Shanghai", currency, POLICY_VERSION),
        )

    if connection is not None:
        write(connection)
    else:
        with transaction("create_account") as db:
            write(db)
    return key


def authorize_increment(
    *,
    account_id: str,
    increments: dict[str, int],
    idempotency_key: str,
    reason: str,
    expected_version: int,
    actor: str = "self",
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    _amounts(increments)
    if actor != "self" or not reason.strip() or not idempotency_key.strip():
        raise store.HarnessValidationError("trusted authorization and reason required")
    payload = {
        "account_id": account_id,
        "increments": increments,
        "actor": actor,
        "reason": reason,
        "expected_version": expected_version,
        "policy": POLICY_VERSION,
    }

    def write(db: sqlite3.Connection) -> dict[str, Any]:
        existing = db.execute(
            "SELECT * FROM cost_authorizations WHERE account_id=? AND idempotency_key=?",
            (account_id, idempotency_key),
        ).fetchone()
        if existing:
            if existing["payload_hash"] != digest(payload):
                raise store.HarnessConflict("authorization key reused with different increments")
            receipt: dict[str, Any] = json.loads(existing["receipt_json"])
            return receipt | {"created": False}
        account = db.execute(
            "SELECT * FROM cost_accounts WHERE account_id=?", (account_id,)
        ).fetchone()
        if not account:
            raise store.HarnessNotFound("cost account not found")
        if account["version"] != expected_version:
            raise store.HarnessConflict("account changed before authorization")
        if "cash_micros" in increments and not account["currency"]:
            raise store.HarnessValidationError("cash authorization requires account currency")
        receipt = {**payload, "authorization_id": uuid.uuid4().hex, "authorized_at": store._now()}
        db.execute(
            "INSERT INTO cost_authorizations VALUES(?,?,?,?,?,?)",
            (
                receipt["authorization_id"],
                account_id,
                idempotency_key,
                digest(payload),
                store._json(receipt),
                receipt["authorized_at"],
            ),
        )
        for dimension, amount in increments.items():
            db.execute(
                "INSERT INTO cost_balances(account_id,dimension,allowance) VALUES(?,?,?) "
                "ON CONFLICT(account_id,dimension) DO UPDATE SET allowance="
                "COALESCE(allowance,0)+excluded.allowance",
                (account_id, dimension, amount),
            )
        db.execute("UPDATE cost_accounts SET version=version+1 WHERE account_id=?", (account_id,))
        _event(db, "authorization:" + receipt["authorization_id"], account_id, "authorize", receipt)
        return receipt | {"created": True}

    if connection is not None:
        return write(connection)
    with transaction("authorize_increment") as db:
        return write(db)


def create_run(
    *,
    run_key: str,
    scope_key: str,
    authorization_id: str | None = None,
    connection: sqlite3.Connection | None = None,
) -> None:
    def write(db: sqlite3.Connection) -> None:
        scope = _scope(db, scope_key)
        if scope["kind"] == "task":
            run = db.execute(
                "SELECT task_id FROM harness_budget_runs WHERE budget_run_id=?", (run_key,)
            ).fetchone()
            if not run or run["task_id"] != scope["scope_id"]:
                raise store.HarnessValidationError("cost Run must belong to its Task")
        if authorization_id:
            receipt = db.execute(
                "SELECT a.subject,a.level FROM cost_authorizations g JOIN cost_accounts a "
                "ON a.account_id=g.account_id WHERE g.authorization_id=?",
                (authorization_id,),
            ).fetchone()
            if not receipt or receipt["subject"] != scope_key or receipt["level"] != "scope":
                raise store.HarnessValidationError("run authorization belongs to another scope")
        existing = db.execute("SELECT * FROM cost_runs WHERE run_key=?", (run_key,)).fetchone()
        if existing and (
            existing["scope_key"] != scope_key or existing["authorization_id"] != authorization_id
        ):
            raise store.HarnessConflict("cost Run identity changed")
        db.execute(
            "INSERT OR IGNORE INTO cost_runs VALUES(?,?,?,?)",
            (run_key, scope_key, authorization_id, store._now()),
        )

    if connection is not None:
        write(connection)
    else:
        with transaction("create_run") as db:
            write(db)


def scope_exists(scope_key: str) -> bool:
    """Read an existing trusted scope without creating an account or allowance."""
    with store._read_connection() as db:
        row = db.execute(
            "SELECT actor,deployment FROM cost_scopes WHERE scope_key=?", (scope_key,)
        ).fetchone()
        return bool(row and row["actor"] == "self" and row["deployment"] == "local")


def scope_view(scope_key: str, *, history: bool = False, limit: int = 100) -> CostScopeView:
    from app.core import cost_epoch, cost_legacy, cost_pricing, cost_tail_policy

    limit = min(200, max(1, limit))
    with store._read_connection() as db:
        db.execute("BEGIN")
        scope = _trusted_scope(db, scope_key)
        now = store._now()
        accounts: list[cost_schema.CostAccountView] = []
        for level, subject in (
            ("scope", scope_key),
            ("user", scope["actor"]),
            ("deployment", scope["deployment"]),
        ):
            rows = db.execute(
                "SELECT * FROM cost_accounts WHERE level=? AND subject=? "
                + ("" if history else "AND period_start<=? AND period_end>? ")
                + "ORDER BY period_start DESC,account_id LIMIT ?",
                ((level, subject, limit) if history else (level, subject, now, now, limit)),
            ).fetchall()
            accounts.extend(_public_account(db, row, history=history, limit=limit) for row in rows)
        requests = [
            _public_request(db, row)
            for row in db.execute(
                "SELECT * FROM cost_requests WHERE scope_key=? "
                "ORDER BY created_at DESC,request_id LIMIT ?",
                (scope_key, limit),
            )
        ]
        grants = [
            _public_authorization(json.loads(row["receipt_json"]))
            for row in db.execute(
                "SELECT g.receipt_json FROM cost_authorizations g JOIN cost_accounts a "
                "ON a.account_id=g.account_id WHERE a.level='scope' AND a.subject=? "
                "ORDER BY g.created_at DESC,g.authorization_id LIMIT ?",
                (scope_key, limit),
            )
        ]
        plan = db.execute(
            "SELECT plan_json FROM cost_completion_plans WHERE scope_key=?",
            (scope_key,),
        ).fetchone()
        return CostScopeView.model_validate(
            {
                **{
                    name: scope[name]
                    for name in (
                        "scope_key",
                        "kind",
                        "scope_id",
                        "actor",
                        "policy_version",
                        "work_version",
                        "plan_version",
                    )
                },
                "enabled": bool(scope["enabled"]),
                "plan_valid": bool(scope["plan_valid"]),
                "accounts": accounts,
                "requests": requests,
                "authorizations": grants,
                "completion_plan": _public_plan(plan),
                "legacy_pending": cost_legacy.unresolved_blockers(db, scope_key, set(DIMENSIONS)),
                "history": history,
                "metering": cost_epoch.public(db),
                "activity_tail_risk": cost_tail_policy.public(db, scope),
                "request_limit": limit,
                "cash_status": cost_pricing.status(
                    [account.model_dump(mode="json") for account in accounts]
                ),
            }
        )


def control_active(
    connection: sqlite3.Connection | None = None,
    *,
    deployment: str = "local",
    actor: str = "self",
) -> bool:
    """An enabled upper account also covers legacy/new consumers sharing its identity."""
    if connection is None:
        with store._read_connection() as db:
            return control_active(db, deployment=deployment, actor=actor)
    from app.core import cost_epoch

    return bool(
        (deployment == "local" and actor == "self" and cost_epoch.receipt(connection))
        or
        connection.execute(
            "SELECT 1 FROM cost_scopes WHERE enabled=1 AND deployment=? AND actor=? LIMIT 1",
            (deployment, actor),
        ).fetchone()
        )


def _scope(db: sqlite3.Connection, key: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM cost_scopes WHERE scope_key=?", (key,)).fetchone()
    if row is None:
        raise store.HarnessNotFound("cost scope not registered")
    return cast(sqlite3.Row, row)


def _accounts(db: sqlite3.Connection, scope: sqlite3.Row) -> list[sqlite3.Row]:
    now = store._now()
    return db.execute(
        "SELECT * FROM cost_accounts WHERE period_start<=? AND period_end>? AND "
        "((level='scope' AND subject=?) OR (level='user' AND subject=?) "
        "OR (level='deployment' AND subject=?)) ORDER BY account_id",
        (now, now, scope["scope_key"], scope["actor"], scope["deployment"]),
    ).fetchall()


def invalidate(scope_key: str, db: sqlite3.Connection) -> None:
    """Must run in the same transaction as a necessary-work/input mutation."""
    row = db.execute("SELECT * FROM cost_scopes WHERE scope_key=?", (scope_key,)).fetchone()
    if not row:
        return
    db.execute(
        "UPDATE cost_scopes SET work_version=work_version+1,plan_valid=0 WHERE scope_key=?",
        (scope_key,),
    )
    db.execute(
        "UPDATE cost_accounts SET obligation_version=obligation_version+1 WHERE "
        "(level='scope' AND subject=?) OR (level='user' AND subject=?) "
        "OR (level='deployment' AND subject=?)",
        (scope_key, row["actor"], row["deployment"]),
    )


def binding_valid(db: sqlite3.Connection, scope: sqlite3.Row, binding: dict[str, Any], *,
                  allow_archived: bool = False) -> None:
    if scope["kind"] != "task":
        operation = db.execute(
            "SELECT * FROM cost_operations WHERE operation_id=? AND scope_key=?",
            (binding.get("operation_id"), scope["scope_key"]),
        ).fetchone()
        if (
            not operation
            or operation["status"] != "running"
            or operation["actor"] != scope["actor"]
            or binding.get("operation_version") != operation["version"]
            or binding.get("input_hash") != operation["input_hash"]
            or operation["owner_boot"] != PROCESS_BOOT
            or operation["owner_pid"] != os.getpid()
            or not hmac.compare_digest(
                str(binding.get("operation_owner", "")), operation["owner_token"]
            )
        ):
            raise store.HarnessOwnerLost("cost operation is stale, closed or not owned")
        return
    if not allow_archived:
        harness_archive.require_live(db, scope["scope_id"])
    attempt_id = binding.get("worker_attempt_id") or binding.get("attempt_id")
    if not attempt_id:
        raise store.HarnessOwnerLost("Task consumption requires an owned worker Attempt")
    row = db.execute(
        "SELECT a.*,t.owner_attempt_id,t.current_revision_id,t.owner_epoch AS task_epoch,"
        "t.status AS task_status,r.task_id AS work_task,w.revision_id AS work_revision,"
        "b.status AS budget_status,b.task_id AS budget_task "
        "FROM harness_attempts a JOIN harness_tasks t ON a.task_id=t.task_id "
        "JOIN harness_work_items w ON w.work_item_id=a.work_item_id "
        "JOIN harness_revisions r ON r.revision_id=w.revision_id "
        "JOIN harness_budget_runs b ON b.budget_run_id=a.budget_run_id "
        "WHERE a.attempt_id=? AND a.task_id=?",
        (attempt_id, scope["scope_id"]),
    ).fetchone()
    if (
        not row
        or row["status"] != "running"
        or row["owner_attempt_id"] != attempt_id
        or row["task_epoch"] != row["owner_epoch"]
        or row["revision_id"] != row["current_revision_id"]
        or binding.get("owner_epoch") != row["owner_epoch"]
        or any(
            binding.get(key) != row[key]
            for key in ("task_id", "revision_id", "work_item_id", "budget_run_id")
        )
        or row["work_task"] != row["task_id"]
        or row["budget_task"] != row["task_id"]
        or row["work_revision"] != row["revision_id"]
        or row["task_status"] != "running"
        or row["budget_status"] != "active"
        or any(
            binding.get(key) is not None and binding[key] != row[key]
            for key in ("action_id", "trace_run_id")
        )
    ):
        raise store.HarnessOwnerLost("cost request lost its Task/Revision/owner epoch")
    run = db.execute(
        "SELECT scope_key FROM cost_runs WHERE run_key=?", (row["budget_run_id"],)
    ).fetchone()
    if not run or run["scope_key"] != scope["scope_key"]:
        raise store.HarnessOwnerLost("cost Run is not bound to this Task scope")
    from app.core import cost_legacy

    revision = store._revision_record(db, row["revision_id"])
    cost_legacy.require_binding(revision, binding)
    cost_legacy.require_attempt_binding(db, str(attempt_id), binding)


def _covers_step(
    db: sqlite3.Connection,
    scope: sqlite3.Row,
    step: dict[str, Any],
    request: sqlite3.Row | dict[str, Any],
) -> bool:
    if not step or request["state"] not in {"reserved", "dispatching"}:
        return False
    payload = json.loads(request["evidence_json"])
    if payload.get("step_key") != step["step_key"]:
        return False
    binding = json.loads(request["binding_json"])
    try:
        binding_valid(db, scope, binding)
    except store.HarnessOwnerLost:
        return False
    expected = step.get("coverage")
    if not expected:
        # Only explicitly estimated author/future steps may lack exact review metadata.
        # Still require same Task revision/work or operation, not a bare step_key.
        return False
    if any(binding.get(key) != value for key, value in expected["binding"].items()):
        return False
    actual = payload.get("evidence", {})
    return all(actual.get(key) == value for key, value in expected["evidence"].items())


def install_completion_plan(
    scope_key: str,
    *,
    steps: list[dict[str, Any]],
    expected_work_version: int,
    expected_plan_version: int,
    expected_accounts: dict[str, int],
    basis: dict[str, Any],
    binding: dict[str, Any] | None = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Estimates are prepared outside the transaction, then installed with one CAS.

    step_key identifies necessary work, not a candidate or a retry. Amounts are the
    remaining obligations; live requests already covering a step are subtracted here.
    """
    unique: set[str] = set()
    for step in steps:
        key = step.get("step_key")
        if not isinstance(key, str) or not key or key in unique or not step.get("work_key"):
            raise store.HarnessValidationError("completion steps require unique stable identities")
        unique.add(key)
        _amounts(step["amounts"])
    with _write("install_completion_plan", connection) as db:
        scope = _scope(db, scope_key)
        if scope["kind"] == "task":
            harness_archive.require_live(db, scope["scope_id"])
        if binding:
            binding_valid(db, scope, binding)
        accounts = _accounts(db, scope)
        if (
            scope["work_version"] != expected_work_version
            or scope["plan_version"] != expected_plan_version
            or {a["account_id"]: a["obligation_version"] for a in accounts} != expected_accounts
        ):
            raise store.HarnessConflict("completion estimate snapshot changed; replan required")
        plan = {
            "scope_key": scope_key,
            "steps": steps,
            "basis": basis,
            "policy_version": POLICY_VERSION,
            "work_version": expected_work_version,
            "version": expected_plan_version + 1,
        }
        db.execute("DELETE FROM cost_obligations WHERE scope_key=?", (scope_key,))
        for step in steps:
            for dimension, amount in step["amounts"].items():
                covered = 0
                for row in db.execute(
                    "SELECT r.*,c.amount AS converted_amount,d.reserved AS dim_reserved,"
                    "d.confirmed AS dim_confirmed FROM cost_conversions c "
                    "JOIN cost_requests r ON r.request_id=c.request_id "
                    "JOIN cost_request_dimensions d ON d.request_id=c.request_id "
                    "AND d.dimension=c.dimension WHERE c.scope_key=? AND c.step_key=? "
                    "AND c.dimension=? AND r.state IN ('reserved','dispatching')",
                    (scope_key, step["step_key"], dimension),
                ):
                    if _covers_step(db, scope, step, row):
                        covered += (
                            max(0, row["dim_reserved"] - row["dim_confirmed"])
                            if row["kind"] == "activity"
                            else row["converted_amount"]
                        )
                db.execute(
                    "INSERT INTO cost_obligations VALUES(?,?,?,?,?,?,?)",
                    (
                        scope_key,
                        step["step_key"],
                        step["work_key"],
                        dimension,
                        amount,
                        min(amount, covered),
                        plan["version"],
                    ),
                )
        db.execute(
            "INSERT INTO cost_completion_plans VALUES(?,?,?,?,?,?) ON CONFLICT(scope_key) "
            "DO UPDATE SET version=excluded.version,work_version=excluded.work_version,"
            "payload_hash=excluded.payload_hash,plan_json=excluded.plan_json,updated_at=excluded.updated_at",
            (
                scope_key,
                plan["version"],
                expected_work_version,
                digest(plan),
                store._json(plan),
                store._now(),
            ),
        )
        changed = db.execute(
            "UPDATE cost_scopes SET plan_valid=1,plan_version=? WHERE scope_key=? "
            "AND work_version=? AND plan_version=?",
            (plan["version"], scope_key, expected_work_version, expected_plan_version),
        ).rowcount
        if changed != 1:
            raise store.HarnessConflict("completion plan CAS lost")
        db.execute(
            "UPDATE cost_accounts SET obligation_version=obligation_version+1 "
            "WHERE account_id IN (SELECT account_id FROM cost_accounts WHERE "
            "(level='scope' AND subject=?) OR (level='user' AND subject=?) "
            "OR (level='deployment' AND subject=?))",
            (scope_key, scope["actor"], scope["deployment"]),
        )
        _event(db, f"plan:{scope_key}:{plan['version']}", scope_key, "completion_plan", plan)
        return plan


def plan_snapshot(
    scope_key: str, *, connection: sqlite3.Connection | None = None
) -> dict[str, Any]:
    def read(db: sqlite3.Connection) -> dict[str, Any]:
        row = _scope(db, scope_key)
        return {
            "work_version": row["work_version"],
            "plan_version": row["plan_version"],
            "plan_valid": bool(row["plan_valid"]),
            "accounts": {a["account_id"]: a["obligation_version"] for a in _accounts(db, row)},
        }

    if connection is not None:
        return read(connection)
    with store._read_connection() as db:
        db.execute("BEGIN")
        return read(db)


def _protection(db: sqlite3.Connection, account: sqlite3.Row) -> bool:
    if account["period_end"] <= store._now():
        # Future work belongs to the next period. Original consumption/unknown stays here.
        db.execute(
            "UPDATE cost_balances SET protected=0 WHERE account_id=?", (account["account_id"],)
        )
        return True
    from app.core import cost_pricing

    column = {"scope": "scope_key", "user": "actor", "deployment": "deployment"}[account["level"]]
    scopes = db.execute(
        f"SELECT * FROM cost_scopes WHERE enabled=1 AND {column}=?", (account["subject"],)
    ).fetchall()
    if any(not row["plan_valid"] for row in scopes):
        return False
    amounts = db.execute(
        f"SELECT o.dimension,SUM(MAX(0,o.amount-o.converted)) AS amount "
        f"FROM cost_obligations o JOIN cost_scopes s ON s.scope_key=o.scope_key "
        f"WHERE s.enabled=1 AND s.{column}=? "
        "AND o.dimension<>'cash_micros' GROUP BY o.dimension",
        (account["subject"],),
    ).fetchall()
    db.execute("UPDATE cost_balances SET protected=0 WHERE account_id=?", (account["account_id"],))
    for amount in amounts:
        db.execute(
            "INSERT INTO cost_balances(account_id,dimension,protected) VALUES(?,?,?) "
            "ON CONFLICT(account_id,dimension) DO UPDATE SET protected=excluded.protected",
            (account["account_id"], amount["dimension"], amount["amount"]),
        )
    cash = cost_pricing.future_cash_protected(db, account)
    if cash:
        db.execute(
            "INSERT INTO cost_balances(account_id,dimension,protected) "
            "VALUES(?,'cash_micros',?) ON CONFLICT(account_id,dimension) "
            "DO UPDATE SET protected=excluded.protected",
            (account["account_id"], cash),
        )
    db.execute(
        "UPDATE cost_accounts SET protection_version=obligation_version WHERE account_id=?",
        (account["account_id"],),
    )
    return True


def refresh_protection(scope_key: str, *, expected_work_version: int, reason: str) -> None:
    """Publish one coherent projection; never grant, settle or dispatch anything."""
    from app.core.cost_runtime import CostControlStop

    with transaction("refresh_protection") as db:
        scope = _trusted_scope(db, scope_key)
        if not scope["enabled"] or scope["work_version"] != expected_work_version:
            raise store.HarnessConflict(
                "scope changed or is not enabled; refresh before replanning")
        scopes = db.execute(
            "SELECT * FROM cost_scopes WHERE enabled=1 AND deployment=? AND actor=? "
            "ORDER BY scope_key", (scope["deployment"], scope["actor"]),
        ).fetchall()
        if any(not row["plan_valid"] for row in scopes):
            raise store.HarnessConflict("necessary work changed; replan required")
        accounts = {}
        for row in scopes:
            current = _accounts(db, row)
            blockers = _account_blockers(db, row, current)
            if blockers:
                raise CostControlStop(_decision(row, decision="deny", blockers=blockers))
            accounts.update({account["account_id"]: account for account in current})
        versions = {}
        for key, account in accounts.items():
            if not _protection(db, account):
                raise store.HarnessConflict("shared necessary work changed; replan required")
            versions[key] = {"version": account["version"],
                             "obligation_version": account["obligation_version"],
                             "protection_version": account["obligation_version"]}
        _event(db, "protection-refresh:" + uuid.uuid4().hex, scope_key, "protection_refresh", {
            "actor": scope["actor"], "reason": reason, "work_version": scope["work_version"],
            "plan_versions": {row["scope_key"]: row["plan_version"] for row in scopes},
            "accounts": versions,
        })


def _account_blockers(
    db: sqlite3.Connection, scope: sqlite3.Row, accounts: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    """Every configured cycle remains a constraint; rollover never grants resources."""
    blockers: list[dict[str, Any]] = []
    levels = {row["level"] for row in accounts}
    for level in sorted({"deployment", "user", "scope"} - levels):
        blockers.append(
            {"reason_code": "account_not_authorized", "resolution": f"明确{level}当前周期限额"}
        )
    configured = db.execute(
        "SELECT DISTINCT level,cycle FROM cost_accounts WHERE "
        "(level='scope' AND subject=?) OR (level='user' AND subject=?) "
        "OR (level='deployment' AND subject=?)",
        (scope["scope_key"], scope["actor"], scope["deployment"]),
    ).fetchall()
    for row in configured:
        if not any(a["level"] == row["level"] and a["cycle"] == row["cycle"] for a in accounts):
            blockers.append({
                "reason_code": "period_not_authorized",
                "resolution": f"明确{row['level']}的{row['cycle']}新周期限额；周期切换不自动发额度",
            })
    return blockers


def _activity_tail_blockers(
    db: sqlite3.Connection, scope: sqlite3.Row, binding: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """An unproved execution tail is distinct from its retained numeric reservation.

    Match original shared account subjects across scopes AND periods. Neither a
    rollover, a zero remaining reservation, nor an ordinary estimate/bound-ack
    proves a stopped channel's total. A verified complete final may resolve it.
    """
    from app.core import cost_tail_policy

    accepted = cost_tail_policy.accepted_tails(db, scope, binding)
    # Exclude only an exact applicable immutable bundle, before the bounded result
    # limit. Accepted old rows must never hide a later unproved tail.
    exclude = "AND r.request_id NOT IN (" + ",".join("?" for _ in accepted) + ") " \
        if accepted else ""
    rows = db.execute(
        "SELECT e.event_key,r.*,d.confirmed,d.unknown FROM cost_events e "
        "JOIN cost_requests r ON r.request_id=e.target "
        "JOIN cost_request_dimensions d ON d.request_id=r.request_id "
        "AND d.dimension='active_microseconds' "
        "WHERE e.operation='activity_tail_unproven' AND d.status!='confirmed' "
        "AND EXISTS(SELECT 1 FROM cost_request_accounts ra JOIN cost_accounts a "
        "ON a.account_id=ra.account_id WHERE ra.request_id=r.request_id AND "
        "((a.level='deployment' AND a.subject=?) OR (a.level='user' AND a.subject=?) "
        "OR (a.level='scope' AND a.subject=?))) " + exclude + "ORDER BY e.event_key LIMIT 20",
        (scope["deployment"], scope["actor"], scope["scope_key"], *accepted),
    ).fetchall()
    blockers = []
    for row in rows:
        diagnostic = cost_tail_policy.diagnostic(db, row, scope=scope, binding=binding)
        blockers.append({
            "reason_code": "activity_tail_unproven", "source_key": row["event_key"],
            "dimension": "active_microseconds", "confirmed": row["confirmed"],
            "unknown": row["unknown"], "activity_tail": diagnostic,
            "resolution": ("原请求 " + row["request_id"] + "（来源Task "
                           + str(diagnostic["source_task_id"] or "未记录") + "）："
                           + diagnostic["resolution"]),
        })
    return blockers


def _decision(
    scope: sqlite3.Row | None,
    *,
    decision: str = "allow",
    request_hash: str | None = None,
    reservation: str | None = None,
    blockers: list[dict[str, Any]] | None = None,
    accounts: dict[str, dict[str, int]] | None = None,
) -> Any:
    from app.schemas.cost import CostDecision

    return CostDecision.model_validate(
        {
            "decision": decision,
            "evaluated_at": store._now(),
            "policy_version": POLICY_VERSION,
            "scope_key": scope["scope_key"] if scope else None,
            "request_hash": request_hash,
            "work_version": scope["work_version"] if scope else None,
            "plan_version": scope["plan_version"] if scope else None,
            "reservation": reservation,
            "blockers": blockers or [],
            "account_versions": accounts or {},
        }
    )


def reserve_request(
    scope_key: str,
    *,
    idempotency_key: str,
    logical_id: str,
    kind: str,
    route: dict[str, Any],
    request_hash: str,
    amounts: dict[str, int],
    binding: dict[str, Any],
    step_key: str | None = None,
    expected_work_version: int | None = None,
    expected_plan_version: int | None = None,
    expected_accounts: dict[str, int] | None = None,
    evidence: dict[str, Any] | None = None,
    cash_bound: dict[str, Any] | None = None,
    preflight: bool = False,
    connection: sqlite3.Connection | None = None,
) -> Any:
    """Successful duplicate precedes stale owner/plan checks; only a new CAS may send."""
    from app.core import cost_pricing

    _amounts(amounts)
    if not idempotency_key or not logical_id:
        raise store.HarnessValidationError("request identity required")
    payload = {
        "logical_id": logical_id,
        "kind": kind,
        "route": route,
        "request_hash": request_hash,
        "amounts": amounts,
        "binding": binding,
        "step_key": step_key,
        "evidence": evidence or {},
        "cash_bound": cash_bound,
    }
    hashed = digest(payload)
    with _write("reserve_request", connection) as db:
        scope = _scope(db, scope_key)
        prior = db.execute(
            "SELECT * FROM cost_requests WHERE scope_key=? AND idempotency_key=?",
            (scope_key, idempotency_key),
        ).fetchone()
        if prior:
            if prior["payload_hash"] != hashed:
                raise store.HarnessConflict("request key reused for a different final request")
            return _decision(scope, request_hash=request_hash, reservation=prior["request_id"])
        binding_valid(db, scope, binding)
        from app.core import cost_legacy

        blockers = cost_legacy.unresolved_blockers(
            db, scope_key, cost_legacy.controlled_dimensions(db, scope_key))
        if not scope["enabled"]:
            blockers.append(
                {"reason_code": "scope_not_enabled", "resolution": "明确范围及授权后启用成本政策"}
            )
        if (
            not scope["plan_valid"]
            or expected_work_version != scope["work_version"]
            or expected_plan_version != scope["plan_version"]
        ):
            blockers.append(
                {
                    "reason_code": "completion_plan_stale",
                    "resolution": "按当前必要工作重新估算收尾计划",
                }
            )
        accounts = _accounts(db, scope)
        cash_accounts = {
            account["account_id"]: account
            for account in accounts
            if db.execute(
                "SELECT 1 FROM cost_balances WHERE account_id=? "
                "AND dimension='cash_micros' AND allowance IS NOT NULL",
                (account["account_id"],),
            ).fetchone()
        }
        cash_currencies = {account["currency"] for account in cash_accounts.values()}
        currency = next(iter(cash_currencies)) if len(cash_currencies) == 1 else None
        cash_quote = cost_pricing.quote(
            db,
            kind=kind,
            route=route,
            request_hash=request_hash,
            currency=currency,
            bounds=cash_bound,
        )
        # Caller estimates cannot create cash. Only the versioned quote may do so.
        amounts = {name: value for name, value in amounts.items() if name != "cash_micros"}
        if cash_quote["status"] == "known" and kind != "activity":
            amounts["cash_micros"] = cash_quote["cash_micros"]
        payload = payload | {"amounts": amounts, "cash_quote": cash_quote}
        if len(cash_currencies) > 1:
            blockers.append(
                {
                    "reason_code": "cash_currency_conflict",
                    "dimension": "cash_micros",
                    "resolution": "现金账户币种不一致；按原币种分别配置，不自动汇率换算",
                }
            )
        if expected_accounts is not None and expected_accounts != {
            a["account_id"]: a["obligation_version"] for a in accounts
        }:
            blockers.append(
                {
                    "reason_code": "account_obligations_stale",
                    "resolution": "账户义务已变化，重新取得工作与账户快照",
                }
            )
        blockers.extend(_account_blockers(db, scope, accounts))
        blockers.extend(_activity_tail_blockers(db, scope, binding))
        for breach in db.execute(
            "SELECT event_key FROM cost_events e WHERE target=? "
            "AND operation='upper_bound_breach' AND NOT EXISTS (SELECT 1 FROM cost_events a "
            "WHERE a.event_key='bound-ack:'||e.event_key) LIMIT 1",
            (scope_key,),
        ):
            blockers.append(
                {
                    "reason_code": "upper_bound_invalid",
                    "resolution": "实际消费超过预占上界；先核对该请求、修正上界并明确解除暂停："
                    + breach[0],
                }
            )
        conversions: dict[str, int] = {}
        if step_key:
            plan_row = db.execute(
                "SELECT plan_json FROM cost_completion_plans WHERE scope_key=?", (scope_key,)
            ).fetchone()
            step: dict[str, Any] = (
                next((s for s in json.loads(plan_row[0])["steps"] if s["step_key"] == step_key), {})
                if plan_row
                else {}
            )
            exact = _covers_step(
                db,
                scope,
                step,
                {
                    "state": "reserved",
                    "evidence_json": store._json(payload),
                    "binding_json": store._json(binding),
                },
            )
            if not exact:
                blockers.append(
                    {
                        "reason_code": "completion_step_stale",
                        "resolution": "必要工作步骤不存在或请求输入已变化，按当前工作重新估算",
                    }
                )
            live = db.execute(
                "SELECT * FROM cost_requests WHERE scope_key=? "
                "AND state IN ('reserved','dispatching') "
                "AND json_extract(evidence_json,'$.step_key')=?",
                (scope_key, step_key),
            ).fetchall()
            if kind != "activity" and any(_covers_step(db, scope, step, r) for r in live):
                blockers.append(
                    {"reason_code": "step_inflight", "resolution": "等待同一步骤已领取的请求结算"}
                )
            if exact and cash_accounts and kind != "activity":
                projected = step.get("cash_pricing")
                if (
                    isinstance(projected, dict)
                    and projected.get("proof_type") == cost_pricing.ZERO_PROJECTION_VERSION
                ):
                    if cost_pricing.bind_zero_projection(
                        db,
                        projected,
                        quote_proof=cash_quote,
                        kind=kind,
                        route=route,
                        request_hash=request_hash,
                    ):
                        payload["cash_future_projection"] = projected
                    else:
                        blockers.append(
                            {
                                "reason_code": "cash_projection_stale",
                                "dimension": "cash_micros",
                                "resolution": "按最终路由重新估算必要工作的零边际证明",
                            }
                        )
            if exact:
                for row in db.execute(
                    "SELECT * FROM cost_obligations WHERE scope_key=? AND step_key=?",
                    (scope_key, step_key),
                ):
                    if row["dimension"] not in amounts:
                        continue
                    remaining = max(0, row["amount"] - row["converted"])
                    conversions[row["dimension"]] = (
                        min(amounts.get(row["dimension"], 0), remaining)
                        if kind == "activity" or not step.get("single_request")
                        else remaining
                    )
        for account in accounts:
            ready = _protection(db, account)
            if not ready:
                blockers.append(
                    {
                        "reason_code": "future_obligations_stale",
                        "account_id": account["account_id"],
                        "resolution": "先刷新同一账户下全部有效工作的必要义务",
                    }
                )
            balances = {
                r["dimension"]: r
                for r in db.execute(
                    "SELECT * FROM cost_balances WHERE account_id=?", (account["account_id"],)
                )
            }
            for dimension in {"model_requests", "active_microseconds"}:
                if dimension not in balances or balances[dimension]["allowance"] is None:
                    blockers.append(
                        {
                            "reason_code": "dimension_not_authorized",
                            "dimension": dimension,
                            "account_id": account["account_id"],
                            "resolution": "提交该维度明确增量授权",
                        }
                    )
            for dimension, balance in balances.items():
                if balance["allowance"] is None:
                    continue
                required = amounts.get(dimension, 0)
                if dimension == "cash_micros":
                    if cash_quote["status"] != "known":
                        blockers.append(
                            {
                                "reason_code": cash_quote["reason_code"],
                                "dimension": dimension,
                                "account_id": account["account_id"],
                                "resolution": "补齐实际路由可靠计价契约及最终请求上界",
                            }
                        )
                    elif kind != "activity" and cash_quote["currency"] != account["currency"]:
                        blockers.append(
                            {
                                "reason_code": "cash_currency_conflict",
                                "dimension": dimension,
                                "account_id": account["account_id"],
                                "resolution": "按原币种核对现金账户；不自动汇率换算",
                            }
                        )
                    if cost_pricing.future_cash_unknown(
                        db,
                        account,
                        scope_key=scope_key,
                        step_key=step_key,
                        conversions=conversions,
                    ):
                        blockers.append(
                            {
                                "reason_code": "future_cash_unknown",
                                "dimension": dimension,
                                "account_id": account["account_id"],
                                "resolution": "补齐该账户全部必要未来工作的可靠现金上界",
                            }
                        )
                protected = max(0, balance["protected"] - conversions.get(dimension, 0))
                occupied = sum(
                    balance[k] for k in ("confirmed", "estimated", "inflight", "unknown")
                )
                available = balance["allowance"] - occupied - protected
                if required > available:
                    blockers.append(
                        {
                            "reason_code": "limit_exceeded",
                            "account_id": account["account_id"],
                            "period_start": account["period_start"],
                            "period_end": account["period_end"],
                            "dimension": dimension,
                            "unit": dimension,
                            "limit": balance["allowance"],
                            "confirmed": balance["confirmed"],
                            "estimated": balance["estimated"],
                            "inflight": balance["inflight"],
                            "unknown": balance["unknown"],
                            "protected": protected,
                            "required": required,
                            "available": available,
                            "shortfall": required - available,
                            "resolution": "等待在途结算、优化必要计划或提交该维明确增量",
                        }
                    )
        if blockers:
            decision = (
                "replan" if any(b["reason_code"].endswith("stale") for b in blockers) else "deny"
            )
            if decision == "deny" and all(
                b["reason_code"] == "step_inflight"
                or b["reason_code"] == "limit_exceeded"
                and b.get("inflight", 0) >= b.get("shortfall", 1)
                for b in blockers
            ):
                decision = "wait"
            return _decision(scope, decision=decision, request_hash=request_hash, blockers=blockers)
        if preflight:
            return _decision(scope, request_hash=request_hash)
        request_id = uuid.uuid4().hex
        now = store._now()
        committed_plan = scope["plan_version"] + 1
        if (
            db.execute(
                "UPDATE cost_scopes SET plan_version=? WHERE scope_key=? AND "
                "work_version=? AND plan_version=?",
                (committed_plan, scope_key, expected_work_version, expected_plan_version),
            ).rowcount
            != 1
        ):
            raise store.HarnessConflict("request conversion plan CAS lost")
        db.execute(
            "INSERT INTO "
            "cost_requests(request_id,scope_key,idempotency_key,payload_hash,logical_id,"
            "kind,route_json,binding_json,state,created_at,evidence_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                request_id,
                scope_key,
                idempotency_key,
                hashed,
                logical_id,
                kind,
                store._json(route),
                store._json(binding),
                "reserved",
                now,
                store._json(
                    {
                        **payload,
                        "work_version": expected_work_version,
                        "plan_version": expected_plan_version,
                        "admitted_plan_version": committed_plan,
                        "dispatch_expires_at": (
                            datetime.now(UTC) + timedelta(seconds=120)
                        ).isoformat(),
                    }
                ),
            ),
        )
        for dimension, amount in amounts.items():
            db.execute(
                "INSERT INTO cost_request_dimensions(request_id,dimension,reserved) VALUES(?,?,?)",
                (request_id, dimension, amount),
            )
        for dimension, amount in conversions.items():
            db.execute(
                "UPDATE cost_obligations SET converted=converted+? WHERE scope_key=? "
                "AND step_key=? AND dimension=?",
                (amount, scope_key, step_key, dimension),
            )
            db.execute(
                "INSERT INTO cost_conversions VALUES(?,?,?,?,?)",
                (request_id, scope_key, step_key, dimension, amount),
            )
        for account in accounts:
            aid = account["account_id"]
            db.execute("INSERT INTO cost_request_accounts VALUES(?,?)", (request_id, aid))
            for dimension, amount in amounts.items():
                if dimension == "cash_micros" and (
                    not cash_quote["currency"] or account["currency"] != cash_quote["currency"]
                ):
                    continue  # Request retains original-currency evidence.
                db.execute(
                    "INSERT INTO cost_balances(account_id,dimension,inflight) VALUES(?,?,?) "
                    "ON CONFLICT(account_id,dimension) DO UPDATE SET "
                    "inflight=inflight+excluded.inflight",
                    (aid, dimension, amount),
                )
            db.execute(
                "UPDATE cost_accounts SET obligation_version=obligation_version+1 WHERE "
                "account_id=?",
                (aid,),
            )
            _protection(db, account)
            db.execute("UPDATE cost_accounts SET version=version+1 WHERE account_id=?", (aid,))
        _event(db, "reserve:" + request_id, request_id, "reserve", payload)
        return _decision(
            _scope(db, scope_key),
            request_hash=request_hash,
            reservation=request_id,
            accounts={
                a["account_id"]: {
                    "obligation_version": a["obligation_version"],
                    "protection_version": a["protection_version"],
                }
                for a in _accounts(db, scope)
            },
        )


def claim_dispatch(request_id: str, *, connection: sqlite3.Connection | None = None) -> bool:
    from app.core import cost_pricing
    from app.core.cost_runtime import CostControlStop

    with _write("claim_dispatch", connection) as db:
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        if not row:
            raise store.HarnessNotFound("cost reservation not found")
        if row["state"] != "reserved":
            return False
        scope = _scope(db, row["scope_key"])
        binding = json.loads(row["binding_json"])
        binding_valid(db, scope, binding)
        if blockers := _activity_tail_blockers(db, scope, binding):
            raise CostControlStop(_decision(scope, decision="wait", blockers=blockers))
        from app.core import cost_legacy

        if cost_legacy.unresolved_blockers(
            db, scope["scope_key"], cost_legacy.controlled_dimensions(db, scope["scope_key"])
        ):
            raise store.HarnessConflict("legacy evidence changed before dispatch; reconcile first")
        if db.execute(
            "SELECT 1 FROM cost_events e WHERE target=? AND operation='upper_bound_breach' "
            "AND NOT EXISTS (SELECT 1 FROM cost_events a "
            "WHERE a.event_key='bound-ack:'||e.event_key) LIMIT 1",
            (row["scope_key"],),
        ).fetchone():
            raise store.HarnessConflict("upper bound guarantee suspended pending review")
        payload = json.loads(row["evidence_json"])
        if (
            not scope["enabled"]
            or not scope["plan_valid"]
            or payload.get("work_version") != scope["work_version"]
            or payload.get("admitted_plan_version") != scope["plan_version"]
        ):
            raise store.HarnessConflict("reserved request plan changed before dispatch")
        cost_pricing.require_dispatch_price(db, row)
        now = store._now()
        if (
            now >= payload["dispatch_expires_at"]
            or db.execute(
                "SELECT 1 FROM cost_request_accounts r JOIN cost_accounts a ON "
                "a.account_id=r.account_id "
                "WHERE r.request_id=? AND a.period_end<=? LIMIT 1",
                (request_id, now),
            ).fetchone()
        ):
            raise store.HarnessConflict(
                "unsent reservation expired; release and reapply in current period"
            )
        for account in db.execute(
            "SELECT a.* FROM cost_accounts a JOIN cost_request_accounts r "
            "ON a.account_id=r.account_id WHERE r.request_id=?",
            (request_id,),
        ).fetchall():
            if db.execute(
                "SELECT 1 FROM cost_balances WHERE account_id=? "
                "AND dimension='cash_micros' AND allowance IS NOT NULL",
                (account["account_id"],),
            ).fetchone() and cost_pricing.future_cash_unknown(db, account):
                raise store.HarnessConflict("necessary cash pricing changed before dispatch")
            if not _protection(db, account):
                raise store.HarnessConflict("future obligations changed before dispatch")
            if db.execute(
                "SELECT 1 FROM cost_balances WHERE account_id=? AND allowance IS NOT NULL "
                "AND confirmed+estimated+inflight+unknown+protected>allowance LIMIT 1",
                (account["account_id"],),
            ).fetchone():
                raise store.HarnessConflict(
                    "account no longer covers the reserved request and necessary work"
                )
        review = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
        changed = db.execute(
            "UPDATE cost_requests SET state='dispatching',version=version+1,"
            "dispatched_at=?,review_at=?,review_due_at=?,review_state='scheduled' "
            "WHERE request_id=? AND state='reserved'",
            (now, review, review, request_id),
        ).rowcount
        if changed:
            if row["kind"] == "activity":
                from app.core.cost_monitoring import observe_activity

                observe_activity()
            _event(
                db,
                "dispatch:" + request_id,
                request_id,
                "dispatch_intent",
                {"at": now, "payload_hash": digest(payload)},
            )
        return bool(changed)


def settle_request(
    request_id: str,
    *,
    values: dict[str, int],
    unknown: set[str] | None = None,
    estimated: set[str] | None = None,
    evidence: dict[str, Any],
    event_key: str,
    not_sent: bool = False,
    expected_version: int | None = None,
    unknown_totals: dict[str, int] | None = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Dimension evidence replaces its previous projection, always in original periods.

    Unknown estimates retain the full reservation. Late provider evidence may resolve
    only supplied dimensions, including after the worker lost content ownership.
    """
    if values:
        _amounts(values)
    unknown = unknown or set()
    estimated = estimated or set()
    unknown_totals = unknown_totals or {}
    if unknown_totals:
        _amounts(unknown_totals)
        if (not set(unknown_totals) <= unknown or expected_version is None
                or not evidence.get("worker_stopped")
                or not evidence.get("stopped_observation_event")):
            raise store.HarnessValidationError("unknown envelope requires stopped-worker evidence")
    if not (unknown | estimated) <= DIMENSIONS or not estimated <= set(values):
        raise store.HarnessValidationError(
            "unknown/estimated dimensions must match supplied evidence"
        )
    payload = {
        "values": values,
        "unknown": sorted(unknown),
        "estimated": sorted(estimated),
        "evidence": evidence,
        "not_sent": not_sent,
    }
    if unknown_totals:
        payload["unknown_totals"] = unknown_totals
    if not evidence or set(values) & unknown:
        raise store.HarnessValidationError("dimension settlement requires disjoint evidence")
    with _write("settle_request", connection) as db:
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        if not row:
            raise store.HarnessNotFound("cost request not found")
        prior = db.execute(
            "SELECT payload_hash,target,operation FROM cost_events WHERE event_key=?", (event_key,)
        ).fetchone()
        if prior:
            if (
                prior["payload_hash"] != digest(payload)
                or prior["target"] != request_id
                or prior["operation"] != "settle"
            ):
                raise store.HarnessConflict("settlement key reused with different evidence")
            return dict(row) | {"created": False}
        if expected_version is not None and row["version"] != expected_version:
            raise store.HarnessConflict("request changed before reconciliation")
        if not_sent and row["state"] == "released":
            return dict(row) | {"created": False}
        if not_sent and row["state"] != "reserved" and not evidence.get("not_sent_proof"):
            raise store.HarnessValidationError(
                "dispatch intent requires positive not-sent evidence"
            )
        accounts = db.execute(
            "SELECT a.* FROM cost_request_accounts r JOIN cost_accounts a "
            "ON a.account_id=r.account_id WHERE request_id=?",
            (request_id,),
        ).fetchall()
        dimensions = {
            r["dimension"]: r
            for r in db.execute(
                "SELECT * FROM cost_request_dimensions WHERE request_id=?", (request_id,)
            )
        }
        if not_sent and any(d["confirmed"] or d["estimated"] for d in dimensions.values()):
            raise store.HarnessConflict("observed consumption cannot be released as not sent")
        if not not_sent and (not row["dispatched_at"] or row["state"] == "released"):
            raise store.HarnessConflict(
                "consumption evidence requires an actually claimed dispatch"
            )
        targets = set(dimensions) if not_sent else set(values) | unknown
        if not set(values) <= set(evidence.get("dimension_totals", [])):
            raise store.HarnessValidationError(
                "settlement requires complete totals for supplied dimensions; partial evidence "
                "retains unknown"
            )
        quote_currency = json.loads(row["evidence_json"]).get("cash_quote", {}).get("currency")
        for dimension in targets:
            old = dimensions.get(dimension)
            partial = old["confirmed"] if old and row["kind"] == "activity" else 0
            amount = 0 if not_sent else values.get(dimension, 0)
            status = (
                "released"
                if not_sent
                else "unknown"
                if dimension in unknown
                else "estimated"
                if dimension in estimated
                else "confirmed"
            )
            if old and old["status"] == "confirmed" and status != "confirmed":
                continue  # weaker late evidence cannot erase a confirmed dimension
            if old and old["status"] == "estimated" and status == "unknown":
                continue  # late incomplete evidence cannot refund an explicit estimate
            if status == "estimated" and (
                expected_version is None or not old or old["status"] != "unknown"
            ):
                raise store.HarnessConflict(
                    "estimate closure requires versioned unknown reconciliation"
                )
            if (
                old
                and old["status"] == "confirmed"
                and amount != old["confirmed"]
                and expected_version is None
            ):
                raise store.HarnessConflict(
                    "conflicting confirmed evidence requires versioned reconciliation"
                )
            if partial and ((not_sent) or (status == "confirmed" and amount < partial)):
                raise store.HarnessConflict("activity evidence cannot erase confirmed time")
            retained = max(
                max(0, amount - partial), max(0, old["reserved"] - partial) if old else 0,
                max(0, unknown_totals.get(dimension, 0) - partial),
                old["unknown"] if old and status == "unknown" else 0,
            )
            if status == "estimated":
                assert old is not None
                retained = old[
                    "unknown"
                ]  # close the original conservative amount, never mint balance
                if amount != partial + retained:
                    raise store.HarnessValidationError(
                        "estimate closure must retain the original unknown total"
                    )
            if (
                status == "confirmed"
                and amount > (old["reserved"] if old else 0)
                and any(
                    db.execute(
                        "SELECT 1 FROM cost_balances WHERE account_id=? AND dimension=? "
                        "AND allowance IS NOT NULL",
                        (account["account_id"], dimension),
                    ).fetchone()
                    for account in accounts
                    if dimension != "cash_micros"
                    or (quote_currency and account["currency"] == quote_currency)
                )
            ):
                _event(
                    db,
                    f"bound:{request_id}:{dimension}:{amount}",
                    row["scope_key"],
                    "upper_bound_breach",
                    {
                        "request_id": request_id,
                        "dimension": dimension,
                        "reserved": old["reserved"] if old else 0,
                        "actual": amount,
                        "route": json.loads(row["route_json"]),
                        "policy": POLICY_VERSION,
                        "accounts": [dict(account) for account in accounts],
                        "guarantee": "suspended_pending_upper_bound_review",
                    },
                )
            if old is None:
                db.execute(
                    "INSERT INTO cost_request_dimensions(request_id,dimension,reserved) "
                    "VALUES(?,?,0)",
                    (request_id, dimension),
                )
            for account in accounts:
                if dimension == "cash_micros" and (
                    not quote_currency or account["currency"] != quote_currency
                ):
                    continue  # Never add different or unnamed currencies.
                old_values = {
                    key: (old[key] if old else 0) for key in ("confirmed", "estimated", "unknown")
                }
                inflight = (
                    max(0, old["reserved"] - partial) if old and old["status"] == "reserved" else 0
                )
                db.execute(
                    "INSERT OR IGNORE INTO cost_balances(account_id,dimension) VALUES(?,?)",
                    (account["account_id"], dimension),
                )
                db.execute(
                    "UPDATE cost_balances SET inflight=inflight-?,confirmed=confirmed-?+?,"
                    "estimated=estimated-?+?,unknown=unknown-?+? WHERE account_id=? AND "
                    "dimension=?",
                    (
                        inflight,
                        old_values["confirmed"],
                        amount if status == "confirmed" else partial,
                        old_values["estimated"],
                        retained if status == "estimated" else 0,
                        old_values["unknown"],
                        retained if status == "unknown" else 0,
                        account["account_id"],
                        dimension,
                    ),
                )
                db.execute(
                    "UPDATE cost_accounts SET version=version+1 WHERE account_id=?",
                    (account["account_id"],),
                )
            db.execute(
                "UPDATE cost_request_dimensions SET status=?,confirmed=?,estimated=?,unknown=? "
                "WHERE request_id=? AND dimension=?",
                (
                    status,
                    amount if status == "confirmed" else partial,
                    retained if status == "estimated" else 0,
                    retained if status == "unknown" else 0,
                    request_id,
                    dimension,
                ),
            )
        unresolved = db.execute(
            "SELECT COUNT(*) FROM cost_request_dimensions WHERE request_id=? "
            "AND status IN ('unknown','reserved')",
            (request_id,),
        ).fetchone()[0]
        state = "released" if not_sent else "unknown" if unresolved else "settled"
        now = store._now()
        unknown_since = (row["unknown_since"] or now) if unresolved and not not_sent else None
        # Once attention is required, partial evidence does not reset its age or
        # restart an unavailable provider-query loop. Complete evidence resolves it.
        pending_review = unresolved and row["review_state"] == "pending_review"
        review_at = (
            row["review_at"] or (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
        ) if unresolved and not pending_review and not not_sent else None
        db.execute(
            "UPDATE cost_requests SET state=?,version=version+1,settled_at=?,unknown_since=?,"
            "review_state=?,review_at=?,review_reason=? WHERE request_id=?",
            (state, now, unknown_since,
             "pending_review" if pending_review else "scheduled" if unresolved else "resolved",
             review_at, row["review_reason"] if pending_review else None, request_id),
        )
        _event(db, event_key, request_id, "settle", payload)
        # Settlements invalidate in-flight coverage, even before content checkpoint.
        db.execute(
            "UPDATE cost_scopes SET plan_valid=0,plan_version=plan_version+1 WHERE scope_key=?",
            (row["scope_key"],),
        )
        for account in accounts:
            db.execute(
                "UPDATE cost_accounts SET obligation_version=obligation_version+1 WHERE "
                "account_id=?",
                (account["account_id"],),
            )
            _protection(db, account)
        return dict(
            db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        ) | {"created": True}


def reconcile_due(*, limit: int = 50) -> list[str]:
    """Bounded attention scan; no provider query adapter is assumed or retried.

    The public import action can invoke a real verified adapter once installed.
    An overdue dispatch is not stop evidence, and its inflight amount stays held.
    """
    due = store._now()
    with store._read_connection() as db:
        pending = db.execute(
            "SELECT 1 FROM cost_requests WHERE state IN ('dispatching','unknown') "
            "AND review_at<=? AND review_state IN ('none','scheduled') LIMIT 1", (due,),
        ).fetchone()
    if pending is None:
        return []
    with transaction("review_due") as db:
        rows = db.execute(
            "SELECT * FROM cost_requests WHERE state IN ('dispatching','unknown') "
            "AND review_at<=? AND review_state IN ('none','scheduled') "
            "ORDER BY review_at,request_id LIMIT ?",
            (due, max(1, min(100, limit))),
        ).fetchall()
        if not rows:
            # Another scanner may have handled them after the read above.
            db.rollback()
            return []
        ids = []
        for row in rows:
            reason = (
                "dispatch_outcome_unproven" if row["state"] == "dispatching"
                else "provider_evidence_required"
            )
            db.execute(
                "UPDATE cost_requests SET review_state='pending_review',review_reason=?,"
                "review_at=NULL,review_count=review_count+1,version=version+1 "
                "WHERE request_id=?",
                (reason, row["request_id"]),
            )
            _event(db, "review-due:" + row["request_id"], row["request_id"], "review_due", {
                "reason": reason, "due_at": row["review_due_at"],
                "occupancy": "retained", "automatic_provider_queries": 0,
            })
            LOGGER.warning("cost_review_required request=%s reason=%s occupancy=retained",
                           row["request_id"], reason)
            ids.append(str(row["request_id"]))
        return ids


def migrate_reviews(db: sqlite3.Connection) -> None:
    """Schema 13: durable unknown age and bounded attention, without refunds."""
    db.execute("ALTER TABLE cost_requests ADD COLUMN unknown_since TEXT")
    db.execute("ALTER TABLE cost_requests ADD COLUMN review_state TEXT NOT NULL DEFAULT 'none'")
    db.execute("ALTER TABLE cost_requests ADD COLUMN review_reason TEXT")
    db.execute(
        "UPDATE cost_requests SET unknown_since=COALESCE(settled_at,dispatched_at,created_at),"
        "review_state='scheduled' WHERE state='unknown'"
    )
    db.execute("UPDATE cost_requests SET review_state='scheduled' WHERE state='dispatching'")
    db.execute(
        "CREATE INDEX cost_review_attention ON cost_requests(review_state,review_at,request_id)"
    )


def migrate_runtime(db: sqlite3.Connection) -> None:
    """Same-transaction invalidation for every writer, including outline sub-store."""

    def body(task: str) -> str:
        return (
            "UPDATE cost_scopes SET work_version=work_version+1,plan_valid=0 WHERE "
            "scope_key='task:'||" + task + ";"
            "UPDATE cost_accounts SET obligation_version=obligation_version+1 WHERE "
            "(level='scope' AND subject='task:'||"
            + task
            + ") OR EXISTS(SELECT 1 FROM cost_scopes s "
            "WHERE s.scope_key='task:'||" + task + " AND ((cost_accounts.level='user' AND "
            "cost_accounts.subject=s.actor) OR (cost_accounts.level='deployment' AND "
            "cost_accounts.subject=s.deployment)));"
        )

    for operation in ("INSERT", "UPDATE", "DELETE"):
        ref = "OLD" if operation == "DELETE" else "NEW"
        name = f"cost_work_{operation.lower()}"
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
        task = f"(SELECT task_id FROM harness_revisions WHERE revision_id={ref}.revision_id)"
        db.execute(
            f"CREATE TRIGGER {name} AFTER {operation} ON harness_work_items BEGIN {body(task)} END"
        )
    db.execute("DROP TRIGGER IF EXISTS cost_revision_change")
    db.execute("DROP TRIGGER IF EXISTS cost_checkpoint")
    db.execute(
        "CREATE TRIGGER cost_revision_change AFTER UPDATE OF current_revision_id "
        "ON harness_tasks WHEN NEW.current_revision_id IS NOT OLD.current_revision_id "
        f"BEGIN {body('NEW.task_id')} END"
    )
    db.execute(
        "CREATE TRIGGER cost_checkpoint AFTER INSERT ON harness_checkpoints "
        f"BEGIN {body('(SELECT task_id FROM harness_attempts WHERE attempt_id=NEW.attempt_id)')}"
        " END"
    )
    db.execute("DROP TRIGGER IF EXISTS cost_task_status")
    db.execute(
        "CREATE TRIGGER cost_task_status AFTER UPDATE OF status ON harness_tasks "
        "WHEN NEW.status IS NOT OLD.status "
        f"BEGIN {body('NEW.task_id')} END"
    )


def migrate_operations(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE cost_operations (
        operation_id TEXT PRIMARY KEY, scope_key TEXT NOT NULL REFERENCES cost_scopes(scope_key),
        actor TEXT NOT NULL, invocation_key TEXT NOT NULL, input_hash TEXT NOT NULL,
        operation TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL, result_json TEXT, created_at TEXT NOT NULL, ended_at TEXT,
        UNIQUE(scope_key,invocation_key))""")
    migrate_runtime(db)


def migrate_operation_owners(db: sqlite3.Connection) -> None:
    db.execute("ALTER TABLE cost_operations ADD COLUMN owner_token TEXT NOT NULL DEFAULT ''")
    db.execute("ALTER TABLE cost_operations ADD COLUMN owner_boot TEXT NOT NULL DEFAULT ''")
    db.execute("ALTER TABLE cost_operations ADD COLUMN owner_pid INTEGER")


def migrate_operation_work(db: sqlite3.Connection) -> None:
    """Schema 12: persisted necessary steps, input references and queued children."""
    db.execute(
        "ALTER TABLE cost_operations ADD COLUMN completion_steps_json TEXT NOT NULL DEFAULT '[]'"
    )
    db.execute("ALTER TABLE cost_operations ADD COLUMN input_ref_json TEXT NOT NULL DEFAULT '{}'")
    db.execute(
        "ALTER TABLE cost_operations ADD COLUMN parent_operation_id TEXT REFERENCES "
        "cost_operations(operation_id)"
    )
    db.execute(
        "CREATE INDEX cost_operations_active ON "
        "cost_operations(scope_key,status,created_at,operation_id)"
    )
    db.execute("CREATE INDEX cost_operations_parent ON cost_operations(parent_operation_id)")


def _operation_view(row: sqlite3.Row) -> dict[str, Any]:
    """Safe cache/receipt. Never publish a stored owner capability on replay."""
    return {
        "scope_key": row["scope_key"],
        "operation_id": row["operation_id"],
        "operation_version": row["version"],
        "invocation_key": row["invocation_key"],
        "input_hash": row["input_hash"],
        "operation": row["operation"],
        "status": row["status"],
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
        "input_ref": json.loads(row["input_ref_json"]),
        "completion_steps": json.loads(row["completion_steps_json"]),
        "parent_operation_id": row["parent_operation_id"],
        "created_at": row["created_at"],
        "ended_at": row["ended_at"],
        "created": False,
        "may_dispatch": False,
    }


def _operation_steps_valid(steps: list[dict[str, Any]], input_hash: str) -> None:
    names: set[str] = set()
    for step in steps:
        if not isinstance(step, dict):
            raise store.HarnessValidationError("operation completion step must be an object")
        name = step.get("name")
        if not isinstance(name, str) or not name or ":" in name or name in names:
            raise store.HarnessValidationError(
                "operation completion names must be unique and contain no colon"
            )
        names.add(name)
        if step.get("status") not in {
            "queued",
            "running",
            "done",
            "skipped",
            "blocked",
            "cancelled",
        }:
            raise store.HarnessValidationError("invalid operation completion step status")
        if step.get("input_hash") != input_hash:
            raise store.HarnessValidationError("operation completion step input changed")
        amounts = step.get("amounts")
        if not isinstance(amounts, dict):
            raise store.HarnessValidationError("operation completion amounts required")
        _amounts(amounts)
        active = step.get("active_microseconds", 0)
        if type(active) is not int or active < 0:
            raise store.HarnessValidationError("invalid operation activity projection")
        if active and amounts.get("active_microseconds", 0):
            raise store.HarnessValidationError("operation activity projection is duplicated")
        if "single_request" in step and type(step["single_request"]) is not bool:
            raise store.HarnessValidationError("single_request must be boolean")
        if not isinstance(step.get("evidence", {}), dict):
            raise store.HarnessValidationError("operation completion evidence must be an object")
    store._json(steps)  # Reject non-finite/non-JSON facts before entering the ledger.


def _operation_row(db: sqlite3.Connection, scope_key: str, operation_id: str) -> sqlite3.Row:
    scope = _scope(db, scope_key)
    if scope["kind"] == "task":
        raise store.HarnessValidationError("Task work must use its Harness Attempt")
    row = db.execute(
        "SELECT * FROM cost_operations WHERE operation_id=? AND scope_key=?",
        (operation_id, scope_key),
    ).fetchone()
    if row is None or row["actor"] != scope["actor"]:
        raise store.HarnessNotFound("trusted cost operation not found")
    return cast(sqlite3.Row, row)


@contextmanager
def _operation_write(
    operation: str, connection: sqlite3.Connection | None
) -> Iterator[sqlite3.Connection]:
    """All operation mutations, invalidations and receipts share a live transaction."""
    with _write(operation, connection) as db:
        if not db.in_transaction:
            raise store.HarnessValidationError(
                "operation mutation requires a live write transaction"
            )
        yield db


def _create_operation(
    *,
    kind: str,
    scope_id: str,
    operation: str,
    invocation_key: str,
    input_hash: str,
    mode: str,
    completion_steps: list[dict[str, Any]] | None,
    input_ref: dict[str, Any] | None,
    parent_binding: dict[str, Any] | None,
    connection: sqlite3.Connection | None,
) -> dict[str, Any]:
    store._require_sha256(input_hash, "input_hash")
    if kind not in {"conversation", "job"} or not operation or not invocation_key:
        raise store.HarnessValidationError("trusted operation and invocation identity required")
    parent_id = parent_binding.get("operation_id") if parent_binding else None
    reference = input_ref if input_ref is not None else {}
    if not isinstance(reference, dict):
        raise store.HarnessValidationError("operation input reference must be an object")
    store._json(reference)
    with _operation_write("create_operation", connection) as db:
        key = register_scope(kind=kind, scope_id=scope_id, connection=db)
        prior = db.execute(
            "SELECT * FROM cost_operations WHERE scope_key=? AND invocation_key=?",
            (key, invocation_key),
        ).fetchone()
        # Duplicate first: no owner refresh, work invalidation, child creation or dispatch.
        if prior:
            if (
                prior["input_hash"] != input_hash
                or prior["operation"] != operation
                or prior["parent_operation_id"] != parent_id
                or json.loads(prior["input_ref_json"]) != reference
            ):
                raise store.HarnessConflict("operation key reused for different input")
            event = db.execute(
                "SELECT payload_json FROM cost_events WHERE event_key=? AND target=? AND "
                "operation='operation_create'",
                ("operation-create:" + prior["operation_id"], prior["operation_id"]),
            ).fetchone()
            original = json.loads(event["payload_json"])["intent"] if event else None
            if original is not None and original["mode"] != mode:
                raise store.HarnessConflict("queued work must be claimed, not restarted")
            if completion_steps is not None:
                _operation_steps_valid(completion_steps, input_hash)
                expected = (
                    original["completion_steps"]
                    if original
                    else json.loads(prior["completion_steps_json"])
                )
                if expected != completion_steps:
                    raise store.HarnessConflict(
                        "operation key reused for different completion facts"
                    )
            return _operation_view(prior)
        if completion_steps is None:
            raise store.HarnessValidationError(
                "new operation requires explicit completion_steps (use [] for deterministic work)"
            )
        _operation_steps_valid(completion_steps, input_hash)
        if parent_binding is not None:
            if parent_binding.get("scope_key") != key:
                raise store.HarnessConflict("child operation must retain its trusted parent scope")
            require_content_owner(parent_binding, connection=db)
        identity = uuid.uuid4().hex
        owner = uuid.uuid4().hex if mode == "running" else ""
        db.execute(
            "INSERT INTO "
            "cost_operations(operation_id,scope_key,actor,invocation_key,input_hash,operation,"
            "status,created_at,owner_token,owner_boot,owner_pid,completion_steps_json,"
            "input_ref_json,parent_operation_id) "
            "VALUES(?,?,'self',?,?,?,?,?,?,?,?,?,?,?)",
            (
                identity,
                key,
                invocation_key,
                input_hash,
                operation,
                mode,
                store._now(),
                owner,
                PROCESS_BOOT if owner else "",
                os.getpid() if owner else None,
                store._json(completion_steps),
                store._json(reference),
                parent_id,
            ),
        )
        invalidate(key, db)
        receipt = _operation_view(_operation_row(db, key, identity))
        _event(
            db,
            "operation-create:" + identity,
            identity,
            "operation_create",
            {
                "intent": {
                    "scope_key": key,
                    "operation": operation,
                    "invocation_key": invocation_key,
                    "input_hash": input_hash,
                    "mode": mode,
                    "input_ref": reference,
                    "parent_operation_id": parent_id,
                    "completion_steps": completion_steps,
                },
                "receipt": receipt,
            },
        )
        if owner:
            return receipt | {"created": True, "may_dispatch": True, "operation_owner": owner}
        return receipt | {"created": True}


def start_operation(
    *,
    kind: str,
    scope_id: str,
    operation: str,
    invocation_key: str,
    input_hash: str,
    completion_steps: list[dict[str, Any]] | None = None,
    input_ref: dict[str, Any] | None = None,
    parent_binding: dict[str, Any] | None = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """New outer invocation gets one binding; a replay returns only its safe cache."""
    return _create_operation(
        kind=kind,
        scope_id=scope_id,
        operation=operation,
        invocation_key=invocation_key,
        input_hash=input_hash,
        mode="running",
        completion_steps=completion_steps,
        input_ref=input_ref,
        parent_binding=parent_binding,
        connection=connection,
    )


def queue_operation(
    *,
    kind: str,
    scope_id: str,
    operation: str,
    invocation_key: str,
    input_hash: str,
    completion_steps: list[dict[str, Any]],
    input_ref: dict[str, Any] | None = None,
    parent_binding: dict[str, Any] | None = None,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Queue downstream work in the foreground's content/finish transaction."""
    return _create_operation(
        kind=kind,
        scope_id=scope_id,
        operation=operation,
        invocation_key=invocation_key,
        input_hash=input_hash,
        mode="queued",
        completion_steps=completion_steps,
        input_ref=input_ref,
        parent_binding=parent_binding,
        connection=connection,
    )


def claim_operation(
    scope_key: str,
    *,
    operation_id: str,
    expected_version: int,
    input_hash: str,
    claim_key: str,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """CAS one queued worker. Claim receipt replays never return its stored owner."""
    store._require_sha256(input_hash, "input_hash")
    if not claim_key or type(expected_version) is not int or expected_version < 0:
        raise store.HarnessValidationError("claim identity and version required")
    intent = {
        "scope_key": scope_key,
        "operation_id": operation_id,
        "expected_version": expected_version,
        "input_hash": input_hash,
        "claim_key": claim_key,
    }
    event_key = "operation-claim:" + digest([scope_key, operation_id, claim_key])
    with _operation_write("claim_operation", connection) as db:
        row = _operation_row(db, scope_key, operation_id)
        prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (event_key,)).fetchone()
        if prior:
            payload = json.loads(prior["payload_json"])
            if (
                prior["target"] != operation_id
                or prior["operation"] != "operation_claim"
                or payload["intent"] != intent
            ):
                raise store.HarnessConflict("operation claim key reused")
            return _operation_view(row)
        if (
            row["version"] != expected_version
            or row["input_hash"] != input_hash
            or row["status"] != "queued"
        ):
            raise store.HarnessOwnerLost("operation is no longer claimable")
        if row["parent_operation_id"]:
            parent = _operation_row(db, scope_key, row["parent_operation_id"])
            if parent["status"] != "succeeded":
                raise store.HarnessConflict("queued operation prerequisite has not succeeded")
        owner = uuid.uuid4().hex
        changed = db.execute(
            "UPDATE cost_operations SET "
            "status='running',version=version+1,owner_token=?,owner_boot=?,owner_pid=? "
            "WHERE operation_id=? AND scope_key=? AND version=? AND input_hash=? AND "
            "status='queued'",
            (
                owner,
                PROCESS_BOOT,
                os.getpid(),
                operation_id,
                scope_key,
                expected_version,
                input_hash,
            ),
        ).rowcount
        if changed != 1:
            raise store.HarnessOwnerLost("operation claim CAS lost")
        invalidate(scope_key, db)
        receipt = _operation_view(_operation_row(db, scope_key, operation_id))
        _event(
            db, event_key, operation_id, "operation_claim", {"intent": intent, "receipt": receipt}
        )
        return receipt | {"created": True, "may_dispatch": True, "operation_owner": owner}


def require_content_owner(binding: dict[str, Any], *, connection: sqlite3.Connection) -> None:
    """Must run inside the exact content-write transaction, never on a prior read."""
    if not connection.in_transaction:
        raise store.HarnessValidationError("content ownership requires a live write transaction")
    row = _operation_row(
        connection, str(binding.get("scope_key", "")), str(binding.get("operation_id", ""))
    )
    if binding.get("operation") != row["operation"]:
        raise store.HarnessOwnerLost("content operation identity changed")
    binding_valid(connection, _scope(connection, row["scope_key"]), binding)


def _close_operation_steps(row: sqlite3.Row, status: str) -> str:
    steps = json.loads(row["completion_steps_json"])
    terminal = (
        "done" if status == "succeeded" else "cancelled" if status == "cancelled" else "blocked"
    )
    return store._json(
        [
            step | {"status": terminal} if step["status"] in {"queued", "running"} else step
            for step in steps
        ]
    )


def complete_operation_steps(binding: dict[str, Any]) -> None:
    """Close completed provider work before the final activity slice is settled.

    This changes necessary work, not the owner's capability. The work/plan CAS is
    invalidated in the same transaction; a heartbeat keeps its valid owner while
    projecting only the remaining activity and already queued child operations.
    """
    with _operation_write("complete_operation_steps", None) as db:
        require_content_owner(binding, connection=db)
        row = _operation_row(db, binding["scope_key"], binding["operation_id"])
        steps = json.loads(row["completion_steps_json"])
        if not any(step["status"] in {"queued", "running"} for step in steps):
            return
        closed = _close_operation_steps(row, "succeeded")
        changed = db.execute(
            "UPDATE cost_operations SET completion_steps_json=? WHERE operation_id=? "
            "AND scope_key=? AND version=? AND status='running' AND owner_token=?",
            (
                closed,
                row["operation_id"],
                row["scope_key"],
                row["version"],
                binding["operation_owner"],
            ),
        ).rowcount
        if changed != 1:
            raise store.HarnessOwnerLost("operation completion facts lost their CAS")
        invalidate(row["scope_key"], db)
        _event(
            db,
            "operation-steps-complete:" + row["operation_id"],
            row["operation_id"],
            "operation_steps_complete",
            {"input_hash": row["input_hash"], "steps": json.loads(closed)},
        )


def finish_operation(
    binding: dict[str, Any],
    *,
    status: str,
    result: dict[str, Any] | None = None,
    connection: sqlite3.Connection | None = None,
    commit_content: Callable[[sqlite3.Connection], None] | None = None,
) -> dict[str, Any]:
    """Duplicate-first content commit + close. Callback must only write on this db.

    When passing connection, the caller must roll back on any raised exception.
    Prefer this callback over guard -> write -> finish: terminal replay skips it.
    """
    if status not in {"succeeded", "failed", "blocked", "cancelled"}:
        raise store.HarnessValidationError("invalid operation outcome")
    if commit_content is not None and (status != "succeeded" or result is None):
        raise store.HarnessValidationError("content commit requires a successful identified result")
    result_json = store._json(result)
    identity = str(binding.get("operation_id", ""))
    intent = {
        "scope_key": binding.get("scope_key"),
        "operation_id": identity,
        "binding_version": binding.get("operation_version"),
        "input_hash": binding.get("input_hash"),
        "operation": binding.get("operation"),
        "owner_hash": digest(str(binding.get("operation_owner", ""))),
        "status": status,
        "result": json.loads(result_json),
        "content_commit": commit_content is not None,
    }
    event_key = "operation-finish:" + identity
    with _operation_write("finish_operation", connection) as db:
        prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (event_key,)).fetchone()
        if prior:
            payload = json.loads(prior["payload_json"])
            if (
                prior["target"] != identity
                or prior["operation"] != "operation_finish"
                or payload["intent"] != intent
            ):
                raise store.HarnessConflict(
                    "operation completion replay differs from original receipt"
                )
            return dict(payload["receipt"]) | {"created": False, "may_dispatch": False}
        require_content_owner(binding, connection=db)
        row = _operation_row(db, binding["scope_key"], identity)
        if commit_content is not None:
            commit_content(db)
            require_content_owner(binding, connection=db)
        changed = db.execute(
            "UPDATE cost_operations SET "
            "status=?,result_json=?,ended_at=?,version=version+1,completion_steps_json=? "
            "WHERE operation_id=? AND scope_key=? AND version=? AND status='running' AND "
            "owner_token=?",
            (
                status,
                result_json,
                store._now(),
                _close_operation_steps(row, status),
                identity,
                binding["scope_key"],
                binding["operation_version"],
                binding["operation_owner"],
            ),
        ).rowcount
        if changed != 1:
            raise store.HarnessOwnerLost("cost operation completion lost its CAS")
        invalidate(binding["scope_key"], db)
        receipt = _operation_view(_operation_row(db, binding["scope_key"], identity)) | {
            "event_key": event_key
        }
        _event(db, event_key, identity, "operation_finish", {"intent": intent, "receipt": receipt})
        return receipt | {"created": True}


def cancel_operation(
    scope_key: str,
    *,
    operation_id: str,
    expected_version: int,
    reason: str,
    idempotency_key: str,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Trusted cancellation revokes this owner and active descendants; no cost refund."""
    if (
        not reason
        or not idempotency_key
        or type(expected_version) is not int
        or expected_version < 0
    ):
        raise store.HarnessValidationError("cancellation identity, reason and version required")
    intent = {
        "scope_key": scope_key,
        "operation_id": operation_id,
        "expected_version": expected_version,
        "reason": reason,
        "idempotency_key": idempotency_key,
    }
    event_key = "operation-cancel:" + digest([scope_key, operation_id, idempotency_key])
    with _operation_write("cancel_operation", connection) as db:
        prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (event_key,)).fetchone()
        if prior:
            payload = json.loads(prior["payload_json"])
            if (
                prior["target"] != operation_id
                or prior["operation"] != "operation_cancel"
                or payload["intent"] != intent
            ):
                raise store.HarnessConflict("operation cancellation key reused")
            return dict(payload["receipt"]) | {"created": False, "may_dispatch": False}
        row = _operation_row(db, scope_key, operation_id)
        if row["version"] != expected_version or row["status"] not in {"queued", "running"}:
            raise store.HarnessOwnerLost("operation cancellation snapshot changed")
        descendants = db.execute(
            "WITH RECURSIVE tree(operation_id) AS (SELECT operation_id FROM cost_operations "
            "WHERE operation_id=? AND scope_key=? "
            "UNION ALL SELECT c.operation_id FROM cost_operations c JOIN tree t ON "
            "c.parent_operation_id=t.operation_id WHERE c.scope_key=?) "
            "SELECT c.* FROM cost_operations c JOIN tree t ON c.operation_id=t.operation_id "
            "WHERE c.status IN ('queued','running') ORDER BY c.operation_id",
            (operation_id, scope_key, scope_key),
        ).fetchall()
        closed: list[dict[str, Any]] = []
        for item in descendants:
            changed = db.execute(
                "UPDATE cost_operations SET status='cancelled',version=version+1,ended_at=?,"
                "result_json=?,completion_steps_json=? "
                "WHERE operation_id=? AND scope_key=? AND version=? AND status IN "
                "('queued','running')",
                (
                    store._now(),
                    store._json({"reason": reason, "cancellation": event_key}),
                    _close_operation_steps(item, "cancelled"),
                    item["operation_id"],
                    scope_key,
                    item["version"],
                ),
            ).rowcount
            if changed != 1:
                raise store.HarnessOwnerLost("operation cancellation CAS lost")
            closed.append(
                {
                    "operation_id": item["operation_id"],
                    "previous_version": item["version"],
                    "closed_version": item["version"] + 1,
                }
            )
        invalidate(scope_key, db)
        receipt = _operation_view(_operation_row(db, scope_key, operation_id)) | {
            "event_key": event_key,
            "cancelled_operations": closed,
        }
        _event(
            db, event_key, operation_id, "operation_cancel", {"intent": intent, "receipt": receipt}
        )
        return receipt | {"created": True}


def configure_scope(
    *, kind: str, scope_id: str, cycle: str, currency: str | None = None
) -> dict[str, Any]:
    """Creates zero-authority records. Never opens consumption or creates allowance."""
    with transaction("configure_scope") as db:
        key = register_scope(kind=kind, scope_id=scope_id, connection=db)
        ids = {
            level: create_account(
                level=level,
                subject=subject,
                cycle=("lifetime" if level == "scope" else cycle),
                currency=currency,
                connection=db,
            )
            for level, subject in (("deployment", "local"), ("user", "self"), ("scope", key))
        }
        return {"scope_key": key, "accounts": ids, "enabled": bool(_scope(db, key)["enabled"])}


def enable_scope(
    scope_key: str, *, expected_work_version: int, reason: str, idempotency_key: str
) -> dict[str, Any]:
    if not reason.strip() or not idempotency_key.strip():
        raise store.HarnessValidationError("explicit policy handoff evidence required")
    with transaction("enable_scope") as db:
        row = _scope(db, scope_key)
        payload = {
            "scope_key": scope_key,
            "expected_work_version": expected_work_version,
            "reason": reason,
            "actor": "self",
            "policy_version": POLICY_VERSION,
        }
        if not _event(db, "enable:" + idempotency_key, scope_key, "enable", payload):
            return {"enabled": bool(row["enabled"]), "created": False}
        if row["work_version"] != expected_work_version:
            raise store.HarnessConflict("cost scope changed before enable")
        if row["kind"] == "task":
            harness_archive.require_live(db, row["scope_id"])
            task = db.execute(
                "SELECT * FROM harness_tasks WHERE task_id=?", (row["scope_id"],)
            ).fetchone()
            if not task or task["owner_attempt_id"]:
                raise store.HarnessConflict("policy handoff requires an idle existing Task")
            revision = store._revision_record(db, task["current_revision_id"])
            selected = revision["resource_execution_policy"]["resource_policy"]
            if not isinstance(selected, dict) or selected.get("version") != POLICY_VERSION:
                raise store.HarnessValidationError(
                    "Task requires explicit cost-policy Revision handoff first"
                )
        accounts = _accounts(db, row)
        if {a["level"] for a in accounts} != {"scope", "user", "deployment"}:
            raise store.HarnessValidationError(
                "all three account levels need current-period configuration"
            )
        for account in accounts:
            enabled = {
                r[0]
                for r in db.execute(
                    "SELECT dimension FROM cost_balances WHERE account_id=? AND allowance IS NOT "
                    "NULL",
                    (account["account_id"],),
                )
            }
            if not {"model_requests", "active_microseconds"} <= enabled:
                raise store.HarnessValidationError(
                    "all levels require explicit model/activity authority (zero is valid)"
                )
        from app.core import cost_legacy

        if cost_legacy.unresolved_blockers(
            db, scope_key, cost_legacy.controlled_dimensions(db, scope_key)
        ):
            raise store.HarnessConflict(
                "legacy controlled dimensions require evidence reconciliation")
        db.execute("UPDATE cost_scopes SET enabled=1 WHERE scope_key=?", (scope_key,))
        invalidate(scope_key, db)
        return {"enabled": True, "created": True}


def activity_heartbeat(
    request_id: str,
    *,
    cumulative: int,
    final: bool = False,
    connection: sqlite3.Connection | None = None,
) -> None:
    """Partial confirmation keeps only the tail inflight; final evidence can arrive late."""
    if type(cumulative) is not int or cumulative < 0:
        raise store.HarnessValidationError("nonnegative activity measurement required")
    with _write("activity_heartbeat", connection) as db:
        request = db.execute(
            "SELECT * FROM cost_requests WHERE request_id=? AND kind='activity'", (request_id,)
        ).fetchone()
        dim = db.execute(
            "SELECT * FROM cost_request_dimensions WHERE request_id=? "
            "AND dimension='active_microseconds'",
            (request_id,),
        ).fetchone()
        if final:
            if (
                not request
                or not dim
                or not request["dispatched_at"]
                or request["state"] == "released"
                or cumulative < dim["confirmed"]
            ):
                raise store.HarnessConflict("activity final requires dispatched monotone evidence")
            settle_request(
                request_id,
                values={"active_microseconds": cumulative},
                evidence={
                    "monotonic_measurement": True,
                    "dimension_totals": ["active_microseconds"],
                },
                event_key=f"activity:{request_id}:final:{cumulative}",
                connection=db,
            )
            return
        if (
            not request
            or not dim
            or request["state"] != "dispatching"
            or dim["status"] != "reserved"
            or cumulative < dim["confirmed"]
        ):
            raise store.HarnessConflict(
                "activity slice is closed or measurement is nonmonotone"
            )
        delta = cumulative - dim["confirmed"]
        retained_inflight = max(0, dim["reserved"] - dim["confirmed"])
        if cumulative > dim["reserved"]:
            _event(db, f"bound-partial:{request_id}:active_microseconds:{cumulative}",
                   request["scope_key"], "upper_bound_breach", {
                       "request_id": request_id, "dimension": "active_microseconds",
                       "reserved": dim["reserved"], "actual_lower_bound": cumulative,
                       "measurement": "partial", "route": json.loads(request["route_json"]),
                       "guarantee": "suspended_pending_upper_bound_review",
                   })
        if delta == 0:
            return
        from app.core.cost_monitoring import observe_activity

        observe_activity(heartbeat=True)
        for account in db.execute(
            "SELECT account_id FROM cost_request_accounts WHERE request_id=?", (request_id,)
        ):
            db.execute(
                "UPDATE cost_balances SET inflight=inflight-?,confirmed=confirmed+? "
                "WHERE account_id=? AND dimension='active_microseconds'",
                (min(delta, retained_inflight), delta, account["account_id"]),
            )
            db.execute(
                "UPDATE cost_accounts SET version=version+1 WHERE account_id=?",
                (account["account_id"],),
            )
        db.execute(
            "UPDATE cost_request_dimensions SET confirmed=? WHERE request_id=? AND "
            "dimension='active_microseconds'",
            (cumulative, request_id),
        )
        db.execute("UPDATE cost_requests SET version=version+1 WHERE request_id=?", (request_id,))
        _event(
            db,
            f"activity:{request_id}:{cumulative}",
            request_id,
            "activity_checkpoint",
            {"cumulative_microseconds": cumulative},
        )
        if cumulative > dim["reserved"]:
            db.execute(
                "UPDATE cost_scopes SET plan_valid=0,plan_version=plan_version+1 "
                "WHERE scope_key=?", (request["scope_key"],),
            )
            for account in db.execute(
                "SELECT a.* FROM cost_request_accounts r JOIN cost_accounts a "
                "ON a.account_id=r.account_id WHERE request_id=?", (request_id,),
            ).fetchall():
                db.execute(
                    "UPDATE cost_accounts SET obligation_version=obligation_version+1 "
                    "WHERE account_id=?", (account["account_id"],),
                )
                _protection(db, account)


def _recover_activity_partial(
    db: sqlite3.Connection, request_id: str, *, cumulative: int, evidence: dict[str, Any],
) -> bool:
    """Merge a trusted stopped channel's lower bound without releasing its tail.

    Full finals use settle_request; a partial only moves the measured part of
    inflight/unknown/estimated to confirmed, in the request's original accounts.
    """
    if type(cumulative) is not int or cumulative < 0 or not evidence:
        raise store.HarnessValidationError("nonnegative bound activity evidence required")
    key = f"durable-activity-partial:{request_id}:{cumulative}"
    source = {"cumulative_microseconds": cumulative, "evidence": evidence}
    prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (key,)).fetchone()
    if prior:
        payload = json.loads(prior["payload_json"])
        if (prior["target"] != request_id or prior["operation"] != "durable_activity_partial"
                or prior["payload_hash"] != digest(payload) or payload.get("source") != source):
            raise store.HarnessConflict("durable activity partial receipt changed")
        return False  # Compare immutable source before rebuilding state-derived evidence.
    row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
    dim = db.execute(
        "SELECT * FROM cost_request_dimensions WHERE request_id=? "
        "AND dimension='active_microseconds'", (request_id,),
    ).fetchone()
    if (not row or row["kind"] != "activity" or not row["dispatched_at"]
            or row["state"] not in {"dispatching", "unknown", "settled"} or not dim
            or dim["status"] not in {"reserved", "unknown", "estimated", "confirmed"}):
        raise store.HarnessConflict("partial recovery requires an originally dispatched channel")
    if dim["status"] == "confirmed" and cumulative > dim["confirmed"]:
        raise store.HarnessConflict("partial conflicts with complete activity evidence")
    confirmed = max(dim["confirmed"], cumulative)
    delta = confirmed - dim["confirmed"]
    bucket = {"reserved": "inflight", "unknown": "unknown", "estimated": "estimated"}.get(
        dim["status"])
    tail = (max(0, dim["reserved"] - dim["confirmed"]) if bucket == "inflight"
            else dim[bucket] if bucket is not None else 0)
    consumed_tail = min(delta, tail)
    accounts = db.execute(
        "SELECT a.*,b.confirmed AS activity_confirmed,b.inflight AS activity_inflight,"
        "b.unknown AS activity_unknown,b.estimated AS activity_estimated "
        "FROM cost_request_accounts ra JOIN cost_accounts a USING(account_id) "
        "JOIN cost_balances b USING(account_id) "
        "WHERE ra.request_id=? AND b.dimension='active_microseconds' ORDER BY a.account_id",
        (request_id,),
    ).fetchall()
    count = db.execute("SELECT COUNT(*) FROM cost_request_accounts WHERE request_id=?",
                       (request_id,)).fetchone()[0]
    if (not accounts or len(accounts) != count or any(
        a["activity_confirmed"] < dim["confirmed"]
        or (bucket is not None and a["activity_" + bucket] < tail) for a in accounts
    )):
        raise store.HarnessConflict("original activity account projection changed")
    if delta:
        assert bucket is not None
        for account in accounts:
            if db.execute(
                f"UPDATE cost_balances SET {bucket}={bucket}-?,confirmed=confirmed+? "
                f"WHERE account_id=? AND dimension='active_microseconds' AND {bucket}=? "
                "AND confirmed=?",
                (consumed_tail, delta, account["account_id"], account["activity_" + bucket],
                 account["activity_confirmed"]),
            ).rowcount != 1 or db.execute(
                "UPDATE cost_accounts SET version=version+1 WHERE account_id=? AND version=?",
                (account["account_id"], account["version"]),
            ).rowcount != 1:
                raise store.HarnessConflict("activity partial account CAS changed")
        new_unknown = dim["unknown"] - consumed_tail if bucket == "unknown" else dim["unknown"]
        new_estimated = (dim["estimated"] - consumed_tail if bucket == "estimated"
                         else dim["estimated"])
        if db.execute(
            "UPDATE cost_request_dimensions SET confirmed=?,unknown=?,estimated=? "
            "WHERE request_id=? AND dimension='active_microseconds' AND status=? "
            "AND confirmed=? AND unknown=? AND estimated=?",
            (confirmed, new_unknown, new_estimated, request_id, dim["status"],
             dim["confirmed"], dim["unknown"], dim["estimated"]),
        ).rowcount != 1 or db.execute(
            "UPDATE cost_requests SET version=version+1 WHERE request_id=? AND version=?",
            (request_id, row["version"]),
        ).rowcount != 1:
            raise store.HarnessConflict("activity partial request CAS changed")
        if cumulative > dim["reserved"]:
            _event(db, f"bound-partial:{request_id}:active_microseconds:{cumulative}",
                   row["scope_key"], "upper_bound_breach", {
                       "request_id": request_id, "dimension": "active_microseconds",
                       "reserved": dim["reserved"], "actual_lower_bound": cumulative,
                       "measurement": "partial", "route": json.loads(row["route_json"]),
                       "guarantee": "suspended_pending_upper_bound_review",
                   })
            db.execute(
                "UPDATE cost_scopes SET plan_valid=0,plan_version=plan_version+1 WHERE scope_key=?",
                (row["scope_key"],),
            )
            for account in accounts:
                db.execute("UPDATE cost_accounts SET obligation_version=obligation_version+1 "
                           "WHERE account_id=?", (account["account_id"],))
                _protection(db, account)
    after = db.execute("SELECT * FROM cost_request_dimensions WHERE request_id=? "
                       "AND dimension='active_microseconds'", (request_id,)).fetchone()
    _event(db, key, request_id, "durable_activity_partial", {
        "source": source, "dimension_before": dict(dim), "dimension_after": dict(after),
        "request_version_before": row["version"],
        "request_version_after": row["version"] + bool(delta),
        "accounts_before": [dict(a) for a in accounts],
        "policy": "measured-lower-bound-retain-original-tail-v1",
    })
    return True


def _recovery_binding_valid(
    db: sqlite3.Connection, scope: sqlite3.Row, binding: dict[str, Any], expected_pid: int,
) -> sqlite3.Row:
    """A dead terminal worker may settle costs, never regain dispatch/content rights."""
    from app.core import cost_legacy

    attempt_id = binding.get("worker_attempt_id")
    row = db.execute(
        "SELECT a.*,r.task_id AS work_task,w.revision_id AS work_revision,"
        "b.task_id AS run_task FROM harness_attempts a "
        "JOIN harness_work_items w USING(work_item_id) "
        "JOIN harness_revisions r ON r.revision_id=w.revision_id "
        "JOIN harness_budget_runs b USING(budget_run_id) WHERE a.attempt_id=?",
        (attempt_id,),
    ).fetchone()
    if (
        not row or scope["kind"] != "task" or scope["actor"] != "self"
        or scope["deployment"] != "local" or scope["scope_id"] != row["task_id"]
        or row["pid"] != expected_pid
        or any(binding.get(key) != row[key] for key in (
            "task_id", "revision_id", "work_item_id", "budget_run_id", "owner_epoch"))
        or row["work_task"] != row["task_id"] or row["run_task"] != row["task_id"]
        or row["work_revision"] != row["revision_id"]
    ):
        raise store.HarnessConflict("stopped worker recovery identity changed")
    if row["status"] == "running":
        binding_valid(db, scope, binding, allow_archived=True)
    elif row["status"] not in {"succeeded", "failed", "blocked", "cancelled", "interrupted"} \
            or not row["ended_at"]:
        raise store.HarnessConflict("stopped worker has no durable terminal boundary")
    run = db.execute("SELECT scope_key FROM cost_runs WHERE run_key=?",
                     (row["budget_run_id"],)).fetchone()
    if not run or run["scope_key"] != scope["scope_key"]:
        raise store.HarnessConflict("stopped worker Run scope changed")
    recorded = cost_legacy._event_payload(db, "attempt-cost-binding:" + str(attempt_id))
    if recorded is None:
        raise store.HarnessConflict("stopped worker has no immutable cost binding")
    cost_legacy.require_attempt_binding(db, str(attempt_id), binding)
    return cast(sqlite3.Row, row)


def _retain_unproved_activity_tail(
    db: sqlite3.Connection, row: sqlite3.Row, *, source_key: str, source_hash: str,
) -> None:
    """A retained reservation is not evidence of the channel's execution upper bound."""
    key = "activity-tail:" + row["request_id"]
    prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (key,)).fetchone()
    binding_hash = digest(json.loads(row["binding_json"]))
    policy = "retained-reservation-not-execution-bound-v1"
    if prior:
        saved = json.loads(prior["payload_json"])
        if (prior["target"] != row["request_id"]
                or prior["operation"] != "activity_tail_unproven"
                or prior["payload_hash"] != digest(saved)
                or saved.get("binding_hash") != binding_hash or saved.get("policy") != policy):
            raise store.HarnessConflict("unproved activity tail receipt changed")
        return
    _event(db, key, row["request_id"], "activity_tail_unproven", {
               "source_key": source_key, "source_hash": source_hash,
               "binding_hash": binding_hash, "policy": policy,
           })
    db.execute(
        "UPDATE cost_requests SET review_state='pending_review',review_at=NULL,"
        "review_reason='activity_tail_unproven' WHERE request_id=?",
        (row["request_id"],),
    )


def _correct_recovery_envelope(
    db: sqlite3.Connection, row: sqlite3.Row, stopped: dict[str, Any],
) -> bool:
    """Correct only the exact obsolete recovery projection, keeping its evidence.

    The original accounts/periods receive the delta. Confirmed time stays intact;
    even a zero retained reservation leaves an independent unproved-tail blocker.
    """
    worker = stopped["worker_attempt_id"]
    events = db.execute(
        "SELECT * FROM cost_events WHERE target=? AND operation='settle' ORDER BY event_key",
        (row["request_id"],),
    ).fetchall()
    candidates = [event for event in events if event["event_key"].startswith(
        f"task-recovery:{worker}:{row['request_id']}:")
        and json.loads(event["payload_json"]).get("evidence", {}).get("activity_envelope")]
    if not candidates:
        return False
    if len(candidates) != 1:
        raise store.HarnessConflict("ambiguous activity recovery projection")
    original = candidates[0]
    key = "activity-envelope-correction:" + original["payload_hash"]
    prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (key,)).fetchone()
    if prior:
        if (prior["target"] != row["request_id"]
                or prior["operation"] != "activity_envelope_correction"
                or prior["payload_hash"] != digest(json.loads(prior["payload_json"]))):
            raise store.HarnessConflict("activity correction receipt changed")
        return False
    payload = json.loads(original["payload_json"])
    span = (datetime.fromisoformat(stopped["observed_dead_at"])
            - datetime.fromisoformat(row["dispatched_at"]))
    micros = (span.days * 86400 + span.seconds) * 1_000_000 + span.microseconds
    expected = {
        "values": {}, "unknown": ["active_microseconds"], "estimated": [],
        "not_sent": False, "unknown_totals": {"active_microseconds": micros},
        "evidence": {
            "worker_stopped": True, "worker_attempt_id": worker, "pid": stopped["pid"],
            "stopped_observation_event": "worker-stopped:" + worker,
            "activity_envelope": {
                "dispatched_at_lower_bound": row["dispatched_at"],
                "observed_dead_at": stopped["observed_dead_at"],
                "total_microseconds_upper_bound": micros,
                "measurement": "conservative_unknown_not_confirmed",
            },
        },
    }
    dim = db.execute(
        "SELECT * FROM cost_request_dimensions WHERE request_id=? "
        "AND dimension='active_microseconds'", (row["request_id"],),
    ).fetchone()
    if (len(events) != 1 or payload != expected or micros < 0
            or original["payload_hash"] != digest(payload)
            or not original["event_key"].rsplit(":", 1)[-1].isdigit()
            or int(original["event_key"].rsplit(":", 1)[-1]) >= row["version"]
            or row["state"] != "unknown" or not dim or dim["status"] != "unknown"
            or dim["estimated"] or dim["unknown"] != max(
                0, dim["reserved"] - dim["confirmed"], micros - dim["confirmed"])):
        raise store.HarnessConflict("activity recovery projection has independent changes")
    retained = max(0, dim["reserved"] - dim["confirmed"])
    delta = dim["unknown"] - retained
    accounts = db.execute(
        "SELECT a.*,b.unknown AS activity_unknown FROM cost_request_accounts ra "
        "JOIN cost_accounts a USING(account_id) JOIN cost_balances b USING(account_id) "
        "WHERE ra.request_id=? AND b.dimension='active_microseconds' ORDER BY a.account_id",
        (row["request_id"],),
    ).fetchall()
    account_count = db.execute(
        "SELECT COUNT(*) FROM cost_request_accounts WHERE request_id=?", (row["request_id"],),
    ).fetchone()[0]
    if (not accounts or len(accounts) != account_count
            or any(a["activity_unknown"] < dim["unknown"] for a in accounts)):
        raise store.HarnessConflict("original activity account projection changed")
    for account in accounts:
        changed = db.execute(
            "UPDATE cost_accounts SET version=version+1,obligation_version=obligation_version+1 "
            "WHERE account_id=? AND version=? AND obligation_version=?",
            (account["account_id"], account["version"], account["obligation_version"]),
        ).rowcount
        if changed != 1 or db.execute(
            "UPDATE cost_balances SET unknown=unknown-? WHERE account_id=? "
            "AND dimension='active_microseconds' AND unknown=?",
            (delta, account["account_id"], account["activity_unknown"]),
        ).rowcount != 1:
            raise store.HarnessConflict("activity correction account CAS changed")
    if db.execute(
        "UPDATE cost_requests SET version=version+1 WHERE request_id=? AND version=?",
        (row["request_id"], row["version"]),
    ).rowcount != 1:
        raise store.HarnessConflict("activity correction request CAS changed")
    if db.execute(
        "UPDATE cost_request_dimensions SET unknown=? WHERE request_id=? "
        "AND dimension='active_microseconds' AND reserved=? AND confirmed=? AND estimated=0 "
        "AND unknown=? AND status='unknown'",
        (retained, row["request_id"], dim["reserved"], dim["confirmed"], dim["unknown"]),
    ).rowcount != 1:
        raise store.HarnessConflict("activity correction dimension CAS changed")
    _event(db, key, row["request_id"], "activity_envelope_correction", {
        "original_event_key": original["event_key"],
        "original_event_hash": original["payload_hash"], "original_payload": payload,
        "request_version_before": row["version"], "request_version_after": row["version"] + 1,
        "dimension_before": dict(dim), "dimension_after": dict(dim) | {"unknown": retained},
        "accounts_before": [dict(account) for account in accounts],
        "accounts_after": [{"account_id": a["account_id"], "version": a["version"] + 1,
                            "obligation_version": a["obligation_version"] + 1,
                            "activity_unknown": a["activity_unknown"] - delta} for a in accounts],
        "policy": "exclude-discovery-wait-retain-unproved-tail-v1",
    })
    _retain_unproved_activity_tail(db, row, source_key=key, source_hash=digest(payload))
    db.execute("UPDATE cost_scopes SET plan_valid=0,plan_version=plan_version+1 WHERE scope_key=?",
               (row["scope_key"],))
    for account in accounts:
        _protection(db, account)
    return True


def recover_requests(
    scope_key: str,
    *,
    binding: dict[str, Any],
    expected_pid: int,
    require_stopped: Callable[[], None],
    connection: sqlite3.Connection | None = None,
) -> list[str]:
    """Recover an exact dead worker and all unresolved dimensions atomically."""
    if type(expected_pid) is not int or expected_pid <= 1 or not callable(require_stopped):
        raise store.HarnessValidationError("specific stopped worker proof required")
    worker = binding.get("worker_attempt_id")
    if not worker:
        raise store.HarnessValidationError("worker Attempt identity required")
    with _write("recover_task_requests", connection) as db:
        scope = _scope(db, scope_key)
        if scope["kind"] != "task" or scope["scope_id"] != binding.get("task_id"):
            raise store.HarnessConflict("recovery Task scope changed")
        attempt = _recovery_binding_valid(db, scope, binding, expected_pid)
        require_stopped()
        stopped_key = "worker-stopped:" + str(worker)
        stopped_row = db.execute(
            "SELECT * FROM cost_events WHERE event_key=?", (stopped_key,),
        ).fetchone()
        if stopped_row:
            stopped = json.loads(stopped_row["payload_json"])
            if (stopped_row["operation"] != "worker_stopped"
                    or stopped_row["target"] != worker
                    or stopped_row["payload_hash"] != digest(stopped)
                    or stopped["pid"] != expected_pid
                    or stopped["binding_hash"] != digest(binding)):
                raise store.HarnessConflict("stopped worker observation changed")
        else:
            stopped = {
                "worker_attempt_id": worker, "pid": expected_pid,
                "binding_hash": digest(binding),
                "observed_dead_at": datetime.now(UTC).isoformat(timespec="microseconds"),
                "method": "exact_worker_process_absent_or_zombie",
            }
            _event(db, stopped_key, str(worker), "worker_stopped", stopped)
        rows = db.execute(
            "SELECT r.* FROM cost_requests r WHERE r.scope_key=? "
            "AND json_extract(r.binding_json,'$.worker_attempt_id')=? "
            "AND r.state IN ('reserved','dispatching','unknown','settled') "
            "AND (EXISTS(SELECT 1 FROM cost_request_dimensions d "
            "WHERE d.request_id=r.request_id AND d.status='reserved') OR "
            "(r.kind='activity' AND EXISTS(SELECT 1 FROM cost_request_dimensions d "
            "WHERE d.request_id=r.request_id AND d.status IN ('unknown','estimated')))) "
            "ORDER BY r.request_id",
            (scope_key, worker),
        ).fetchall()
        recovered: list[str] = []
        fields = (
            "task_id",
            "revision_id",
            "work_item_id",
            "budget_run_id",
            "worker_attempt_id",
            "owner_epoch",
        )
        for row in rows:
            changed = False
            saved = json.loads(row["binding_json"])
            if (any(saved.get(key) != binding.get(key) for key in fields)
                    or any(saved.get(key) != attempt[key]
                           for key in ("action_id", "trace_run_id"))):
                raise store.HarnessConflict("stopped worker request binding changed")
            _recovery_binding_valid(db, scope, saved, expected_pid)
            if row["kind"] == "activity":
                from app.core import cost_activity

                if cost_activity.recover(db, row):
                    recovered.append(str(row["request_id"]))
                    continue
                changed = _correct_recovery_envelope(db, row, stopped)
                row = db.execute("SELECT * FROM cost_requests WHERE request_id=?",
                                 (row["request_id"],)).fetchone()
                changed = cost_activity.recover_partial(db, row) or changed
                row = db.execute("SELECT * FROM cost_requests WHERE request_id=?",
                                 (row["request_id"],)).fetchone()
                measured = db.execute(
                    "SELECT status FROM cost_request_dimensions WHERE request_id=? "
                    "AND dimension='active_microseconds'", (row["request_id"],),
                ).fetchone()
                if measured and measured["status"] == "confirmed":
                    if changed:
                        recovered.append(str(row["request_id"]))
                    continue
            terminal = json.loads(attempt["terminal_json"] or "{}")
            # A prior renewal rolled back its final, but its server terminal
            # decision retains the exact measured bound. Restore it as PARTIAL.
            if row["kind"] == "activity" and row["state"] == "dispatching":
                for blocker in terminal.get("cost_decision", {}).get("blockers", []):
                    match = re.search(
                        r"bound:([a-f0-9]{32}):active_microseconds:([0-9]+)$",
                        blocker.get("resolution", ""))
                    if match and match[1] == row["request_id"]:
                        measured = db.execute(
                            "SELECT confirmed FROM cost_request_dimensions WHERE request_id=? "
                            "AND dimension='active_microseconds'", (row["request_id"],),
                        ).fetchone()
                        if int(match[2]) > measured["confirmed"]:
                            activity_heartbeat(
                                row["request_id"], cumulative=int(match[2]), connection=db)
                            changed = True
                        _event(db, "terminal-measurement:" + row["request_id"], row["request_id"],
                               "terminal_activity_measurement", {
                                   "attempt_id": worker, "terminal_hash": digest(terminal),
                                   "cumulative_lower_bound": int(match[2]),
                               })
                        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?",
                                         (row["request_id"],)).fetchone()
                        break
            unresolved = {
                str(dim["dimension"])
                for dim in db.execute(
                    "SELECT dimension FROM cost_request_dimensions "
                    "WHERE request_id=? AND status='reserved'",
                    (row["request_id"],),
                )
            }
            never_claimed = row["state"] == "reserved" and not row["dispatched_at"]
            proof = {"worker_stopped": True, "worker_attempt_id": worker, "pid": expected_pid,
                     "stopped_observation_event": stopped_key}
            if not unresolved:
                if row["kind"] == "activity":
                    _retain_unproved_activity_tail(
                        db, row, source_key=stopped_key, source_hash=digest(stopped))
                if changed:
                    recovered.append(str(row["request_id"]))
                continue
            if never_claimed:
                proof["never_claimed"] = True
            result = settle_request(
                str(row["request_id"]),
                values={},
                unknown=set() if never_claimed else unresolved,
                evidence=proof,
                event_key=f"task-recovery:{worker}:{row['request_id']}:{row['version']}",
                not_sent=never_claimed,
                expected_version=row["version"],
                connection=db,
            )
            if result["created"]:
                if row["kind"] == "activity" and not never_claimed:
                    _retain_unproved_activity_tail(
                        db, row,
                        source_key=f"task-recovery:{worker}:{row['request_id']}:{row['version']}",
                        source_hash=digest(proof),
                    )
            if result["created"] or changed:
                recovered.append(str(row["request_id"]))
        require_stopped()
        return recovered


def authorize_operation_recovery(
    scope_key: str,
    *,
    operation_id: str,
    expected_version: int,
    binding_version: int,
    expected_owner_boot: str,
    expected_owner_pid: int,
    input_hash: str,
    idempotency_key: str,
    evidence: dict[str, Any],
    require_stopped: Callable[[], None],
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Trusted supervisor only; require_stopped proves ALL consumers of this op stopped."""
    if (
        not idempotency_key
        or not expected_owner_boot
        or expected_owner_pid <= 0
        or not evidence.get("operation_stopped")
        or evidence.get("operation_id") != operation_id
    ):
        raise store.HarnessValidationError("specific stopped operation evidence required")
    store._require_sha256(input_hash, "input_hash")
    intent = {
        "scope_key": scope_key,
        "operation_id": operation_id,
        "expected_version": expected_version,
        "binding_version": binding_version,
        "owner_boot": expected_owner_boot,
        "owner_pid": expected_owner_pid,
        "input_hash": input_hash,
        "evidence": evidence,
    }
    event_key = "operation-recovery:" + digest([scope_key, operation_id, idempotency_key])
    # An os.kill(pid, 0) failure or a boot mismatch alone is NOT sufficient proof
    # for all cases. The caller checks the exact process/task/thread termination.
    require_stopped()
    with _operation_write("authorize_operation_recovery", connection) as db:
        prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (event_key,)).fetchone()
        if prior:
            payload = json.loads(prior["payload_json"])
            if (
                prior["operation"] != "operation_recovery"
                or prior["target"] != operation_id
                or payload.get("intent") != intent
            ):
                raise store.HarnessConflict("operation recovery key reused")
            return dict(payload["receipt"]) | {"created": False}
        scope = _scope(db, scope_key)
        operation = db.execute(
            "SELECT * FROM cost_operations WHERE operation_id=? AND scope_key=?",
            (operation_id, scope_key),
        ).fetchone()
        if (
            not operation
            or scope["kind"] == "task"
            or operation["actor"] != scope["actor"]
            or operation["version"] != expected_version
            or operation["input_hash"] != input_hash
            or operation["owner_boot"] != expected_owner_boot
            or operation["owner_pid"] != expected_owner_pid
        ):
            raise store.HarnessConflict("operation recovery snapshot changed")
        if operation["status"] == "running":
            if binding_version != expected_version:
                raise store.HarnessConflict("running operation binding version changed")
            changed = db.execute(
                "UPDATE cost_operations SET status='blocked',version=version+1,ended_at=?,"
                "result_json=? WHERE operation_id=? AND scope_key=? AND status='running' "
                "AND version=? AND owner_boot=? AND owner_pid=? AND input_hash=? AND owner_token=?",
                (
                    store._now(),
                    store._json({"reason": "owner_stopped", "recovery": event_key}),
                    operation_id,
                    scope_key,
                    expected_version,
                    expected_owner_boot,
                    expected_owner_pid,
                    input_hash,
                    operation["owner_token"],
                ),
            ).rowcount
            if changed != 1:
                raise store.HarnessConflict("operation recovery close CAS lost")
            closed_version = expected_version + 1
            invalidate(scope_key, db)
        elif operation["status"] in {"succeeded", "failed", "blocked", "cancelled"}:
            if expected_version != binding_version + 1:
                raise store.HarnessConflict("closed operation binding version changed")
            closed_version = expected_version
        else:
            raise store.HarnessConflict("operation is not recoverable")
        # This callback must be a bounded exact stop check, not a network wait.
        require_stopped()
        receipt = {
            "event_key": event_key,
            "scope_key": scope_key,
            "operation_id": operation_id,
            "binding_version": binding_version,
            "closed_version": closed_version,
            "input_hash": input_hash,
            "owner_boot": expected_owner_boot,
            "owner_pid": expected_owner_pid,
            "owner_token_hash": digest(operation["owner_token"]),
            "recorded_at": store._now(),
        }
        _event(
            db,
            event_key,
            operation_id,
            "operation_recovery",
            {"intent": intent, "receipt": receipt},
        )
        return receipt | {"created": True}


def recover_operation_requests(
    recovery_event_key: str, *, limit: int = 50, after_request_id: str = ""
) -> dict[str, Any]:
    """One bounded page, one short CAS transaction per request; no new dispatch."""
    batch = max(1, min(100, limit))
    with store._read_connection() as db:
        event = db.execute(
            "SELECT * FROM cost_events WHERE event_key=? AND operation='operation_recovery'",
            (recovery_event_key,),
        ).fetchone()
        if not event:
            raise store.HarnessNotFound("trusted operation recovery receipt not found")
        payload = json.loads(event["payload_json"])
        if event["payload_hash"] != digest(payload):
            raise store.HarnessConflict("operation recovery receipt changed")
        receipt = payload["receipt"]
        recovery_hash = event["payload_hash"]
        rows = db.execute(
            "SELECT r.request_id FROM cost_requests r WHERE r.scope_key=? "
            "AND json_extract(r.binding_json,'$.operation_id')=? "
            "AND json_extract(r.binding_json,'$.operation_version')=? "
            "AND json_extract(r.binding_json,'$.input_hash')=? "
            "AND r.state IN ('reserved','dispatching','unknown','settled') AND r.request_id>? "
            "AND (EXISTS (SELECT 1 FROM cost_request_dimensions d "
            "WHERE d.request_id=r.request_id AND d.status='reserved') OR "
            "(r.kind='activity' AND EXISTS (SELECT 1 FROM cost_request_dimensions d "
            "WHERE d.request_id=r.request_id AND d.status IN ('unknown','estimated')))) "
            "ORDER BY r.request_id LIMIT ?",
            (
                receipt["scope_key"],
                receipt["operation_id"],
                receipt["binding_version"],
                receipt["input_hash"],
                after_request_id,
                batch,
            ),
        ).fetchall()
    settled: list[str] = []
    for item in rows:
        request_id = str(item["request_id"])
        with transaction("recover_operation_request") as db:
            changed = False
            row = db.execute(
                "SELECT * FROM cost_requests WHERE request_id=?", (request_id,)
            ).fetchone()
            if not row or row["state"] not in {"reserved", "dispatching", "unknown", "settled"}:
                continue  # a late stronger result has already settled it
            binding = json.loads(row["binding_json"])
            if (
                row["scope_key"] != receipt["scope_key"]
                or binding.get("operation_id") != receipt["operation_id"]
                or binding.get("operation_version") != receipt["binding_version"]
                or binding.get("input_hash") != receipt["input_hash"]
                or digest(binding.get("operation_owner")) != receipt["owner_token_hash"]
            ):
                raise store.HarnessConflict("request does not match stopped operation binding")
            if row["kind"] == "activity":
                from app.core import cost_activity

                if cost_activity.recover(db, row):
                    settled.append(request_id)
                    continue
                changed = cost_activity.recover_partial(db, row)
                row = db.execute("SELECT * FROM cost_requests WHERE request_id=?",
                                 (request_id,)).fetchone()
                measured = db.execute(
                    "SELECT status FROM cost_request_dimensions WHERE request_id=? "
                    "AND dimension='active_microseconds'", (request_id,),
                ).fetchone()
                if measured and measured["status"] == "confirmed":
                    if changed:
                        settled.append(request_id)
                    continue
            unresolved = {
                str(d["dimension"])
                for d in db.execute(
                    "SELECT dimension FROM cost_request_dimensions WHERE request_id=? AND "
                    "status='reserved'",
                    (request_id,),
                )
            }
            if not unresolved:
                if row["kind"] == "activity":
                    _retain_unproved_activity_tail(
                        db, row, source_key=recovery_event_key, source_hash=recovery_hash)
                if changed:
                    settled.append(request_id)
                continue
            proof = {
                "operation_stopped": True,
                "operation_id": receipt["operation_id"],
                "recovery_receipt": recovery_event_key,
            }
            if row["state"] == "reserved" and not row["dispatched_at"]:
                outcome = settle_request(
                    request_id,
                    values={},
                    not_sent=True,
                    evidence={**proof, "never_claimed": True},
                    event_key=f"recovery:{recovery_event_key}:{request_id}:{row['version']}",
                    expected_version=row["version"],
                    connection=db,
                )
            else:
                outcome = settle_request(
                    request_id,
                    values={},
                    unknown=unresolved,
                    evidence=proof,
                    event_key=f"recovery:{recovery_event_key}:{request_id}:{row['version']}",
                    expected_version=row["version"],
                    connection=db,
                )
            if outcome["created"]:
                if row["kind"] == "activity" and row["dispatched_at"]:
                    _retain_unproved_activity_tail(
                        db, row, source_key=recovery_event_key, source_hash=recovery_hash)
            if outcome["created"] or changed:
                settled.append(request_id)
    return {
        "recovered": settled,
        "next_request_id": str(rows[-1]["request_id"]) if rows else after_request_id,
        "scan_complete": len(rows) < batch,
        "recovery_receipt": recovery_event_key,
    }


def evaluate_scope(scope_key: str, *, task_binding: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read-only admission preview; final route/request still needs atomic reservation."""
    with store._read_connection() as db:
        db.execute("BEGIN")
        scope = _scope(db, scope_key)
        accounts = _accounts(db, scope)
        from app.core import cost_legacy, cost_tail_policy

        blockers = cost_legacy.unresolved_blockers(
            db, scope_key, cost_legacy.controlled_dimensions(db, scope_key))
        if not scope["enabled"]:
            blockers.append(
                {"reason_code": "scope_not_enabled", "resolution": "明确三层限额并启用本范围"}
            )
        if task_binding is not None:
            task = db.execute(
                "SELECT * FROM harness_tasks WHERE task_id=?", (scope["scope_id"],)
            ).fetchone()
            run = db.execute(
                "SELECT * FROM cost_runs WHERE run_key=?", (task_binding.get("budget_run_id"),)
            ).fetchone()
            active_runs = db.execute(
                "SELECT budget_run_id FROM harness_budget_runs WHERE task_id=? AND status='active'",
                (scope["scope_id"],),
            ).fetchall()
            if (
                scope["kind"] != "task"
                or not task
                or not run
                or len(active_runs) != 1
                or active_runs[0][0] != task_binding.get("budget_run_id")
                or run["scope_key"] != scope_key
                or task["current_revision_id"] != task_binding.get("revision_id")
                or task["owner_epoch"] != task_binding.get("owner_epoch")
            ):
                blockers.append(
                    {
                        "reason_code": "scope_binding_changed",
                        "resolution": "刷新原Task、Revision和Run",
                    }
                )
        if task_binding is not None and scope["kind"] == "task" and task:
            try:
                cost_legacy.require_binding(
                    store._revision_record(db, task["current_revision_id"]), task_binding)
            except store.HarnessOwnerLost:
                blockers.append({"reason_code": "resource_policy_binding_changed",
                                 "resolution": "刷新资源政策交接及原Task恢复计划"})
        blockers.extend(_account_blockers(db, scope, accounts))
        blockers.extend(_activity_tail_blockers(db, scope, task_binding))
        risk = cost_tail_policy.public(db, scope, task_binding)
        snapshots = []
        for account in accounts:
            balances = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM cost_balances WHERE account_id=? ORDER BY dimension",
                    (account["account_id"],),
                )
            ]
            snapshots.append(dict(account) | {"balances": balances})
            by_dimension = {row["dimension"]: row for row in balances}
            for dimension in {"model_requests", "active_microseconds"}:
                if dimension not in by_dimension or by_dimension[dimension]["allowance"] is None:
                    blockers.append(
                        {
                            "reason_code": "dimension_not_authorized",
                            "account_id": account["account_id"],
                            "dimension": dimension,
                            "resolution": "明确该维度限额",
                        }
                    )
            for balance in balances:
                occupied = sum(
                    balance[name] for name in ("confirmed", "estimated", "inflight", "unknown")
                )
                # Necessary obligations convert at final request admission. Their old
                # estimate cannot veto continuation before that calibration occurs.
                # A fully used dimension may need zero in the next deterministic
                # action. Only final reservation knows the dimensions actually used.
                if balance["allowance"] is not None and occupied > balance["allowance"]:
                    blockers.append(
                        {
                            "reason_code": "limit_exceeded",
                            "account_id": account["account_id"],
                            "period_start": account["period_start"],
                            "period_end": account["period_end"],
                            "dimension": balance["dimension"],
                            "limit": balance["allowance"],
                            **{
                                key: balance[key]
                                for key in (
                                    "confirmed",
                                    "estimated",
                                    "inflight",
                                    "unknown",
                                    "protected",
                                )
                            },
                            "available": balance["allowance"] - occupied,
                            "resolution": "核对占用、缩减必要工作或显式申请该维度增量",
                        }
                    )
        related = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM cost_scopes WHERE deployment=? AND actor=? AND enabled=1 ORDER BY "
                "scope_key",
                (scope["deployment"], scope["actor"]),
            )
        ]
        if not scope["plan_valid"] or any(not row["plan_valid"] for row in related):
            blockers.append(
                {
                    "reason_code": "completion_plan_stale",
                    "resolution": "按当前检查点重算必要收尾义务",
                }
            )
        breaches = [
            row[0]
            for row in db.execute(
                "SELECT event_key FROM cost_events e WHERE target=? AND "
                "operation='upper_bound_breach' "
                "AND NOT EXISTS(SELECT 1 FROM cost_events a WHERE "
                "a.event_key='bound-ack:'||e.event_key)",
                (scope_key,),
            )
        ]
        if breaches:
            blockers.append(
                {
                    "reason_code": "upper_bound_invalid",
                    "resolution": "核对超出上界的请求并显式解除暂停",
                }
            )
        requests = [
            dict(row)
            for row in db.execute(
                "SELECT request_id,version,state,binding_json FROM cost_requests WHERE "
                "scope_key=? ORDER BY request_id",
                (scope_key,),
            )
        ]
        obligations = [
            dict(row)
            for row in db.execute(
                "SELECT o.* FROM cost_obligations o JOIN cost_scopes s USING(scope_key) "
                "WHERE s.deployment=? AND s.actor=? ORDER BY o.scope_key,step_key,dimension",
                (scope["deployment"], scope["actor"]),
            )
        ]
        fingerprint = digest(
            {
                "scope": dict(scope),
                "accounts": snapshots,
                "related": related,
                "requests": requests,
                "obligations": obligations,
                "breaches": breaches,
                "activity_tail_risk": risk,
            }
        )
        replan = blockers and all(row["reason_code"] == "completion_plan_stale" for row in blockers)
        result = _decision(
            scope,
            decision="replan" if replan else "deny" if blockers else "allow",
            blockers=blockers,
            accounts={
                a["account_id"]: {
                    name: a[name]
                    for name in ("version", "obligation_version", "protection_version")
                }
                for a in accounts
            },
        )
        result.evaluation_complete = False
        result.activity_tail_risk = cost_schema.CostActivityTailRiskReceipt.model_validate(
            risk) if risk else None
        return {"decision": result.model_dump(mode="json"), "authority_hash": fingerprint}


def attempt_usage(
    binding: dict[str, Any],
    *,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Report each request once, never the three copies in account balances."""
    scope_key = "task:" + binding["task_id"]
    fields = (
        "task_id",
        "revision_id",
        "work_item_id",
        "budget_run_id",
        "worker_attempt_id",
        "owner_epoch",
    )
    with nullcontext(connection) if connection is not None else store._read_connection() as db:
        if connection is None:
            db.execute("BEGIN")
        rows = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM cost_requests WHERE scope_key=? ORDER BY request_id", (scope_key,)
            )
            if all(json.loads(row["binding_json"]).get(key) == binding.get(key) for key in fields)
        ]
        dimensions = {
            row["request_id"]: [
                dict(d)
                for d in db.execute(
                    "SELECT * FROM cost_request_dimensions WHERE request_id=? ORDER BY dimension",
                    (row["request_id"],),
                )
            ]
            for row in rows
        }
    sent = [row for row in rows if row["dispatched_at"]]
    model = [row for row in sent if row["kind"] == "model"]
    usage: dict[str, Any] = {}
    complete = True
    for dimension, key in (
        ("input_tokens", "input_tokens"),
        ("output_tokens", "output_tokens"),
        ("cache_read_tokens", "cache_read_input_tokens"),
        ("cache_write_tokens", "cache_creation_input_tokens"),
    ):
        ds = [
            next((d for d in dimensions[row["request_id"]] if d["dimension"] == dimension), None)
            for row in model
        ]
        known = all(d is not None and d["status"] == "confirmed" for d in ds)
        usage[key] = sum(d["confirmed"] for d in ds if d) if known else None
        usage[key + "_known_subtotal"] = sum(d["confirmed"] for d in ds if d)
        complete = complete and known
    activity = [
        d
        for row in rows
        for d in dimensions[row["request_id"]]
        if d["dimension"] == "active_microseconds"
    ]
    source_hash = digest({"requests": rows, "dimensions": dimensions})
    usage.update(
        logical_calls=len({row["logical_id"] for row in sent}),
        request_attempts=len([row for row in sent if row["kind"] != "activity"]),
        model_request_attempts=len(model),
        tool_request_attempts=len([row for row in sent if row["kind"] == "tool"]),
        active_time_unknown_seconds=sum(
            d["unknown"] + (max(0, d["reserved"] - d["confirmed"])
                            if d["status"] == "reserved" else 0)
            for d in activity
        )
        / 1_000_000,
        ledger_position={"authority": "sqlite", "sha256": source_hash},
    )
    return {
        "active_time_seconds": sum(d["confirmed"] for d in activity) / 1_000_000,
        "usage": usage,
        "usage_complete": complete,
        "source_hash": source_hash,
    }


def _public_authorization(
    receipt: dict[str, Any], *, created: bool = True
) -> cost_schema.CostAuthorizationReceipt:
    fields = (
        "authorization_id",
        "account_id",
        "increments",
        "actor",
        "reason",
        "expected_version",
        "policy",
        "authorized_at",
    )
    return cost_schema.CostAuthorizationReceipt.model_validate(
        {name: receipt[name] for name in fields} | {"created": created}
    )


def _trusted_scope(db: sqlite3.Connection, scope_key: str) -> sqlite3.Row:
    scope = _scope(db, scope_key)
    if scope["actor"] != "self" or scope["deployment"] != "local":
        raise store.HarnessNotFound("cost scope not found for the current identity")
    return scope


def _trusted_account(db: sqlite3.Connection, account_id: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM cost_accounts WHERE account_id=?", (account_id,)).fetchone()
    if not row:
        raise store.HarnessNotFound("cost account not found")
    if row["level"] == "scope":
        _trusted_scope(db, row["subject"])
    elif (row["level"], row["subject"]) not in {("deployment", "local"), ("user", "self")}:
        raise store.HarnessNotFound("cost account not found for the current identity")
    return cast(sqlite3.Row, row)


def _public_account(
    db: sqlite3.Connection, row: sqlite3.Row, *, history: bool, limit: int
) -> cost_schema.CostAccountView:
    fields = (
        "account_id",
        "level",
        "subject",
        "cycle",
        "period_start",
        "period_end",
        "timezone",
        "currency",
        "policy_version",
        "version",
        "obligation_version",
        "protection_version",
    )
    where, subject = {
        "scope": ("scope_key=?", row["subject"]),
        "user": ("actor=?", row["subject"]),
        "deployment": ("deployment=?", row["subject"]),
    }[row["level"]]
    stale = db.execute(
        "SELECT 1 FROM cost_scopes WHERE enabled=1 AND plan_valid=0 AND " + where + " LIMIT 1",
        (subject,),
    ).fetchone()
    historical = row["period_end"] <= store._now()
    fresh = historical or (row["protection_version"] == row["obligation_version"] and not stale)
    balances = []
    for balance in db.execute(
        "SELECT dimension,allowance,confirmed,estimated,inflight,unknown,protected "
        "FROM cost_balances WHERE account_id=? ORDER BY dimension",
        (row["account_id"],),
    ):
        source = {
            name: balance[name]
            for name in (
                "dimension",
                "allowance",
                "confirmed",
                "estimated",
                "inflight",
                "unknown",
                "protected",
            )
        }
        if historical:
            source["protected"] = 0
        source["protection_fresh"] = bool(fresh)
        source["available"] = (
            None
            if balance["allowance"] is None or not fresh
            else balance["allowance"]
            - sum(
                source[name]
                for name in ("confirmed", "estimated", "inflight", "unknown", "protected")
            )
        )
        attention = db.execute(
            "SELECT MIN(CASE WHEN d.status='unknown' THEN r.unknown_since END) AS oldest,"
            "COUNT(DISTINCT CASE WHEN r.review_state='pending_review' THEN r.request_id END) "
            "AS pending FROM cost_request_accounts a JOIN cost_requests r "
            "ON r.request_id=a.request_id JOIN cost_request_dimensions d "
            "ON d.request_id=r.request_id WHERE a.account_id=? AND d.dimension=? "
            "AND d.status IN ('unknown','reserved')",
            (row["account_id"], balance["dimension"]),
        ).fetchone()
        source["unknown_ratio"] = (
            balance["unknown"] / balance["allowance"] if balance["allowance"] else None
        )
        source["oldest_unknown_seconds"] = (
            max(0, int((datetime.now(UTC) - datetime.fromisoformat(attention["oldest"]))
                       .total_seconds())) if attention["oldest"] else None
        )
        source["pending_review_count"] = attention["pending"]
        balances.append(cost_schema.CostBalanceView.model_validate(source))
    receipts = []
    if history:
        receipts = [
            _public_authorization(json.loads(grant["receipt_json"]))
            for grant in db.execute(
                "SELECT receipt_json FROM cost_authorizations WHERE account_id=? "
                "ORDER BY created_at DESC,authorization_id LIMIT ?",
                (row["account_id"], limit),
            )
        ]
    return cost_schema.CostAccountView.model_validate(
        {name: row[name] for name in fields} | {"balances": balances, "authorizations": receipts}
    )


def _public_evidence(db: sqlite3.Connection, request_id: str) -> list[cost_schema.CostEvidenceView]:
    result = []
    for event in db.execute(
        "SELECT event_key,payload_json,created_at FROM cost_events WHERE target=? "
        "AND operation='settle' ORDER BY created_at DESC,event_key LIMIT 50",
        (request_id,),
    ):
        payload = json.loads(event["payload_json"])
        evidence = payload.get("evidence", {})
        if evidence.get("provider_boundary") is True:
            source = "provider"
        elif evidence.get("monotonic_measurement") is True:
            source = "activity"
        else:
            continue
        complete = set(evidence.get("dimension_totals", [])) - set(payload.get("unknown", []))
        complete -= set(payload.get("estimated", []))
        values = {
            key: value
            for key, value in payload.get("values", {}).items()
            if key in DIMENSIONS and key in complete and type(value) is int and value >= 0
        }
        result.append(
            cost_schema.CostEvidenceView.model_validate(
                {
                    "event_key": event["event_key"],
                    "created_at": event["created_at"],
                    "source": source,
                    "values": values,
                    "complete_dimensions": sorted(values),
                }
            )
        )
    for event in db.execute(
        "SELECT event_key,payload_json,created_at FROM cost_events WHERE target=? "
        "AND operation='verified_external_evidence' ORDER BY created_at DESC,event_key LIMIT 50",
        (request_id,),
    ):
        payload = json.loads(event["payload_json"])
        result.append(cost_schema.CostEvidenceView.model_validate({
            "event_key": event["event_key"], "created_at": event["created_at"],
            "source": "verified_adapter", "values": payload["values"],
            "complete_dimensions": sorted(payload["values"]),
            "not_sent_proven": payload["not_sent_proven"],
        }))
    return result


def _public_request(db: sqlite3.Connection, row: sqlite3.Row) -> cost_schema.CostRequestView:
    fields = (
        "request_id",
        "scope_key",
        "logical_id",
        "kind",
        "state",
        "version",
        "created_at",
        "dispatched_at",
        "settled_at",
        "review_at",
        "review_due_at",
        "review_count",
        "unknown_since",
        "review_state",
        "review_reason",
    )
    source = {name: row[name] for name in fields}
    binding = json.loads(row["binding_json"])
    for name in (
        "task_id",
        "revision_id",
        "attempt_id",
        "budget_run_id",
        "work_item_id",
        "operation_id",
    ):
        if isinstance(binding.get(name), str):
            source[name] = binding[name]
    if type(binding.get("operation_version")) is int:
        source["operation_version"] = binding["operation_version"]
    route = json.loads(row["route_json"])
    source["route"] = {
        name: route[name]
        for name in ("model", "provider", "price_id")
        if isinstance(route.get(name), str)
    }
    cash_quote = json.loads(row["evidence_json"]).get("cash_quote", {})
    source["route"].update(
        {
            name: cash_quote[name]
            for name in ("price_id", "currency", "charge_basis")
            if isinstance(cash_quote.get(name), str)
        }
    )
    source["route"]["cash_status"] = cash_quote.get("status", "unknown")
    source["dimensions"] = [
        {
            name: dimension[name]
            for name in ("dimension", "reserved", "confirmed", "estimated", "unknown", "status")
        }
        for dimension in db.execute(
            "SELECT * FROM cost_request_dimensions WHERE request_id=? ORDER BY dimension",
            (row["request_id"],),
        )
    ]
    source["accounts"] = [
        {
            name: account[name]
            for name in ("account_id", "level", "period_start", "period_end", "currency")
        }
        for account in db.execute(
            "SELECT a.* FROM cost_request_accounts r JOIN cost_accounts a "
            "ON a.account_id=r.account_id WHERE r.request_id=? ORDER BY a.level,a.period_start",
            (row["request_id"],),
        )
    ]
    source["evidence"] = _public_evidence(db, row["request_id"])
    if row["kind"] == "activity" and db.execute(
        "SELECT 1 FROM cost_events e JOIN cost_request_dimensions d "
        "ON d.request_id=e.target AND d.dimension='active_microseconds' "
        "WHERE e.target=? AND e.operation='activity_tail_unproven' "
        "AND d.status!='confirmed' LIMIT 1", (row["request_id"],),
    ).fetchone():
        from app.core import cost_tail_policy

        scope = _scope(db, row["scope_key"])
        if row["request_id"] not in cost_tail_policy.accepted_tails(db, scope, None):
            source["activity_tail"] = cost_tail_policy.diagnostic(db, row, scope=scope)
    return cost_schema.CostRequestView.model_validate(source)


def request_view(request_id: str) -> cost_schema.CostRequestView:
    with store._read_connection() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        if not row:
            raise store.HarnessNotFound("cost request not found")
        _trusted_scope(db, row["scope_key"])
        return _public_request(db, row)


def _public_plan(row: sqlite3.Row | None) -> cost_schema.CostCompletionPlanView | None:
    if row is None:
        return None
    plan = json.loads(row["plan_json"])
    basis = plan.get("basis", {})
    return cost_schema.CostCompletionPlanView.model_validate(
        {
            **{
                name: plan[name]
                for name in ("scope_key", "policy_version", "work_version", "version")
            },
            "steps": [
                {
                    name: step[name]
                    for name in (
                        "step_key",
                        "work_key",
                        "amounts",
                        "estimated",
                        "single_request",
                        "claim_ids",
                    )
                    if name in step
                }
                for step in plan["steps"]
            ],
            "basis": {
                name: basis[name]
                for name in (
                    "source",
                    "unknown_candidate_estimates",
                    "single_call_seconds_estimate",
                )
                if name in basis
            },
        }
    )


def status_view(*, history: bool = False, limit: int = 100) -> cost_schema.CostStatusView:
    from app.core import cost_epoch, cost_evidence, cost_monitoring, cost_pricing

    limit = min(200, max(1, limit))
    with store._read_connection() as db:
        db.execute("BEGIN")
        now = store._now()
        accounts: list[cost_schema.CostAccountView] = []
        for level, subject in (("deployment", "local"), ("user", "self")):
            rows = db.execute(
                "SELECT * FROM cost_accounts WHERE level=? AND subject=? "
                + ("" if history else "AND period_start<=? AND period_end>? ")
                + "ORDER BY period_start DESC,account_id LIMIT ?",
                ((level, subject, limit) if history else (level, subject, now, now, limit)),
            ).fetchall()
            accounts.extend(_public_account(db, row, history=history, limit=limit) for row in rows)
        return cost_schema.CostStatusView(
            policy_version=POLICY_VERSION,
            enabled_scopes=db.execute(
                "SELECT COUNT(*) FROM cost_scopes WHERE enabled=1 AND actor='self' AND "
                "deployment='local'"
            ).fetchone()[0],
            accounts=accounts,
            history=history,
            metering=(cost_schema.CostMeteringBoundary.model_validate(boundary)
                      if (boundary := cost_epoch.public(db)) is not None else None),
            cash_status=cost_pricing.status(
                [account.model_dump(mode="json") for account in accounts]
            ),
            monitoring=cost_schema.CostMonitoringView.model_validate(cost_monitoring.snapshot()),
            evidence_adapters=cost_evidence.available_adapters(),
        )


def authorize_public(
    account_id: str, request: cost_schema.CostAuthorizationRequest
) -> cost_schema.CostAuthorizationReceipt:
    with transaction("authorize_public") as db:
        _trusted_account(db, account_id)
        receipt = authorize_increment(
            account_id=account_id,
            increments={str(key): value for key, value in request.increments.items()},
            idempotency_key=request.idempotency_key,
            reason=request.reason,
            expected_version=request.expected_version,
            actor="self",
            connection=db,
        )
        return _public_authorization(receipt, created=receipt["created"])


def review_activity_bound(
    request_id: str, request: cost_schema.CostActivityBoundReviewRequest,
) -> cost_schema.CostActivityBoundReviewReceipt:
    """Review one repaired activity breach; never clear its costs or unknown tail."""
    from app.core.cost_runtime import ACTIVITY_RENEWAL_POLICY

    submitted = {"request_id": request_id, "actor": request.actor,
                 **request.model_dump(mode="json", exclude_none=True)}
    key = "bound-ack:" + request.breach_event_key
    with transaction("review_activity_bound") as db:
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?",
                         (request_id,)).fetchone()
        if row is None:
            raise store.HarnessNotFound("cost request not found")
        scope = _trusted_scope(db, row["scope_key"])
        prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (key,)).fetchone()
        if prior:
            payload = json.loads(prior["payload_json"])
            if (prior["operation"] != "upper_bound_review"
                    or prior["target"] != row["scope_key"]
                    or prior["payload_hash"] != digest(payload)
                    or payload.get("submitted") != submitted
                    or (request.expected_event_hash is not None
                        and payload.get("breach_hash") != request.expected_event_hash)):
                raise store.HarnessConflict("upper-bound review was already recorded differently")
            return cost_schema.CostActivityBoundReviewReceipt.model_validate(
                payload["receipt"]).model_copy(update={"created": False})
        if (row["version"] != request.expected_version or row["kind"] != "activity"
                or row["state"] not in {"unknown", "settled"}
                or request.correction != ACTIVITY_RENEWAL_POLICY
                or not request.reason.strip()):
            raise store.HarnessConflict("review needs a stopped, reconciled activity snapshot")
        breach = db.execute(
            "SELECT * FROM cost_events WHERE event_key=? AND target=? "
            "AND operation='upper_bound_breach'",
            (request.breach_event_key, row["scope_key"]),
        ).fetchone()
        detail = json.loads(breach["payload_json"]) if breach else {}
        dimension = db.execute(
            "SELECT * FROM cost_request_dimensions WHERE request_id=? "
            "AND dimension='active_microseconds'", (request_id,),
        ).fetchone()
        if (not breach or breach["payload_hash"] != digest(detail)
                or (request.expected_event_hash is not None
                    and breach["payload_hash"] != request.expected_event_hash)
                or detail.get("request_id") != request_id
                or detail.get("dimension") != "active_microseconds"
                or not dimension or dimension["status"] == "reserved"
                or dimension["confirmed"] < detail.get(
                    "actual", detail.get("actual_lower_bound", 0))):
            raise store.HarnessConflict("exact breach measurement must remain in confirmed costs")
        binding = json.loads(row["binding_json"])
        worker = binding.get("worker_attempt_id")
        stopped = db.execute(
            "SELECT * FROM cost_events WHERE event_key=? AND operation='worker_stopped'",
            ("worker-stopped:" + str(worker),),
        ).fetchone()
        observation = json.loads(stopped["payload_json"]) if stopped else {}
        # Recovery observes the worker identity, without request-local action or
        # trace fields. Reconstruct exactly that immutable stopping boundary.
        canonical = {key: binding.get(key) for key in (
            "task_id", "revision_id", "work_item_id", "budget_run_id", "owner_epoch",
            "resource_policy_hash", "cost_policy_handoff_hash", "worker_attempt_id")}
        if (not worker or not stopped or stopped["target"] != worker
                or stopped["payload_hash"] != digest(observation)
                or observation.get("worker_attempt_id") != worker
                or observation.get("binding_hash") != digest(canonical)
                or type(observation.get("pid")) is not int):
            raise store.HarnessConflict("activity review requires exact stopped-worker recovery")
        _recovery_binding_valid(db, scope, canonical, observation["pid"])
        # Capture the review transaction's versions and original economic periods.
        # This snapshot does not replace the later plan/protection/reservation CAS.
        accounts = [dict(account) for account in db.execute(
            "SELECT a.* FROM cost_request_accounts r JOIN cost_accounts a USING(account_id) "
            "WHERE r.request_id=? ORDER BY a.account_id", (request_id,))]
        for account in accounts:
            account["balances"] = [dict(balance) for balance in db.execute(
                "SELECT * FROM cost_balances WHERE account_id=? ORDER BY dimension",
                (account["account_id"],))]
        evidence = {
            "request_binding": binding, "binding_hash": digest(binding),
            "worker_binding": canonical,
            "scope_versions": [dict(item) for item in db.execute(
                "SELECT scope_key,work_version,plan_version,plan_valid FROM cost_scopes "
                "WHERE (enabled=1 AND deployment=? AND actor=?) OR scope_key=? "
                "ORDER BY scope_key", (scope["deployment"], scope["actor"], scope["scope_key"]))],
            "original_accounts": accounts,
            "breach_event_key": breach["event_key"], "breach_hash": breach["payload_hash"],
            "stopped_observation_event": stopped["event_key"],
            "stopped_observation_hash": stopped["payload_hash"],
            "retained_dimension": dict(dimension),
        }
        receipt = cost_schema.CostActivityBoundReviewReceipt(
            event_key=key, created=True, request_id=request_id, request_version=row["version"],
            actor=request.actor, principal="self", recorded_at=store._now(), evidence=evidence,
        )
        _event(db, key, row["scope_key"], "upper_bound_review", {
            "principal": "self", "actor": request.actor, "recorded_at": receipt.recorded_at,
            "submitted": submitted, "breach_hash": breach["payload_hash"],
            "stopped_observation_event": stopped["event_key"],
            "retained_dimension": dict(dimension),
            "correction": ACTIVITY_RENEWAL_POLICY,
            "receipt": receipt.model_dump(mode="json"),
        })
        return receipt


def reconcile_public(
    request_id: str, request: cost_schema.CostReconcileRequest
) -> cost_schema.CostReconcileReceipt:
    """Reconcile using authoritative stored proof or an explicit conservative closure.

    Client JSON is a pointer/note, never proof that a dispatched provider attempt
    did not run. Confirmed totals must exactly match an immutable provider/activity
    event. Unsent release is proved from the unclaimed dispatch state in this same
    transaction. Import of new external provider evidence is a separate capability.
    """
    with transaction("reconcile_public") as db:
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        if not row:
            raise store.HarnessNotFound("cost request not found")
        _trusted_scope(db, row["scope_key"])
        key = f"manual-reconcile:{row['scope_key']}:{request.idempotency_key}"
        submitted = {"request_id": request_id, "actor": "self", **request.model_dump(mode="json")}
        submitted_hash = digest(submitted)
        prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (key,)).fetchone()
        if prior:
            payload = json.loads(prior["payload_json"])
            if (
                prior["target"] != request_id
                or prior["operation"] != "manual_reconcile"
                or payload.get("submitted_hash") != submitted_hash
            ):
                raise store.HarnessConflict("reconciliation key reused with different content")
            return cost_schema.CostReconcileReceipt.model_validate(payload["receipt"]).model_copy(
                update={"created": False}
            )
        if not request.reason.strip():
            raise store.HarnessValidationError("explicit reconciliation reason required")
        if row["version"] != request.expected_version:
            raise store.HarnessConflict("request changed before reconciliation")
        dimension = db.execute(
            "SELECT * FROM cost_request_dimensions WHERE request_id=? AND dimension=?",
            (request_id, request.dimension),
        ).fetchone()
        if dimension is None:
            raise store.HarnessValidationError("dimension does not belong to this cost request")
        evidence: dict[str, Any] = {
            "manual_reconciliation": True,
            "actor": "self",
            "reason": request.reason,
            "submitted": request.evidence.model_dump(mode="json", exclude_none=True),
            "disposition": request.disposition,
        }
        values: dict[str, int] = {}
        estimated: set[str] = set()
        source_key = request.evidence.source_event_key
        external = db.execute(
            "SELECT payload_json FROM cost_events WHERE event_key=? AND target=? "
            "AND operation='verified_external_evidence'", (source_key, request_id),
        ).fetchone() if source_key else None
        external_proof = json.loads(external[0]) if external else {}
        if request.disposition == "not_sent":
            if request.amount != 0:
                raise store.HarnessValidationError("unsent release amount must be zero")
            unclaimed = not (
                row["state"] != "reserved"
                or row["dispatched_at"] is not None
                or db.execute(
                    "SELECT 1 FROM cost_events WHERE target=? AND operation='dispatch_intent' "
                    "LIMIT 1",
                    (request_id,),
                ).fetchone()
            )
            if not unclaimed and not external_proof.get("not_sent_proven"):
                raise store.HarnessValidationError(
                    "positive verified not-sent evidence is required for a claimed dispatch"
                )
            evidence["not_sent_proof"] = {
                "source": "durable_unclaimed_dispatch" if unclaimed else source_key,
                "version": row["version"],
            }
            evidence["dimension_totals"] = []
        elif request.disposition == "estimated":
            if dimension["status"] != "unknown":
                raise store.HarnessConflict("only an unknown dimension can be explicitly estimated")
            total = dimension["confirmed"] + dimension["unknown"]
            if request.amount != total:
                raise store.HarnessValidationError(
                    "estimate closure must retain the original confirmed plus unknown total"
                )
            values[request.dimension] = request.amount
            estimated.add(request.dimension)
            evidence["dimension_totals"] = [request.dimension]
            evidence["conservative_closure"] = True
        else:
            proof = (
                db.execute(
                    "SELECT * FROM cost_events WHERE event_key=? AND target=? AND "
                    "operation='settle'",
                    (source_key, request_id),
                ).fetchone()
                if source_key
                else None
            )
            payload = json.loads(proof["payload_json"]) if proof else {}
            observed = payload.get("evidence", {})
            trusted = (
                observed.get("provider_boundary") is True
                or observed.get("monotonic_measurement") is True
            )
            stored_totals_match = not (
                not trusted
                or request.dimension not in observed.get("dimension_totals", [])
                or request.dimension in payload.get("unknown", [])
                or request.dimension in payload.get("estimated", [])
                or type(payload.get("values", {}).get(request.dimension)) is not int
                or payload["values"][request.dimension] != request.amount
            )
            external_totals_match = (
                not external_proof.get("not_sent_proven", False)
                and request.dimension in external_proof.get("values", {})
                and external_proof["values"][request.dimension] == request.amount
            )
            if not stored_totals_match and not external_totals_match:
                raise store.HarnessValidationError(
                    "confirmed totals need matching stored provider/activity or verified "
                    "external adapter evidence"
                )
            values[request.dimension] = request.amount
            evidence["dimension_totals"] = [request.dimension]
            evidence["source_event_key"] = source_key
        settled = settle_request(
            request_id,
            values=values,
            estimated=estimated,
            evidence=evidence,
            event_key=key + ":settle",
            not_sent=request.disposition == "not_sent",
            expected_version=request.expected_version,
            connection=db,
        )
        receipt = cost_schema.CostReconcileReceipt(
            reconciliation_id=key,
            created=bool(settled["created"]),
            disposition=request.disposition,
            affects_all_dimensions=request.disposition == "not_sent",
            request=_public_request(
                db,
                db.execute(
                    "SELECT * FROM cost_requests WHERE request_id=?",
                    (request_id,),
                ).fetchone(),
            ),
        )
        _event(
            db,
            key,
            request_id,
            "manual_reconcile",
            {
                "submitted_hash": submitted_hash,
                "receipt": receipt.model_dump(mode="json"),
            },
        )
        return receipt
