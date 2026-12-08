"""Additive SQLite index for unified Harness runtime identities.

This module is deliberately not called from application startup yet. H2 adds
the storage boundary; H5 will wire authorized runtime entry points to it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import os
import re
import sqlite3
import time
import traceback
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any, Literal, cast

from app.core import harness_archive
from app.core.config import settings
from app.core.harness_policy import task_policy
from app.core.trace import digest
from app.schemas.harness import (
    HarnessExecutionPolicy,
    LearningContract,
    contract_digest,
    require_approved_contract,
)

_DB = settings.data_dir / "classroom.db"
LOGGER = logging.getLogger(__name__)
_ARTIFACT_ROOT = settings.data_dir / "harness-artifacts"
_SCHEMA_VERSION = 15
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ACTIVE_TASK_STATUSES = (
    "awaiting_contract",
    "ready",
    "running",
    "awaiting_user",
    "blocked",
    "ready_to_preview",
)
_TERMINAL_TASK_STATUSES = ("cancelled", "delivered", "failed")
_WORK_ITEM_KINDS = ("research", "plan", "section", "review", "final_review", "publication_preview")
_ATTEMPT_OUTCOMES = ("succeeded", "failed", "cancelled", "interrupted", "blocked")
_TASK_FINISH_STATUSES = (
    "running",
    "blocked",
    "awaiting_user",
    "ready_to_preview",
    "cancelled",
    "failed",
)
_LEGACY_REF_TYPES = ("action", "binding", "course", "trace_run", "material_version")


class HarnessStoreError(RuntimeError):
    """Base class for storage-boundary failures."""


class HarnessConflict(HarnessStoreError):
    """The requested state conflicts with a newer owner or immutable record."""


class HarnessNotFound(HarnessStoreError):
    """A Harness entity or migration is absent."""


class HarnessOwnerLost(HarnessConflict):
    """The caller no longer owns the task epoch and cannot commit a result."""


class HarnessValidationError(HarnessStoreError):
    """Input failed a deterministic store invariant."""


class _Transaction:
    def __init__(self) -> None:
        self.connection: sqlite3.Connection | None = None
        self.started = 0.0
        self.acquired: float | None = None

    def _observe(self, error: object) -> None:
        from app.core.cost_monitoring import observe_transaction

        ended = time.perf_counter()
        busy = isinstance(error, sqlite3.OperationalError) and any(
            word in str(error).lower() for word in ("locked", "busy")
        )
        observe_transaction(
            wait_ms=((self.acquired or ended) - self.started) * 1000,
            hold_ms=(ended - (self.acquired or ended)) * 1000,
            outcome="busy" if busy else "failed" if error else "ok",
        )

    def __enter__(self) -> sqlite3.Connection:
        if not _DB.exists():
            raise HarnessNotFound(
                "classroom database does not exist; initialize it explicitly first"
            )
        _DB.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(_DB, timeout=10, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=10000")
        self.started = time.perf_counter()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self.acquired = time.perf_counter()
            _require_schema(self.connection)
        except BaseException as error:
            self.connection.rollback()
            self.connection.close()
            self.connection = None
            self._observe(error)
            raise
        return self.connection

    def __exit__(self, exc_type: object, exc: object, tb: object) -> Literal[False]:
        assert self.connection is not None
        failure = exc
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        except BaseException as error:
            failure = error
            raise
        finally:
            self.connection.close()
            self._observe(failure)
        if isinstance(exc, sqlite3.IntegrityError):
            raise HarnessConflict(
                "Harness index uniqueness or reference constraint failed"
            ) from exc
        return False


@contextmanager
def _read_connection() -> Iterator[sqlite3.Connection]:
    if not _DB.exists():
        raise HarnessNotFound("classroom database does not exist")
    started = time.perf_counter()
    acquired: float | None = None
    connection = sqlite3.connect(f"{_DB.as_uri()}?mode=ro", timeout=10, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=10000")
    try:
        _require_schema(connection)
        acquired = time.perf_counter()
        yield connection
    finally:
        connection.close()
        ended = time.perf_counter()
        if ended - (acquired or ended) > 0.1:
            LOGGER.warning(
                "harness_sqlite_reader wait_ms=%.3f hold_ms=%.3f caller=%s",
                ((acquired or ended) - started) * 1000,
                (ended - (acquired or ended)) * 1000,
                " > ".join(
                    f"{frame.name}:{frame.lineno}"
                    for frame in traceback.extract_stack(limit=12)[:-2]
                ),
            )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _require_sha256(value: str, name: str) -> None:
    if not _is_sha256(value):
        raise HarnessValidationError(f"{name} must be a lowercase SHA-256 hex digest")


def _require_nonempty(value: str, name: str) -> None:
    if not value.strip():
        raise HarnessValidationError(f"{name} must not be empty")


def _verify_artifact(artifact_ref: str, expected_hash: str) -> bytes:
    """Require a real, hash-matching file under the isolated Harness artifact root."""
    _require_nonempty(artifact_ref, "artifact_ref")
    _require_sha256(expected_hash, "artifact_hash")
    if "\\" in artifact_ref or ":" in artifact_ref:
        raise HarnessValidationError("artifact_ref must be a repository-independent relative path")
    raw_parts = artifact_ref.split("/")
    relative = PurePosixPath(artifact_ref)
    if (
        relative.is_absolute()
        or any(part in ("", ".", "..") for part in raw_parts)
        or not relative.parts
    ):
        raise HarnessValidationError("artifact_ref escapes the isolated artifact root")
    if _ARTIFACT_ROOT.is_symlink():
        raise HarnessValidationError("Harness artifact root cannot be a symbolic link")
    root = _ARTIFACT_ROOT.resolve()
    candidate = root.joinpath(*relative.parts)
    if root not in candidate.parents:
        raise HarnessValidationError("artifact_ref escapes the isolated artifact root")
    current = candidate
    while current != root:
        if current.is_symlink():
            raise HarnessValidationError("artifact_ref cannot traverse symbolic links")
        current = current.parent
    if not candidate.is_file():
        raise HarnessValidationError("candidate artifact is missing or not a regular file")
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
        raw = candidate.read_bytes()
        actual_hash = hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError) as error:
        raise HarnessValidationError("candidate artifact cannot be read safely") from error
    if actual_hash != expected_hash:
        raise HarnessValidationError("candidate artifact hash does not match its bytes")
    return raw


def _verify_work_item_artifact(work: sqlite3.Row) -> None:
    status = work["status"]
    revision_candidate = (status == "needs_revision" and work["candidate_hash"] is not None
                          and (work["kind"] == "section" or work["work_key"] in {
                              "curriculum_research", "outline_compose", "outline_review"}))
    if status not in ("candidate_saved", "awaiting_review", "accepted") and not revision_candidate:
        return
    if status == "accepted":
        artifact_ref, artifact_hash = work["accepted_ref"], work["accepted_hash"]
        if artifact_ref != work["candidate_ref"] or artifact_hash != work["candidate_hash"]:
            raise HarnessValidationError("accepted artifact no longer matches its candidate")
    else:
        artifact_ref, artifact_hash = work["candidate_ref"], work["candidate_hash"]
    if not isinstance(artifact_ref, str) or not isinstance(artifact_hash, str):
        raise HarnessValidationError("indexed candidate artifact reference is incomplete")
    _verify_artifact(artifact_ref, artifact_hash)


def _verify_work_item_dependencies(connection: sqlite3.Connection, work: sqlite3.Row) -> None:
    dependency_ids = json.loads(work["dependencies_json"])
    if not dependency_ids:
        return
    placeholders = ",".join("?" for _ in dependency_ids)
    dependencies = connection.execute(
        f"SELECT * FROM harness_work_items WHERE work_item_id IN ({placeholders})",
        dependency_ids,
    ).fetchall()
    from app.core.harness_outline_store import delivered_dependency

    accepted_ids = {row["work_item_id"] for row in dependencies
                    if row["status"] == "accepted" or delivered_dependency(connection, work, row)}
    if accepted_ids != set(dependency_ids):
        raise HarnessConflict("WorkItem dependencies are not all accepted")
    for dependency in dependencies:
        _verify_work_item_artifact(dependency)


def _require_schema(connection: sqlite3.Connection) -> None:
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='harness_schema_migrations'"
    ).fetchone()
    if exists is None:
        raise HarnessNotFound(
            "Harness index is not initialized; apply its additive migration explicitly"
        )
    row = connection.execute(
        "SELECT version FROM harness_schema_migrations ORDER BY version DESC LIMIT 1"
    ).fetchone()
    if row is None or int(row["version"]) < _SCHEMA_VERSION:
        raise HarnessNotFound(
            "Harness index is not initialized; apply its additive migration explicitly"
        )


def initialize() -> None:
    """Apply additive H2 tables; never imports or rewrites legacy task rows."""
    _DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(_DB, timeout=10, isolation_level=None)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS harness_schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            rows = connection.execute("SELECT version FROM harness_schema_migrations").fetchall()
            applied = {int(row["version"]) for row in rows}
            if 1 not in applied:
                statements = (
                    """CREATE TABLE harness_tasks (
                        task_id TEXT PRIMARY KEY,
                        project_key TEXT NOT NULL,
                        contract_id TEXT NOT NULL,
                        contract_version INTEGER NOT NULL CHECK(contract_version > 0),
                        contract_hash TEXT NOT NULL,
                        contract_json TEXT NOT NULL,
                        current_revision_id TEXT NOT NULL,
                        active_revision_id TEXT,
                        active_revision_confirmed_at TEXT,
                        status TEXT NOT NULL CHECK(status IN (
                            'awaiting_contract','ready','running','awaiting_user','blocked',
                            'ready_to_preview','cancelled','delivered','failed')),
                        owner_epoch INTEGER NOT NULL DEFAULT 0 CHECK(owner_epoch >= 0),
                        owner_attempt_id TEXT,
                        usage_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )""",
                    "CREATE UNIQUE INDEX harness_one_open_task_per_project "
                    "ON harness_tasks(project_key) WHERE status IN "
                    "('awaiting_contract','ready','running','awaiting_user','blocked','ready_to_preview')",
                    """CREATE TABLE harness_revisions (
                        revision_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL REFERENCES harness_tasks(task_id),
                        revision_no INTEGER NOT NULL CHECK(revision_no > 0),
                        contract_hash TEXT NOT NULL,
                        manifest_json TEXT NOT NULL,
                        manifest_hash TEXT NOT NULL,
                        status TEXT NOT NULL CHECK(status IN ('current','superseded')),
                        created_at TEXT NOT NULL,
                        UNIQUE(task_id, revision_no)
                    )""",
                    """CREATE TABLE harness_work_items (
                        work_item_id TEXT PRIMARY KEY,
                        revision_id TEXT NOT NULL REFERENCES harness_revisions(revision_id),
                        work_key TEXT NOT NULL,
                        kind TEXT NOT NULL CHECK(kind IN (
                            'research','plan','section','review','final_review','publication_preview')),
                        status TEXT NOT NULL CHECK(status IN (
                            'pending','running','candidate_saved','awaiting_review','accepted',
                            'needs_revision','retry_wait','blocked','invalidated')),
                        input_fingerprint TEXT NOT NULL,
                        dependencies_json TEXT NOT NULL,
                        candidate_ref TEXT,
                        candidate_hash TEXT,
                        accepted_ref TEXT,
                        accepted_hash TEXT,
                        gate_report_hash TEXT,
                        gate_passed INTEGER,
                        review_report_hash TEXT,
                        semantic_verdict TEXT,
                        block_reason TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(revision_id, work_key)
                    )""",
                    """CREATE TABLE harness_budget_runs (
                        budget_run_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL REFERENCES harness_tasks(task_id),
                        ordinal INTEGER NOT NULL CHECK(ordinal > 0),
                        idempotency_key TEXT NOT NULL,
                        authorization_hash TEXT NOT NULL,
                        authorization_json TEXT NOT NULL,
                        active_time_limit_seconds INTEGER NOT NULL
                            CHECK(active_time_limit_seconds > 0),
                        used_json TEXT NOT NULL,
                        status TEXT NOT NULL CHECK(status IN ('active','superseded','closed')),
                        created_at TEXT NOT NULL,
                        UNIQUE(task_id, ordinal),
                        UNIQUE(task_id, idempotency_key)
                    )""",
                    "CREATE UNIQUE INDEX harness_one_active_budget_per_task "
                    "ON harness_budget_runs(task_id) WHERE status='active'",
                    """CREATE TABLE harness_attempts (
                        attempt_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL REFERENCES harness_tasks(task_id),
                        revision_id TEXT NOT NULL REFERENCES harness_revisions(revision_id),
                        work_item_id TEXT NOT NULL REFERENCES harness_work_items(work_item_id),
                        budget_run_id TEXT NOT NULL REFERENCES harness_budget_runs(budget_run_id),
                        idempotency_key TEXT NOT NULL,
                        owner_epoch INTEGER NOT NULL CHECK(owner_epoch > 0),
                        owner_token TEXT NOT NULL,
                        action_id INTEGER,
                        trace_run_id TEXT,
                        pid INTEGER,
                        status TEXT NOT NULL CHECK(status IN (
                            'running','succeeded','failed','cancelled','interrupted','blocked')),
                        started_at TEXT NOT NULL,
                        ended_at TEXT,
                        usage_json TEXT,
                        usage_complete INTEGER,
                        active_time_seconds REAL,
                        terminal_json TEXT,
                        UNIQUE(task_id, idempotency_key)
                    )""",
                    "CREATE INDEX harness_attempts_work_item_idx "
                    "ON harness_attempts(work_item_id, started_at)",
                    """CREATE TABLE harness_legacy_refs (
                        ref_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id TEXT REFERENCES harness_tasks(task_id),
                        ref_type TEXT NOT NULL CHECK(ref_type IN (
                            'action','binding','course','trace_run','material_version')),
                        external_id TEXT NOT NULL,
                        mapping_state TEXT NOT NULL
                            CHECK(mapping_state IN ('mapped','inspect_required')),
                        note TEXT,
                        created_at TEXT NOT NULL,
                        UNIQUE(ref_type, external_id)
                    )""",
                    """CREATE TABLE harness_task_requests (
                        project_key TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL,
                        request_hash TEXT NOT NULL,
                        task_id TEXT NOT NULL UNIQUE REFERENCES harness_tasks(task_id),
                        PRIMARY KEY(project_key, idempotency_key)
                    )""",
                    """CREATE TABLE harness_revision_requests (
                        task_id TEXT NOT NULL REFERENCES harness_tasks(task_id),
                        idempotency_key TEXT NOT NULL,
                        request_hash TEXT NOT NULL,
                        revision_id TEXT NOT NULL UNIQUE REFERENCES harness_revisions(revision_id),
                        PRIMARY KEY(task_id, idempotency_key)
                    )""",
                )
                for statement in statements:
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO harness_schema_migrations(version,applied_at) VALUES(?,?)",
                    (1, _now()),
                )
            if 2 not in applied:
                columns = {
                    str(row[1])
                    for row in connection.execute("PRAGMA table_info(harness_tasks)")
                }
                if "active_revision_id" not in columns:
                    connection.execute(
                        "ALTER TABLE harness_tasks ADD COLUMN active_revision_id TEXT"
                    )
                if "active_revision_confirmed_at" not in columns:
                    connection.execute(
                        "ALTER TABLE harness_tasks "
                        "ADD COLUMN active_revision_confirmed_at TEXT"
                    )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS harness_preview_decisions (
                        decision_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL REFERENCES harness_tasks(task_id),
                        revision_id TEXT NOT NULL REFERENCES harness_revisions(revision_id),
                        work_item_id TEXT NOT NULL REFERENCES harness_work_items(work_item_id),
                        candidate_hash TEXT NOT NULL,
                        decision TEXT NOT NULL CHECK(decision IN ('confirmed','rejected')),
                        idempotency_key TEXT NOT NULL,
                        request_hash TEXT NOT NULL,
                        decided_by TEXT NOT NULL,
                        reason TEXT,
                        created_at TEXT NOT NULL,
                        UNIQUE(task_id, idempotency_key)
                    )"""
                )
                connection.execute(
                    "INSERT INTO harness_schema_migrations(version,applied_at) VALUES(?,?)",
                    (2, _now()),
                )
            if 3 not in applied:
                connection.execute(
                    """CREATE TABLE harness_checkpoints (
                        checkpoint_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        attempt_id TEXT NOT NULL REFERENCES harness_attempts(attempt_id),
                        work_item_id TEXT NOT NULL REFERENCES harness_work_items(work_item_id),
                        input_fingerprint TEXT NOT NULL,
                        artifact_ref TEXT NOT NULL,
                        artifact_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        UNIQUE(attempt_id, artifact_hash)
                    )"""
                )
                connection.execute(
                    "CREATE INDEX harness_checkpoints_work_item_idx "
                    "ON harness_checkpoints(work_item_id, checkpoint_id)"
                )
                connection.execute(
                    "INSERT INTO harness_schema_migrations(version,applied_at) VALUES(?,?)",
                    (3, _now()),
                )
            if 4 not in applied:
                connection.execute(
                    """CREATE TABLE harness_outline_preview_decisions (
                        decision_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL REFERENCES harness_tasks(task_id),
                        revision_id TEXT NOT NULL REFERENCES harness_revisions(revision_id),
                        work_item_id TEXT NOT NULL REFERENCES harness_work_items(work_item_id),
                        preview_hash TEXT NOT NULL,
                        preview_json TEXT NOT NULL,
                        decision TEXT NOT NULL CHECK(decision IN ('confirmed','rejected')),
                        idempotency_key TEXT NOT NULL,
                        request_hash TEXT NOT NULL,
                        decided_by TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        feedback_json TEXT,
                        created_at TEXT NOT NULL,
                        UNIQUE(task_id, idempotency_key),
                        UNIQUE(task_id, revision_id, preview_hash)
                    )"""
                )
                connection.execute(
                    "INSERT INTO harness_schema_migrations(version,applied_at) VALUES(?,?)",
                    (4, _now()),
                )
            if 5 not in applied:
                connection.execute(
                    """CREATE TABLE harness_outline_feedback_supplements (
                        supplement_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL REFERENCES harness_tasks(task_id),
                        revision_id TEXT NOT NULL REFERENCES harness_revisions(revision_id),
                        decision_id TEXT NOT NULL
                            REFERENCES harness_outline_preview_decisions(decision_id),
                        idempotency_key TEXT NOT NULL,
                        request_hash TEXT NOT NULL,
                        request_json TEXT NOT NULL,
                        original_receipt_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        UNIQUE(task_id, idempotency_key),
                        UNIQUE(decision_id)
                    )"""
                )
                for operation in ("UPDATE", "DELETE"):
                    connection.execute(
                        f"CREATE TRIGGER outline_supplement_no_{operation.lower()} "
                        f"BEFORE {operation} ON harness_outline_feedback_supplements "
                        "BEGIN SELECT RAISE(ABORT, 'outline supplement is immutable'); END"
                    )
                connection.execute(
                    "INSERT INTO harness_schema_migrations(version,applied_at) VALUES(?,?)",
                    (5, _now()),
                )
            if 6 not in applied:
                connection.execute(
                    """CREATE TABLE harness_outline_provenance (
                        correction_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL UNIQUE REFERENCES harness_tasks(task_id),
                        revision_id TEXT NOT NULL REFERENCES harness_revisions(revision_id),
                        idempotency_key TEXT NOT NULL,
                        request_hash TEXT NOT NULL,
                        receipt_json TEXT NOT NULL,
                        receipt_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        UNIQUE(task_id, idempotency_key)
                    )"""
                )
                for operation in ("UPDATE", "DELETE"):
                    connection.execute(
                        f"CREATE TRIGGER outline_provenance_no_{operation.lower()} "
                        f"BEFORE {operation} ON harness_outline_provenance "
                        "BEGIN SELECT RAISE(ABORT, 'outline provenance is immutable'); END"
                    )
                connection.execute(
                    "INSERT INTO harness_schema_migrations(version,applied_at) VALUES(?,?)",
                    (6, _now()),
                )
            if 7 not in applied:
                from app.core.cost_store import migrate

                migrate(connection)
                connection.execute(
                    "INSERT INTO harness_schema_migrations(version,applied_at) VALUES(?,?)",
                    (7, _now()),
                )
            if 8 not in applied:
                from app.core.cost_store import migrate_runtime

                migrate_runtime(connection)
                connection.execute(
                    "INSERT INTO harness_schema_migrations VALUES (?, ?)", (8, _now())
                )
            if 9 not in applied:
                from app.core.cost_store import migrate_runtime

                migrate_runtime(connection)
                connection.execute(
                    "INSERT INTO harness_schema_migrations VALUES (?, ?)", (9, _now())
                )
            if 10 not in applied:
                from app.core.cost_store import migrate_operations

                migrate_operations(connection)
                connection.execute("INSERT INTO harness_schema_migrations VALUES (?, ?)",
                                   (10, _now()))
            if 11 not in applied:
                from app.core.cost_store import migrate_operation_owners

                migrate_operation_owners(connection)
                connection.execute("INSERT INTO harness_schema_migrations VALUES (?, ?)",
                                   (11, _now()))
            if 12 not in applied:
                from app.core.cost_store import migrate_operation_work

                migrate_operation_work(connection)
                connection.execute("INSERT INTO harness_schema_migrations VALUES (?, ?)",
                                   (12, _now()))
            if 13 not in applied:
                from app.core.cost_store import migrate_reviews

                migrate_reviews(connection)
                connection.execute("INSERT INTO harness_schema_migrations VALUES (?, ?)",
                                   (13, _now()))
            if 14 not in applied:
                harness_archive.migrate(connection)
                connection.execute("INSERT INTO harness_schema_migrations VALUES (?, ?)",
                                   (14, _now()))
            if 15 not in applied:
                from app.core.cost_store import migrate_read_indexes

                migrate_read_indexes(connection)
                connection.execute("INSERT INTO harness_schema_migrations VALUES (?, ?)",
                                   (15, _now()))
            connection.commit()
        except BaseException:
            connection.rollback()
            raise


