"""Remove idle tasks from business discovery while retaining online cost evidence."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core import harness_store as store
from app.core.trace import digest


def migrate(connection: sqlite3.Connection) -> None:
    connection.execute(
        """CREATE TABLE harness_task_archives (
            task_id TEXT PRIMARY KEY REFERENCES harness_tasks(task_id),
            revision_id TEXT NOT NULL REFERENCES harness_revisions(revision_id),
            owner_epoch INTEGER NOT NULL CHECK(owner_epoch >= 0),
            batch_key TEXT NOT NULL, request_hash TEXT NOT NULL,
            database_version_hash TEXT NOT NULL, archived_by TEXT NOT NULL,
            reason TEXT NOT NULL, evidence_json TEXT NOT NULL, created_at TEXT NOT NULL)"""
    )
    connection.execute("CREATE INDEX harness_archive_batch ON harness_task_archives(batch_key)")
    for operation in ("UPDATE", "DELETE"):
        connection.execute(
            f"CREATE TRIGGER harness_archive_no_{operation.lower()} BEFORE {operation} "
            "ON harness_task_archives BEGIN "
            "SELECT RAISE(ABORT, 'task archive evidence is immutable'); END"
        )


def require_live(connection: sqlite3.Connection, task_id: str) -> None:
    """Fence new business actions; reads, original-period settlement and audit stay available."""
    if connection.execute(
        "SELECT 1 FROM harness_task_archives WHERE task_id=?", (task_id,)
    ).fetchone():
        raise store.HarnessConflict("task_archived: this Task is retained only for read-only audit")


def archive_tasks(
    *, expectations: list[dict[str, Any]], archived_by: str, reason: str,
    evidence: dict[str, str], idempotency_key: str,
) -> dict[str, Any]:
    """Authorized maintenance only: atomically archive exact idle identities, granting nothing.

    Callers save a recoverable database/file backup and supply its manifest before this call.
    The original Task/Run/usage rows and files remain intact for subsequent cost reconciliation.
    """
    from app.core.cost_legacy import _database_state

    for value, name in ((archived_by, "archived_by"), (reason, "reason"),
                        (idempotency_key, "idempotency_key")):
        store._require_nonempty(value, name)
    if not expectations or not evidence:
        raise store.HarnessValidationError("exact identities and recovery evidence are required")
    targets = sorted(expectations, key=lambda item: str(item["task_id"]))
    ids = [str(item["task_id"]) for item in targets]
    if len(set(ids)) != len(ids):
        raise store.HarnessValidationError("archive Task identities must be unique")
    for item in targets:
        for field in ("task_id", "revision_id", "project_key"):
            store._require_nonempty(item[field], field)
        store._require_sha256(item["database_version_hash"], "database_version_hash")
        if type(item["owner_epoch"]) is not int or item["owner_epoch"] < 0:
            raise store.HarnessValidationError("archive owner epoch must be non-negative")
    request_hash = digest({"targets": targets, "archived_by": archived_by, "reason": reason,
                           "evidence": evidence})
    with store._Transaction() as connection:
        prior = connection.execute(
            "SELECT * FROM harness_task_archives WHERE batch_key=? ORDER BY task_id",
            (idempotency_key,),
        ).fetchall()
        if prior:
            if ([row["task_id"] for row in prior] != ids
                    or any(row["request_hash"] != request_hash for row in prior)):
                raise store.HarnessConflict("archive key was reused with different input")
            return {"created": False, "task_ids": ids, "request_hash": request_hash}
        for item in targets:
            task_id = str(item["task_id"])
            require_live(connection, task_id)
            state = _database_state(connection, task_id, "month")
            task = state["task"]
            if (task["project_key"] != item["project_key"]
                    or task["current_revision_id"] != item["revision_id"]
                    or task["owner_epoch"] != item["owner_epoch"]
                    or digest(state) != item["database_version_hash"]):
                raise store.HarnessConflict("archive Task evidence changed; refresh before cleanup")
            if (task["owner_attempt_id"] is not None or task["active_revision_id"] is not None
                    or connection.execute(
                        "SELECT 1 FROM harness_attempts WHERE task_id=? AND status='running'",
                        (task_id,),
                    ).fetchone()):
                raise store.HarnessConflict(
                    "archive requires an idle Task without an active course"
                )
        # Validate the whole batch before adding any record. No Task epoch, budget, cost
        # balance, unknown amount or obligation changes as a side effect of archiving.
        now = store._now()
        for item in targets:
            connection.execute(
                "INSERT INTO harness_task_archives VALUES(?,?,?,?,?,?,?,?,?,?)",
                (item["task_id"], item["revision_id"], item["owner_epoch"], idempotency_key,
                 request_hash, item["database_version_hash"], archived_by, reason,
                 store._json(evidence), now),
            )
        return {"created": True, "task_ids": ids, "request_hash": request_hash,
                "evidence": dict(evidence), "created_at": now}
