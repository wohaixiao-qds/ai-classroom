"""Pre-Task chat records in the normal database; short transactions, no model calls."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any

from app.core.config import settings
from app.core.harness_store import HarnessConflict, HarnessNotFound, HarnessOwnerLost
from app.core.trace import digest

_DB = settings.data_dir / "classroom.db"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS outline_intent_sessions (
 session_id TEXT PRIMARY KEY, create_key TEXT UNIQUE NOT NULL,
 version INTEGER NOT NULL DEFAULT 0, draft TEXT NOT NULL DEFAULT '{}',
 sources TEXT NOT NULL DEFAULT '{}', question TEXT, ready INTEGER NOT NULL DEFAULT 0,
 pending TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS outline_intent_messages (
 request_id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
 sequence INTEGER NOT NULL, expected_version INTEGER NOT NULL, text TEXT NOT NULL,
 status TEXT NOT NULL, reply TEXT, error TEXT,
 UNIQUE(session_id, sequence),
 FOREIGN KEY(session_id) REFERENCES outline_intent_sessions(session_id)
);
CREATE TABLE IF NOT EXISTS outline_intent_attempts (
 request_id TEXT NOT NULL, number INTEGER NOT NULL CHECK(number BETWEEN 1 AND 2),
 payload TEXT NOT NULL, PRIMARY KEY(request_id, number),
 FOREIGN KEY(request_id) REFERENCES outline_intent_messages(request_id)
);
CREATE TABLE IF NOT EXISTS outline_intent_confirmations (
 session_id TEXT PRIMARY KEY REFERENCES outline_intent_sessions(session_id),
 idempotency_key TEXT UNIQUE NOT NULL, version INTEGER NOT NULL,
 draft_hash TEXT NOT NULL, snapshot TEXT NOT NULL,
 confirmed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 task_id TEXT UNIQUE, revision_id TEXT, budget_run_id TEXT,
 attempt_id TEXT, pid INTEGER, status TEXT NOT NULL, error TEXT
);
"""


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(_DB, timeout=10)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        with connection:
            yield connection


def initialize() -> None:
    with _connection() as c:
        c.executescript(_SCHEMA)
        # A restarted process cannot replay an uncertain paid call.
        c.execute("UPDATE outline_intent_messages SET status='failed', "
                  "error='服务进程重启；原请求不会自动重发，用量未知项保留。' "
                  "WHERE status IN ('running','correcting') AND NOT EXISTS("
                  "SELECT 1 FROM cost_operations o WHERE o.scope_key="
                  "'conversation:outline:'||outline_intent_messages.session_id "
                  "AND o.invocation_key=outline_intent_messages.request_id)")
        c.execute("UPDATE outline_intent_sessions SET pending=NULL WHERE pending IS NOT NULL "
                  "AND EXISTS(SELECT 1 FROM outline_intent_messages m "
                  "WHERE m.request_id=pending AND m.status IN ('failed','cancelled','succeeded'))")


def create(key: str) -> str:
    with _connection() as c:
        c.execute("INSERT OR IGNORE INTO outline_intent_sessions(session_id,create_key) "
                  "VALUES(?,?)",
                  (uuid.uuid4().hex, key))
        row = c.execute("SELECT session_id FROM outline_intent_sessions WHERE create_key=?",
                        (key,)).fetchone()
        assert row
        return str(row[0])


