"""任务跨重试的产物绑定。执行尝试用 action id,材料与课件用稳定 binding id。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from app.core.catalog_store import _conn

_COMMIT_CONTEXT: ContextVar[tuple[int, sqlite3.Connection] | None] = ContextVar(
    "artifact_commit_connection", default=None)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_bindings (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    course_id TEXT NOT NULL UNIQUE,
    material_json TEXT NOT NULL,
    material_hash TEXT NOT NULL,
    plan_hash TEXT,
    UNIQUE(kind, target)
);
CREATE TABLE IF NOT EXISTS job_run_history (
    binding_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    binding_json TEXT NOT NULL,
    last_action_id INTEGER NOT NULL UNIQUE,
    next_action_id INTEGER NOT NULL UNIQUE,
    archived_at TEXT NOT NULL
);
"""


def material_hash(material: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        material, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def get_binding(kind: str, target: str) -> dict[str, Any] | None:
    with _conn() as c:
        c.executescript(_SCHEMA)
        row = c.execute("SELECT * FROM job_bindings WHERE kind=? AND target=?",
                        (kind, target)).fetchone()
    return dict(row) if row else None


def bind_material(kind: str, target: str, material: dict[str, Any],
                  *, legacy_course_id: str | None = None) -> dict[str, Any]:
    """首次保留原料快照并预留课件 id;重试输入变动必须显式处理。"""
    fingerprint = material_hash(material)
    with _conn() as c:
        c.executescript(_SCHEMA)
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM job_bindings WHERE kind=? AND target=?",
                        (kind, target)).fetchone()
        if row:
            if row["material_hash"] != fingerprint:
                raise ValueError("备课材料已变化,拒绝沿用旧规划续写;原课件保留,请先审阅材料差异")
            return dict(row)
        binding_id = uuid.uuid4().hex
        course_id = legacy_course_id or f"course-{binding_id[:16]}"
        c.execute("INSERT INTO job_bindings"
                  " (id,kind,target,course_id,material_json,material_hash) VALUES(?,?,?,?,?,?)",
                  (binding_id, kind, target, course_id,
                   json.dumps(material, ensure_ascii=False), fingerprint))
        row = c.execute("SELECT * FROM job_bindings WHERE id=?", (binding_id,)).fetchone()
    return dict(row)


def run_history(kind: str, target: str) -> list[dict[str, Any]]:
    with _conn() as connection:
        connection.executescript(_SCHEMA)
        rows = connection.execute(
            "SELECT * FROM job_run_history WHERE kind=? AND target=? ORDER BY next_action_id",
            (kind, target),
        ).fetchall()
    return [{"binding_id": row["binding_id"],
             "course_id": json.loads(row["binding_json"])["course_id"],
             "last_action_id": row["last_action_id"], "next_action_id": row["next_action_id"],
             "archived_at": row["archived_at"]} for row in rows]


def new_run(binding: dict[str, Any], previous_action: dict[str, Any]) -> dict[str, Any]:
    """原子保存历史绑定、建立新执行和切换当前绑定，不改旧运行产物。"""
    with _conn() as connection:
        connection.executescript(_SCHEMA)
        connection.execute("BEGIN IMMEDIATE")
        latest = connection.execute(
            "SELECT * FROM catalog_actions WHERE kind=? AND target=? ORDER BY id DESC LIMIT 1",
            (binding["kind"], binding["target"]),
        ).fetchone()
        current = connection.execute("SELECT * FROM job_bindings WHERE id=?",
                                     (binding["id"],)).fetchone()
        if (latest is None or dict(latest) != previous_action or current is None
                or dict(current) != binding
                or latest["status"] not in ("failed", "cancelled", "blocked")):
            raise ValueError("任务状态或绑定已变化，请刷新后重新确认运行")
        created_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        cursor = connection.execute(
            "INSERT INTO catalog_actions(kind,target,label,status,created_at) VALUES(?,?,?,?,?)",
            (binding["kind"], binding["target"], latest["label"], "queued", created_at),
        )
        action_id = cursor.lastrowid
        connection.execute(
            "INSERT INTO job_run_history VALUES(?,?,?,?,?,?,?)",
            (binding["id"], binding["kind"], binding["target"],
             json.dumps(binding, ensure_ascii=False), latest["id"], action_id, created_at),
        )
        binding_id = uuid.uuid4().hex
        connection.execute(
            "UPDATE job_bindings SET id=?,course_id=?,plan_hash=NULL WHERE id=?",
            (binding_id, f"course-{binding_id[:16]}", binding["id"]),
        )
    return {"id": action_id, "created": True}


