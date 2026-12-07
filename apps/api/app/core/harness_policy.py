"""Task-scoped policy for read-only preflight and worker execution; no global settings edits."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any

_manifest: ContextVar[dict[str, Any] | None] = ContextVar("harness_manifest", default=None)


def current_manifest() -> dict[str, Any] | None:
    return _manifest.get()


@contextmanager
def manifest_policy(manifest: dict[str, Any]) -> Iterator[None]:
    token = _manifest.set(manifest)
    try:
        yield
    finally:
        _manifest.reset(token)


def task_policy[F: Callable[..., Any]](function: F) -> F:
    @wraps(function)
    def wrapped(identity: Any, *args: Any, **kwargs: Any) -> Any:
        from app.core import harness_store

        task_id = identity if isinstance(identity, str) else (
            identity.get("task_id") or identity.get("plan", {}).get("task_id"))
        manifest = harness_store.get_current_revision(str(task_id))["manifest"]
        with manifest_policy(manifest):
            return function(identity, *args, **kwargs)
    return wrapped  # type: ignore[return-value]