def read(session_id: str) -> dict[str, Any]:
    with _connection() as c:
        row = c.execute("SELECT * FROM outline_intent_sessions WHERE session_id=?",
                        (session_id,)).fetchone()
        if not row:
            raise HarnessNotFound("intent session not found")
        result = dict(row)
        result["draft"] = json.loads(result["draft"])
        result["sources"] = json.loads(result["sources"])
        result["draft_hash"] = digest(result["draft"])
        confirmation = c.execute("SELECT * FROM outline_intent_confirmations WHERE session_id=?",
                                 (session_id,)).fetchone()
        result["confirmation"] = dict(confirmation) if confirmation else None
        result["messages"] = []
        for message in c.execute("SELECT * FROM outline_intent_messages WHERE session_id=? "
                                 "ORDER BY sequence", (session_id,)).fetchall():
            item = dict(message)
            item["attempts"] = [json.loads(a[0]) for a in c.execute(
                "SELECT payload FROM outline_intent_attempts WHERE request_id=? ORDER BY number",
                (item["request_id"],)).fetchall()]
            result["messages"].append(item)
        scope_key = "conversation:outline:" + session_id
        result["cost_scope_key"] = (scope_key if c.execute(
            "SELECT 1 FROM cost_scopes WHERE scope_key=? AND actor='self' AND deployment='local'",
            (scope_key,)).fetchone() else None)
        result["cost_decision"] = None
        last = result["messages"][-1] if result["messages"] else None
        if last:
            operation = c.execute(
                "SELECT status,result_json FROM cost_operations "
                "WHERE scope_key=? AND invocation_key=?", (scope_key, last["request_id"])
            ).fetchone()
            receipt = json.loads(operation["result_json"]) if (
                operation and operation["result_json"]) else {}
            decision = receipt.get("cost_decision")
            if isinstance(decision, dict):
                decision["retry"] = {**decision.get("retry", {}),
                                     "operation_status": operation["status"]}
                result["cost_decision"] = decision
        return result


def sync_cost_terminal(session_id: str, *, connection: sqlite3.Connection | None = None) -> None:
    """Project only a durable terminal operation; never infer death from boot mismatch."""
    if connection is None:
        with _connection() as db:
            db.execute("BEGIN IMMEDIATE")
            sync_cost_terminal(session_id, connection=db)
        return
    row = connection.execute(
        "SELECT s.pending,o.status,o.result_json FROM outline_intent_sessions s "
        "JOIN cost_operations o ON o.scope_key='conversation:outline:'||s.session_id "
        "AND o.invocation_key=s.pending WHERE s.session_id=? "
        "AND o.status IN ('blocked','failed','cancelled')", (session_id,)
    ).fetchone()
    if row:
        status = "cancelled" if row["status"] == "cancelled" else "failed"
        connection.execute(
            "UPDATE outline_intent_messages SET status=?,error=COALESCE(error,?) "
            "WHERE request_id=? AND status IN ('running','correcting')",
            (status, "原操作已结束；保留用量未知项与原草案，请读取成本决定。", row["pending"]),
        )
        connection.execute("UPDATE outline_intent_sessions SET pending=NULL "
                           "WHERE session_id=? AND pending=?", (session_id, row["pending"]))


def begin(session_id: str, request_id: str, version: int, text: str
          ) -> tuple[bool, dict[str, Any] | None]:
    from app.core import cost_store
    from app.core.cost_runtime import controlled
    from app.services.cost_execution import model_steps

    with _connection() as c:
        c.execute("BEGIN IMMEDIATE")
        sync_cost_terminal(session_id, connection=c)
        prior = c.execute("SELECT * FROM outline_intent_messages WHERE request_id=?",
                          (request_id,)).fetchone()
        if prior:
            if (prior["session_id"], prior["expected_version"], prior["text"]) != (
                    session_id, version, text):
                raise HarnessConflict("request identity reused with different input")
            return False, None
        row = c.execute("SELECT * FROM outline_intent_sessions WHERE session_id=?",
                        (session_id,)).fetchone()
        if not row:
            raise HarnessNotFound("intent session not found")
        if row["version"] != version or row["pending"]:
            raise HarnessConflict("draft version changed or another message is running")
        if c.execute("SELECT 1 FROM outline_intent_confirmations WHERE session_id=?",
                     (session_id,)).fetchone():
            raise HarnessConflict("confirmed intent is frozen; use the Task revision boundary")
        seq = c.execute("SELECT count(*)+1 FROM outline_intent_messages WHERE session_id=?",
                        (session_id,)).fetchone()[0]
        c.execute("INSERT INTO outline_intent_messages "
                  "(request_id,session_id,sequence,expected_version,text,status) "
                  "VALUES(?,?,?,?,?,'running')", (request_id, session_id, seq, version, text))
        c.execute("UPDATE outline_intent_sessions SET pending=?, ready=0 WHERE session_id=?",
                  (request_id, session_id))
        binding = None
        if controlled():
            input_hash = digest({"session_id": session_id, "request_id": request_id,
                "version": version, "text": text, "draft": json.loads(row["draft"]),
                "sources": json.loads(row["sources"])})
            binding = cost_store.queue_operation(
                kind="conversation",
                scope_id="outline:" + session_id,
                operation="outline_positioning",
                invocation_key=request_id,
                input_hash=input_hash,
                completion_steps=model_steps(input_hash),
                input_ref={
                    "session_id": session_id,
                    "request_id": request_id,
                    "expected_version": version,
                    "draft_hash": digest(json.loads(row["draft"])),
                },
                connection=c,
            )
        return True, binding