def _contract_payload(contract: LearningContract) -> dict[str, Any]:
    return contract.model_dump(mode="json")


def _revision_manifest(contract: LearningContract, contract_hash: str, *,
                       review_policy: str | None = None,
                       research_format_policy: str | None = None,
                       resource_policy: dict[str, Any] | None = None,
                       execution_policy: dict[str, Any] | None = None,
                       artifact_type: str = "course",
                       outline_intent: dict[str, Any] | None = None,
                       model_policy: dict[str, Any] | None = None,
                       outline_course_handoff: dict[str, Any] | None = None,
                       outline_rerun: dict[str, Any] | None = None) -> dict[str, Any]:
    from app.core.call_budget import PREP_REVIEW_RETRY_POLICY, RESEARCH_FORMAT_POLICY

    if review_policy not in (None, PREP_REVIEW_RETRY_POLICY):
        raise ValueError("unknown Prep review retry policy")
    if research_format_policy not in (None, RESEARCH_FORMAT_POLICY):
        raise ValueError("unknown Research format policy")
    manifest = {
        "contract_id": contract.contract_id,
        "contract_version": contract.version,
        "contract_hash": contract_hash,
        # Keep the immutable contract payload with each Revision.  The Task
        # row advances to the working Revision, while the active pointer may
        # still address an older confirmed Revision during preview.
        "contract": _contract_payload(contract),
    }
    if review_policy is not None:
        manifest["prep_review_retry_policy"] = review_policy
    if research_format_policy is not None:
        manifest["research_format_policy"] = research_format_policy
    if resource_policy is not None:
        from app.core.harness_resources import COST_CONTROL, HY4_AUTONOMY, HY4_CALIBRATION

        if resource_policy not in (HY4_CALIBRATION, HY4_AUTONOMY, COST_CONTROL):
            raise ValueError("unknown Harness resource policy")
        manifest["resource_policy"] = resource_policy
    if execution_policy is not None:
        manifest["execution_policy"] = HarnessExecutionPolicy.model_validate(
            execution_policy).model_dump(mode="json")
    if artifact_type == "system_outline":
        from app.schemas.outline_harness import OutlineIntent, OutlineModelPolicy

        if outline_intent is None or model_policy is None:
            raise ValueError(
                "system outline manifest requires its confirmed intent and model policy"
            )
        manifest["artifact_type"] = artifact_type
        manifest["outline_intent"] = OutlineIntent.model_validate(
            outline_intent).model_dump(mode="json")
        manifest["model_policy"] = OutlineModelPolicy.model_validate(
            model_policy).model_dump(mode="json")
        if outline_rerun is not None:
            manifest["outline_rerun"] = outline_rerun
    elif (artifact_type != "course" or outline_intent is not None
          or outline_rerun is not None):
        raise ValueError("course manifest cannot carry system outline identity")
    elif outline_course_handoff is not None:
        from app.core.harness_resources import COST_CONTROL, HY4_AUTONOMY, OUTLINE_MODEL_POLICY

        if model_policy != OUTLINE_MODEL_POLICY or resource_policy not in (
            HY4_AUTONOMY,
            COST_CONTROL,
        ):
            raise ValueError("outline course requires the frozen single-Hy4 policy")
        manifest["model_policy"] = model_policy
        manifest["outline_course_handoff"] = outline_course_handoff
    elif model_policy is not None:
        raise ValueError("course model policy requires an outline handoff")
    return manifest


def _record_task(connection: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)).fetchone()
    if row is None:
        raise HarnessNotFound("Harness Task not found")
    result = dict(row)
    result["contract"] = json.loads(result.pop("contract_json"))
    result["usage"] = json.loads(result.pop("usage_json"))
    result["active_budget_run"] = _active_budget(connection, task_id)
    result["legacy_refs"] = _legacy_refs(connection, task_id)
    return result