def new_run_with_material(
    binding: dict[str, Any], previous_action: dict[str, Any], material: dict[str, Any],
) -> dict[str, Any]:
    """原子归档旧绑定并用已审阅的追加材料建立全新预算运行。"""
    fingerprint = material_hash(material)
    with _conn() as connection:
        connection.executescript(_SCHEMA)
        connection.execute("BEGIN IMMEDIATE")
        latest = connection.execute(
            "SELECT * FROM catalog_actions WHERE kind=? AND target=? ORDER BY id DESC LIMIT 1",
            (binding["kind"], binding["target"]),
        ).fetchone()
        current = connection.execute("SELECT * FROM job_bindings WHERE id=?",
                                     (binding["id"],)).fetchone()
        if (latest is None or dict(latest) != previous_action or current is None
                or dict(current) != binding
                or latest["status"] not in ("failed", "cancelled", "blocked")):
            raise ValueError("任务状态或绑定已变化，请刷新后重新确认材料运行")
        created_at = time.strftime("%Y-%m-%dT%H:%M:%S")
        cursor = connection.execute(
            "INSERT INTO catalog_actions(kind,target,label,status,created_at) VALUES(?,?,?,?,?)",
            (binding["kind"], binding["target"], latest["label"], "queued", created_at),
        )
        action_id = cursor.lastrowid
        connection.execute(
            "INSERT INTO job_run_history VALUES(?,?,?,?,?,?,?)",
            (binding["id"], binding["kind"], binding["target"],
             json.dumps(binding, ensure_ascii=False), latest["id"], action_id, created_at),
        )
        binding_id = uuid.uuid4().hex
        connection.execute(
            "UPDATE job_bindings SET id=?,course_id=?,material_json=?,material_hash=?,"
            "plan_hash=NULL WHERE id=?",
            (binding_id, f"course-{binding_id[:16]}", json.dumps(material, ensure_ascii=False),
             fingerprint, binding["id"]),
        )
    return {"id": action_id, "created": True, "material_hash": fingerprint}


def record_plan(binding_id: str, path: Path) -> None:
    with _conn() as c:
        row = c.execute("SELECT * FROM job_bindings WHERE id=?", (binding_id,)).fetchone()
    if not row:
        raise ValueError("规划缺少有效任务绑定")
    save_plan(dict(row), path, json.loads(path.read_bytes()))


def _version_path(path: Path, fingerprint: str) -> Path:
    if len(fingerprint) != 64 or any(value not in "0123456789abcdef" for value in fingerprint):
        raise ValueError("规划版本指纹无效")
    return path.parent / ".plan-versions" / path.name / f"{fingerprint}.json"


def _archive_version(path: Path, fingerprint: str, data: bytes) -> None:
    from app.core.artifacts import atomic_bytes, file_hash

    version = _version_path(path, fingerprint)
    actual = file_hash(version)
    if actual == fingerprint:
        return
    if actual != "missing" or hashlib.sha256(data).hexdigest() != fingerprint:
        raise ValueError("不可变规划版本损坏,保留现场并停止提交")
    atomic_bytes(version, data, expected_hash="missing")


def save_plan(binding: dict[str, Any], path: Path, payload: dict[str, Any]) -> None:
    from app.core.artifacts import artifact_lock, atomic_bytes, atomic_json, file_hash

    data = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode()
    fingerprint = hashlib.sha256(data).hexdigest()
    with artifact_lock(path), commit_guard(binding) as transaction:
        connection_context = closing(_conn()) if transaction is None else nullcontext(transaction)
        with connection_context as connection:
            if transaction is None:
                connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute("SELECT plan_hash FROM job_bindings WHERE id=?",
                                         (binding["id"],)).fetchone()
                if row is None:
                    raise ValueError("规划缺少有效任务绑定")
                previous = row["plan_hash"]
                actual = file_hash(path)
                if previous and actual != previous:
                    raise ValueError("规划版本冲突,请先恢复已提交版本")
                if actual != "missing":
                    _archive_version(path, actual, path.read_bytes())
                _archive_version(path, fingerprint, data)
                atomic_json(path.with_suffix(".commit.json"), {
                    "version": 1, "binding_id": binding["id"],
                    "previous_hash": previous, "new_hash": fingerprint,
                })
                atomic_bytes(path, data)
                connection.execute("UPDATE job_bindings SET plan_hash=? WHERE id=?",
                                   (fingerprint, binding["id"]))
                if transaction is None:
                    connection.commit()
            except BaseException:
                if transaction is None:
                    connection.rollback()
                raise


