"""Bounded recovery of owned thread consumers after a proven process termination.

A boot mismatch or arbitrary live/reused PID is never stop evidence. This service
only knows consumers whose provider/tool/activity threads live in their owner PID.
Queued children retain necessary-work protection and are never replayed here.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
from typing import Any

from app.core import cost_store, harness_store
from app.schemas.cost import (
    CostOperationPage,
    CostOperationRecoveryRequest,
    CostOperationRecoveryResult,
    CostOperationView,
)

LOGGER = logging.getLogger(__name__)
THREAD_OPERATIONS = frozenset(
    {
        "tutor",
        "self_eval",
        "grade",
        "note_draft",
        "note_recheck",
        "evidence_translation",
        "outline_attribution",
        "outline_positioning",
    }
)


def _process_state(pid: Any) -> str:
    if type(pid) is not int or pid <= 1:
        return "no_owner"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "dead"
    except (PermissionError, OSError):
        return "unknown"
    try:
        result = subprocess.run(  # noqa: S603 fixed read-only process state query
            ["ps", "-p", str(pid), "-o", "stat="],
            capture_output=True,
            text=True,
            check=False,
            timeout=1,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    state = result.stdout.strip()
    if result.returncode == 0 and state:
        return "dead" if state.startswith("Z") else "live_or_reused"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "dead"
    except (PermissionError, OSError):
        return "unknown"
    return "unknown"


def _row(operation_id: str) -> tuple[sqlite3.Row, int]:
    with harness_store._read_connection() as db:
        row = db.execute(
            "SELECT o.* FROM cost_operations o JOIN cost_scopes s ON s.scope_key=o.scope_key "
            "WHERE o.operation_id=? AND o.actor='self' AND s.actor='self' "
            "AND s.deployment='local' AND s.kind IN ('conversation','job')",
            (operation_id,),
        ).fetchone()
        if row is None:
            raise harness_store.HarnessNotFound("trusted cost operation not found")
        pending = db.execute(
            "SELECT COUNT(*) FROM cost_requests r WHERE r.scope_key=? "
            "AND json_extract(r.binding_json,'$.operation_id')=? "
            "AND r.state IN ('reserved','dispatching','unknown') AND EXISTS "
            "(SELECT 1 FROM cost_request_dimensions d WHERE d.request_id=r.request_id "
            "AND d.status='reserved')",
            (row["scope_key"], operation_id),
        ).fetchone()[0]
    return row, int(pending)


def _view(row: sqlite3.Row, pending: int) -> CostOperationView:
    view = cost_store._operation_view(row)
    process = _process_state(row["owner_pid"])
    supported = row["operation"] in THREAD_OPERATIONS and bool(row["owner_boot"])
    binding_version = (
        int(row["version"])
        if row["status"] == "running"
        else max(0, int(row["version"]) - 1)
        if row["owner_boot"]
        else None
    )
    resolution = (
        "所属进程已结束；可按精确版本核账，已发送用量缺失保留未知"
        if supported and process == "dead"
        else "原操作已结束，保留回执"
        if row["status"] not in {"queued", "running"} and not pending
        else "等待原操作；进程存在、PID复用或身份不明均不证明消费已停止"
    )
    if row["status"] == "queued":
        resolution = "排队工作保留收尾义务；不自动重派、退款或取消"
    if not supported:
        resolution = "此消费者尚无可证明全体停止的恢复适配；保留现有占用与回执"
    return CostOperationView.model_validate(
        {
            **view,
            "pending_requests": pending,
            "process_state": process,
            "recovery_supported": supported,
            "binding_version": binding_version,
            "resolution": resolution,
        }
    )


def operations(
    *, limit: int = 50, after_operation_id: str = "", recovery_candidates: bool = False
) -> CostOperationPage:
    batch = max(1, min(100, limit))
    predicate = (
        "AND (o.status='running' OR EXISTS (SELECT 1 FROM cost_requests r "
        "WHERE r.scope_key=o.scope_key "
        "AND json_extract(r.binding_json,'$.operation_id')=o.operation_id "
        "AND r.state IN ('reserved','dispatching','unknown') AND EXISTS "
        "(SELECT 1 FROM cost_request_dimensions d WHERE d.request_id=r.request_id "
        "AND d.status='reserved'))) "
        if recovery_candidates
        else ""
    )
    with harness_store._read_connection() as db:
        rows = db.execute(
            "SELECT o.operation_id FROM cost_operations o JOIN cost_scopes s "
            "ON s.scope_key=o.scope_key WHERE o.actor='self' AND s.actor='self' "
            "AND s.deployment='local' AND s.kind IN ('conversation','job') "
            "AND o.operation_id>? " + predicate + "ORDER BY o.operation_id LIMIT ?",
            (after_operation_id, batch),
        ).fetchall()
    result = []
    for item in rows:
        row, pending = _row(item["operation_id"])
        result.append(_view(row, pending))
    return CostOperationPage(
        operations=result,
        next_operation_id=str(rows[-1]["operation_id"]) if rows else after_operation_id,
        scan_complete=len(rows) < batch,
    )


def recover(
    operation_id: str, request: CostOperationRecoveryRequest
) -> CostOperationRecoveryResult:
    row, _ = _row(operation_id)
    if row["operation"] not in THREAD_OPERATIONS or not row["owner_boot"]:
        raise harness_store.HarnessConflict(
            "consumer has no verified stopped-process recovery adapter"
        )
    if row["status"] == "queued":
        raise harness_store.HarnessConflict("queued downstream work is not a stopped invocation")
    if row["input_hash"] != request.input_hash:
        raise harness_store.HarnessConflict("operation input changed before recovery")
    owner_pid = row["owner_pid"]
    if type(owner_pid) is not int or owner_pid <= 1:
        raise harness_store.HarnessConflict("operation has no provable owner process")

    def require_stopped() -> None:
        if _process_state(owner_pid) != "dead":
            raise harness_store.HarnessConflict("operation owner termination is unproven")

    with cost_store.transaction("recover_operation_owner") as db:
        receipt = cost_store.authorize_operation_recovery(
            row["scope_key"],
            operation_id=operation_id,
            expected_version=request.expected_version,
            binding_version=request.binding_version,
            expected_owner_boot=row["owner_boot"],
            expected_owner_pid=owner_pid,
            input_hash=request.input_hash,
            idempotency_key=request.idempotency_key,
            evidence={
                "operation_stopped": True,
                "operation_id": operation_id,
                "proof": "owner-process-absent-or-zombie",
                "execution": "same-process-threads-v1",
            },
            require_stopped=require_stopped,
            connection=db,
        )
        # Terminal pending is a projection only; preserve original draft/sources.
        if row["operation"] == "outline_positioning":
            from app.core import outline_intent_store

            reference = cost_store._operation_view(row)["input_ref"]
            session_id = reference.get("session_id")
            if isinstance(session_id, str) and session_id:
                outline_intent_store.sync_cost_terminal(session_id, connection=db)
    result = cost_store.recover_operation_requests(
        receipt["event_key"], limit=request.limit, after_request_id=request.after_request_id
    )
    updated, pending = _row(operation_id)
    return CostOperationRecoveryResult.model_validate(
        {
            "created": receipt["created"],
            "operation": _view(updated, pending),
            **result,
        }
    )


def recover_stopped_batch(*, limit: int = 20, after_operation_id: str = "") -> dict[str, Any]:
    """One bounded startup page. The public cursor allows continuing beyond live owners."""
    page = operations(limit=limit, after_operation_id=after_operation_id, recovery_candidates=True)
    recovered: list[str] = []
    pending: list[str] = []
    for item in page.operations:
        if (
            not item.recovery_supported
            or item.process_state != "dead"
            or item.binding_version is None
        ):
            pending.append(item.operation_id)
            continue
        try:
            outcome = recover(
                item.operation_id,
                CostOperationRecoveryRequest(
                    expected_version=item.operation_version,
                    binding_version=item.binding_version,
                    input_hash=item.input_hash,
                    idempotency_key=f"startup:{item.operation_id}:{item.operation_version}:{item.binding_version}",
                    limit=50,
                ),
            )
        except (harness_store.HarnessStoreError, sqlite3.Error, OSError) as error:
            LOGGER.warning(
                "cost_recovery_pending operation=%s error=%s",
                item.operation_id,
                type(error).__name__,
            )
            pending.append(item.operation_id)
            continue
        recovered.append(item.operation_id)
        if not outcome.scan_complete:
            LOGGER.info(
                "cost_recovery_more operation=%s next_request_id=%s receipt=%s",
                item.operation_id,
                outcome.next_request_id,
                outcome.recovery_receipt,
            )
    summary = {
        "recovered": recovered,
        "pending": pending,
        "next_operation_id": page.next_operation_id,
        "scan_complete": page.scan_complete,
    }
    LOGGER.info("cost_recovery_scan %s", summary)
    return summary