def _active_budget(connection: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM harness_budget_runs WHERE task_id=? AND status='active'",
        (task_id,),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["authorization"] = json.loads(result.pop("authorization_json"))
    result["used"] = json.loads(result.pop("used_json"))
    return result


def _empty_usage() -> dict[str, Any]:
    return {
        "active_time_seconds": 0.0,
        "worker_attempts": 0,
        "usage_unknown_worker_attempts": 0,
    }


def _legacy_refs(connection: sqlite3.Connection, task_id: str | None) -> list[dict[str, Any]]:
    if task_id is None:
        return []
    return [
        dict(row)
        for row in connection.execute(
            "SELECT ref_id,ref_type,external_id,mapping_state,note,created_at "
            "FROM harness_legacy_refs WHERE task_id=? ORDER BY ref_id",
            (task_id,),
        ).fetchall()
    ]


def create_task(
    *,
    project_key: str,
    contract: LearningContract,
    authorized_by: str,
    authorization_reason: str,
    idempotency_key: str,
    active_time_limit_seconds: int = 2700,
    legacy_refs: list[dict[str, str]] | None = None,
    initial_work_items: list[dict[str, Any]] | None = None,
    research_format_policy: str | None = None,
    resource_policy: dict[str, Any] | None = None,
    execution_policy: dict[str, Any] | None = None,
    artifact_type: str = "course",
    outline_intent: dict[str, Any] | None = None,
    model_policy: dict[str, Any] | None = None,
    outline_course_handoff: dict[str, Any] | None = None,
    outline_rerun: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create Task, first Revision and explicitly authorized BudgetRun atomically."""
    require_approved_contract(contract)
    for value, label in (
        (project_key, "project_key"),
        (authorized_by, "authorized_by"),
        (authorization_reason, "authorization_reason"),
        (idempotency_key, "idempotency_key"),
    ):
        _require_nonempty(value, label)
    from app.core.harness_resources import COST_CONTROL, HY4_AUTONOMY, HY4_CALIBRATION

    if (
        resource_policy is not None
        and resource_policy not in (HY4_CALIBRATION, HY4_AUTONOMY, COST_CONTROL)
        or active_time_limit_seconds
        != (
            (1 if resource_policy == COST_CONTROL else resource_policy["active_seconds"])
            if resource_policy
            else 2700
        )
    ):
        raise HarnessValidationError(
            "the initial full-chain BudgetRun must use 2700 active seconds"
        )
    refs = legacy_refs or []
    seen_refs: set[tuple[str, str]] = set()
    for ref in refs:
        ref_type = ref.get("ref_type", "")
        external_id = ref.get("external_id", "")
        if ref_type not in _LEGACY_REF_TYPES:
            raise HarnessValidationError("unsupported legacy reference type")
        _require_nonempty(external_id, "legacy external_id")
        key = (ref_type, external_id)
        if key in seen_refs:
            raise HarnessValidationError("duplicate legacy reference")
        seen_refs.add(key)

    work_specs = _validate_initial_work_items(
        [] if initial_work_items is None else initial_work_items
    )

    if artifact_type not in ("course", "system_outline"):
        raise HarnessValidationError("unsupported Harness artifact type")
    if artifact_type == "system_outline":
        from app.schemas.outline_harness import OutlineIntent, OutlineModelPolicy

        if outline_intent is None or model_policy is None:
            raise HarnessValidationError("system outline Task requires an intent and model policy")
        outline_intent = OutlineIntent.model_validate(outline_intent).model_dump(mode="json")
        model_policy = OutlineModelPolicy.model_validate(model_policy).model_dump(mode="json")
        expected_keys = {
            "curriculum_research", "outline_compose", "outline_review", "outline_preview",
        }
        if {item["work_key"] for item in work_specs} != expected_keys:
            raise HarnessValidationError(
                "system outline Task requires its four explicit work nodes"
            )
    elif (outline_intent is not None
          or (model_policy is not None and outline_course_handoff is None)):
        raise HarnessValidationError("course Task cannot carry system outline metadata")
    if outline_course_handoff is not None:
        from app.core.harness_resources import OUTLINE_MODEL_POLICY

        if (artifact_type != "course" or model_policy != OUTLINE_MODEL_POLICY
                or resource_policy not in (HY4_AUTONOMY, COST_CONTROL)):
            raise HarnessValidationError("outline course policy mismatch")
    if outline_rerun is not None:
        from app.core.harness_resources import OUTLINE_MODEL_POLICY

        if (artifact_type != "system_outline" or model_policy != OUTLINE_MODEL_POLICY
                or resource_policy != COST_CONTROL or outline_course_handoff is not None):
            raise HarnessValidationError("outline rerun requires its explicit cost policy")

    contract_hash = contract_digest(contract)
    request = {
        "project_key": project_key,
        "contract_hash": contract_hash,
        "authorized_by": authorized_by,
        "authorization_reason": authorization_reason,
        "active_time_limit_seconds": active_time_limit_seconds,
        "legacy_refs": sorted((item["ref_type"], item["external_id"]) for item in refs),
        "initial_work_items": work_specs,
    }
    if research_format_policy is not None:
        request["research_format_policy"] = research_format_policy
    if resource_policy is not None:
        request["resource_policy"] = resource_policy
    if execution_policy is not None:
        request["execution_policy"] = HarnessExecutionPolicy.model_validate(
            execution_policy).model_dump(mode="json")
    if artifact_type != "course":
        request["artifact_type"] = artifact_type
        request["outline_intent"] = outline_intent
        request["model_policy"] = model_policy
    if outline_course_handoff is not None:
        request["outline_course_handoff"] = outline_course_handoff
        request["model_policy"] = model_policy
    if outline_rerun is not None:
        request["outline_rerun"] = outline_rerun
    request_hash = digest(request)
    now = _now()
    with _Transaction() as connection:
        prior = connection.execute(
            "SELECT request_hash,task_id FROM harness_task_requests "
            "WHERE project_key=? AND idempotency_key=?",
            (project_key, idempotency_key),
        ).fetchone()
        if prior:
            if not hmac.compare_digest(prior["request_hash"], request_hash):
                raise HarnessConflict(
                    "Task idempotency key was reused with different authorized input"
                )
            return _record_task(connection, prior["task_id"]) | {"created": False}

        if outline_course_handoff is not None:
            from app.services.outline_course import validate_creation

            validate_creation(connection, outline_course_handoff, project_key, contract_hash)
        if outline_rerun is not None:
            from app.services.outline_rerun import validate_creation as validate_rerun

            assert outline_intent is not None
            validate_rerun(connection, outline_rerun, project_key,
                           _contract_payload(contract), outline_intent)
        task_id = uuid.uuid4().hex
        revision_id = uuid.uuid4().hex
        budget_run_id = uuid.uuid4().hex
        from app.core.call_budget import PREP_REVIEW_RETRY_POLICY

        manifest = _revision_manifest(contract, contract_hash,
            review_policy=PREP_REVIEW_RETRY_POLICY, research_format_policy=research_format_policy,
            resource_policy=resource_policy, execution_policy=execution_policy,
            artifact_type=artifact_type, outline_intent=outline_intent,
            model_policy=model_policy, outline_course_handoff=outline_course_handoff,
            outline_rerun=outline_rerun)
        manifest_json = _json(manifest)
        authorization: dict[str, Any] = {
            "authorized_by": authorized_by,
            "authorized_at": now,
            "reason": authorization_reason,
            "basis": "initial_task_start",
            "active_time_limit_seconds": active_time_limit_seconds,
            "limits": {"logical_calls": None, "request_attempts": None, "usage": None},
        }
        if resource_policy == COST_CONTROL:
            authorization = {"authority": "sqlite", "metadata_only": True,
                "amount_granted": {}, "authorized_by": authorized_by, "authorized_at": now,
                "reason": authorization_reason, "resource_policy": resource_policy,
                "compatibility": {"active_time_limit_seconds": 1}}
        elif resource_policy is not None:
            authorization["resource_policy"] = resource_policy
            authorization["limits"]["request_attempts"] = resource_policy["model_attempts"]
        connection.execute(
            "INSERT INTO harness_tasks("
            "task_id,project_key,contract_id,contract_version,contract_hash,"
            "contract_json,current_revision_id,active_revision_id,"
            "active_revision_confirmed_at,status,owner_epoch,usage_json,"
            "created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
            (
                task_id,
                project_key,
                contract.contract_id,
                contract.version,
                contract_hash,
                _json(_contract_payload(contract)),
                revision_id,
                None,
                None,
                "ready",
                _json(_empty_usage()),
                now,
                now,
            ),
        )
        connection.execute(
            "INSERT INTO harness_revisions(revision_id,task_id,revision_no,contract_hash,"
            "manifest_json,manifest_hash,status,created_at) VALUES(?,?,1,?,?,?,?,?)",
            (revision_id, task_id, contract_hash, manifest_json, digest(manifest), "current", now),
        )
        _insert_work_item_graph(connection, revision_id, work_specs, now=now)
        connection.execute(
            "INSERT INTO harness_budget_runs(budget_run_id,task_id,ordinal,idempotency_key,"
            "authorization_hash,authorization_json,active_time_limit_seconds,"
            "used_json,status,created_at) "
            "VALUES(?,?,1,?,?,?,?,?,'active',?)",
            (
                budget_run_id,
                task_id,
                idempotency_key,
                digest(authorization),
                _json(authorization),
                active_time_limit_seconds,
                _json(
                    {
                        "active_time_seconds": 0.0,
                        "worker_attempts": 0,
                        "usage_unknown_worker_attempts": 0,
                    }
                ),
                now,
            ),
        )
        if resource_policy == COST_CONTROL:
            from app.core import cost_store

            scope_key = cost_store.register_scope(kind="task", scope_id=task_id,
                                                   connection=connection)
            cost_store.create_run(run_key=budget_run_id, scope_key=scope_key,
                                  connection=connection)
        connection.execute(
            "INSERT INTO harness_task_requests(project_key,idempotency_key,request_hash,task_id) "
            "VALUES(?,?,?,?)",
            (project_key, idempotency_key, request_hash, task_id),
        )
        for ref in refs:
            connection.execute(
                "INSERT INTO harness_legacy_refs("
                "task_id,ref_type,external_id,mapping_state,note,created_at) "
                "VALUES(?,?,?,'mapped',?,?)",
                (
                    task_id,
                    ref["ref_type"],
                    ref["external_id"],
                    "explicitly mapped at Task creation",
                    now,
                ),
            )
        return _record_task(connection, task_id) | {"created": True}


def _validate_initial_work_items(
    items: list[dict[str, Any]], *, existing_work_keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Validate a new Revision's immutable WorkItem DAG before opening its Task transaction."""
    if not isinstance(items, list):
        raise HarnessValidationError("initial WorkItems must be a list")
    if not items:
        return []
    normalized: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    existing_keys = existing_work_keys or set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {
            "work_key", "kind", "input_fingerprint", "depends_on",
        }:
            raise HarnessValidationError("initial WorkItem has unsupported fields")
        work_key = item["work_key"]
        kind = item["kind"]
        fingerprint = item["input_fingerprint"]
        dependencies = item["depends_on"]
        if not isinstance(work_key, str) or not isinstance(kind, str):
            raise HarnessValidationError("initial WorkItem key and kind must be strings")
        _require_nonempty(work_key, "work_key")
        if kind not in _WORK_ITEM_KINDS:
            raise HarnessValidationError("unsupported WorkItem kind")
        _require_sha256(fingerprint, "input_fingerprint")
        if not isinstance(dependencies, list) or any(
            not isinstance(dependency, str) or not dependency.strip()
            for dependency in dependencies
        ):
            raise HarnessValidationError("WorkItem dependencies must be non-empty keys")
        if work_key in by_key:
            raise HarnessValidationError("initial WorkItem keys must be unique")
        if work_key in dependencies or len(dependencies) != len(set(dependencies)):
            raise HarnessValidationError("initial WorkItem dependencies must be unique and acyclic")
        spec = {
            "work_key": work_key,
            "kind": kind,
            "input_fingerprint": fingerprint,
            "depends_on": sorted(dependencies),
        }
        by_key[work_key] = spec
        normalized.append(spec)

    for item in normalized:
        missing = set(item["depends_on"]) - by_key.keys() - existing_keys
        if missing:
            raise HarnessValidationError("initial WorkItem dependency does not exist")

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise HarnessValidationError("initial WorkItem dependencies contain a cycle")
        if key in visited:
            return
        visiting.add(key)
        for dependency in by_key[key]["depends_on"]:
            if dependency in by_key:
                visit(dependency)
        visiting.remove(key)
        visited.add(key)

    for key in by_key:
        visit(key)
    return sorted(normalized, key=lambda item: item["work_key"])


def _insert_work_item_graph(
    connection: sqlite3.Connection,
    revision_id: str,
    items: list[dict[str, Any]],
    *,
    now: str,
) -> list[dict[str, Any]]:
    """Idempotently insert a WorkItem graph whose external dependencies are accepted."""
    existing_rows = connection.execute(
        "SELECT * FROM harness_work_items WHERE revision_id=?",
        (revision_id,),
    ).fetchall()
    existing_by_key = {str(row["work_key"]): row for row in existing_rows}
    specs = _validate_initial_work_items(
        items, existing_work_keys=set(existing_by_key)
    )
    if not specs:
        return []

    new_keys = {item["work_key"] for item in specs}
    work_ids = {key: str(row["work_item_id"]) for key, row in existing_by_key.items()}
    work_ids.update({key: uuid.uuid4().hex for key in new_keys if key not in work_ids})
    inserted_or_existing: list[dict[str, Any]] = []
    for item in specs:
        dependencies = [work_ids[key] for key in item["depends_on"]]
        for dependency_key in item["depends_on"]:
            dependency = existing_by_key.get(dependency_key)
            if dependency_key not in new_keys and (
                dependency is None or dependency["status"] != "accepted"
            ):
                raise HarnessConflict(
                    "new WorkItem graph may depend only on accepted existing WorkItems"
                )
        prior = existing_by_key.get(item["work_key"])
        if prior is not None:
            prior_dependencies = json.loads(prior["dependencies_json"])
            if (
                prior["kind"] != item["kind"]
                or prior["input_fingerprint"] != item["input_fingerprint"]
                or prior_dependencies != dependencies
            ):
                raise HarnessConflict(
                    "WorkItem key already exists with a different input or dependency graph"
                )
            inserted_or_existing.append(_work_item_record(prior))
            continue

        connection.execute(
            "INSERT INTO harness_work_items(work_item_id,revision_id,work_key,kind,status,"
            "input_fingerprint,dependencies_json,created_at,updated_at) "
            "VALUES(?,?,?,?,'pending',?,?,?,?)",
            (
                work_ids[item["work_key"]],
                revision_id,
                item["work_key"],
                item["kind"],
                item["input_fingerprint"],
                _json(dependencies),
                now,
                now,
            ),
        )
        row = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (work_ids[item["work_key"]],),
        ).fetchone()
        assert row is not None
        inserted_or_existing.append(_work_item_record(row))
    return inserted_or_existing


def create_revision(
    *,
    task_id: str,
    contract: LearningContract,
    expected_revision_id: str,
    expected_owner_epoch: int,
    authorized_by: str,
    authorization_reason: str,
    idempotency_key: str,
    initial_work_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a new immutable Revision; never edits or deletes prior artifacts."""
    require_approved_contract(contract)
    for value, label in (
        (expected_revision_id, "expected_revision_id"),
        (authorized_by, "authorized_by"),
        (authorization_reason, "authorization_reason"),
        (idempotency_key, "idempotency_key"),
    ):
        _require_nonempty(value, label)
    work_specs = _validate_initial_work_items(
        [] if initial_work_items is None else initial_work_items
    )
    new_hash = contract_digest(contract)
    request_hash = digest(
        {
            "contract_hash": new_hash,
            "reason": authorization_reason,
            "authorized_by": authorized_by,
            "expected_revision_id": expected_revision_id,
            "expected_owner_epoch": expected_owner_epoch,
            "initial_work_items": work_specs,
        }
    )
    now = _now()
    with _Transaction() as connection:
        prior_request = connection.execute(
            "SELECT request_hash,revision_id FROM harness_revision_requests "
            "WHERE task_id=? AND idempotency_key=?",
            (task_id, idempotency_key),
        ).fetchone()
        if prior_request:
            if not hmac.compare_digest(prior_request["request_hash"], request_hash):
                raise HarnessConflict("Revision idempotency key was reused with different input")
            return _revision_record(connection, prior_request["revision_id"]) | {"created": False}
        harness_archive.require_live(connection, task_id)
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        if task["status"] in ("cancelled", "failed"):
            raise HarnessConflict("terminal Task cannot create a new Revision")
        if task["status"] == "delivered" and task["active_revision_id"] is None:
            raise HarnessConflict(
                "delivered Task has no confirmed active Revision to preserve"
            )
        if task["owner_attempt_id"] is not None or int(task["owner_epoch"]) != expected_owner_epoch:
            raise HarnessConflict("Task owner epoch changed; Revision cannot be switched")
        if task["current_revision_id"] != expected_revision_id:
            raise HarnessConflict("current Revision changed; refresh before creating a new one")
        current = connection.execute(
            "SELECT * FROM harness_revisions WHERE revision_id=? AND task_id=?",
            (expected_revision_id, task_id),
        ).fetchone()
        if current is None:
            raise HarnessNotFound("current Revision not found")
        if contract.contract_id != task["contract_id"] or contract.version <= int(
            task["contract_version"]
        ):
            raise HarnessValidationError(
                "new Revision must retain contract_id and increment version"
            )
        if new_hash == current["contract_hash"]:
            raise HarnessValidationError("unchanged contract does not require a new Revision")
        revision_no = int(current["revision_no"]) + 1
        revision_id = uuid.uuid4().hex
        from app.core.call_budget import PREP_REVIEW_RETRY_POLICY

        current_manifest = json.loads(current["manifest_json"])
        if current_manifest.get("outline_course_handoff"):
            raise HarnessValidationError(
                "outline course contract changes require a new explicit parent-bound authorization")
        manifest = _revision_manifest(contract, new_hash, review_policy=PREP_REVIEW_RETRY_POLICY,
            resource_policy=current_manifest.get("resource_policy"),
            research_format_policy=current_manifest.get("research_format_policy"),
            execution_policy=current_manifest.get("execution_policy"),
            artifact_type=current_manifest.get("artifact_type", "course"),
            outline_intent=current_manifest.get("outline_intent"),
            model_policy=current_manifest.get("model_policy"))
        manifest_json = _json(manifest)
        connection.execute(
            "UPDATE harness_revisions SET status='superseded' "
            "WHERE revision_id=? AND status='current'",
            (expected_revision_id,),
        )
        connection.execute(
            "INSERT INTO harness_revisions(revision_id,task_id,revision_no,contract_hash,"
            "manifest_json,manifest_hash,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                revision_id,
                task_id,
                revision_no,
                new_hash,
                manifest_json,
                digest(manifest),
                "current",
                now,
            ),
        )
        work_items = _insert_work_item_graph(
            connection,
            revision_id,
            work_specs,
            now=now,
        )
        connection.execute(
            "UPDATE harness_tasks SET contract_id=?,contract_version=?,contract_hash=?,"
            "contract_json=?,"
            "current_revision_id=?,owner_epoch=owner_epoch+1,status='ready',updated_at=? "
            "WHERE task_id=? AND owner_epoch=? AND owner_attempt_id IS NULL",
            (
                contract.contract_id,
                contract.version,
                new_hash,
                _json(_contract_payload(contract)),
                revision_id,
                now,
                task_id,
                expected_owner_epoch,
            ),
        )
        connection.execute(
            "INSERT INTO harness_revision_requests("
            "task_id,idempotency_key,request_hash,revision_id) "
            "VALUES(?,?,?,?)",
            (task_id, idempotency_key, request_hash, revision_id),
        )
        return _revision_record(connection, revision_id) | {
            "created": True,
            "work_items": work_items,
        }


def _revision_record(connection: sqlite3.Connection, revision_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT * FROM harness_revisions WHERE revision_id=?", (revision_id,)
    ).fetchone()
    if row is None:
        raise HarnessNotFound("Harness Revision not found")
    result = dict(row)
    result["manifest"] = json.loads(result.pop("manifest_json"))
    from app.core import cost_legacy

    result["resource_execution_policy"] = cost_legacy.effective_policy(result, connection)
    return result


def create_work_item(
    *,
    task_id: str,
    revision_id: str,
    work_key: str,
    kind: str,
    input_fingerprint: str,
    dependencies: list[str] | None = None,
) -> dict[str, Any]:
    if kind not in _WORK_ITEM_KINDS:
        raise HarnessValidationError("unsupported WorkItem kind")
    for value, label in (
        (work_key, "work_key"),
        (task_id, "task_id"),
        (revision_id, "revision_id"),
    ):
        _require_nonempty(value, label)
    _require_sha256(input_fingerprint, "input_fingerprint")
    dependencies = dependencies or []
    if len(dependencies) != len(set(dependencies)):
        raise HarnessValidationError("WorkItem dependencies must be unique")
    now = _now()
    with _Transaction() as connection:
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        if task["current_revision_id"] != revision_id:
            raise HarnessConflict("WorkItem must target the current Revision")
        revision = connection.execute(
            "SELECT revision_id FROM harness_revisions WHERE revision_id=? AND task_id=?",
            (revision_id, task_id),
        ).fetchone()
        if revision is None:
            raise HarnessNotFound("Harness Revision not found for Task")
        for dependency_id in dependencies:
            row = connection.execute(
                "SELECT revision_id FROM harness_work_items WHERE work_item_id=?",
                (dependency_id,),
            ).fetchone()
            if row is None or row["revision_id"] != revision_id:
                raise HarnessValidationError("WorkItem dependency must belong to the same Revision")
        existing = connection.execute(
            "SELECT * FROM harness_work_items WHERE revision_id=? AND work_key=?",
            (revision_id, work_key),
        ).fetchone()
        if existing:
            if (
                existing["input_fingerprint"] != input_fingerprint
                or existing["kind"] != kind
                or json.loads(existing["dependencies_json"]) != dependencies
            ):
                raise HarnessConflict("WorkItem key already exists with a different input or kind")
            return _work_item_record(existing) | {"created": False}
        harness_archive.require_live(connection, task_id)
        work_item_id = uuid.uuid4().hex
        connection.execute(
            "INSERT INTO harness_work_items(work_item_id,revision_id,work_key,kind,status,"
            "input_fingerprint,dependencies_json,created_at,updated_at) "
            "VALUES(?,?,?,?,'pending',?,?,?,?)",
            (
                work_item_id,
                revision_id,
                work_key,
                kind,
                input_fingerprint,
                _json(dependencies),
                now,
                now,
            ),
        )
        row = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (work_item_id,),
        ).fetchone()
        assert row is not None
        return _work_item_record(row) | {"created": True}


def _work_item_record(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["dependencies"] = json.loads(result.pop("dependencies_json"))
    result["gate_passed"] = None if result["gate_passed"] is None else bool(result["gate_passed"])
    return result


def get_work_item(work_item_id: str) -> dict[str, Any]:
    with _read_connection() as connection:
        row = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (work_item_id,),
        ).fetchone()
        if row is None:
            raise HarnessNotFound("Harness WorkItem not found")
        _verify_work_item_artifact(row)
        return _work_item_record(row)


def authorize_budget_run(
    *,
    task_id: str,
    authorized_by: str,
    authorization_reason: str,
    active_time_increment_seconds: int,
    idempotency_key: str,
    expected_owner_epoch: int | None = None,
    expected_budget_run_id: str | None = None,
    recovery_plan_hash: str | None = None,
) -> dict[str, Any]:
    """Create an additional BudgetRun without resetting any earlier usage."""
    for value, label in (
        (authorized_by, "authorized_by"),
        (authorization_reason, "authorization_reason"),
        (idempotency_key, "idempotency_key"),
    ):
        _require_nonempty(value, label)
    if active_time_increment_seconds <= 0:
        raise HarnessValidationError(
            "new BudgetRun must authorize a positive active-time increment"
        )
    if recovery_plan_hash is not None:
        _require_sha256(recovery_plan_hash, "recovery_plan_hash")
        if type(expected_owner_epoch) is not int or expected_owner_epoch < 0:
            raise HarnessValidationError("recovery authorization requires a valid owner epoch")
        if not isinstance(expected_budget_run_id, str) or not expected_budget_run_id.strip():
            raise HarnessValidationError("recovery authorization requires the prior BudgetRun")
    now = _now()
    with _Transaction() as connection:
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        existing = connection.execute(
            "SELECT * FROM harness_budget_runs WHERE task_id=? AND idempotency_key=?",
            (task_id, idempotency_key),
        ).fetchone()
        authorization_request: dict[str, Any] = {
            "authorized_by": authorized_by,
            "reason": authorization_reason,
            "basis": "explicit_new_budget",
            "active_time_limit_seconds": active_time_increment_seconds,
            "limits": {"logical_calls": None, "request_attempts": None, "usage": None},
        }
        if recovery_plan_hash is not None:
            authorization_request["recovery_basis"] = {
                "plan_hash": recovery_plan_hash,
                "budget_run_id": expected_budget_run_id,
                "owner_epoch": expected_owner_epoch,
            }
        authorization_hash = digest(authorization_request)
        authorization = {**authorization_request, "authorized_at": now}
        if existing:
            if existing["authorization_hash"] != authorization_hash:
                raise HarnessConflict(
                    "BudgetRun idempotency key was reused with different authorization"
                )
            return _budget_record(existing) | {"created": False}
        harness_archive.require_live(connection, task_id)
        from app.core import cost_store
        from app.core.harness_resources import COST_CONTROL

        if _revision_record(connection, task["current_revision_id"])[
            "resource_execution_policy"
        ]["resource_policy"] == COST_CONTROL:
            raise HarnessValidationError(
                "cost policy uses explicit multi-dimensional account authorization; "
                "Run creation grants nothing"
            )
        if cost_store.control_active(connection):
            raise HarnessConflict(
                "cost_handoff_required: shared account is enabled; "
                "legacy BudgetRun authorization cannot grant resources"
            )
        if expected_owner_epoch is not None and int(task["owner_epoch"]) != expected_owner_epoch:
            raise HarnessConflict(
                "Task owner epoch changed; refresh before authorizing a BudgetRun"
            )
        if task["owner_attempt_id"] is not None or task["status"] in _TERMINAL_TASK_STATUSES:
            raise HarnessConflict("Task cannot accept a new BudgetRun in its current state")
        active = connection.execute(
            "SELECT * FROM harness_budget_runs WHERE task_id=? AND status='active'",
            (task_id,),
        ).fetchone()
        if expected_budget_run_id is not None and (
            active is None or active["budget_run_id"] != expected_budget_run_id
        ):
            raise HarnessConflict(
                "active BudgetRun changed; refresh before authorizing more resources"
            )
        ordinal = int(
            connection.execute(
                "SELECT COALESCE(MAX(ordinal),0)+1 AS ordinal "
                "FROM harness_budget_runs WHERE task_id=?",
                (task_id,),
            ).fetchone()["ordinal"]
        )
        if active:
            connection.execute(
                "UPDATE harness_budget_runs SET status='superseded' WHERE budget_run_id=?",
                (active["budget_run_id"],),
            )
        budget_run_id = uuid.uuid4().hex
        connection.execute(
            "INSERT INTO harness_budget_runs(budget_run_id,task_id,ordinal,idempotency_key,"
            "authorization_hash,authorization_json,active_time_limit_seconds,"
            "used_json,status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?, 'active',?)",
            (
                budget_run_id,
                task_id,
                ordinal,
                idempotency_key,
                authorization_hash,
                _json(authorization),
                active_time_increment_seconds,
                _json(_empty_usage()),
                now,
            ),
        )
        row = connection.execute(
            "SELECT * FROM harness_budget_runs WHERE budget_run_id=?",
            (budget_run_id,),
        ).fetchone()
        assert row is not None
        return _budget_record(row) | {"created": True}


def _budget_record(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["authorization"] = json.loads(result.pop("authorization_json"))
    result["used"] = json.loads(result.pop("used_json"))
    return result


def claim_attempt(
    *,
    task_id: str,
    work_item_id: str,
    budget_run_id: str,
    expected_owner_epoch: int,
    owner_token: str,
    idempotency_key: str,
    action_id: int | None = None,
    trace_run_id: str | None = None,
    pid: int | None = None,
    allow_blocked: bool = False,
    resource_policy_hash: str | None = None,
    cost_policy_handoff_hash: str | None = None,
    research_evidence_recovery: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """CAS-claim a single worker Attempt for a Task's current Revision."""
    for value, label in ((owner_token, "owner_token"), (idempotency_key, "idempotency_key")):
        _require_nonempty(value, label)
    if expected_owner_epoch < 0:
        raise HarnessValidationError("expected_owner_epoch must be non-negative")
    if pid is not None and pid < 1:
        raise HarnessValidationError("pid must be a positive integer")
    now = _now()
    with _Transaction() as connection:
        harness_archive.require_live(connection, task_id)
        replay = connection.execute(
            "SELECT * FROM harness_attempts WHERE task_id=? AND idempotency_key=?",
            (task_id, idempotency_key),
        ).fetchone()
        if replay:
            expected = (
                replay["work_item_id"] == work_item_id
                and replay["budget_run_id"] == budget_run_id
                and replay["owner_token"] == owner_token
                and replay["action_id"] == action_id
                and replay["trace_run_id"] == trace_run_id
                and int(replay["owner_epoch"]) == expected_owner_epoch + 1
            )
            if not expected:
                raise HarnessConflict(
                    "Attempt idempotency key was reused with different owner input"
                )
            from app.core import cost_legacy

            cost_legacy.require_attempt_binding(connection, replay["attempt_id"], {
                "resource_policy_hash": resource_policy_hash,
                "cost_policy_handoff_hash": cost_policy_handoff_hash,
            })
            return _attempt_record(replay) | {"created": False}

        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        dispatchable_status = task["status"] in ("ready", "running") or (
            allow_blocked and task["status"] == "blocked"
        )
        if not dispatchable_status:
            raise HarnessConflict("Task is not in a dispatchable state")
        if task["owner_attempt_id"] is not None:
            raise HarnessConflict("Task already has a current owner")
        if int(task["owner_epoch"]) != expected_owner_epoch:
            raise HarnessConflict("Task owner epoch changed; refresh before dispatch")
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (work_item_id,),
        ).fetchone()
        if work is None or work["revision_id"] != task["current_revision_id"]:
            raise HarnessConflict("WorkItem does not belong to the Task's current Revision")
        # A system-outline preview is a persisted identity used by the
        # read-only preview/decision protocol. It is never a worker stage;
        # reject direct claims here as a second line of defence behind the
        # recovery planner/UI.
        revision = connection.execute(
            "SELECT manifest_json FROM harness_revisions WHERE revision_id=?",
            (work["revision_id"],),
        ).fetchone()
        if revision is None:
            raise HarnessConflict("WorkItem Revision is missing")
        if (json.loads(revision["manifest_json"]).get("artifact_type") == "system_outline"
                and work["work_key"] == "outline_preview"):
            raise HarnessConflict(
                "system outline preview requires an explicit user decision; it cannot be claimed"
            )
        if work["status"] not in (
            "pending", "retry_wait", "needs_revision", "candidate_saved", "awaiting_review",
        ):
            raise HarnessConflict("WorkItem is not dispatchable")
        if task["status"] == "blocked" and not allow_blocked:
            raise HarnessConflict("blocked Task requires an explicit continuation plan")
        if work["status"] in ("candidate_saved", "awaiting_review", "needs_revision"):
            _verify_work_item_artifact(work)
        _verify_work_item_dependencies(connection, work)
        budget = connection.execute(
            "SELECT * FROM harness_budget_runs WHERE budget_run_id=? AND task_id=? "
            "AND status='active'",
            (budget_run_id, task_id),
        ).fetchone()
        if budget is None:
            raise HarnessConflict("Attempt must use the Task's active BudgetRun")
        used = json.loads(budget["used_json"])
        from app.core import cost_legacy, cost_store
        from app.core.harness_resources import COST_CONTROL

        revision_record = _revision_record(connection, work["revision_id"])
        policy_input = {"resource_policy_hash": resource_policy_hash,
                        "cost_policy_handoff_hash": cost_policy_handoff_hash}
        cost_legacy.require_binding(revision_record, policy_input)
        is_cost = revision_record["resource_execution_policy"]["resource_policy"] == COST_CONTROL
        if not is_cost and cost_store.control_active(connection):
            raise HarnessConflict(
                "cost_handoff_required: shared account is enabled; "
                "legacy Task must be handed over before dispatch"
            )
        if is_cost:
            run = connection.execute("SELECT scope_key FROM cost_runs WHERE run_key=?",
                                     (budget_run_id,)).fetchone()
            if not run or run["scope_key"] != "task:" + task_id:
                raise HarnessConflict("cost Run is not bound to this Task")
            if not cost_store._scope(connection, run["scope_key"])["enabled"]:
                raise HarnessConflict("cost policy needs explicit account authorization and enable")
        if not is_cost and float(used.get("active_time_seconds", 0)) >= int(
            budget["active_time_limit_seconds"]
        ):
            raise HarnessConflict("BudgetRun active-time authorization is exhausted")
        restricted_receipt = None
        if research_evidence_recovery is not None:
            from app.core import research_recovery_store

            restricted_receipt = research_recovery_store.prepare_claim(
                connection, task_id, research_evidence_recovery)
            binding = restricted_receipt["binding"]
            if (not is_cost or binding["work_item_id"] != work_item_id
                    or binding["budget_run_id"] != budget_run_id
                    or binding["owner_epoch"] != expected_owner_epoch):
                raise HarnessConflict("restricted recovery claim identity changed")
        epoch = expected_owner_epoch + 1
        attempt_id = uuid.uuid4().hex
        updated = connection.execute(
            "UPDATE harness_tasks SET owner_epoch=?,owner_attempt_id=?,"
            "status='running',updated_at=? "
            "WHERE task_id=? AND owner_epoch=? AND owner_attempt_id IS NULL",
            (epoch, attempt_id, now, task_id, expected_owner_epoch),
        )
        if updated.rowcount != 1:
            raise HarnessConflict("Task owner claim lost its compare-and-swap")
        if work["status"] in ("pending", "retry_wait", "needs_revision"):
            connection.execute(
                "UPDATE harness_work_items SET status='running',updated_at=? "
                "WHERE work_item_id=?",
                (now, work_item_id),
            )
        connection.execute(
            "INSERT INTO harness_attempts("
            "attempt_id,task_id,revision_id,work_item_id,budget_run_id,"
            "idempotency_key,owner_epoch,owner_token,action_id,trace_run_id,pid,status,started_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,'running',?)",
            (
                attempt_id,
                task_id,
                work["revision_id"],
                work_item_id,
                budget_run_id,
                idempotency_key,
                epoch,
                owner_token,
                action_id,
                trace_run_id,
                pid,
                now,
            ),
        )
        if is_cost:
            cost_legacy.bind_attempt(connection, attempt_id, revision_record, policy_input)
        row = connection.execute(
            "SELECT * FROM harness_attempts WHERE attempt_id=?", (attempt_id,)
        ).fetchone()
        assert row is not None
        if restricted_receipt is not None:
            research_recovery_store.consume(connection, restricted_receipt, dict(row))
        return _attempt_record(row) | {"created": True}


def _attempt_record(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    # owner_token is a write capability used for CAS-protected mutations; never expose it
    # through read helpers or reports.
    result.pop("owner_token", None)
    if result.get("usage_json") is not None:
        result["usage"] = json.loads(result.pop("usage_json"))
    else:
        result.pop("usage_json")
        result["usage"] = None
    if result.get("usage_complete") is not None:
        result["usage_complete"] = bool(result["usage_complete"])
    if result.get("terminal_json") is not None:
        result["terminal"] = json.loads(result.pop("terminal_json"))
    else:
        result.pop("terminal_json")
        result["terminal"] = None
    return result


def _current_attempt(
    connection: sqlite3.Connection,
    attempt_id: str,
    owner_token: str,
) -> tuple[sqlite3.Row, sqlite3.Row]:
    attempt = connection.execute(
        "SELECT * FROM harness_attempts WHERE attempt_id=?",
        (attempt_id,),
    ).fetchone()
    if attempt is None:
        raise HarnessNotFound("Harness Attempt not found")
    task = connection.execute(
        "SELECT * FROM harness_tasks WHERE task_id=?",
        (attempt["task_id"],),
    ).fetchone()
    assert task is not None
    valid = (
        task["owner_attempt_id"] == attempt_id
        and int(task["owner_epoch"]) == int(attempt["owner_epoch"])
        and attempt["status"] == "running"
        and hmac.compare_digest(attempt["owner_token"], owner_token)
    )
    if not valid:
        raise HarnessOwnerLost("Attempt no longer owns the current Task epoch")
    return attempt, task


def require_attempt_owner(*, attempt_id: str, owner_token: str) -> dict[str, Any]:
    """Check the current running identity without mutating the index."""
    with _read_connection() as connection:
        connection.execute("BEGIN")
        attempt, task = _current_attempt(connection, attempt_id, owner_token)
        harness_archive.require_live(connection, task["task_id"])
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],),
        ).fetchone()
        if (work is None or work["status"] != "running"
                or work["revision_id"] != task["current_revision_id"]):
            raise HarnessOwnerLost("Attempt no longer owns the current running WorkItem")
        return _attempt_record(attempt)


def _attachable_attempt(
    connection: sqlite3.Connection, attempt_id: str, owner_token: str,
) -> sqlite3.Row:
    attempt, task = _current_attempt(connection, attempt_id, owner_token)
    work = connection.execute(
        "SELECT * FROM harness_work_items WHERE work_item_id=?",
        (attempt["work_item_id"],),
    ).fetchone()
    if (work is None or work["status"] not in (
            "running", "candidate_saved", "awaiting_review", "needs_revision")
            or work["revision_id"] != task["current_revision_id"]
            or work["revision_id"] != attempt["revision_id"]):
        raise HarnessOwnerLost("Attempt no longer owns an attachable current WorkItem")
    _verify_work_item_dependencies(connection, work)
    if work["status"] != "running":
        _verify_work_item_artifact(work)
    return attempt


def bind_attempt_pid(*, attempt_id: str, owner_token: str, pid: int) -> dict[str, Any]:
    """Hand one deferred claim to its worker exactly once, before granting execution."""
    if type(pid) is not int or pid <= 1:
        raise HarnessValidationError("worker pid must be an integer greater than one")
    with _Transaction() as connection:
        attempt = _attachable_attempt(connection, attempt_id, owner_token)
        if attempt["pid"] is not None:
            raise HarnessConflict("Attempt worker pid is already registered")
        updated = connection.execute(
            "UPDATE harness_attempts SET pid=? WHERE attempt_id=? "
            "AND status='running' AND pid IS NULL",
            (pid, attempt_id),
        )
        if updated.rowcount != 1:
            raise HarnessConflict("Attempt worker pid registration lost its compare-and-swap")
        row = connection.execute(
            "SELECT * FROM harness_attempts WHERE attempt_id=?", (attempt_id,),
        ).fetchone()
        assert row is not None
        return _attempt_record(row)


def require_attached_attempt(
    *, attempt_id: str, owner_token: str, pid: int,
) -> dict[str, Any]:
    """Check this process's existing claim without changing its WorkItem permissions."""
    if type(pid) is not int or pid <= 1:
        raise HarnessValidationError("worker pid must be an integer greater than one")
    if pid != os.getpid():
        raise HarnessOwnerLost("Attempt attach must originate from its registered process")
    with _read_connection() as connection:
        connection.execute("BEGIN")
        attempt = _attachable_attempt(connection, attempt_id, owner_token)
        if attempt["pid"] != pid:
            raise HarnessOwnerLost("Attempt worker pid does not match this process")
        return _attempt_record(attempt)


