"""Legacy dispatch is a durable explicit pause until its full work graph is handed off."""

from __future__ import annotations

import sqlite3
from typing import Any

from app.core import cost_store, harness_store
from app.core.catalog_store import _conn
from app.core.cost_runtime import CostControlStop, stop
from app.core.harness_resources import cost_control_enabled
from app.core.trace import digest
from app.schemas.cost import CostDecision

DETAIL = "成本控制暂停；旧任务缺少完整收尾图，需显式交接"


def required(connection: sqlite3.Connection | None = None) -> bool:
    """When dispatch holds the writer lock, test the same authority snapshot."""
    if cost_control_enabled():
        return True
    if connection is None:
        return cost_store.control_active()
    return bool(
        connection.execute(
            "SELECT 1 FROM cost_scopes WHERE enabled=1 AND deployment='local' AND actor='self' "
            "LIMIT 1"
        ).fetchone()
    )


def _identity(kind: str, target: str) -> str:
    return "legacy-job:" + digest([kind, target])


def pause_dispatch(
    kind: str,
    target: str,
    action_id: int | None,
    *,
    connection: sqlite3.Connection,
) -> CostControlStop | None:
    """Return control flow; caller raises only AFTER committing this transaction."""
    if not connection.in_transaction:
        raise harness_store.HarnessValidationError("legacy dispatch requires a write transaction")
    if not required(connection):
        return None
    current = connection.execute(
        "SELECT id FROM catalog_actions WHERE kind=? AND target=? ORDER BY id DESC LIMIT 1",
        (kind, target),
    ).fetchone()
    if action_id is None and current:
        action_id = int(current["id"])
    if action_id is not None and (not current or current["id"] != action_id):
        raise harness_store.HarnessConflict("legacy job action changed before cost handoff")
    inputs: dict[str, Any] = {"kind": kind, "target": target, "action_id": action_id}
    binding = cost_store.start_operation(
        kind="job",
        scope_id=_identity(kind, target),
        operation="legacy_job_handoff",
        invocation_key="catalog:" + (str(action_id) if action_id is not None else "unbound"),
        input_hash=digest(inputs),
        input_ref=inputs,
        completion_steps=[],
        connection=connection,
    )
    error = stop(
        "cost_handoff_required",
        "为原任务补齐可信归属、完整收尾图和明确政策交接；不自动补额",
        scope_key=binding["scope_key"],
    )
    if binding.get("may_dispatch"):
        cost_store.finish_operation(
            binding,
            status="blocked",
            result={"cost_decision": error.decision.model_dump(mode="json")},
            connection=connection,
        )
    else:
        result = binding.get("result") or {}
        if isinstance(result.get("cost_decision"), dict):
            error = CostControlStop(CostDecision.model_validate(result["cost_decision"]))
        elif binding["status"] in {"running", "queued"}:
            error = stop(
                "operation_already_started",
                "读取原操作；不得重新派发旧任务",
                scope_key=binding["scope_key"],
                decision="wait",
            )
    if action_id is not None:
        connection.execute(
            "UPDATE catalog_actions SET status='blocked',detail=? WHERE id=? AND kind=? "
            "AND target=? AND status IN ('queued','running')",
            (DETAIL, action_id, kind, target),
        )
    return error


def block_if_required(kind: str, target: str, action_id: int | None = None) -> None:
    """Also protect direct CLI/restart entry points before they mutate old bindings."""
    with _conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        error = pause_dispatch(kind, target, action_id, connection=connection)
    if error is not None:
        raise error


def cancel(kind: str, target: str, action_id: int | None) -> None:
    """Revoke a matching operation before signalling; cancellation never refunds cost."""
    with _conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM cost_operations WHERE scope_key=? AND invocation_key=? "
            "AND operation='legacy_job_handoff'",
            ("job:" + _identity(kind, target), "catalog:" + str(action_id)),
        ).fetchone()
        if row and row["status"] in {"queued", "running"}:
            cost_store.cancel_operation(
                row["scope_key"],
                operation_id=row["operation_id"],
                expected_version=row["version"],
                reason="用户停止旧任务",
                idempotency_key="catalog-cancel:" + str(action_id),
                connection=connection,
            )
