"""Task-scoped policy for read-only preflight and worker execution; no global settings edits."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any

_manifest: ContextVar[dict[str, Any] | None] = ContextVar("harness_manifest", default=None)
_resource: ContextVar[dict[str, Any] | None] = ContextVar(
    "harness_resource_projection", default=None)


def effective_resources(manifest: dict[str, Any] | None = None) -> Any:
    from app.core.trace import digest

    selected = current_manifest() if manifest is None else manifest
    projection = _resource.get()
    if projection is not None and selected is not None and (
        projection["original_manifest_hash"] == digest(selected)
    ):
        return projection["resource_policy"]
    return selected.get("resource_policy") if selected is not None else None


def resource_binding() -> dict[str, Any]:
    from app.core.trace import digest

    projection = _resource.get()
    return {
        "resource_policy_hash": projection["resource_policy_hash"] if projection else
            digest(effective_resources()),
        "cost_policy_handoff_hash": projection["handoff_hash"] if projection else None,
    }



def current_manifest() -> dict[str, Any] | None:
    return _manifest.get()


@contextmanager
def manifest_policy(
    manifest: dict[str, Any], projection: dict[str, Any] | None = None,
) -> Iterator[None]:
    from app.core.trace import digest

    if projection is not None and (
        projection.get("original_manifest_hash") != digest(manifest)
        or projection.get("resource_policy_hash") != digest(projection.get("resource_policy"))
    ):
        raise ValueError("resource projection no longer binds its immutable manifest")
    token = _manifest.set(manifest)
    resource_token = _resource.set(projection)
    try:
        yield
    finally:
        _resource.reset(resource_token)
        _manifest.reset(token)


def task_policy[F: Callable[..., Any]](function: F) -> F:
    @wraps(function)
    def wrapped(identity: Any, *args: Any, **kwargs: Any) -> Any:
        from app.core import harness_store

        task_id = identity if isinstance(identity, str) else (
            identity.get("task_id") or identity.get("plan", {}).get("task_id"))
        revision = harness_store.get_current_revision(str(task_id))
        with manifest_policy(revision["manifest"], revision.get("resource_execution_policy")):
            return function(identity, *args, **kwargs)
    return wrapped  # type: ignore[return-value]