def read_review_candidate(
    *, attempt_id: str, owner_token: str, expected_kind: str,
) -> tuple[dict[str, Any], bytes]:
    """Read exact saved bytes for the current review owner without author permissions."""
    with _read_connection() as connection:
        connection.execute("BEGIN")
        attempt, task = _current_attempt(connection, attempt_id, owner_token)
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],),
        ).fetchone()
        if (work is None or work["status"] not in ("candidate_saved", "awaiting_review")
                or work["revision_id"] != task["current_revision_id"]
                or work["revision_id"] != attempt["revision_id"]
                or work["kind"] != expected_kind):
            raise HarnessOwnerLost("Attempt no longer owns the current saved WorkItem for review")
        _verify_work_item_dependencies(connection, work)
        if (not isinstance(work["candidate_ref"], str)
                or not isinstance(work["candidate_hash"], str)):
            raise HarnessValidationError("indexed candidate artifact reference is incomplete")
        raw = _verify_artifact(work["candidate_ref"], work["candidate_hash"])
        return _work_item_record(work), raw


def _verified_checkpoint(
    connection: sqlite3.Connection, checkpoint: sqlite3.Row | dict[str, Any], work: sqlite3.Row,
) -> dict[str, Any]:
    raw = _verify_artifact(checkpoint["artifact_ref"], checkpoint["artifact_hash"])
    try:
        envelope = json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise HarnessValidationError("Checkpoint envelope is unreadable") from error
    if (not isinstance(envelope, dict) or type(envelope.get("schema_version")) is not int
            or envelope["schema_version"] != 1
            or envelope.get("kind") not in {"research", "plan", "section", "final_review"}
            or work["kind"] != envelope.get("kind")):
        raise HarnessValidationError("Checkpoint envelope schema or kind is invalid")
    binding, context, state = (envelope.get(key) for key in ("binding", "context", "state"))
    if not all(isinstance(value, dict) for value in (binding, context, state)):
        raise HarnessValidationError("Checkpoint envelope is incomplete")
    assert isinstance(binding, dict) and isinstance(context, dict) and isinstance(state, dict)
    if state.get("artifact_type") == "system_outline_stage":
        from app.core.harness_policy import manifest_policy
        from app.services.system_outline import verify_checkpoint

        revision = _revision_record(connection, work["revision_id"])
        projection = (revision["resource_execution_policy"]
                      if binding.get("resource_policy_handoff") else None)
        with manifest_policy(revision["manifest"], projection):
            verify_checkpoint(connection, checkpoint, work, envelope)
        return envelope
    origin = connection.execute(
        "SELECT * FROM harness_attempts WHERE attempt_id=?", (checkpoint["attempt_id"],),
    ).fetchone()
    revision = _revision_record(connection, str(work["revision_id"]))
    manifest = revision["manifest"]
    contract = manifest.get("contract", {})
    expected = {
        "task_id": revision["task_id"], "revision_id": work["revision_id"],
        "work_item_id": work["work_item_id"], "attempt_id": checkpoint["attempt_id"],
        "input_fingerprint": work["input_fingerprint"],
        "contract_hash": revision["contract_hash"], "context_hash": digest(context),
    }
    handoff = binding.get("handoff", {})
    cross_stage = False
    if origin is not None and isinstance(handoff, dict) and handoff:
        predecessor = connection.execute(
            "SELECT * FROM harness_checkpoints WHERE checkpoint_id=? AND work_item_id=?",
            (handoff.get("checkpoint_id"), work["work_item_id"]),).fetchone()
        actor = connection.execute("SELECT * FROM harness_work_items WHERE work_item_id=?",
                                   (origin["work_item_id"],)).fetchone()
        if predecessor is not None and actor is not None:
            prior = json.loads(_verify_artifact(
                predecessor["artifact_ref"], predecessor["artifact_hash"]))
            final_parent = False
            if work["kind"] == "plan" and actor["kind"] == "final_review":
                for section_id in json.loads(actor["dependencies_json"]):
                    section = connection.execute(
                        "SELECT dependencies_json FROM harness_work_items WHERE work_item_id=?",
                        (section_id,),).fetchone()
                    if section is not None and work["work_item_id"] in json.loads(section[0]):
                        final_parent = True
            cross_stage = (
                handoff.get("artifact_hash") == predecessor["artifact_hash"]
                and ((work["kind"] == "plan" and actor["kind"] == "section"
                      and work["work_item_id"] in json.loads(actor["dependencies_json"]))
                     or (work["kind"] == "section" and actor["kind"] == "plan"
                         and actor["work_item_id"] in json.loads(work["dependencies_json"]))
                     or final_parent)
                and all(state.get("runtime", {}).get(key) == prior["state"]["runtime"].get(key)
                        for key in ("stage_calls", "write_attempts", "transport_retries",
                                    "protocol_retries", "elapsed_s", "charged_unknown_time_s"))
            )
            if (manifest.get("artifact_type") == "system_outline"
                    and work["work_key"] == "curriculum_research"
                    and actor["work_key"] == "outline_review"):
                from app.core.harness_outline_store import verify_research_handoff

                cross_stage = verify_research_handoff(envelope, prior, dict(predecessor))
    if (origin is None or origin["task_id"] != revision["task_id"]
            or origin["revision_id"] != work["revision_id"]
            or (origin["work_item_id"] != work["work_item_id"] and not cross_stage)
            or type(binding.get("owner_epoch")) is not int
            or binding["owner_epoch"] != origin["owner_epoch"]
            or binding.get("budget_run_id") != origin["budget_run_id"]
            or checkpoint["input_fingerprint"] != work["input_fingerprint"]
            or any(binding.get(key) != value for key, value in expected.items())
            or not _is_sha256(binding.get("policy_hash"))
            or not isinstance(contract, dict)
            or context.get("learning_goal") != contract.get("goal")
            or context.get("scope") != contract.get("scope")
            or context.get("harness_contract_ref") != {
                "contract_id": manifest.get("contract_id"),
                "version": manifest.get("contract_version"),
                "contract_hash": revision["contract_hash"],
            }):
        raise HarnessValidationError("Checkpoint identity, input or contract binding changed")
    if envelope["kind"] == "research":
        valid_state = state.get("research_context_hash") == binding["context_hash"] and all(
            isinstance(binding.get(key), str) and binding[key].strip()
            for key in ("topic", "subtopic"))
    else:
        valid_state = (
            state.get("course_id") is None
            and state.get("learning_goal") == contract.get("goal")
            and state.get("material_hash") == context.get("material_hash")
            and _is_sha256(context.get("material_hash"))
            and _is_sha256(context.get("research_candidate_hash"))
            and isinstance(state.get("runtime"), dict)
        )
        if envelope["kind"] == "section":
            sections, target = state.get("sections"), context.get("section_id")
            candidate = state.get("candidate_section")
            valid_state = valid_state and (
                isinstance(target, str) and bool(target.strip())
                and _is_sha256(context.get("plan_candidate_hash"))
                and _is_sha256(context.get("plan_sections_hash"))
                and isinstance(sections, list)
                and digest(sections) == context["plan_sections_hash"]
                and sum(isinstance(item, dict) and item.get("id") == target
                        for item in sections) == 1
                and (candidate is None or (
                    isinstance(candidate, dict) and candidate.get("id") == target))
            )
    if not valid_state:
        raise HarnessValidationError("Checkpoint state does not match its stage inputs")
    return envelope


def _save_handoff_checkpoint(
    connection: sqlite3.Connection, *, actor: sqlite3.Row, work: sqlite3.Row,
    envelope: dict[str, Any], expected_checkpoint_id: int,
) -> None:
    """Index an explicit cross-stage dependency rebase, attributed to its real actor."""
    from app.core.artifacts import atomic_json

    latest = connection.execute(
        "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
        "ORDER BY checkpoint_id DESC LIMIT 1",
        (work["work_item_id"],),).fetchone()
    if latest is None or latest["checkpoint_id"] != expected_checkpoint_id:
        raise HarnessConflict("Upstream handoff checkpoint changed")
    binding = envelope["binding"]
    binding.update(attempt_id=actor["attempt_id"], owner_epoch=actor["owner_epoch"],
                   budget_run_id=actor["budget_run_id"],
                   input_fingerprint=work["input_fingerprint"],
                   context_hash=digest(envelope["context"]),
                   handoff={"checkpoint_id": latest["checkpoint_id"],
                            "artifact_hash": latest["artifact_hash"]})
    raw = json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False).encode()
    artifact_hash = hashlib.sha256(raw).hexdigest()
    artifact_ref = (f"{actor['task_id']}/{work['revision_id']}/{work['work_item_id']}/"
                    f"checkpoints/{actor['attempt_id']}/{artifact_hash}.json")
    atomic_json(_ARTIFACT_ROOT / artifact_ref, envelope, expected_hash="missing")
    saved = {"attempt_id": actor["attempt_id"], "input_fingerprint": work["input_fingerprint"],
             "artifact_ref": artifact_ref, "artifact_hash": artifact_hash}
    _verified_checkpoint(connection, saved, work)
    connection.execute(
        "INSERT INTO harness_checkpoints(work_item_id,attempt_id,input_fingerprint,"
        "artifact_ref,artifact_hash,created_at) VALUES(?,?,?,?,?,?)",
        (work["work_item_id"], actor["attempt_id"], work["input_fingerprint"],
         artifact_ref, artifact_hash, _now()))



def _save_section_review_checkpoint(
    connection: sqlite3.Connection, *, actor: sqlite3.Row, work: sqlite3.Row,
    envelope: dict[str, Any], expected_checkpoint_id: int | None, candidate_hash: str,
    accepted: bool,
) -> None:
    """Append only a bound independent-review proof inside its owner result CAS."""
    from app.core import cost_business

    if work["kind"] != "section" or work["candidate_hash"] != candidate_hash:
        raise HarnessConflict("Review checkpoint requires the same exact Section candidate")
    latest = connection.execute(
        "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
        "ORDER BY checkpoint_id DESC LIMIT 1", (work["work_item_id"],)).fetchone()
    if (latest is None or type(expected_checkpoint_id) is not int
            or latest["checkpoint_id"] != expected_checkpoint_id):
        raise HarnessConflict("Section review checkpoint changed")
    previous = _verified_checkpoint(connection, latest, work)
    old, new = previous["state"], envelope.get("state", {})
    if (envelope.get("kind") != "section" or envelope.get("schema_version") != 1
            or envelope.get("binding") != previous["binding"]
            or envelope.get("context") != previous["context"]
            or {k: v for k, v in new.items() if k != "runtime"}
               != {k: v for k, v in old.items() if k != "runtime"}
            or new.get("candidate_section") != json.loads(_verify_artifact(
                work["candidate_ref"], candidate_hash))):
        raise HarnessConflict("Section review proof cannot change author state or candidate")
    old_runtime, new_runtime = old["runtime"], new["runtime"]
    if ({k: v for k, v in new_runtime.items() if k not in {"cost_continuation", "feedback"}}
            != {k: v for k, v in old_runtime.items()
                if k not in {"cost_continuation", "feedback"}}):
        raise HarnessConflict("Section review proof cannot change counters or permissions")
    sid = str(envelope["context"]["section_id"])
    old_feedback = old_runtime.get("feedback", {})
    expected_feedback = {k: v for k, v in old_feedback.items() if not accepted or k != sid}
    if new_runtime.get("feedback", {}) != expected_feedback:
        raise HarnessConflict("Section review proof cannot replace author feedback")
    key = f"section:{sid}"
    if ({k: v for k, v in old_runtime.get("cost_continuation", {}).items() if k != key}
            != {k: v for k, v in new_runtime.get("cost_continuation", {}).items() if k != key}):
        raise HarnessConflict("Section review proof cannot change another stage")
    cost_business.validate(new_runtime, old_runtime)
    assert expected_checkpoint_id is not None
    _save_handoff_checkpoint(connection, actor=actor, work=work, envelope=envelope,
                             expected_checkpoint_id=expected_checkpoint_id)


def read_latest_checkpoint(work_item_id: str) -> dict[str, Any] | None:
    """Read the latest registered envelope; never fall back to an older snapshot."""
    with _read_connection() as connection:
        connection.execute("BEGIN")
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?", (work_item_id,),
        ).fetchone()
        if work is None:
            raise HarnessNotFound("Harness WorkItem not found")
        row = connection.execute(
            "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
            "ORDER BY checkpoint_id DESC LIMIT 1", (work_item_id,),
        ).fetchone()
        if row is None:
            return None
        return dict(row) | {"envelope": _verified_checkpoint(connection, row, work)}


def save_checkpoint(
    *,
    attempt_id: str,
    owner_token: str,
    artifact_ref: str,
    artifact_hash: str,
    expected_latest_checkpoint_id: int | None,
) -> dict[str, Any]:
    """Index an immutable recovery snapshot without accepting a stage candidate."""
    from app.core.cost_runtime import check_activity

    _require_nonempty(artifact_ref, "artifact_ref")
    _require_sha256(artifact_hash, "artifact_hash")
    with _Transaction() as connection:
        attempt, task = _current_attempt(connection, attempt_id, owner_token)
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],),
        ).fetchone()
        assert work is not None
        if work["status"] != "running" or work["revision_id"] != task["current_revision_id"]:
            raise HarnessConflict("Checkpoint requires the current running WorkItem")
        _verified_checkpoint(connection, {
            "attempt_id": attempt_id, "input_fingerprint": work["input_fingerprint"],
            "artifact_ref": artifact_ref, "artifact_hash": artifact_hash,
        }, work)
        latest = connection.execute(
            "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
            "ORDER BY checkpoint_id DESC LIMIT 1", (work["work_item_id"],),
        ).fetchone()
        latest_id = latest["checkpoint_id"] if latest is not None else None
        replay = connection.execute(
            "SELECT * FROM harness_checkpoints WHERE attempt_id=? AND artifact_hash=?",
            (attempt_id, artifact_hash),
        ).fetchone()
        if replay is not None:
            if replay["artifact_ref"] != artifact_ref or replay["checkpoint_id"] != latest_id:
                raise HarnessConflict(
                    "Checkpoint replay changed its reference or is no longer latest"
                )
            return dict(replay) | {"created": False}
        if (type(expected_latest_checkpoint_id) is not int
                and expected_latest_checkpoint_id is not None):
            raise HarnessValidationError("Expected checkpoint identity must be an integer or null")
        if latest_id != expected_latest_checkpoint_id:
            raise HarnessConflict("Latest checkpoint changed before registration")
        # Writer waits and artifact verification can outlive the activity lease.
        # Recheck after both, before persisting another business checkpoint.
        check_activity()
        cursor = connection.execute(
            "INSERT INTO harness_checkpoints(attempt_id,work_item_id,input_fingerprint,"
            "artifact_ref,artifact_hash,created_at) VALUES(?,?,?,?,?,?)",
            (attempt_id, work["work_item_id"], work["input_fingerprint"],
             artifact_ref, artifact_hash, _now()),
        )
        row = connection.execute(
            "SELECT * FROM harness_checkpoints WHERE checkpoint_id=?", (cursor.lastrowid,),
        ).fetchone()
        assert row is not None
        return dict(row) | {"created": True}


def save_candidate(
    *,
    attempt_id: str,
    owner_token: str,
    artifact_ref: str,
    artifact_hash: str,
) -> dict[str, Any]:
    _require_nonempty(artifact_ref, "artifact_ref")
    _require_sha256(artifact_hash, "artifact_hash")
    now = _now()
    with _Transaction() as connection:
        attempt, _task = _current_attempt(connection, attempt_id, owner_token)
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],),
        ).fetchone()
        assert work is not None
        _verify_artifact(artifact_ref, artifact_hash)
        if work["status"] in ("candidate_saved", "accepted"):
            if work["candidate_hash"] == artifact_hash and work["candidate_ref"] == artifact_ref:
                return _work_item_record(work) | {"created": False}
            raise HarnessConflict("WorkItem candidate is immutable once saved")
        if work["status"] != "running":
            raise HarnessConflict("WorkItem is not owned for candidate submission")
        connection.execute(
            "UPDATE harness_work_items SET status='candidate_saved',candidate_ref=?,"
            "candidate_hash=?,"
            "accepted_ref=NULL,accepted_hash=NULL,gate_report_hash=NULL,gate_passed=NULL,"
            "review_report_hash=NULL,semantic_verdict=NULL,block_reason=NULL,"
            "updated_at=? WHERE work_item_id=? AND status='running'",
            (artifact_ref, artifact_hash, now, attempt["work_item_id"]),
        )
        row = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],),
        ).fetchone()
        assert row is not None
        return _work_item_record(row) | {"created": True}


def require_section_revision(
    *, attempt_id: str, owner_token: str, candidate_hash: str,
    gate_report_hash: str, review_report_hash: str,
    reason_code: str = "section_content_rejected",
    gate_passed: bool = True, semantic_verdict: str | None = "partial",
    section_review_checkpoint: dict[str, Any] | None = None,
    expected_section_checkpoint_id: int | None = None,
) -> dict[str, Any]:
    """Persist a Runtime-rebuilt section review; this boundary does not perform review.

    Like accept_candidate, only the trusted Runtime may supply report bindings.
    Keep the rejected bytes and receipts for the next bounded author Attempt.
    """
    for value, name in ((candidate_hash, "candidate_hash"),
                        (gate_report_hash, "gate_report_hash"),
                        (review_report_hash, "review_report_hash")):
        _require_sha256(value, name)
    _require_nonempty(reason_code, "reason_code")
    if ((reason_code, gate_passed, semantic_verdict) not in {
            ("section_content_rejected", True, "partial"),
            ("section_gate_failed", False, None)}):
        raise HarnessConflict("Section revision must preserve its actual Gate/review outcome")
    with _Transaction() as connection:
        attempt, task = _current_attempt(connection, attempt_id, owner_token)
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],),
        ).fetchone()
        if (work is None or work["kind"] != "section"
                or work["revision_id"] != task["current_revision_id"]
                or work["revision_id"] != attempt["revision_id"]
                or work["status"] not in ("candidate_saved", "awaiting_review", "needs_revision")):
            raise HarnessConflict("Section revision requires the current saved section owner")
        _verify_work_item_dependencies(connection, work)
        _verify_work_item_artifact(work)
        if work["candidate_hash"] != candidate_hash:
            raise HarnessConflict("Section revision report does not bind the current candidate")
        if work["status"] == "needs_revision":
            if (work["gate_report_hash"] != gate_report_hash
                    or work["review_report_hash"] != review_report_hash
                    or work["block_reason"] != reason_code
                    or work["gate_passed"] != int(gate_passed)
                    or work["semantic_verdict"] != semantic_verdict):
                raise HarnessConflict("Section revision cannot be rebound to another review")
            return _work_item_record(work) | {"created": False}
        cursor = connection.execute(
            "UPDATE harness_work_items SET status='needs_revision',"
            "gate_report_hash=?,gate_passed=?,review_report_hash=?,semantic_verdict=?,"
            "block_reason=?,updated_at=? WHERE work_item_id=? "
            "AND status IN ('candidate_saved','awaiting_review') AND candidate_hash=?",
            (gate_report_hash, int(gate_passed), review_report_hash, semantic_verdict, reason_code,
             _now(), work["work_item_id"], candidate_hash),
        )
        if cursor.rowcount != 1:
            raise HarnessConflict("Section candidate changed before revision was recorded")
        row = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?", (work["work_item_id"],),
        ).fetchone()
        assert row is not None
        if section_review_checkpoint is not None:
            _save_section_review_checkpoint(connection, actor=attempt, work=row,
                envelope=section_review_checkpoint,
                expected_checkpoint_id=expected_section_checkpoint_id,
                candidate_hash=candidate_hash, accepted=False)
        return _work_item_record(row) | {"created": True}


def return_final_section_revision(
    *, attempt_id: str, owner_token: str, section_work_item_id: str,
    candidate_hash: str, gate_report_hash: str, review_report_hash: str,
) -> dict[str, Any]:
    """Return one exact accepted dependency to its author; retain immutable artifacts."""
    for value, name in ((candidate_hash, "candidate_hash"),
                        (gate_report_hash, "gate_report_hash"),
                        (review_report_hash, "review_report_hash")):
        _require_sha256(value, name)
    with _Transaction() as connection:
        attempt, task = _current_attempt(connection, attempt_id, owner_token)
        final = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],)).fetchone()
        section = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (section_work_item_id,)).fetchone()
        if (final is None or final["kind"] != "final_review" or final["status"] != "running"
                or section is None or section["kind"] != "section"
                or section_work_item_id not in json.loads(final["dependencies_json"])
                or section["revision_id"] != task["current_revision_id"]
                or section["revision_id"] != final["revision_id"]):
            raise HarnessConflict("Final revision requires the current final owner and section")
        _verify_work_item_dependencies(connection, final)
        _verify_work_item_artifact(section)
        if (section["status"] != "accepted" or section["accepted_hash"] != candidate_hash
                or section["candidate_hash"] != candidate_hash):
            raise HarnessConflict("Final revision does not bind the accepted section")
        cursor = connection.execute(
            "UPDATE harness_work_items SET status='needs_revision',accepted_ref=NULL,"
            "accepted_hash=NULL,gate_report_hash=?,gate_passed=1,review_report_hash=?,"
            "semantic_verdict='partial',block_reason='final_section_content_rejected',"
            "updated_at=? WHERE work_item_id=? AND status='accepted' AND accepted_hash=?",
            (gate_report_hash, review_report_hash, _now(), section_work_item_id, candidate_hash))
        if cursor.rowcount != 1:
            raise HarnessConflict("Accepted section changed during final handback")
        row = connection.execute("SELECT * FROM harness_work_items WHERE work_item_id=?",
                                 (section_work_item_id,)).fetchone()
        assert row is not None
        return _work_item_record(row)


