"""产物路径约束与单文件原子提交。跨存储提交由任务版本协议负责。"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

_HELD_LOCKS: ContextVar[frozenset[tuple[int, str]]] = ContextVar(
    "artifact_locks", default=frozenset())


def file_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return "missing"


def course_path(root: Path, course_id: str, suffix: str = ".csl.json") -> Path:
    if (
        not isinstance(course_id, str)
        or not re.fullmatch(r"[\w][\w.-]{0,127}", course_id)
        or course_id.endswith(".")
    ):
        raise ValueError("课件id须为1～128位字母、数字、下划线或短横线，可含内部圆点")
    return confined_path(root, f"{course_id}{suffix}")


def confined_path(root: Path, relative: str) -> Path:
    if (
        not relative
        or "\\" in relative
        or Path(relative).is_absolute()
        or any(part in ("..", ".") for part in relative.split("/"))
    ):
        raise ValueError("产物路径必须位于指定目录内")
    path = root / relative
    if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError("产物路径或符号链接越过指定目录")
    return path


@contextmanager
def artifact_lock(path: Path) -> Iterator[None]:
    identity = (threading.get_ident(), str(path.absolute()))
    held = _HELD_LOCKS.get()
    if identity in held:
        yield
        return
    directory = path.parent / ".artifact-locks"
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(str(path.absolute()).encode()).hexdigest()
    with (directory / key).open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        token = _HELD_LOCKS.set(held | {identity})
        try:
            yield
        finally:
            _HELD_LOCKS.reset(token)
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def atomic_bytes(
    path: Path, data: bytes, *, before_commit: Callable[[], None] | None = None,
    binding: dict[str, Any] | None = None, expected_hash: str = "",
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        with artifact_lock(path):
            from app.core.job_store import commit_guard

            with commit_guard(binding):
                if expected_hash and file_hash(path) != expected_hash:
                    raise ValueError("产物版本冲突,保留原版本并停止旧提交")
                if before_commit is not None:
                    before_commit()
                temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def atomic_json(path: Path, value: Any, *, before_commit: Callable[[], None] | None = None,
                binding: dict[str, Any] | None = None, expected_hash: str = "") -> None:
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    json.loads(data)
    atomic_bytes(path, data, before_commit=before_commit, binding=binding,
                 expected_hash=expected_hash)