def attempt(session_id: str, request_id: str, value: dict[str, Any]) -> bool:
    with _connection() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT pending FROM outline_intent_sessions WHERE session_id=?",
                        (session_id,)).fetchone()
        if not row or row[0] != request_id:
            return False
        c.execute("INSERT INTO outline_intent_attempts VALUES(?,?,?)",
                  (request_id, value["number"], json.dumps(value, ensure_ascii=False)))
        if value["number"] == 2:
            c.execute("UPDATE outline_intent_messages SET status='correcting' WHERE request_id=?",
                      (request_id,))
        return True


def settle_attempt(request_id: str, value: dict[str, Any]) -> None:
    with _connection() as c:
        c.execute("UPDATE outline_intent_attempts SET payload=? WHERE request_id=? AND number=?",
                  (json.dumps(value, ensure_ascii=False), request_id, value["number"]))


def finish(session_id: str, request_id: str, version: int, *, error: str | None = None,
           draft: dict[str, Any] | None = None, sources: dict[str, Any] | None = None,
           reply: str | None = None, question: str | None = None, ready: bool = False,
           connection: sqlite3.Connection | None = None) -> None:
    if connection is not None:
        _finish(connection, session_id, request_id, version, error=error, draft=draft,
                sources=sources, reply=reply, question=question, ready=ready, strict=True)
        return
    with _connection() as c:
        c.execute("BEGIN IMMEDIATE")
        _finish(c, session_id, request_id, version, error=error, draft=draft,
                sources=sources, reply=reply, question=question, ready=ready, strict=False)


def _finish(c: sqlite3.Connection, session_id: str, request_id: str, version: int, *,
            error: str | None, draft: dict[str, Any] | None, sources: dict[str, Any] | None,
            reply: str | None, question: str | None, ready: bool, strict: bool) -> None:
    row = c.execute("SELECT pending,version FROM outline_intent_sessions WHERE session_id=?",
                    (session_id,)).fetchone()
    if not row or row["pending"] != request_id or row["version"] != version:
        if strict:
            raise HarnessOwnerLost("outline positioning content version changed")
        return  # Cancelled or stale: usage still settles, draft never commits.
    if draft is not None:
        c.execute("UPDATE outline_intent_sessions SET draft=?,sources=?,version=version+1, "
                  "question=?,ready=? WHERE session_id=?",
                  (json.dumps(draft, ensure_ascii=False),
                   json.dumps(sources, ensure_ascii=False),
                   question, int(ready), session_id))
    c.execute("UPDATE outline_intent_messages SET status=?,reply=?,error=? WHERE request_id=?",
              ("failed" if error else "succeeded", reply, error, request_id))
    c.execute("UPDATE outline_intent_sessions SET pending=NULL WHERE session_id=?",
              (session_id,))