def return_section_plan_revision(
    *, attempt_id: str, owner_token: str, plan_work_item_id: str, section_work_item_id: str,
    accepted_plan_hash: str, candidate_hash: str, feedback_ref: str,
    feedback_hash: str, checkpoint: dict[str, Any], expected_checkpoint_id: int,
) -> dict[str, Any]:
    """Hand an exact downstream counterexample to the existing planning author."""
    with _Transaction() as connection:
        actor, task = _current_attempt(connection, attempt_id, owner_token)
        section = connection.execute("SELECT * FROM harness_work_items WHERE work_item_id=?",
                                     (section_work_item_id,)).fetchone()
        owner_work = connection.execute("SELECT * FROM harness_work_items WHERE work_item_id=?",
                                        (actor["work_item_id"],)).fetchone()
        plan = connection.execute("SELECT * FROM harness_work_items WHERE work_item_id=?",
                                  (plan_work_item_id,)).fetchone()
        feedback = json.loads(_verify_artifact(feedback_ref, feedback_hash))
        authorized = (owner_work is not None and (
            (owner_work["kind"] == "section" and actor["work_item_id"] == section_work_item_id)
            or (owner_work["kind"] == "final_review" and section is not None
                and section["status"] == "accepted"
                and section_work_item_id in json.loads(owner_work["dependencies_json"]))))
        if (not authorized or section is None or section["kind"] != "section"
                or section["candidate_hash"] != candidate_hash or plan is None
                or plan["kind"] != "plan" or plan["status"] != "accepted"
                or plan["accepted_hash"] != accepted_plan_hash
                or plan["revision_id"] != task["current_revision_id"]
                or plan_work_item_id not in json.loads(section["dependencies_json"])
                or feedback.get("section_candidate_hash") != candidate_hash
                or feedback.get("plan", {}).get("accepted_hash") != accepted_plan_hash
                or feedback.get("section_work_item_id") != section["work_item_id"]):
            raise HarnessConflict("Upstream revision does not bind the current section and Plan")
        _verify_work_item_dependencies(connection, section)
        _verify_work_item_artifact(section)
        _verify_work_item_artifact(plan)
        connection.execute(
            "UPDATE harness_work_items SET status='needs_revision',accepted_ref=NULL,"
            "accepted_hash=NULL,semantic_verdict='partial',review_report_hash=?,"
            "block_reason='accepted_plan_revision_required',updated_at=? "
            "WHERE work_item_id=? AND status='accepted' AND accepted_hash=?",
            (feedback_hash, _now(), plan_work_item_id, accepted_plan_hash))
        updated = connection.execute("SELECT * FROM harness_work_items WHERE work_item_id=?",
                                     (plan_work_item_id,)).fetchone()
        assert updated is not None
        _save_handoff_checkpoint(connection, actor=actor, work=updated,
            envelope=checkpoint, expected_checkpoint_id=expected_checkpoint_id)
        return _work_item_record(updated)


def accept_candidate(
    *,
    attempt_id: str,
    owner_token: str,
    gate_passed: bool,
    gate_report_hash: str,
    gate_candidate_hash: str,
    semantic_verdict: (
        Literal["supported", "partial", "unsupported", "uncertain", "missing"] | None
    ) = None,
    review_report_hash: str | None = None,
    reviewed_candidate_hash: str | None = None,
    block_reason: str | None = None,
    downstream_work_items: list[dict[str, Any]] | None = None,
    downstream_rebases: list[dict[str, Any]] | None = None,
    section_review_checkpoint: dict[str, Any] | None = None,
    expected_section_checkpoint_id: int | None = None,
) -> dict[str, Any]:
    """Accept only the exact candidate that passes the hard Gate and review policy."""
    _require_sha256(gate_report_hash, "gate_report_hash")
    _require_sha256(gate_candidate_hash, "gate_candidate_hash")
    if review_report_hash is not None:
        _require_sha256(review_report_hash, "review_report_hash")
    if reviewed_candidate_hash is not None:
        _require_sha256(reviewed_candidate_hash, "reviewed_candidate_hash")
    if gate_passed and (
        semantic_verdict is None
        or review_report_hash is None
        or reviewed_candidate_hash is None
    ):
        raise HarnessValidationError(
            "a passing deterministic Gate requires a bound semantic review"
        )
    now = _now()
    with _Transaction() as connection:
        attempt, _task = _current_attempt(connection, attempt_id, owner_token)
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],),
        ).fetchone()
        assert work is not None
        _verify_work_item_artifact(work)
        if work["status"] == "accepted":
            same = (
                work["candidate_hash"] == gate_candidate_hash
                and work["gate_report_hash"] == gate_report_hash
                and work["review_report_hash"] == review_report_hash
            )
            if same:
                _verify_work_item_dependencies(connection, work)
                if downstream_work_items is not None:
                    _insert_work_item_graph(
                        connection,
                        str(work["revision_id"]),
                        downstream_work_items,
                        now=now,
                    )
                return _work_item_record(work) | {"created": False}
            raise HarnessConflict("accepted WorkItem cannot be rebound to another report")
        if work["status"] not in ("candidate_saved", "awaiting_review") \
                or not work["candidate_hash"]:
            raise HarnessConflict("WorkItem has no saved candidate to accept")
        if (
            work["candidate_hash"] != gate_candidate_hash
            or (
                gate_passed
                and work["candidate_hash"] != reviewed_candidate_hash
            )
        ):
            raise HarnessConflict("Gate and review reports do not bind the current candidate bytes")
        if not gate_passed:
            status = "blocked"
            reason = block_reason or "deterministic_gate_failed"
            accepted_ref = accepted_hash = None
        elif semantic_verdict != "supported":
            status = "blocked"
            reason = block_reason or f"semantic_review_{semantic_verdict}"
            accepted_ref = accepted_hash = None
        else:
            _verify_work_item_dependencies(connection, work)
            status = "accepted"
            reason = None
            accepted_ref = work["candidate_ref"]
            accepted_hash = work["candidate_hash"]
        if downstream_work_items is not None and (
            status != "accepted" or work["kind"] != "plan"
        ):
            raise HarnessConflict(
                "downstream WorkItems require an accepted plan candidate"
            )
        cursor = connection.execute(
            "UPDATE harness_work_items SET status=?,accepted_ref=?,accepted_hash=?,"
            "gate_report_hash=?,"
            "gate_passed=?,review_report_hash=?,semantic_verdict=?,block_reason=?,updated_at=? "
            "WHERE work_item_id=? AND status IN ('candidate_saved','awaiting_review')",
            (
                status,
                accepted_ref,
                accepted_hash,
                gate_report_hash,
                int(gate_passed),
                review_report_hash,
                semantic_verdict,
                reason,
                now,
                work["work_item_id"],
            ),
        )
        if cursor.rowcount != 1:
            raise HarnessConflict("WorkItem candidate state changed before acceptance")
        row = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?",
            (work["work_item_id"],),
        ).fetchone()
        assert row is not None
        if downstream_work_items is not None:
            if downstream_rebases is not None:
                _rebind_plan_work_items(connection, actor=attempt, plan=work,
                    specs=downstream_work_items, rebases=downstream_rebases)
            _insert_work_item_graph(
                connection,
                str(work["revision_id"]),
                downstream_work_items,
                now=now,
            )
        if section_review_checkpoint is not None:
            if status != "accepted":
                raise HarnessConflict("Review proof acceptance requires supported outcome")
            _save_section_review_checkpoint(connection, actor=attempt, work=row,
                envelope=section_review_checkpoint,
                expected_checkpoint_id=expected_section_checkpoint_id,
                candidate_hash=gate_candidate_hash, accepted=True)
        return _work_item_record(row) | {"created": True}


def _rebind_plan_work_items(
    connection: sqlite3.Connection, *, actor: sqlite3.Row, plan: sqlite3.Row,
    specs: list[dict[str, Any]], rebases: list[dict[str, Any]],
) -> None:
    """Invalidate the changed dependency, preserve bytes/counters, then re-admit."""
    by_key = {item["work_key"]: item for item in specs}
    rows = connection.execute("SELECT * FROM harness_work_items WHERE revision_id=? "
                              "AND kind IN ('section','final_review','publication_preview')",
                              (plan["revision_id"],)).fetchall()
    if set(by_key) != {row["work_key"] for row in rows} or len(rebases) != len(rows):
        raise HarnessConflict("Plan repair cannot add, remove or reorder graph identities")
    for rebase in rebases:
        old = next(row for row in rows if row["work_item_id"] == rebase["work_item_id"])
        spec = by_key[old["work_key"]]
        if (old["status"] == "running" or any(old[key] != rebase["previous"][key]
                for key in ("input_fingerprint", "candidate_hash", "accepted_hash", "status"))):
            raise HarnessConflict("Downstream input changed before Plan acceptance")
        status = ("candidate_saved" if old["kind"] == "section"
                  and old["candidate_hash"] else "pending")
        connection.execute("UPDATE harness_work_items SET input_fingerprint=?,status=?,"
            "accepted_ref=NULL,accepted_hash=NULL,gate_report_hash=NULL,gate_passed=NULL,"
            "review_report_hash=NULL,semantic_verdict=NULL,block_reason=NULL,updated_at=? "
            "WHERE work_item_id=?",
            (spec["input_fingerprint"], status, _now(), old["work_item_id"]))
        if old["kind"] != "section":
            connection.execute("UPDATE harness_work_items SET "
                               "candidate_ref=NULL,candidate_hash=NULL "
                               "WHERE work_item_id=?", (old["work_item_id"],))
        if rebase.get("checkpoint") is not None:
            current = connection.execute("SELECT * FROM harness_work_items WHERE work_item_id=?",
                                         (old["work_item_id"],)).fetchone()
            assert current is not None
            _save_handoff_checkpoint(connection, actor=actor, work=current,
                envelope=rebase["checkpoint"], expected_checkpoint_id=rebase["checkpoint_id"])


def _preview_work_item(
    connection: sqlite3.Connection,
    *,
    task: sqlite3.Row,
    revision_id: str,
    expected_candidate_hash: str | None = None,
) -> sqlite3.Row:
    """Verify the complete immutable graph before exposing a preview.

    This is intentionally deterministic and runs inside the same transaction
    as the state transition.  A semantic verdict is only considered after the
    candidate, report hashes, dependencies and exact artifact bytes are all
    present.  No model output can turn a hard failure into a preview.
    """
    if task["current_revision_id"] != revision_id:
        raise HarnessConflict("preview Revision is not the Task's working Revision")
    revision = connection.execute(
        "SELECT * FROM harness_revisions WHERE revision_id=? AND task_id=?",
        (revision_id, task["task_id"]),
    ).fetchone()
    if revision is None or revision["status"] != "current":
        raise HarnessConflict("preview Revision is not current")
    rows = connection.execute(
        "SELECT * FROM harness_work_items WHERE revision_id=? ORDER BY created_at,work_key",
        (revision_id,),
    ).fetchall()
    if not rows:
        raise HarnessConflict("current Revision has no WorkItems to preview")
    by_id = {str(row["work_item_id"]): row for row in rows}
    preview_rows = [row for row in rows if row["kind"] == "publication_preview"]
    if len(preview_rows) != 1:
        raise HarnessConflict("current Revision must have exactly one publication preview")
    for row in rows:
        if row["status"] != "accepted":
            raise HarnessConflict(
                f"WorkItem {row['work_key']} is not accepted for preview"
            )
        if row["gate_passed"] != 1 or row["semantic_verdict"] != "supported":
            raise HarnessConflict(
                f"WorkItem {row['work_key']} lacks a passing Gate and semantic review"
            )
        for field in ("candidate_hash", "accepted_hash", "gate_report_hash", "review_report_hash"):
            if not _is_sha256(row[field]):
                raise HarnessValidationError(
                    f"accepted WorkItem {row['work_key']} has an invalid {field}"
                )
        if row["candidate_hash"] != row["accepted_hash"]:
            raise HarnessConflict("accepted WorkItem does not bind its candidate bytes")
        _verify_work_item_artifact(row)
        dependencies = json.loads(row["dependencies_json"])
        if any(
            dependency not in by_id or by_id[dependency]["status"] != "accepted"
            for dependency in dependencies
        ):
            raise HarnessConflict(
                f"WorkItem {row['work_key']} has an unaccepted preview dependency"
            )
    preview = cast(sqlite3.Row, preview_rows[0])
    if expected_candidate_hash is not None:
        _require_sha256(expected_candidate_hash, "preview_candidate_hash")
        if preview["candidate_hash"] != expected_candidate_hash:
            raise HarnessConflict("preview candidate hash does not match indexed bytes")
    return preview


def mark_ready_to_preview(
    *,
    task_id: str,
    expected_revision_id: str,
    expected_owner_epoch: int,
    preview_candidate_hash: str | None = None,
) -> dict[str, Any]:
    """Move a fully accepted working Revision into the user-preview state."""
    now = _now()
    with _Transaction() as connection:
        harness_archive.require_live(connection, task_id)
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        if int(task["owner_epoch"]) != expected_owner_epoch:
            raise HarnessConflict("Task owner epoch changed; refresh before preview")
        if task["owner_attempt_id"] is not None:
            raise HarnessConflict("an active Attempt must finish before preview")
        if task["status"] in ("cancelled", "failed"):
            raise HarnessConflict("terminal Task cannot enter preview")
        preview = _preview_work_item(
            connection,
            task=task,
            revision_id=expected_revision_id,
            expected_candidate_hash=preview_candidate_hash,
        )
        updated = connection.execute(
            "UPDATE harness_tasks SET status='ready_to_preview',updated_at=? "
            "WHERE task_id=? AND owner_epoch=? AND current_revision_id=? "
            "AND owner_attempt_id IS NULL",
            (now, task_id, expected_owner_epoch, expected_revision_id),
        )
        if updated.rowcount != 1:
            raise HarnessConflict("Task changed while entering preview")
        return _record_task(connection, task_id) | {
            "preview_work_item": _work_item_record(preview),
            "created": task["status"] != "ready_to_preview",
        }


def _preview_decision_request(
    *,
    revision_id: str,
    work_item_id: str,
    candidate_hash: str,
    decision: str,
    decided_by: str,
    reason: str | None,
) -> dict[str, Any]:
    return {
        "revision_id": revision_id,
        "work_item_id": work_item_id,
        "candidate_hash": candidate_hash,
        "decision": decision,
        "decided_by": decided_by,
        "reason": reason,
    }


def _insert_preview_decision(
    connection: sqlite3.Connection,
    *,
    task_id: str,
    request_hash: str,
    idempotency_key: str,
    revision_id: str,
    work_item_id: str,
    candidate_hash: str,
    decision: Literal["confirmed", "rejected"],
    decided_by: str,
    reason: str | None,
    now: str,
) -> dict[str, Any]:
    decision_id = uuid.uuid4().hex
    connection.execute(
        "INSERT INTO harness_preview_decisions("
        "decision_id,task_id,revision_id,work_item_id,candidate_hash,decision,"
        "idempotency_key,request_hash,decided_by,reason,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            decision_id,
            task_id,
            revision_id,
            work_item_id,
            candidate_hash,
            decision,
            idempotency_key,
            request_hash,
            decided_by,
            reason,
            now,
        ),
    )
    row = connection.execute(
        "SELECT * FROM harness_preview_decisions WHERE decision_id=?", (decision_id,)
    ).fetchone()
    assert row is not None
    return dict(row) | {"created": True}


def _replay_preview_decision(
    connection: sqlite3.Connection,
    *,
    task_id: str,
    idempotency_key: str,
    request_hash: str,
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM harness_preview_decisions WHERE task_id=? AND idempotency_key=?",
        (task_id, idempotency_key),
    ).fetchone()
    if row is None:
        return None
    if not hmac.compare_digest(str(row["request_hash"]), request_hash):
        raise HarnessConflict("preview idempotency key was reused with different input")
    return dict(row) | {"created": False}


def reject_preview(
    *,
    task_id: str,
    expected_revision_id: str,
    expected_owner_epoch: int,
    expected_candidate_hash: str,
    decided_by: str,
    reason: str,
    idempotency_key: str,
) -> dict[str, Any]:
    """Record a user rejection while preserving the prior active Revision."""
    for value, label in (
        (decided_by, "decided_by"),
        (reason, "reason"),
        (idempotency_key, "idempotency_key"),
    ):
        _require_nonempty(value, label)
    _require_sha256(expected_candidate_hash, "preview_candidate_hash")
    now = _now()
    with _Transaction() as connection:
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        if int(task["owner_epoch"]) != expected_owner_epoch:
            raise HarnessConflict("Task owner epoch changed; refresh before rejecting preview")
        if task["status"] not in ("ready_to_preview", "awaiting_user"):
            raise HarnessConflict("Task is not waiting for a preview decision")
        preview = _preview_work_item(
            connection,
            task=task,
            revision_id=expected_revision_id,
            expected_candidate_hash=expected_candidate_hash,
        )
        decision_request = _preview_decision_request(
            revision_id=expected_revision_id,
            work_item_id=str(preview["work_item_id"]),
            candidate_hash=expected_candidate_hash,
            decision="rejected",
            decided_by=decided_by,
            reason=reason,
        )
        request_hash = digest(decision_request)
        # The first lookup intentionally uses the complete request.  A caller
        # cannot turn a previous key into a different decision after reading
        # the candidate.
        replay = _replay_preview_decision(
            connection,
            task_id=task_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        if replay is not None:
            return replay
        harness_archive.require_live(connection, task_id)
        result = _insert_preview_decision(
            connection,
            task_id=task_id,
            request_hash=request_hash,
            idempotency_key=idempotency_key,
            revision_id=expected_revision_id,
            work_item_id=str(preview["work_item_id"]),
            candidate_hash=expected_candidate_hash,
            decision="rejected",
            decided_by=decided_by,
            reason=reason,
            now=now,
        )
        connection.execute(
            "UPDATE harness_tasks SET status='awaiting_user',updated_at=? "
            "WHERE task_id=? AND owner_epoch=?",
            (now, task_id, expected_owner_epoch),
        )
        return result


def confirm_preview(
    *,
    task_id: str,
    expected_revision_id: str,
    expected_owner_epoch: int,
    expected_candidate_hash: str,
    confirmed_by: str,
    idempotency_key: str,
    reason: str | None = None,
    before_commit: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Atomically make the exact preview candidate the active Revision."""
    _require_nonempty(confirmed_by, "confirmed_by")
    _require_nonempty(idempotency_key, "idempotency_key")
    if reason is not None:
        _require_nonempty(reason, "reason")
    _require_sha256(expected_candidate_hash, "preview_candidate_hash")
    now = _now()
    with _Transaction() as connection:
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        if task["status"] == "delivered" and task["active_revision_id"] == expected_revision_id:
            preview = _preview_work_item(
                connection,
                task=task,
                revision_id=expected_revision_id,
                expected_candidate_hash=expected_candidate_hash,
            )
            request_hash = digest({
                **_preview_decision_request(
                    revision_id=expected_revision_id,
                    work_item_id=str(preview["work_item_id"]),
                    candidate_hash=expected_candidate_hash,
                    decision="confirmed",
                    decided_by=confirmed_by,
                    reason=reason,
                ),
            })
            replay = _replay_preview_decision(
                connection,
                task_id=task_id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            if replay is not None:
                if before_commit is not None:
                    before_commit()
                return replay | {"active_revision_id": expected_revision_id}
            raise HarnessConflict(
                "Revision is already active; use a new idempotency key only for an exact replay"
            )
        if int(task["owner_epoch"]) != expected_owner_epoch:
            raise HarnessConflict("Task owner epoch changed; refresh before confirming preview")
        if task["status"] not in ("ready_to_preview", "awaiting_user"):
            raise HarnessConflict("Task is not waiting for a preview confirmation")
        preview = _preview_work_item(
            connection,
            task=task,
            revision_id=expected_revision_id,
            expected_candidate_hash=expected_candidate_hash,
        )
        request_hash = digest(_preview_decision_request(
            revision_id=expected_revision_id,
            work_item_id=str(preview["work_item_id"]),
            candidate_hash=expected_candidate_hash,
            decision="confirmed",
            decided_by=confirmed_by,
            reason=reason,
        ))
        replay = _replay_preview_decision(
            connection,
            task_id=task_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        if replay is not None:
            if before_commit is not None:
                before_commit()
            return replay | {"active_revision_id": task["active_revision_id"]}
        harness_archive.require_live(connection, task_id)
        decision = _insert_preview_decision(
            connection,
            task_id=task_id,
            request_hash=request_hash,
            idempotency_key=idempotency_key,
            revision_id=expected_revision_id,
            work_item_id=str(preview["work_item_id"]),
            candidate_hash=expected_candidate_hash,
            decision="confirmed",
            decided_by=confirmed_by,
            reason=reason,
            now=now,
        )
        if before_commit is not None:
            before_commit()
        updated = connection.execute(
            "UPDATE harness_tasks SET active_revision_id=?,"
            "active_revision_confirmed_at=?,status='delivered',owner_epoch=owner_epoch+1,"
            "updated_at=? WHERE task_id=? AND current_revision_id=? "
            "AND owner_epoch=? AND owner_attempt_id IS NULL",
            (
                expected_revision_id,
                now,
                now,
                task_id,
                expected_revision_id,
                expected_owner_epoch,
            ),
        )
        if updated.rowcount != 1:
            raise HarnessConflict("Task changed while confirming preview")
        return decision | {"active_revision_id": expected_revision_id, "created": True}


def finish_attempt(
    *,
    attempt_id: str,
    owner_token: str,
    outcome: str,
    active_time_seconds: float,
    usage: dict[str, Any] | None,
    usage_complete: bool,
    terminal: dict[str, Any] | None = None,
    next_task_status: str | None = None,
) -> dict[str, Any]:
    if outcome not in _ATTEMPT_OUTCOMES:
        raise HarnessValidationError("unsupported Attempt terminal outcome")
    if not math.isfinite(active_time_seconds) or active_time_seconds < 0:
        raise HarnessValidationError("active_time_seconds cannot be negative")
    if usage_complete and not isinstance(usage, dict):
        raise HarnessValidationError("complete usage must be an object")
    task_status = (
        next_task_status
        or {
            "succeeded": "running",
            "failed": "blocked",
            "cancelled": "cancelled",
            "interrupted": "blocked",
            "blocked": "blocked",
        }[outcome]
    )
    if task_status not in _TASK_FINISH_STATUSES:
        raise HarnessValidationError("unsupported Task status after Attempt")
    now = _now()
    with _Transaction() as connection:
        attempt, task = _current_attempt(connection, attempt_id, owner_token)
        return _finish_attempt_in_transaction(
            connection,
            attempt=attempt,
            task=task,
            outcome=outcome,
            active_time_seconds=active_time_seconds,
            usage=usage,
            usage_complete=usage_complete,
            terminal=terminal,
            task_status=task_status,
            now=now,
        )


def settle_interrupted_attempt(
    *,
    task_id: str,
    attempt_id: str,
    expected_owner_epoch: int,
    expected_pid: int,
    active_time_seconds: float,
    usage: dict[str, Any] | None,
    usage_complete: bool,
    source_hash: str,
    before_commit: Callable[[], None],
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Settle a dead worker only from Runtime's verified, fully closed root phase.

    Runtime must recheck process death and the unchanged ledger in ``before_commit``.
    The callback executes inside this transaction; failure rolls back every counter
    and owner change. An exact historic replay has no new accounting to authorize.
    """
    for value, label in ((task_id, "task_id"), (attempt_id, "attempt_id")):
        _require_nonempty(value, label)
    if type(expected_owner_epoch) is not int or expected_owner_epoch <= 0:
        raise HarnessValidationError("interrupted Attempt requires a positive owner epoch")
    if type(expected_pid) is not int or expected_pid <= 1:
        raise HarnessValidationError("worker pid must be an integer greater than one")
    if (isinstance(active_time_seconds, bool)
            or not isinstance(active_time_seconds, (int, float))
            or not math.isfinite(active_time_seconds) or active_time_seconds < 0):
        raise HarnessValidationError("active_time_seconds must be finite and non-negative")
    if type(usage_complete) is not bool or (usage is not None and not isinstance(usage, dict)):
        raise HarnessValidationError("interrupted usage and completeness are invalid")
    if usage_complete and not isinstance(usage, dict):
        raise HarnessValidationError("complete usage must be an object")
    _require_sha256(source_hash, "source_hash")
    if not callable(before_commit):
        raise HarnessValidationError("interruption requires a before_commit proof recheck")
    usage_json = None if usage is None else _json(usage)
    terminal = {"stop_code": "worker_interrupted", "reconciliation_hash": source_hash}
    with (nullcontext(connection) if connection is not None else _Transaction()) as connection:
        attempt = connection.execute(
            "SELECT * FROM harness_attempts WHERE attempt_id=?", (attempt_id,),
        ).fetchone()
        if attempt is None:
            raise HarnessNotFound("Harness Attempt not found")
        if (attempt["task_id"] != task_id
                or attempt["owner_epoch"] != expected_owner_epoch
                or attempt["pid"] != expected_pid):
            raise HarnessConflict("interrupted Attempt identity changed")
        if attempt["status"] == "interrupted":
            if (attempt["terminal_json"] != _json(terminal)
                    or attempt["active_time_seconds"] != active_time_seconds
                    or attempt["usage_json"] != usage_json
                    or attempt["usage_complete"] != int(usage_complete)):
                raise HarnessConflict("interrupted Attempt replay changed its settlement")
            return _attempt_record(attempt) | {"created": False}
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,),
        ).fetchone()
        if (task is None or attempt["status"] != "running" or task["status"] != "running"
                or task["owner_attempt_id"] != attempt_id
                or task["owner_epoch"] != expected_owner_epoch
                or task["current_revision_id"] != attempt["revision_id"]):
            raise HarnessOwnerLost("interrupted Attempt no longer owns the current Task")
        work = connection.execute(
            "SELECT revision_id FROM harness_work_items WHERE work_item_id=?",
            (attempt["work_item_id"],),
        ).fetchone()
        revision = connection.execute(
            "SELECT task_id,status FROM harness_revisions WHERE revision_id=?",
            (attempt["revision_id"],),
        ).fetchone()
        budget = connection.execute(
            "SELECT task_id,status FROM harness_budget_runs WHERE budget_run_id=?",
            (attempt["budget_run_id"],),
        ).fetchone()
        if (work is None or work["revision_id"] != attempt["revision_id"]
                or revision is None or revision["task_id"] != task_id
                or revision["status"] != "current"
                or budget is None or budget["task_id"] != task_id or budget["status"] != "active"):
            raise HarnessConflict("interrupted Attempt Revision or active BudgetRun changed")
        result = _finish_attempt_in_transaction(
            connection,
            attempt=attempt,
            task=task,
            outcome="interrupted",
            active_time_seconds=active_time_seconds,
            usage=usage,
            usage_complete=usage_complete,
            terminal=terminal,
            task_status="blocked",
            now=_now(),
            advance_epoch=True,
        )
        before_commit()
        return result | {"created": True}


