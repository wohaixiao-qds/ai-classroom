"""One SQLite cost authority, sharing Harness transactions and original-period evidence.

No limits are minted by schema, scope, execution or cycle creation. Only an explicit,
trusted authorize_increment transaction changes an account's lifetime allowance.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core import harness_store as store
from app.core.trace import digest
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


@contextmanager
def transaction(operation: str) -> Iterator[sqlite3.Connection]:
    """Busy timeout is part of the bounded total, with no unbounded outer retry."""
    started = time.perf_counter()
    acquired: float | None = None
    outcome = "ok"
    try:
        with store._Transaction() as connection:
            acquired = time.perf_counter()
            yield connection
    except sqlite3.OperationalError as error:
        outcome = "busy" if "locked" in str(error) or "busy" in str(error) else "failed"
        raise
    except BaseException:
        outcome = "failed"
        raise
    finally:
        ended = time.perf_counter()
        LOGGER.info(
            "cost_transaction operation=%s wait_ms=%.3f hold_ms=%.3f total_ms=%.3f "
            "outcome=%s retries=0",
            operation,
            ((acquired or ended) - started) * 1000,
            (ended - (acquired or ended)) * 1000,
            (ended - started) * 1000,
            outcome,
        )


def _event(
    connection: sqlite3.Connection, key: str, target: str, operation: str, payload: dict[str, Any]
) -> bool:
    existing = connection.execute(
        "SELECT payload_hash FROM cost_events WHERE event_key=?", (key,)
    ).fetchone()
    hashed = digest(payload)
    if existing:
        if existing["payload_hash"] != hashed:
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
        if authorization_id:
            receipt = db.execute(
                "SELECT a.subject FROM cost_authorizations g JOIN cost_accounts a "
                "ON a.account_id=g.account_id WHERE g.authorization_id=?",
                (authorization_id,),
            ).fetchone()
            if not receipt or receipt["subject"] != scope_key:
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


def scope_view(scope_key: str, *, history: bool = False, limit: int = 100) -> CostScopeView:
    with store._read_connection() as db:
        scope = db.execute("SELECT * FROM cost_scopes WHERE scope_key=?", (scope_key,)).fetchone()
        if not scope:
            raise store.HarnessNotFound("cost scope not registered; no allowance has been created")
        now = store._now()
        accounts = db.execute(
            "SELECT * FROM cost_accounts WHERE (level='scope' AND subject=?) "
            "OR (level='user' AND subject=?) OR (level='deployment' AND subject=?) "
            "ORDER BY level,period_start DESC",
            (scope_key, scope["actor"], scope["deployment"]),
        ).fetchall()
        result = []
        for account in accounts:
            if not history and account["period_end"] <= now:
                continue
            balances = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM cost_balances WHERE account_id=?", (account["account_id"],)
                )
            ]
            for balance in balances:
                allowance = balance["allowance"]
                balance["available"] = (
                    None
                    if allowance is None
                    else allowance
                    - sum(
                        balance[key]
                        for key in ("confirmed", "estimated", "inflight", "unknown", "protected")
                    )
                )
            result.append(dict(account) | {"balances": balances})
        requests = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM cost_requests WHERE scope_key=? "
                "ORDER BY created_at DESC,request_id LIMIT ?",
                (scope_key, min(200, limit)),
            )
        ]
        for request in requests:
            request["dimensions"] = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM cost_request_dimensions WHERE request_id=?",
                    (request["request_id"],),
                )
            ]
        grants = [
            json.loads(row["receipt_json"])
            for row in db.execute(
                "SELECT g.receipt_json FROM cost_authorizations g JOIN cost_accounts a "
                "ON a.account_id=g.account_id WHERE a.level='scope' AND a.subject=? "
                "ORDER BY g.created_at DESC LIMIT ?",
                (scope_key, min(200, limit)),
            )
        ]
        plan = db.execute(
            "SELECT plan_json FROM cost_completion_plans WHERE scope_key=?", (scope_key,)
        ).fetchone()
        return CostScopeView(
            **dict(scope),
            accounts=result,
            requests=requests,
            authorizations=grants,
            completion_plan=json.loads(plan["plan_json"]) if plan else None,
        )