def cancel(session_id: str, request_id: str) -> None:
    from app.core import cost_store

    with _connection() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT pending FROM outline_intent_sessions WHERE session_id=?",
                        (session_id,)).fetchone()
        if not row:
            raise HarnessNotFound("intent session not found")
        if row[0] == request_id:
            operation = c.execute(
                "SELECT * FROM cost_operations WHERE scope_key=? AND invocation_key=?",
                ("conversation:outline:" + session_id, request_id),
            ).fetchone()
            if operation and operation["status"] in {"queued", "running"}:
                cost_store.cancel_operation(
                    operation["scope_key"], operation_id=operation["operation_id"],
                    expected_version=operation["version"], reason="用户停止定位草案提交",
                    idempotency_key="outline-stop:" + request_id, connection=c,
                )
            c.execute("UPDATE outline_intent_messages SET status='cancelled', "
                      "error='已停止草案提交；已发请求仍按实际结算，不代表上游停止计费。' "
                      "WHERE request_id=?", (request_id,))
            c.execute("UPDATE outline_intent_sessions SET pending=NULL WHERE session_id=?",
                      (session_id,))


def confirm(session_id: str, key: str, version: int, draft_hash: str,
            snapshot: dict[str, Any]) -> dict[str, Any]:
    """Freeze one exact server draft before creating a Task, without holding its lock."""
    with _connection() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM outline_intent_sessions WHERE session_id=?",
                        (session_id,)).fetchone()
        if not row:
            raise HarnessNotFound("intent session not found")
        if (row["version"] != version or row["pending"] or not row["ready"]
                or digest(json.loads(row["draft"])) != draft_hash):
            raise HarnessConflict("draft version/hash changed or draft is not ready")
        prior = c.execute("SELECT * FROM outline_intent_confirmations "
                          "WHERE session_id=? OR idempotency_key=?", (session_id, key)).fetchall()
        if prior:
            if any((r["session_id"], r["version"], r["draft_hash"]) != (
                    session_id, version, draft_hash) for r in prior):
                raise HarnessConflict("confirmation identity reused with different draft")
            if json.loads(prior[0]["snapshot"])["resource_policy"] != snapshot["resource_policy"]:
                raise HarnessConflict("confirmation identity reused with different resource policy")
            return dict(prior[0])
        c.execute("INSERT INTO outline_intent_confirmations "
                  "(session_id,idempotency_key,version,draft_hash,snapshot,status) "
                  "VALUES(?,?,?,?,?,'creating')", (session_id, key, version, draft_hash,
                    json.dumps(snapshot, ensure_ascii=False)))
        result = c.execute("SELECT * FROM outline_intent_confirmations WHERE session_id=?",
                           (session_id,)).fetchone()
        assert result
        return dict(result)


def task_created(session_id: str, task_id: str, revision_id: str, budget_run_id: str) -> None:
    with _connection() as c:
        c.execute("UPDATE outline_intent_confirmations SET task_id=?,revision_id=?,budget_run_id=?,"
                  "status='created',error=NULL WHERE session_id=? AND task_id IS NULL",
                  (task_id, revision_id, budget_run_id, session_id))


def creation_error(session_id: str, error: str) -> None:
    with _connection() as c:
        c.execute("UPDATE outline_intent_confirmations SET error=? "
                  "WHERE session_id=? AND task_id IS NULL", (error, session_id))


def claim_dispatch(session_id: str) -> bool:
    with _connection() as c:
        return c.execute("UPDATE outline_intent_confirmations SET status='dispatching',error=NULL "
                         "WHERE session_id=? AND status='created'", (session_id,)).rowcount == 1


def dispatch_result(session_id: str, *, error: str | None = None,
                    attempt_id: str | None = None, pid: int | None = None) -> None:
    with _connection() as c:
        c.execute("UPDATE outline_intent_confirmations SET status=?,error=?,attempt_id=?,pid=? "
                  "WHERE session_id=? AND status='dispatching'",
                  ("failed" if error else "started", error, attempt_id, pid, session_id))