def check_plan(binding: dict[str, Any], path: Path) -> None:
    from app.core.artifacts import artifact_lock, atomic_bytes, file_hash

    expected = binding.get("plan_hash")
    if not expected and path.with_suffix(".commit.json").exists():
        with artifact_lock(path), commit_guard(binding) as connection:
            if connection is None:
                raise ValueError("首次规划恢复需要有效执行代次")
            journal = json.loads(path.with_suffix(".commit.json").read_bytes())
            fingerprint = file_hash(path)
            if (not isinstance(journal, dict) or journal.get("binding_id") != binding["id"]
                    or journal.get("previous_hash") is not None
                    or journal.get("new_hash") != fingerprint
                    or fingerprint == "missing"
                    or _version_path(path, fingerprint).read_bytes() != path.read_bytes()):
                raise ValueError("首次规划提交记录不完整,保留产物,拒绝恢复")
            row = connection.execute("SELECT plan_hash FROM job_bindings WHERE id=?",
                                     (binding["id"],)).fetchone()
            if row is None or row["plan_hash"] not in (None, fingerprint):
                raise ValueError("首次规划恢复指针冲突")
            connection.execute("UPDATE job_bindings SET plan_hash=? WHERE id=?",
                               (fingerprint, binding["id"]))
            binding["plan_hash"] = fingerprint
        return
    if not expected or file_hash(path) == expected:
        return
    with artifact_lock(path), commit_guard(binding):
        atomic_bytes(path, committed_plan_bytes(binding, path))


def committed_plan_bytes(binding: dict[str, Any], path: Path) -> bytes:
    from app.core.artifacts import file_hash

    expected = binding.get("plan_hash")
    if not expected:
        raise ValueError("缺少已提交规划指针")
    if file_hash(path) == expected:
        return path.read_bytes()
    try:
        journal = json.loads(path.with_suffix(".commit.json").read_bytes())
        if not isinstance(journal, dict):
            raise ValueError("提交日志损坏")
        known = {journal.get("previous_hash"), journal.get("new_hash")}
        if (journal.get("binding_id") != binding["id"] or expected not in known
                or file_hash(path) not in known):
            raise ValueError("不是已知提交中断")
        data = _version_path(path, expected).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("已提交版本损坏")
        return data
    except (OSError, ValueError, TypeError) as error:
        raise ValueError("恢复规划已变化或丢失,拒绝继续写入;原课件保留,请先审阅规划") from error


def incomplete_course_ids() -> set[str]:
    """发布时过滤其他任务的恢复产物;绑定本身不等于成功交付。"""
    with _conn() as c:
        c.executescript(_SCHEMA)
        rows = c.execute(
            "SELECT b.course_id FROM job_bindings b LEFT JOIN catalog_actions a ON a.id="
            " (SELECT MAX(id) FROM catalog_actions WHERE kind=b.kind AND target=b.target)"
            " WHERE a.status IS NULL OR a.status!='done'"
        ).fetchall()
        archived = c.execute("SELECT binding_json FROM job_run_history").fetchall()
    return ({str(row["course_id"]) for row in rows}
            | {str(json.loads(row["binding_json"])["course_id"]) for row in archived})


def ensure_active(binding: dict[str, Any]) -> None:
    """取消/新重试之后,旧循环不得继续修改同一产物。CLI 不带执行尝试则跳过。"""
    action_id = binding.get("action_id")
    if action_id is None:
        return
    current = _COMMIT_CONTEXT.get()
    if current is not None and current[0] == threading.get_ident():
        _check_active(current[1], binding)
        return
    with closing(_conn()) as connection:
        _check_active(connection, binding)


def _check_active(connection: sqlite3.Connection, binding: dict[str, Any]) -> None:
    latest = connection.execute(
        "SELECT id,status FROM catalog_actions WHERE kind=? AND target=?"
        " ORDER BY id DESC LIMIT 1", (binding["kind"], binding["target"]),
    ).fetchone()
    action_id = binding.get("action_id")
    if not latest or latest["id"] != action_id or latest["status"] not in ("queued", "running"):
        raise RuntimeError("任务已取消或已有新的执行尝试,停止写入旧任务产物")


@contextmanager
def commit_guard(binding: dict[str, Any] | None = None) -> Iterator[sqlite3.Connection | None]:
    from app.core.job_progress import current_binding

    context = current_binding()
    if binding is None:
        binding = context
    elif (context and binding.get("action_id") is None
          and all(context[key] == binding.get(key) for key in ("kind", "target"))):
        binding = {**binding, "action_id": context["action_id"]}
    if not binding or binding.get("action_id") is None:
        yield None
        return
    current = _COMMIT_CONTEXT.get()
    if current is not None and current[0] == threading.get_ident():
        _check_active(current[1], binding)
        yield current[1]
        return
    with closing(_conn()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        _check_active(connection, binding)
        token = _COMMIT_CONTEXT.set((threading.get_ident(), connection))
        try:
            yield connection
        finally:
            _COMMIT_CONTEXT.reset(token)