def _finish_attempt_in_transaction(
    connection: sqlite3.Connection,
    *,
    attempt: sqlite3.Row,
    task: sqlite3.Row,
    outcome: str,
    active_time_seconds: float,
    usage: dict[str, Any] | None,
    usage_complete: bool,
    terminal: dict[str, Any] | None,
    task_status: str,
    now: str,
    advance_epoch: bool = False,
) -> dict[str, Any]:
    """Share one Attempt settlement transaction with explicit crash reconciliation."""
    attempt_id = str(attempt["attempt_id"])
    work = connection.execute(
        "SELECT * FROM harness_work_items WHERE work_item_id=?",
        (attempt["work_item_id"],),
    ).fetchone()
    budget = connection.execute(
        "SELECT * FROM harness_budget_runs WHERE budget_run_id=?",
        (attempt["budget_run_id"],),
    ).fetchone()
    assert work is not None and budget is not None
    outline_delivered = False
    if (outcome == "succeeded" and work["work_key"] == "outline_compose"
            and work["status"] == "awaiting_review"):
        from app.core.harness_outline_store import delivery

        delivery(connection, work, settling_attempt_id=attempt_id)
        outline_delivered = True
    if outcome == "succeeded" and work["status"] != "accepted" and not outline_delivered:
        reason = (
            "candidate_artifact_missing"
            if work["status"] == "running"
            else "candidate_not_accepted"
        )
        outcome = "blocked"
        terminal = terminal or {"reason_code": reason}
        connection.execute(
            "UPDATE harness_work_items SET status='blocked',block_reason=?,"
            "updated_at=? WHERE work_item_id=?",
            (reason, now, work["work_item_id"]),
        )
        task_status = "blocked"
    elif outcome == "succeeded":
        _verify_work_item_artifact(work)
        revision = _revision_record(connection, str(work["revision_id"]))
        controls = revision["manifest"].get("execution_policy") or {}
        if (revision["manifest"].get("artifact_type") == "system_outline"
                and work["work_key"] == "outline_review"
                and work["status"] == "accepted"):
            # Independent review is the last executable outline stage.  Keep
            # the Task at a human decision boundary; outline_preview remains
            # a persisted identity for the dedicated preview protocol and is
            # never dispatched as a worker Attempt.
            task_status = "awaiting_user"
        paused_before = any(
            (json.loads(row["terminal_json"]) or {}).get("stop_code")
            == "first_section_accepted_pause"
            for row in connection.execute(
                "SELECT terminal_json FROM harness_attempts "
                "WHERE revision_id=? AND terminal_json IS NOT NULL",
                (work["revision_id"],)).fetchall())
        if (work["kind"] == "section"
                and controls.get("pause_after_first_accepted_section") is True
                and not paused_before):
            # Acceptance is durable, the root span has closed, and no next
            # Attempt can claim before this transaction releases the owner.
            task_status = "awaiting_user"
            terminal = {**(terminal or {}), "stop_code": "first_section_accepted_pause",
                "pause": {"work_item_id": work["work_item_id"],
                    "accepted_hash": work["accepted_hash"],
                    "gate_report_hash": work["gate_report_hash"],
                    "review_report_hash": work["review_report_hash"],
                    "execution_policy_hash": digest(controls),
                    "budget_run_id": attempt["budget_run_id"],
                    "ledger_position": (usage or {}).get("ledger_position"),
                    "paused_at": now}}
        if work["kind"] == "publication_preview":
            # The worker still owns the Attempt while this transaction is
            # finishing.  Only promote the Task when the complete graph
            # is already accepted; otherwise it remains runnable and the
            # explicit preview gate can report the precise missing item.
            try:
                _preview_work_item(
                    connection,
                    task=task,
                    revision_id=str(work["revision_id"]),
                )
            except (HarnessConflict, HarnessValidationError):
                pass
            else:
                task_status = "ready_to_preview"
    elif outcome != "succeeded" and work["status"] == "running":
        connection.execute(
            "UPDATE harness_work_items SET status='retry_wait',block_reason=?,updated_at=? "
            "WHERE work_item_id=?",
            (f"attempt_{outcome}", now, work["work_item_id"]),
        )
    updated_attempt = connection.execute(
        "UPDATE harness_attempts SET status=?,ended_at=?,usage_json=?,usage_complete=?,"
        "active_time_seconds=?,terminal_json=? WHERE attempt_id=? AND status='running'",
        (
            outcome,
            now,
            None if usage is None else _json(usage),
            int(usage_complete),
            active_time_seconds,
            None if terminal is None else _json(terminal),
            attempt_id,
        ),
    )
    if updated_attempt.rowcount != 1:
        raise HarnessConflict("Attempt changed while settling its terminal state")
    used = json.loads(budget["used_json"])
    used["active_time_seconds"] = (
        float(used.get("active_time_seconds", 0)) + active_time_seconds
    )
    used["worker_attempts"] = int(used.get("worker_attempts", 0)) + 1
    if not usage_complete:
        used["usage_unknown_worker_attempts"] = (
            int(used.get("usage_unknown_worker_attempts", 0)) + 1
        )
    task_usage = json.loads(task["usage_json"])
    task_usage["active_time_seconds"] = (
        float(task_usage.get("active_time_seconds", 0)) + active_time_seconds
    )
    task_usage["worker_attempts"] = int(task_usage.get("worker_attempts", 0)) + 1
    if not usage_complete:
        task_usage["usage_unknown_worker_attempts"] = (
            int(task_usage.get("usage_unknown_worker_attempts", 0)) + 1
        )
    updated_budget = connection.execute(
        "UPDATE harness_budget_runs SET used_json=? WHERE budget_run_id=?",
        (_json(used), attempt["budget_run_id"]),
    )
    if updated_budget.rowcount != 1:
        raise HarnessConflict("BudgetRun changed while settling its Attempt")
    updated_task = connection.execute(
        "UPDATE harness_tasks SET owner_epoch=owner_epoch+?,owner_attempt_id=NULL,"
        "status=?,usage_json=?,updated_at=? "
        "WHERE task_id=? AND owner_attempt_id=? AND owner_epoch=?",
        (
            int(advance_epoch),
            task_status,
            _json(task_usage),
            now,
            task["task_id"],
            attempt_id,
            attempt["owner_epoch"],
        ),
    )
    if updated_task.rowcount != 1:
        raise HarnessConflict("Task changed while settling its current Attempt")
    row = connection.execute(
        "SELECT * FROM harness_attempts WHERE attempt_id=?", (attempt_id,)
    ).fetchone()
    assert row is not None
    return _attempt_record(row)


def revoke_current_owner(
    *, task_id: str, attempt_id: str, expected_owner_epoch: int,
) -> dict[str, Any]:
    """Cancel an active worker by advancing the epoch; unresolved usage stays unknown."""
    now = _now()
    with _Transaction() as connection:
        return _revoke_current_owner_in_transaction(
            connection,
            task_id=task_id,
            attempt_id=attempt_id,
            expected_owner_epoch=expected_owner_epoch,
            now=now,
        )


def cancel_harness_task(
    *, task_id: str, expected_revision_id: str, expected_owner_epoch: int,
) -> dict[str, Any]:
    """Cancel the current Task with or without an owner, retaining unknown usage."""
    _require_nonempty(task_id, "task_id")
    _require_nonempty(expected_revision_id, "expected_revision_id")
    if type(expected_owner_epoch) is not int or expected_owner_epoch < 0:
        raise HarnessValidationError("expected_owner_epoch must be a non-negative integer")
    now = _now()
    with _Transaction() as connection:
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,),
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        if task["current_revision_id"] != expected_revision_id:
            raise HarnessConflict("current Revision changed before Task cancellation")
        if (task["status"] == "cancelled" and task["owner_attempt_id"] is None
                and task["owner_epoch"] == expected_owner_epoch + 1):
            return _record_task(connection, task_id) | {"created": False}
        harness_archive.require_live(connection, task_id)
        if task["status"] in ("cancelled", "delivered"):
            raise HarnessConflict("Task is already terminal and cannot be cancelled")
        if task["owner_epoch"] != expected_owner_epoch:
            raise HarnessConflict("Task owner epoch changed before cancellation")
        if task["owner_attempt_id"] is not None:
            _revoke_current_owner_in_transaction(
                connection,
                task_id=task_id,
                attempt_id=str(task["owner_attempt_id"]),
                expected_owner_epoch=expected_owner_epoch,
                now=now,
            )
        else:
            connection.execute(
                "UPDATE harness_budget_runs SET status='closed' "
                "WHERE task_id=? AND status='active'", (task_id,),
            )
            updated = connection.execute(
                "UPDATE harness_tasks SET owner_epoch=owner_epoch+1,status='cancelled',"
                "updated_at=? WHERE task_id=? AND current_revision_id=? "
                "AND owner_epoch=? AND owner_attempt_id IS NULL",
                (now, task_id, expected_revision_id, expected_owner_epoch),
            )
            if updated.rowcount != 1:
                raise HarnessConflict("Task cancellation lost its compare-and-swap")
        return _record_task(connection, task_id) | {"created": True}


def _revoke_current_owner_in_transaction(
    connection: sqlite3.Connection,
    *,
    task_id: str,
    attempt_id: str,
    expected_owner_epoch: int,
    now: str,
) -> dict[str, Any]:
    """Use the existing cancellation semantics inside a caller's owner CAS transaction."""
    terminal = {
        "stop_code": "user_cancelled",
        "usage_integrity": "unknown",
    }
    unknown_usage = {
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_input_tokens": None,
        "cache_creation_input_tokens": None,
    }
    task = connection.execute(
        "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)
    ).fetchone()
    if task is None:
        raise HarnessNotFound("Harness Task not found")
    attempt = connection.execute(
        "SELECT * FROM harness_attempts WHERE attempt_id=? AND task_id=?",
        (attempt_id, task_id),
    ).fetchone()
    if attempt is None:
        raise HarnessNotFound("Harness Attempt not found")
    if (
        task["status"] == "cancelled"
        and task["owner_attempt_id"] is None
        and attempt["status"] == "cancelled"
    ):
        return _attempt_record(attempt) | {"created": False}
    if (
        task["owner_attempt_id"] != attempt_id
        or attempt["status"] != "running"
        or int(task["owner_epoch"]) != expected_owner_epoch
        or int(attempt["owner_epoch"]) != expected_owner_epoch
    ):
        raise HarnessOwnerLost("Attempt no longer owns the current Task epoch")
    work = connection.execute(
        "SELECT * FROM harness_work_items WHERE work_item_id=?",
        (attempt["work_item_id"],),
    ).fetchone()
    budget = connection.execute(
        "SELECT * FROM harness_budget_runs WHERE budget_run_id=?",
        (attempt["budget_run_id"],),
    ).fetchone()
    assert work is not None and budget is not None
    if work["status"] == "running":
        connection.execute(
            "UPDATE harness_work_items SET status='retry_wait',"
            "block_reason='attempt_cancelled',updated_at=? WHERE work_item_id=?",
            (now, work["work_item_id"]),
        )
    updated_attempt = connection.execute(
        "UPDATE harness_attempts SET status='cancelled',ended_at=?,usage_json=?,"
        "usage_complete=0,active_time_seconds=NULL,terminal_json=? "
        "WHERE attempt_id=? AND status='running'",
        (now, _json(unknown_usage), _json(terminal), attempt_id),
    )
    if updated_attempt.rowcount != 1:
        raise HarnessConflict("Attempt changed while revoking its owner")
    used = json.loads(budget["used_json"])
    used["worker_attempts"] = int(used.get("worker_attempts", 0)) + 1
    used["usage_unknown_worker_attempts"] = (
        int(used.get("usage_unknown_worker_attempts", 0)) + 1
    )
    task_usage = json.loads(task["usage_json"])
    task_usage["worker_attempts"] = int(task_usage.get("worker_attempts", 0)) + 1
    task_usage["usage_unknown_worker_attempts"] = (
        int(task_usage.get("usage_unknown_worker_attempts", 0)) + 1
    )
    updated_budget = connection.execute(
        "UPDATE harness_budget_runs SET status='closed',used_json=? "
        "WHERE budget_run_id=? AND status='active'",
        (_json(used), attempt["budget_run_id"]),
    )
    if updated_budget.rowcount != 1:
        raise HarnessConflict("active BudgetRun changed while revoking its owner")
    updated_task = connection.execute(
        "UPDATE harness_tasks SET owner_epoch=owner_epoch+1,owner_attempt_id=NULL,"
        "status='cancelled',usage_json=?,updated_at=? "
        "WHERE task_id=? AND owner_attempt_id=? AND owner_epoch=?",
        (_json(task_usage), now, task_id, attempt_id, expected_owner_epoch),
    )
    if updated_task.rowcount != 1:
        raise HarnessConflict("Task changed while revoking its owner")
    row = connection.execute(
        "SELECT * FROM harness_attempts WHERE attempt_id=?", (attempt_id,)
    ).fetchone()
    assert row is not None
    return _attempt_record(row) | {"created": True}


def record_unmapped_legacy_ref(*, ref_type: str, external_id: str, note: str) -> dict[str, Any]:
    """Record unknown history for inspection without guessing a Task mapping."""
    if ref_type not in _LEGACY_REF_TYPES:
        raise HarnessValidationError("unsupported legacy reference type")
    _require_nonempty(external_id, "external_id")
    _require_nonempty(note, "note")
    now = _now()
    with _Transaction() as connection:
        existing = connection.execute(
            "SELECT * FROM harness_legacy_refs WHERE ref_type=? AND external_id=?",
            (ref_type, external_id),
        ).fetchone()
        if existing:
            if existing["mapping_state"] == "inspect_required" and existing["note"] == note:
                return dict(existing) | {"created": False}
            raise HarnessConflict("legacy reference already has a different explicit mapping")
        cursor = connection.execute(
            "INSERT INTO harness_legacy_refs("
            "task_id,ref_type,external_id,mapping_state,note,created_at) "
            "VALUES(NULL,?,?, 'inspect_required',?,?)",
            (ref_type, external_id, note, now),
        )
        row = connection.execute(
            "SELECT * FROM harness_legacy_refs WHERE ref_id=?",
            (cursor.lastrowid,),
        ).fetchone()
        assert row is not None
        return dict(row) | {"created": True}


def map_legacy_ref(
    *, task_id: str, ref_type: str, external_id: str, note: str,
) -> dict[str, Any]:
    """Append an explicit, idempotent mapping for a later action/binding/trace version."""
    if ref_type not in _LEGACY_REF_TYPES:
        raise HarnessValidationError("unsupported legacy reference type")
    for value, label in ((task_id, "task_id"), (external_id, "external_id"), (note, "note")):
        _require_nonempty(value, label)
    now = _now()
    with _Transaction() as connection:
        if connection.execute(
            "SELECT 1 FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone() is None:
            raise HarnessNotFound("Harness Task not found")
        existing = connection.execute(
            "SELECT * FROM harness_legacy_refs WHERE ref_type=? AND external_id=?",
            (ref_type, external_id),
        ).fetchone()
        if existing:
            if existing["task_id"] == task_id and existing["mapping_state"] == "mapped":
                if existing["note"] != note:
                    raise HarnessConflict(
                        "legacy reference is already mapped with a different note"
                    )
                return dict(existing) | {"created": False}
            raise HarnessConflict(
                "legacy reference already has another mapping or inspection state"
            )
        harness_archive.require_live(connection, task_id)
        cursor = connection.execute(
            "INSERT INTO harness_legacy_refs("
            "task_id,ref_type,external_id,mapping_state,note,created_at) "
            "VALUES(?,?,?,'mapped',?,?)",
            (task_id, ref_type, external_id, note, now),
        )
        row = connection.execute(
            "SELECT * FROM harness_legacy_refs WHERE ref_id=?", (cursor.lastrowid,)
        ).fetchone()
        assert row is not None
        return dict(row) | {"created": True}


def get_task(task_id: str) -> dict[str, Any]:
    with _read_connection() as connection:
        return _record_task(connection, task_id)


def list_tasks(limit: int = 100) -> list[dict[str, Any]]:
    """Bounded read-only discovery; an uninitialized index is an empty list.

    HTTP reads must not initialize or migrate an existing classroom database.
    """
    if type(limit) is not int or not 1 <= limit <= 200:
        raise HarnessValidationError("Task list limit must be between 1 and 200")
    if not _DB.exists():
        return []
    try:
        with _read_connection() as connection:
            rows = connection.execute(
                "SELECT t.*,r.revision_no,r.manifest_json FROM harness_tasks t "
                "JOIN harness_revisions r ON r.revision_id=t.current_revision_id "
                "WHERE NOT EXISTS (SELECT 1 FROM harness_task_archives a "
                "WHERE a.task_id=t.task_id) "
                "ORDER BY t.updated_at DESC,t.task_id LIMIT ?", (limit,),
            ).fetchall()
            revision_ids = [row["current_revision_id"] for row in rows]
            decision_rows = connection.execute(
                "SELECT d.*,c.candidate_hash AS compose_candidate_hash,"
                "v.accepted_hash AS review_accepted_hash "
                "FROM harness_outline_preview_decisions d "
                "LEFT JOIN harness_work_items c ON c.revision_id=d.revision_id "
                "AND c.work_key='outline_compose' "
                "LEFT JOIN harness_work_items v ON v.revision_id=d.revision_id "
                "AND v.work_key='outline_review' "
                f"WHERE d.revision_id IN ({','.join('?' for _ in revision_ids)}) "
                "AND d.rowid=(SELECT MAX(latest.rowid) "
                "FROM harness_outline_preview_decisions latest "
                "WHERE latest.task_id=d.task_id AND latest.revision_id=d.revision_id)",
                revision_ids,
            ).fetchall() if revision_ids else []
            decisions = {(row["task_id"], row["revision_id"]): _matching_outline_decision(
                row, row["compose_candidate_hash"], row["review_accepted_hash"],
            ) for row in decision_rows}
            tasks: list[dict[str, Any]] = []
            for row in rows:
                manifest = json.loads(row["manifest_json"])
                decision = decisions.get((row["task_id"], row["current_revision_id"]))
                tasks.append(dict(row) | {
                    "contract": json.loads(row["contract_json"]),
                    "artifact_type": manifest.get("artifact_type", "course"),
                    "outline_decision_status": decision["status"] if decision else None,
                })
            return tasks
    except HarnessNotFound:
        return []


def list_budget_runs(task_id: str) -> list[dict[str, Any]]:
    """Return prior authorizations without changing the active BudgetRun."""
    with _read_connection() as connection:
        _record_task(connection, task_id)
        rows = connection.execute(
            "SELECT * FROM harness_budget_runs WHERE task_id=? ORDER BY ordinal", (task_id,),
        ).fetchall()
        return [_budget_record(row) for row in rows]


@task_policy
def read_preview_candidate(task_id: str) -> tuple[dict[str, Any], bytes]:
    """Read the exact working candidate, separately from the confirmed course.

    Reuse the existing whole-graph Gate inside a read-only transaction. No GET
    promotes state or creates publication copies.
    """
    with _read_connection() as connection:
        connection.execute("BEGIN")
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,),
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        if task["status"] not in ("ready_to_preview", "awaiting_user", "delivered"):
            raise HarnessConflict("Task has no previewable candidate")
        if task["owner_attempt_id"] is not None:
            raise HarnessConflict("Task still has an active owner")
        preview = _preview_work_item(
            connection, task=task, revision_id=task["current_revision_id"],
        )
        raw = _verify_artifact(preview["accepted_ref"], preview["accepted_hash"])
        return {"revision_id": task["current_revision_id"], "owner_epoch": task["owner_epoch"],
                "candidate_hash": preview["accepted_hash"]}, raw


def get_current_revision(task_id: str) -> dict[str, Any]:
    with _read_connection() as connection:
        task = connection.execute(
            "SELECT current_revision_id FROM harness_tasks WHERE task_id=?",
            (task_id,),
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        return _revision_record(connection, task["current_revision_id"])


def get_active_revision(task_id: str) -> dict[str, Any] | None:
    """Return the last user-confirmed Revision, independent of the working one."""
    with _read_connection() as connection:
        task = connection.execute(
            "SELECT active_revision_id FROM harness_tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        revision_id = task["active_revision_id"]
        if revision_id is None:
            return None
        revision = _revision_record(connection, str(revision_id))
        if revision["task_id"] != task_id:
            raise HarnessValidationError("active Revision does not belong to the Task")
        return revision


@contextmanager
def _active_read_connection() -> Iterator[sqlite3.Connection | None]:
    """Inspect optional legacy environments without creating a database or schema."""
    if not _DB.is_file():
        yield None
        return
    connection = sqlite3.connect(f"{_DB.as_uri()}?mode=ro", timeout=10, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("BEGIN")
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'harness_*'",
        ).fetchall()
        if not tables:
            yield None
            return
        try:
            _require_schema(connection)
        except HarnessNotFound as error:
            raise HarnessValidationError("identified Harness schema is incomplete") from error
        yield connection
    except sqlite3.Error as error:
        raise HarnessValidationError("Harness active course index cannot be read") from error
    finally:
        connection.close()


def _read_active_preview_candidate(
    connection: sqlite3.Connection, task: sqlite3.Row,
) -> tuple[dict[str, Any], bytes]:
    """Resolve the confirmed snapshot, independently of the mutable working graph."""
    revision_id = task["active_revision_id"]
    if revision_id is None:
        raise HarnessConflict("Harness Task has no confirmed active Revision")
    revision = connection.execute(
        "SELECT * FROM harness_revisions WHERE revision_id=?", (revision_id,),
    ).fetchone()
    if revision is None or revision["task_id"] != task["task_id"]:
        raise HarnessValidationError("active Revision does not belong to the Task")
    try:
        manifest = json.loads(revision["manifest_json"])
        contract = LearningContract.model_validate(manifest["contract"])
        require_approved_contract(contract)
        contract_hash = contract_digest(contract)
        if (digest(manifest) != revision["manifest_hash"]
                or revision["contract_hash"] != contract_hash
                or manifest != _revision_manifest(contract, contract_hash,
                    review_policy=manifest.get("prep_review_retry_policy"),
                    research_format_policy=manifest.get("research_format_policy"),
                    resource_policy=manifest.get("resource_policy"),
                    execution_policy=manifest.get("execution_policy"),
                    artifact_type=manifest.get("artifact_type", "course"),
                    outline_intent=manifest.get("outline_intent"),
                    model_policy=manifest.get("model_policy"),
                    outline_course_handoff=manifest.get("outline_course_handoff"))
                or contract.contract_id != task["contract_id"]
                or revision["status"] not in ("current", "superseded")):
            raise ValueError("active Revision manifest changed")
    except (KeyError, TypeError, ValueError) as error:
        raise HarnessValidationError("active Revision contract or manifest is invalid") from error
    previews = connection.execute(
        "SELECT * FROM harness_work_items WHERE revision_id=? AND kind='publication_preview'",
        (revision_id,),
    ).fetchall()
    if len(previews) != 1:
        raise HarnessValidationError("active Revision must have exactly one publication preview")
    preview = previews[0]
    if (preview["status"] != "accepted" or preview["gate_passed"] != 1
            or preview["semantic_verdict"] != "supported"
            or preview["accepted_ref"] != preview["candidate_ref"]
            or preview["accepted_hash"] != preview["candidate_hash"]
            or not isinstance(preview["accepted_ref"], str)
            or not all(_is_sha256(preview[key]) for key in (
                "candidate_hash", "accepted_hash", "gate_report_hash", "review_report_hash"))):
        raise HarnessValidationError("active preview candidate or admission binding is invalid")
    decisions = connection.execute(
        "SELECT * FROM harness_preview_decisions WHERE revision_id=? AND decision='confirmed'",
        (revision_id,),
    ).fetchall()
    if not decisions:
        raise HarnessConflict("active Revision lacks its exact user confirmation")
    confirmations = [
        decision for decision in decisions
        if decision["created_at"] == task["active_revision_confirmed_at"]
    ]
    if len(confirmations) != 1:
        raise HarnessValidationError("active preview user confirmation binding is invalid")
    decision = confirmations[0]
    request = _preview_decision_request(
        revision_id=str(revision_id), work_item_id=str(preview["work_item_id"]),
        candidate_hash=str(preview["candidate_hash"]), decision="confirmed",
        decided_by=str(decision["decided_by"]), reason=decision["reason"])
    if (decision["task_id"] != task["task_id"]
            or decision["work_item_id"] != preview["work_item_id"]
            or decision["candidate_hash"] != preview["candidate_hash"]
            or (decision["reason"] is not None and not str(decision["reason"]).strip())
            or not str(decision["decided_by"]).strip()
            or decision["request_hash"] != digest(request)
            or not decision["created_at"]
            or task["active_revision_confirmed_at"] != decision["created_at"]):
        raise HarnessValidationError("active preview user confirmation binding is invalid")
    # Confirmation binds WorkItem + exact SHA; its candidate reference is immutable
    # after acceptance. Read once so every downstream consumer shares these bytes.
    raw = _verify_artifact(preview["accepted_ref"], preview["accepted_hash"])
    revision_record = dict(revision)
    revision_record["manifest"] = manifest
    revision_record.pop("manifest_json")
    selection = {
        "task_id": task["task_id"], "revision_id": revision_id,
        "work_item_id": preview["work_item_id"],
        "artifact_ref": preview["accepted_ref"], "artifact_hash": preview["accepted_hash"],
        "candidate_ref": preview["candidate_ref"], "candidate_hash": preview["candidate_hash"],
        "contract_hash": contract_hash, "gate_report_hash": preview["gate_report_hash"],
        "review_report_hash": preview["review_report_hash"],
        "decision_id": decision["decision_id"], "confirmed_at": decision["created_at"],
        "confirmed_by": decision["decided_by"], "revision": revision_record,
    }
    return selection, raw


def read_active_preview_candidate(task_id: str) -> tuple[dict[str, Any], bytes] | None:
    """Read one confirmed active artifact; None only denotes an absent Harness index."""
    with _active_read_connection() as connection:
        if connection is None:
            return None
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,),
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        return _read_active_preview_candidate(connection, task)


def read_confirmed_course_by_revision(
    revision_id: str,
) -> tuple[dict[str, Any], bytes] | None:
    """Return None only for unknown legacy IDs; identified Harness errors never fall back."""
    with _active_read_connection() as connection:
        if connection is None:
            return None
        revision = connection.execute(
            "SELECT task_id FROM harness_revisions WHERE revision_id=?", (revision_id,),
        ).fetchone()
        if revision is None:
            return None
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (revision["task_id"],),
        ).fetchone()
        if task is None:
            raise HarnessValidationError("identified Harness Revision has no owning Task")
        if task["active_revision_id"] != revision_id:
            raise HarnessConflict("identified Harness Revision is not the confirmed active course")
        return _read_active_preview_candidate(connection, task)


def list_active_preview_candidates() -> list[tuple[dict[str, Any], bytes]]:
    """List confirmed active artifacts in one read transaction; never omit corrupt entries."""
    with _active_read_connection() as connection:
        if connection is None:
            return []
        tasks = connection.execute(
            "SELECT * FROM harness_tasks WHERE active_revision_id IS NOT NULL ORDER BY task_id",
        ).fetchall()
        return [_read_active_preview_candidate(connection, task) for task in tasks]


def get_attempt(attempt_id: str) -> dict[str, Any]:
    with _read_connection() as connection:
        row = connection.execute(
            "SELECT * FROM harness_attempts WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
        if row is None:
            raise HarnessNotFound("Harness Attempt not found")
        return _attempt_record(row)


def _outline_decision_record(row: sqlite3.Row) -> dict[str, Any]:
    preview = json.loads(row["preview_json"])
    return {
        "decision_id": row["decision_id"],
        "status": row["decision"],
        "revision_id": row["revision_id"],
        "preview_hash": row["preview_hash"],
        "candidate_hash": preview["candidate_hash"],
        "decided_at": row["created_at"],
        "feedback": json.loads(row["feedback_json"]) if row["feedback_json"] else None,
    }


def _current_outline_decision(
    connection: sqlite3.Connection, task_id: str, revision_id: str,
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT d.* FROM harness_outline_preview_decisions d "
        "WHERE d.task_id=? AND d.revision_id=? ORDER BY d.rowid DESC LIMIT 1",
        (task_id, revision_id),
    ).fetchone()
    if row is None:
        return None
    works = {row["work_key"]: row for row in connection.execute(
        "SELECT work_key,candidate_hash,accepted_hash FROM harness_work_items "
        "WHERE revision_id=? AND work_key IN ('outline_compose','outline_review')",
        (revision_id,),
    ).fetchall()}
    compose, review = works.get("outline_compose"), works.get("outline_review")
    return _matching_outline_decision(
        row, compose["candidate_hash"] if compose else None,
        review["accepted_hash"] if review else None,
    )


def _matching_outline_decision(
    row: sqlite3.Row, candidate_hash: str | None, review_report_hash: str | None,
) -> dict[str, Any] | None:
    from app.services.system_outline_contracts import mapping_rules_hash

    preview = json.loads(row["preview_json"])
    result = _outline_decision_record(row)
    if (candidate_hash is None or candidate_hash != result["candidate_hash"]
            or preview.get("_mapping_rules_hash") != mapping_rules_hash()
            or result["status"] == "confirmed"
            and review_report_hash != preview["review_report_hash"]):
        return None
    return result


def _outline_repair_handoff(
    connection: sqlite3.Connection, *, task_id: str, revision: dict[str, Any],
    preview: dict[str, Any], decision_id: str, request_hash: str, feedback: dict[str, Any],
) -> dict[str, Any]:
    """Bind a real rejection to existing immutable author/reviewer checkpoints."""
    from app.services.system_outline import policy_hash

    budget = _active_budget(connection, task_id)
    if budget is None:
        raise HarnessConflict("outline repair requires the Task's active BudgetRun")
    checkpoints: dict[str, Any] = {}
    works = {row["work_key"]: row for row in connection.execute(
        "SELECT * FROM harness_work_items WHERE revision_id=? "
        "AND work_key IN ('outline_compose','outline_review')",
        (revision["revision_id"],),
    ).fetchall()}
    for role in ("outline_compose", "outline_review"):
        work = works.get(role)
        checkpoint = connection.execute(
            "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
            "ORDER BY checkpoint_id DESC LIMIT 1",
            (work["work_item_id"],),
        ).fetchone() if work is not None else None
        if work is None or checkpoint is None:
            raise HarnessConflict(f"{role} has no existing checkpoint for user repair")
        envelope = _verified_checkpoint(connection, checkpoint, work)
        binding = envelope["binding"]
        if (binding["budget_run_id"] != budget["budget_run_id"]
                or envelope["state"].get("outline_hash") != preview["outline_hash"]):
            raise HarnessValidationError("outline rejection checkpoint source changed")
        checkpoints[role] = {
            "work_item_id": work["work_item_id"],
            "input_fingerprint": work["input_fingerprint"],
            "checkpoint_id": checkpoint["checkpoint_id"],
            "artifact_ref": checkpoint["artifact_ref"],
            "artifact_hash": checkpoint["artifact_hash"],
            "from_policy_hash": binding["policy_hash"],
            "state_hash": digest(envelope["state"]),
            "context_hash": digest(envelope["context"]),
        }
    return {
        "schema_version": 1, "kind": "system_outline_user_feedback_repair",
        "task_id": task_id, "revision_id": revision["revision_id"],
        "budget_run_id": budget["budget_run_id"], "manifest_hash": revision["manifest_hash"],
        "decision_id": decision_id, "request_hash": request_hash,
        "feedback_hash": digest(feedback), "preview_hash": preview["preview_hash"],
        "candidate_hash": preview["candidate_hash"],
        "candidate_ref": works["outline_compose"]["accepted_ref"],
        "review_report_hash": preview["review_report_hash"],
        "review_report_ref": works["outline_review"]["accepted_ref"],
        "to_policy_hash": policy_hash(), "checkpoints": checkpoints,
    }


def read_system_outline_repair_handoff(
    task_id: str, work_item_id: str, *, decision_id: str | None = None,
) -> dict[str, Any] | None:
    """Verify a rejection root independently of mutable candidates or later acceptance."""
    with _read_connection() as connection:
        connection.execute("BEGIN")
        task = _record_task(connection, task_id)
        parameters: tuple[Any, ...] = (task_id, task["current_revision_id"])
        query = (
            "SELECT * FROM harness_outline_preview_decisions WHERE task_id=? "
            "AND revision_id=? AND decision='rejected'"
        )
        if decision_id is not None:
            query += " AND decision_id=?"
            parameters += (decision_id,)
        row = connection.execute(query + " ORDER BY rowid DESC LIMIT 1", parameters).fetchone()
        if row is None:
            return None
        preview = json.loads(row["preview_json"])
        receipt = preview.get("_repair_handoff")
        if receipt is None:
            return None
        revision = _revision_record(connection, str(task["current_revision_id"]))
        budget = task["active_budget_run"]
        feedback = json.loads(row["feedback_json"]) if row["feedback_json"] else None
        if not isinstance(receipt, dict) or not isinstance(feedback, dict):
            raise HarnessValidationError("outline user repair receipt is incomplete")
        expected = {
            "schema_version": 1, "kind": "system_outline_user_feedback_repair",
            "task_id": task_id, "revision_id": revision["revision_id"],
            "manifest_hash": revision["manifest_hash"], "decision_id": row["decision_id"],
            "request_hash": row["request_hash"], "feedback_hash": digest(feedback),
            "preview_hash": row["preview_hash"], "candidate_hash": preview["candidate_hash"],
            "review_report_hash": preview["review_report_hash"],
        }
        request = {
            "revision_id": row["revision_id"], "owner_epoch": preview["owner_epoch"],
            "preview_hash": row["preview_hash"], "decision": "rejected",
            "decided_by": row["decided_by"], "reason": row["reason"], "feedback": feedback,
        }
        if (revision["manifest"].get("artifact_type") != "system_outline"
                or digest(revision["manifest"]) != revision["manifest_hash"]
                or budget is None or receipt.get("budget_run_id") != budget["budget_run_id"]
                or any(receipt.get(key) != value for key, value in expected.items())
                or digest(request) != row["request_hash"]
                or not _is_sha256(receipt.get("to_policy_hash"))):
            raise HarnessValidationError("outline user repair receipt identity changed")
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=? AND revision_id=?",
            (work_item_id, revision["revision_id"]),
        ).fetchone()
        if work is None or work["work_key"] not in {"outline_compose", "outline_review"}:
            raise HarnessValidationError("outline user repair WorkItem is not a repair role")
        roots = receipt.get("checkpoints")
        root = roots.get(work["work_key"]) if isinstance(roots, dict) else None
        if not isinstance(root, dict):
            raise HarnessValidationError("outline user repair checkpoint binding is missing")
        checkpoint = connection.execute(
            "SELECT * FROM harness_checkpoints WHERE checkpoint_id=? AND work_item_id=?",
            (root.get("checkpoint_id"), work_item_id),
        ).fetchone()
        if (checkpoint is None or root.get("work_item_id") != work_item_id
                or root.get("input_fingerprint") != work["input_fingerprint"]
                or any(root.get(key) != checkpoint[key]
                       for key in ("artifact_ref", "artifact_hash", "input_fingerprint"))):
            raise HarnessValidationError("outline user repair root checkpoint identity changed")
        envelope = _verified_checkpoint(connection, checkpoint, work)
        binding, context, state = (envelope[key] for key in ("binding", "context", "state"))
        candidate = json.loads(_verify_artifact(
            receipt["candidate_ref"], receipt["candidate_hash"],
        ))
        report = json.loads(_verify_artifact(
            receipt["review_report_ref"], receipt["review_report_hash"],
        ))
        from app.services.harness_outline_research import requirements

        _validate_outline_user_feedback(
            feedback, candidate["outline"], requirements(revision["manifest"]["outline_intent"]),
        )
        preview_work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=? AND revision_id=? "
            "AND work_key='outline_preview'", (row["work_item_id"], revision["revision_id"]),
        ).fetchone()
        preview_identity = {
            "task_id": task_id, "revision_id": revision["revision_id"],
            "work_item_id": row["work_item_id"],
            "input_fingerprint": preview_work["input_fingerprint"] if preview_work else None,
            "intent_hash": digest(revision["manifest"]["outline_intent"]),
            "candidate_hash": preview["candidate_hash"], "outline_hash": preview["outline_hash"],
            "review_report_hash": preview["review_report_hash"],
            "contract_mapping_hash": preview["contract_mapping_hash"],
        }
        if (preview_work is None or digest(preview_identity) != row["preview_hash"]
                or binding["budget_run_id"] != receipt["budget_run_id"]
                or binding["policy_hash"] != root.get("from_policy_hash")
                or digest(state) != root.get("state_hash")
                or digest(context) != root.get("context_hash")
                or state.get("outline_hash") != preview["outline_hash"]
                or digest(candidate["outline"]) != preview["outline_hash"]
                or candidate["inputs"] != context["inputs"]
                or report.get("candidate_hash") != receipt["candidate_hash"]
                or report.get("input_hash") != digest(candidate["inputs"])):
            raise HarnessValidationError("outline user repair original bytes or input changed")
        supplement = connection.execute(
            "SELECT * FROM harness_outline_feedback_supplements WHERE decision_id=?",
            (row["decision_id"],),
        ).fetchone()
        target_policy, receipt_hash = receipt["to_policy_hash"], digest(dict(row))
        if supplement is not None:
            request = json.loads(supplement["request_json"])
            if (supplement["original_receipt_hash"] != receipt_hash
                    or digest(request) != supplement["request_hash"]
                    or request["expected_revision_id"] != revision["revision_id"]
                    or request["decision_id"] != row["decision_id"]
                    or request["expected_candidate_hash"] != receipt["candidate_hash"]
                    or supplement["task_id"] != task_id
                    or supplement["revision_id"] != revision["revision_id"]
                    or not _is_sha256(request["expected_policy_hash"])):
                raise HarnessValidationError("outline supplement binding changed")
            target_policy = request["expected_policy_hash"]
            receipt_hash = digest({"decision": dict(row), "supplement": dict(supplement)})
        return {
            "task_id": task_id, "revision_id": revision["revision_id"],
            "work_item_id": work_item_id, "budget_run_id": receipt["budget_run_id"],
            "input_fingerprint": work["input_fingerprint"],
            "manifest_hash": receipt["manifest_hash"],
            "from_checkpoint": {key: root[key] for key in (
                "checkpoint_id", "artifact_ref", "artifact_hash",
            )},
            "from_policy_hash": root["from_policy_hash"],
            "to_policy_hash": target_policy,
            "state_hash": root["state_hash"], "context_hash": root["context_hash"],
            "decision_id": row["decision_id"], "receipt_hash": receipt_hash,
            "candidate_hash": receipt["candidate_hash"], "preview_hash": row["preview_hash"],
        }


def read_system_outline_feedback(
    task_id: str, *, include_resolved: bool = False,
) -> dict[str, Any] | None:
    """Read named user feedback without creating model findings or checkpoints."""
    with _read_connection() as connection:
        task = _record_task(connection, task_id)
        row = connection.execute(
            "SELECT * FROM harness_outline_preview_decisions WHERE task_id=? "
            "AND revision_id=? ORDER BY rowid DESC LIMIT 1",
            (task_id, task["current_revision_id"]),
        ).fetchone()
        if row is None or row["decision"] != "rejected":
            return None
        compose = connection.execute(
            "SELECT status,candidate_hash FROM harness_work_items "
            "WHERE revision_id=? AND work_key='outline_compose'",
            (task["current_revision_id"],),
        ).fetchone()
        preview = json.loads(row["preview_json"])
        if compose is None or (not include_resolved and compose["status"] == "accepted"
                               and compose["candidate_hash"] != preview["candidate_hash"]):
            return None
        return _outline_decision_record(row) | {
            "preview": {key: value for key, value in preview.items() if not key.startswith("_")},
            "reason": row["reason"], "decided_by": row["decided_by"],
            "supplements": [_outline_supplement_record(item) for item in connection.execute(
                "SELECT * FROM harness_outline_feedback_supplements WHERE decision_id=?",
                (row["decision_id"],),
            ).fetchall()],
        }


def _outline_supplement_record(row: sqlite3.Row) -> dict[str, Any]:
    return {"supplement_id": row["supplement_id"], "task_id": row["task_id"],
            "revision_id": row["revision_id"], "created_at": row["created_at"],
            "request_hash": row["request_hash"],
            "original_receipt_hash": row["original_receipt_hash"],
            **json.loads(row["request_json"])}


def append_system_outline_feedback(
    *, task_id: str, expected_revision_id: str, expected_owner_epoch: int,
    decision_id: str, expected_candidate_hash: str, expected_policy_hash: str,
    added_by: str, conditions: list[str], idempotency_key: str,
) -> dict[str, Any]:
    """One explicit immutable addition to a rejected version, before its repair begins."""
    from app.services.system_outline import policy_hash

    for value, name in ((task_id, "task_id"), (decision_id, "decision_id"),
                        (added_by, "added_by"), (idempotency_key, "idempotency_key")):
        _require_nonempty(value, name)
    _require_sha256(expected_candidate_hash, "candidate_hash")
    _require_sha256(expected_policy_hash, "policy_hash")
    if not 1 <= len(conditions) <= 20:
        raise HarnessValidationError("provide 1 to 20 supplemental acceptance conditions")
    for condition in conditions:
        _require_nonempty(condition, "acceptance condition")
    request = {"expected_revision_id": expected_revision_id,
               "expected_owner_epoch": expected_owner_epoch, "decision_id": decision_id,
               "expected_candidate_hash": expected_candidate_hash,
               "expected_policy_hash": expected_policy_hash,
               "added_by": added_by, "conditions": conditions}
    request_hash = digest(request)
    with _Transaction() as connection:
        prior = connection.execute(
            "SELECT * FROM harness_outline_feedback_supplements "
            "WHERE task_id=? AND idempotency_key=?", (task_id, idempotency_key),
        ).fetchone()
        if prior is not None:
            if prior["request_hash"] != request_hash:
                raise HarnessConflict("supplement idempotency key used for another payload")
            return {"ok": True, "created": False, "record": _outline_supplement_record(prior)}
        harness_archive.require_live(connection, task_id)
        task = _record_task(connection, task_id)
        if (task["current_revision_id"] != expected_revision_id
                or task["owner_epoch"] != expected_owner_epoch
                or task["owner_attempt_id"] is not None):
            raise HarnessConflict("outline Revision or owner changed; refresh before supplementing")
        decision = connection.execute(
            "SELECT * FROM harness_outline_preview_decisions WHERE task_id=? AND revision_id=? "
            "ORDER BY rowid DESC LIMIT 1", (task_id, expected_revision_id),
        ).fetchone()
        if (decision is None or decision["decision_id"] != decision_id
                or decision["decision"] != "rejected"):
            raise HarnessConflict("supplement requires the current original rejected decision")
        preview = json.loads(decision["preview_json"])
        if (preview["candidate_hash"] != expected_candidate_hash
                or expected_policy_hash != policy_hash()):
            raise HarnessConflict("outline candidate or policy changed; refresh first")
        works = connection.execute(
            "SELECT * FROM harness_work_items WHERE revision_id=? "
            "AND work_key IN ('outline_compose','outline_review')", (expected_revision_id,),
        ).fetchall()
        for work in works:
            # Verify the original immutable rejection and checkpoint bytes. This does not
            # waive policy checks: only this new receipt authorizes the exact new policy.
            root = read_system_outline_repair_handoff(task_id, work["work_item_id"],
                                                     decision_id=decision_id)
            latest = connection.execute(
                "SELECT checkpoint_id FROM harness_checkpoints WHERE work_item_id=? "
                "ORDER BY checkpoint_id DESC LIMIT 1", (work["work_item_id"],),
            ).fetchone()
            if (root is None or latest is None
                    or latest["checkpoint_id"] != root["from_checkpoint"]["checkpoint_id"]
                    or work["work_key"] == "outline_compose"
                    and (work["status"] != "needs_revision"
                         or work["candidate_hash"] != expected_candidate_hash)):
                raise HarnessConflict("add supplement before the rejected candidate repair")
        if len(works) != 2:
            raise HarnessValidationError("outline repair roles are incomplete")
        supplement_id, now = uuid.uuid4().hex, _now()
        connection.execute(
            "INSERT INTO harness_outline_feedback_supplements VALUES(?,?,?,?,?,?,?,?,?)",
            (supplement_id, task_id, expected_revision_id, decision_id, idempotency_key,
             request_hash, _json(request), digest(dict(decision)), now),
        )
        for key, status in (("outline_compose", "needs_revision"),
                            ("outline_review", "retry_wait"), ("outline_preview", "pending")):
            connection.execute(
                "UPDATE harness_work_items SET status=?,accepted_ref=NULL,accepted_hash=NULL,"
                "gate_report_hash=NULL,gate_passed=NULL,review_report_hash=NULL,"
                "semantic_verdict=NULL,block_reason=?,updated_at=? "
                "WHERE revision_id=? AND work_key=?",
                (status, "user_outline_feedback:" + decision_id, now, expected_revision_id, key),
            )
        updated = connection.execute(
            "UPDATE harness_tasks SET status='running',owner_epoch=owner_epoch+1,updated_at=? "
            "WHERE task_id=? AND current_revision_id=? AND owner_epoch=? "
            "AND owner_attempt_id IS NULL",
            (now, task_id, expected_revision_id, expected_owner_epoch),
        )
        if updated.rowcount != 1:
            raise HarnessConflict("Task changed while adding outline supplement")
        row = connection.execute(
            "SELECT * FROM harness_outline_feedback_supplements WHERE supplement_id=?",
            (supplement_id,),
        ).fetchone()
        assert row is not None
        return {"ok": True, "created": True, "record": _outline_supplement_record(row)}


def _system_outline_preview_identity(
    connection: sqlite3.Connection, task: sqlite3.Row, mapping: dict[str, Any] | None,
) -> dict[str, Any]:
    revision_id = str(task["current_revision_id"])
    revision = _revision_record(connection, revision_id)
    if revision["manifest"].get("artifact_type") != "system_outline":
        raise HarnessValidationError("system outline preview requires a system_outline Task")
    if task["owner_attempt_id"] is not None:
        raise HarnessConflict("an active Attempt must finish before outline preview")
    if task["status"] in _TERMINAL_TASK_STATUSES:
        raise HarnessConflict("terminal Task cannot decide an outline preview")
    if mapping is None or mapping["status"] != "complete":
        raise HarnessConflict("all outline course contracts must pass before preview")
    rows = connection.execute(
        "SELECT * FROM harness_work_items WHERE revision_id=?", (revision_id,),
    ).fetchall()
    works = {str(row["work_key"]): row for row in rows}
    if set(works) != {
        "curriculum_research", "outline_compose", "outline_review", "outline_preview",
    }:
        raise HarnessValidationError("system outline preview requires its exact four-node graph")
    for key in ("curriculum_research", "outline_compose", "outline_review"):
        work = works[key]
        if (work["status"] != "accepted" or work["gate_passed"] != 1
                or work["semantic_verdict"] != "supported"):
            raise HarnessConflict(f"{key} is not accepted for outline preview")
        _verify_work_item_artifact(work)
        _verify_work_item_dependencies(connection, work)
    preview = works["outline_preview"]
    if preview["kind"] != "publication_preview" or preview["status"] not in ("pending", "accepted"):
        raise HarnessConflict("outline preview WorkItem is not waiting for a user decision")
    if set(json.loads(preview["dependencies_json"])) != {works["outline_review"]["work_item_id"]}:
        raise HarnessValidationError("outline preview dependency identity changed")
    compose = works["outline_compose"]
    if (mapping["revision_id"] != revision_id
            or mapping["compose_candidate_hash"] != compose["accepted_hash"]
            or mapping["review_candidate_hash"] != works["outline_review"]["accepted_hash"]
            or mapping["research_candidate_hash"] != works["curriculum_research"]["accepted_hash"]):
        raise HarnessConflict("outline mapping changed while the preview was read; refresh")
    artifact = json.loads(_verify_artifact(compose["accepted_ref"], compose["accepted_hash"]))
    identity = {
        "task_id": task["task_id"], "revision_id": revision_id,
        "work_item_id": preview["work_item_id"],
        "input_fingerprint": preview["input_fingerprint"],
        "intent_hash": mapping["intent_hash"],
        "candidate_hash": compose["accepted_hash"],
        "outline_hash": mapping["outline_hash"],
        "review_report_hash": works["outline_review"]["accepted_hash"],
        "contract_mapping_hash": digest(mapping),
    }
    return {
        "task_id": task["task_id"], "revision_id": revision_id,
        "owner_epoch": int(task["owner_epoch"]), "work_item_id": preview["work_item_id"],
        "candidate_hash": identity["candidate_hash"], "outline_hash": identity["outline_hash"],
        "review_report_hash": identity["review_report_hash"],
        "contract_mapping_hash": identity["contract_mapping_hash"],
        "preview_hash": digest(identity), "title": artifact["outline"]["title"],
        "status": "ready", "decided_at": None, "decided_by": None, "decision_reason": None,
    }


def read_system_outline_preview(task_id: str) -> dict[str, Any]:
    """Build a read-only preview identity, or display the last rejected exact version."""
    from app.services.system_outline_contracts import project

    # project opens its own readers. Finish them before holding this snapshot:
    # a rollback-journal writer waiting to COMMIT can block a new nested reader.
    # The identity builder still validates its Revision and accepted hashes below.
    mapping = project(task_id)
    with _read_connection() as connection:
        connection.execute("BEGIN")
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,),
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        try:
            preview = _system_outline_preview_identity(connection, task, mapping)
        except HarnessConflict:
            row = connection.execute(
                "SELECT * FROM harness_outline_preview_decisions WHERE task_id=? "
                "AND revision_id=? ORDER BY rowid DESC LIMIT 1",
                (task_id, task["current_revision_id"]),
            ).fetchone()
            if row is None or row["decision"] != "rejected":
                raise
            preview = {key: value for key, value in json.loads(row["preview_json"]).items()
                       if not key.startswith("_")}
            preview["owner_epoch"] = int(task["owner_epoch"])
            return preview | {"status": "rejected", "decided_at": row["created_at"],
                              "decided_by": row["decided_by"], "decision_reason": row["reason"]}
        row = connection.execute(
            "SELECT * FROM harness_outline_preview_decisions WHERE task_id=? "
            "AND revision_id=? AND preview_hash=?",
            (task_id, task["current_revision_id"], preview["preview_hash"]),
        ).fetchone()
        if row is not None:
            preview.update(status=row["decision"], decided_at=row["created_at"],
                           decided_by=row["decided_by"], decision_reason=row["reason"])
        return preview


def _validate_outline_user_feedback(
    feedback: dict[str, Any], outline: dict[str, Any], requirements: dict[str, Any],
) -> None:
    fields = {"node_id", "requirement_id", "field", "responsible_work_key", "instruction"}
    if set(feedback) != fields or feedback["responsible_work_key"] != "outline_compose":
        raise HarnessValidationError(
            "outline feedback must name the outline_compose responsibility"
        )
    for key in ("field", "instruction"):
        if not isinstance(feedback[key], str) or not feedback[key].strip():
            raise HarnessValidationError(f"outline feedback {key} must not be empty")
    nodes = {node["id"]: node for node in outline["nodes"]}
    node_id, requirement_id, field = (
        feedback["node_id"], feedback["requirement_id"], feedback["field"],
    )
    if node_id is not None and (not isinstance(node_id, str) or node_id not in nodes):
        raise HarnessValidationError("outline feedback node_id does not belong to this preview")
    if requirement_id is not None and (
        not isinstance(requirement_id, str) or requirement_id not in requirements
    ):
        raise HarnessValidationError(
            "outline feedback requirement_id does not belong to this intent"
        )
    if node_id is not None and requirement_id is not None:
        if requirement_id not in nodes[node_id]["requirement_ids"]:
            raise HarnessValidationError("outline feedback node does not carry this requirement")
    target = nodes[node_id] if node_id is not None else outline
    if field not in target or field in ("id", "nodes"):
        raise HarnessValidationError("outline feedback field does not belong to its named target")


def decide_system_outline_preview(
    *, task_id: str, expected_revision_id: str, expected_owner_epoch: int,
    expected_preview_hash: str, decision: Literal["confirmed", "rejected"],
    decided_by: str, reason: str, idempotency_key: str,
    feedback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist a user decision with precise CAS; never publish or activate a course."""
    from app.services.harness_outline_research import requirements
    from app.services.system_outline_contracts import mapping_rules_hash, project

    for value, name in ((task_id, "task_id"), (expected_revision_id, "revision_id"),
                        (decided_by, "decided_by"), (reason, "reason"),
                        (idempotency_key, "idempotency_key")):
        _require_nonempty(value, name)
    _require_sha256(expected_preview_hash, "preview_hash")
    if decision not in ("confirmed", "rejected"):
        raise HarnessValidationError("unsupported outline preview decision")
    if (decision == "rejected") != (feedback is not None):
        raise HarnessValidationError("only rejected outline previews require named feedback")
    request_hash = digest({
        "revision_id": expected_revision_id, "owner_epoch": expected_owner_epoch,
        "preview_hash": expected_preview_hash, "decision": decision,
        "decided_by": decided_by, "reason": reason, "feedback": feedback,
    })
    with _Transaction() as connection:
        row = connection.execute(
            "SELECT * FROM harness_outline_preview_decisions WHERE task_id=? AND idempotency_key=?",
            (task_id, idempotency_key),
        ).fetchone()
        if row is not None:
            if row["request_hash"] != request_hash:
                raise HarnessConflict(
                    "outline decision idempotency key was used for another request"
                )
            return _outline_decision_result(row, created=False)
        harness_archive.require_live(connection, task_id)
        task = connection.execute(
            "SELECT * FROM harness_tasks WHERE task_id=?", (task_id,),
        ).fetchone()
        if task is None:
            raise HarnessNotFound("Harness Task not found")
        if (task["current_revision_id"] != expected_revision_id
                or int(task["owner_epoch"]) != expected_owner_epoch
                or task["owner_attempt_id"] is not None):
            raise HarnessConflict("outline Revision or owner epoch changed; refresh the preview")
        preview = _system_outline_preview_identity(connection, task, project(task_id))
        if preview["preview_hash"] != expected_preview_hash:
            raise HarnessConflict("outline preview hash changed; refresh before deciding")
        revision = _revision_record(connection, expected_revision_id)
        if feedback is not None:
            compose = connection.execute(
                "SELECT * FROM harness_work_items WHERE revision_id=? "
                "AND work_key='outline_compose'",
                (expected_revision_id,),
            ).fetchone()
            assert compose is not None
            artifact = json.loads(_verify_artifact(
                compose["accepted_ref"], compose["accepted_hash"],
            ))
            _validate_outline_user_feedback(
                feedback, artifact["outline"], requirements(revision["manifest"]["outline_intent"]),
            )
        now, decision_id = _now(), uuid.uuid4().hex
        stored_preview = preview | {"_mapping_rules_hash": mapping_rules_hash()}
        if feedback is not None:
            stored_preview["_repair_handoff"] = _outline_repair_handoff(
                connection, task_id=task_id, revision=revision, preview=preview,
                decision_id=decision_id, request_hash=request_hash, feedback=feedback,
            )
        connection.execute(
            "INSERT INTO harness_outline_preview_decisions("
            "decision_id,task_id,revision_id,work_item_id,preview_hash,preview_json,decision,"
            "idempotency_key,request_hash,decided_by,reason,feedback_json,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (decision_id, task_id, expected_revision_id, preview["work_item_id"],
             expected_preview_hash, _json(stored_preview),
             decision, idempotency_key, request_hash,
             decided_by, reason, _json(feedback) if feedback is not None else None, now),
        )
        if decision == "rejected":
            for work_key, status in (("outline_compose", "needs_revision"),
                                     ("outline_review", "retry_wait"),
                                     ("outline_preview", "pending")):
                connection.execute(
                    "UPDATE harness_work_items SET status=?,accepted_ref=NULL,accepted_hash=NULL,"
                    "gate_report_hash=NULL,gate_passed=NULL,review_report_hash=NULL,"
                    "semantic_verdict=NULL,block_reason=?,updated_at=? "
                    "WHERE revision_id=? AND work_key=?",
                    (status, "user_outline_feedback:" + decision_id, now,
                     expected_revision_id, work_key),
                )
        updated = connection.execute(
            "UPDATE harness_tasks SET status=?,owner_epoch=owner_epoch+1,updated_at=? "
            "WHERE task_id=? AND current_revision_id=? AND owner_epoch=? "
            "AND owner_attempt_id IS NULL",
            ("running" if decision == "rejected" else "awaiting_user", now,
             task_id, expected_revision_id, expected_owner_epoch),
        )
        if updated.rowcount != 1:
            raise HarnessConflict("Task changed while deciding outline preview")
        row = connection.execute(
            "SELECT * FROM harness_outline_preview_decisions WHERE decision_id=?", (decision_id,),
        ).fetchone()
        assert row is not None
        return _outline_decision_result(row, created=True)


def _outline_decision_result(row: sqlite3.Row, *, created: bool) -> dict[str, Any]:
    return {
        "ok": True, "created": created, "task_id": row["task_id"],
        "revision_id": row["revision_id"], "status": row["decision"],
        "decision_id": row["decision_id"], "preview_hash": row["preview_hash"],
        "active_revision_id": None, "decided_at": row["created_at"],
    }


def get_runtime_snapshot(task_id: str) -> dict[str, Any]:
    """Read one consistent, read-only snapshot for deterministic recovery planning."""
    with _read_connection() as connection:
        connection.execute("BEGIN")
        task = _record_task(connection, task_id)
        revision = _revision_record(connection, str(task["current_revision_id"]))
        active_revision = None
        if task.get("active_revision_id") is not None:
            active_revision = _revision_record(
                connection, str(task["active_revision_id"])
            )
            if active_revision["task_id"] != task_id:
                raise HarnessValidationError("active Revision does not belong to the Task")
        rows = connection.execute(
            "SELECT * FROM harness_work_items WHERE revision_id=? ORDER BY created_at,work_key",
            (revision["revision_id"],),
        ).fetchall()
        work_items: list[dict[str, Any]] = []
        for row in rows:
            work = _work_item_record(row)
            checkpoint = connection.execute(
                "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
                "ORDER BY checkpoint_id DESC LIMIT 1", (row["work_item_id"],),
            ).fetchone()
            work["checkpoint"] = None
            if checkpoint is not None:
                work["checkpoint"] = dict(checkpoint)
                try:
                    envelope = _verified_checkpoint(connection, checkpoint, row)
                except HarnessValidationError:
                    work["checkpoint"]["integrity"] = "failed"
                else:
                    work["checkpoint"]["integrity"] = "passed"
                    work["checkpoint"]["policy_hash"] = envelope["binding"]["policy_hash"]
                    work["checkpoint"]["context_hash"] = envelope["binding"]["context_hash"]
            try:
                _verify_work_item_artifact(row)
            except HarnessValidationError:
                work["artifact_integrity"] = "failed"
            else:
                work["artifact_integrity"] = (
                    "passed" if row["status"] in (
                        "candidate_saved", "awaiting_review", "accepted",
                    ) or (row["status"] == "needs_revision" and row["kind"] == "section")
                    else "not_applicable"
                )
            work_items.append(work)
        attempt_rows = connection.execute(
            "SELECT * FROM harness_attempts WHERE task_id=? ORDER BY started_at,attempt_id",
            (task_id,),
        ).fetchall()
        refs = task["legacy_refs"]
        action_ids = [
            ref["external_id"] for ref in refs
            if ref["ref_type"] == "action" and ref["mapping_state"] == "mapped"
        ]
        binding_ids = [
            ref["external_id"] for ref in refs
            if ref["ref_type"] == "binding" and ref["mapping_state"] == "mapped"
        ]
        return {
            "task": task,
            "revision": revision,
            "active_revision": active_revision,
            "work_items": work_items,
            "attempts": [_attempt_record(row) for row in attempt_rows],
            "legacy_action_ids": action_ids,
            "legacy_binding_ids": binding_ids,
            "system_outline_decision": _current_outline_decision(
                connection, task_id, str(revision["revision_id"]),
            ) if revision["manifest"].get("artifact_type") == "system_outline" else None,
        }


def get_attempt_by_idempotency_key(task_id: str, idempotency_key: str) -> dict[str, Any] | None:
    """Read the result of a previously claimed idempotency key without exposing its token."""
    with _read_connection() as connection:
        row = connection.execute(
            "SELECT * FROM harness_attempts WHERE task_id=? AND idempotency_key=?",
            (task_id, idempotency_key),
        ).fetchone()
        return _attempt_record(row) if row is not None else None


def get_budget_run_by_idempotency_key(task_id: str, key: str) -> dict[str, Any] | None:
    """Read an existing authorization so Runtime can replay its original request."""
    with _read_connection() as connection:
        row = connection.execute(
            "SELECT * FROM harness_budget_runs WHERE task_id=? AND idempotency_key=?",
            (task_id, key),
        ).fetchone()
        return _budget_record(row) if row is not None else None


def get_revision_by_idempotency_key(task_id: str, key: str) -> dict[str, Any] | None:
    """Read only the original Revision request binding; no current-state inference."""
    with _read_connection() as connection:
        row = connection.execute(
            "SELECT request_hash,revision_id FROM harness_revision_requests "
            "WHERE task_id=? AND idempotency_key=?", (task_id, key),
        ).fetchone()
        return dict(row) if row is not None else None
