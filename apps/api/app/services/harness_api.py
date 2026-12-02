"""H6 HTTP application boundary over the existing deterministic H5 runtime.

No initialization, automatic recovery or model authorization is performed here.
All responses are projections; owner capabilities and source material stay local.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from app.core import harness_store as store
from app.core.config import settings
from app.core.harness_sources import FixedSourcesError
from app.schemas.harness import LearningContract, approve_contract, contract_digest
from app.schemas.jobs import (
    HarnessBudgetRequest,
    HarnessCancelRequest,
    HarnessConfirmation,
    HarnessPlanRequest,
    HarnessPreviewDecision,
    HarnessReconcileRequest,
    HarnessRevisionRequest,
    HarnessTaskCreate,
)
from app.services import executor
from app.services import harness_runtime as runtime


class HarnessAPIError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def review_contract(contract: LearningContract) -> dict[str, Any]:
    draft = contract.model_copy(update={"approval": None})
    return {"contract": draft, "contract_hash": contract_digest(draft)}


def _confirmed_contract(request: HarnessConfirmation) -> LearningContract:
    if contract_digest(request.contract) != request.expected_contract_hash:
        raise HarnessAPIError("contract_hash_mismatch", "契约已变更，请重新核对完整契约。")
    # Confirmation comes from this explicit human HTTP action. Client approval
    # metadata never impersonates a server-recorded confirmation.
    return approve_contract(request.contract.model_copy(update={"approval": None}),
                            confirmed_by=request.confirmed_by, confirmed_at=datetime.now(UTC))


def _summary(task: dict[str, Any], revision_no: int | None = None) -> dict[str, Any]:
    return {"task_id": task["task_id"], "project_key": task["project_key"],
            "goal": task["contract"]["goal"], "status": task["status"],
            "revision_id": task["current_revision_id"],
            "revision_no": revision_no if revision_no is not None else task["revision_no"],
            "active_revision_id": task.get("active_revision_id"),
            "contract_version": task["contract_version"],
            "created_at": task["created_at"], "updated_at": task["updated_at"]}


def list_tasks(limit: int = 100) -> list[dict[str, Any]]:
    return [_summary(task) for task in store.list_tasks(limit)]


def _research_view(work_items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Display registered diagnostics only; never expose source bodies or authorize work."""
    work = next((item for item in work_items if item["kind"] == "research"), None)
    if work is None or (work.get("checkpoint") or {}).get("integrity") != "passed":
        return None
    latest = store.read_latest_checkpoint(work["work_item_id"])
    if latest is None:
        return None
    state = latest["envelope"]["state"]
    saved_urls = {point["url"] for point in state.get("points", [])}
    from app.services.evidence import normalized_body

    sources = []
    for url, page in state["pages"].items():
        capture = page.get("capture", {})
        status = capture.get("status", "unknown")
        sources.append({"url": url, "characters": len(normalized_body(page["body"])),
            "capture_status": status if status in {"complete", "truncated"} else "unknown",
            "capture_reason": capture.get("reason", "legacy_snapshot_completeness_unknown"),
            "has_saved_points": url in saved_urls})
    reading = state["budget"].get("last_snapshot_read")
    return {"phase": state["phase"], "points": len(state["points"]),
        "gaps": list(dict.fromkeys([*state.get("coverage_gaps", []),
                                   *state.get("validation_errors", [])])),
        "sources": sources,
        "last_read": ({key: reading[key] for key in (
            "url", "offset", "end", "total", "query", "repeated", "instruction")}
            if reading else None)}


def _result(task_id: str, result: dict[str, Any], note: str) -> dict[str, Any]:
    return {"ok": True, "created": bool(result.get("created", True)), "task_id": task_id,
            "status": store.get_task(task_id)["status"], "note": note}


def create_task(request: HarnessTaskCreate) -> dict[str, Any]:
    try:
        result = runtime.start_approved_harness_task(project_key=request.project_key,
            contract=_confirmed_contract(request), authorized_by=request.confirmed_by,
            authorization_reason=request.reason, idempotency_key=request.idempotency_key,
            execution_policy=(request.execution_policy.model_dump(mode="json")
                              if request.execution_policy else None))
    except FixedSourcesError as error:
        raise HarnessAPIError(str(error), "冻结原文不可读或哈希不符，未创建任务。") from error
    return _result(result["task_id"], result, "已保存完整契约并创建任务；可明确开始执行。")


def _safe_code(value: Any) -> str | None:
    return (value if isinstance(value, str)
            and re.fullmatch(r"[a-z][a-z0-9_]{0,127}", value) else None)


def _resources(task: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    budgets = store.list_budget_runs(task["task_id"])
    views, logical, requests, reserved, unknown = [], 0, 0, 0.0, False
    model_requests = 0
    for budget in budgets:
        used = budget["used"]
        views.append({"budget_run_id": budget["budget_run_id"], "ordinal": budget["ordinal"],
            "status": budget["status"], "authorized_seconds": budget["active_time_limit_seconds"],
            "used_seconds": float(used["active_time_seconds"]),
            "unknown_worker_attempts": int(used["usage_unknown_worker_attempts"])})
        ledger, error = runtime._load_ledger_snapshot(settings.data_dir / "harness-ledgers",
            task["task_id"], budget["budget_run_id"],
            active_time_limit_seconds=budget["active_time_limit_seconds"])
        unknown |= bool(error or used["usage_unknown_worker_attempts"])
        if ledger:
            logical += sum(row.get("operation") != "worker_attempt"
                           for row in ledger.get("logical_calls", []))
            requests += len(ledger.get("attempts", []))
            model_requests += sum(row.get("kind") == "model"
                                  for row in ledger.get("attempts", []))
            unknown |= not bool(ledger.get("usage_complete"))
            reserved += sum(float(row.get("reserved_active_seconds") or 0)
                for key in ("attempts", "tool_actions") for row in ledger.get(key, [])
                if row.get("status") == "started")
    return {"current_budget_run_id": plan["budget_run_id"],
        "current_authorized_seconds": plan["budget_time_limit_seconds"] or 0,
        "current_used_seconds": float(plan["budget_time_used_seconds"] or 0),
        "remaining_active_seconds": float(plan["remaining_active_seconds"]),
        "task_authorized_seconds": sum(row["authorized_seconds"] for row in views),
        "task_used_seconds": float(task["usage"]["active_time_seconds"]),
        "reserved_active_seconds": reserved, "logical_calls": logical,
        "request_attempts": requests, "model_request_attempts": model_requests,
        "usage_unknown": unknown,
        "balance_verified": plan["status"] != "inspect_required" and not unknown,
        "call_limit": None,
        "attempt_limit": (budgets[0]["authorization"].get("resource_policy") or {}).get(
            "model_attempts") if budgets else None,
        "budgets": views}


def _autonomy_view(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    policy = snapshot["revision"]["manifest"].get("resource_policy", {})
    if policy.get("version") != "hy4-autonomy-v1":
        return None
    plans = 0
    sections: dict[str, int] = {}
    decisions: list[str] = []
    for work in snapshot["work_items"]:
        if (work.get("checkpoint") or {}).get("integrity") != "passed":
            continue
        latest = store.read_latest_checkpoint(work["work_item_id"])
        if latest is None:
            continue
        runtime = latest["envelope"]["state"].get("runtime", {})
        autonomy = runtime.get("autonomy", {})
        if not autonomy:
            continue
        plans = max(plans, len(runtime["planning_policy"]["grants"]))
        for sid, grants in autonomy["section_grants"].items():
            sections[sid] = max(sections.get(sid, 0), len(grants))
        decision = autonomy.get("decision", {})
        if decision:
            decisions.append(f"{work['kind']}: {decision['reason_code']}")
    return {"policy_version": policy["version"], "plan_extensions": plans,
            "section_extensions": sum(sections.values()),
            "last_decisions": list(dict.fromkeys(decisions)), "reserve_estimated": True}


def detail_task(task_id: str) -> dict[str, Any]:
    snapshot = store.get_runtime_snapshot(task_id)
    task = snapshot["task"]
    plan = runtime.preview_recovery_plan(task_id)
    if (plan["expected_owner_epoch"] != task["owner_epoch"]
            or plan["revision_id"] != task["current_revision_id"]
            or plan["task_status"] != task["status"]):
        raise HarnessAPIError("view_changed", "运行状态正在变化，请刷新。")
    decisions = {row["work_item_id"]: row for row in plan["work_items"]}
    work_views = []
    for work in snapshot["work_items"]:
        decision = decisions[work["work_item_id"]]
        work_views.append({"work_item_id": work["work_item_id"], "kind": work["kind"],
            "status": work["status"], "decision": decision["decision"],
            "inherit_reason": decision["reason_code"] or "accepted_bytes_and_receipts_verified",
            "candidate_hash": work["candidate_hash"], "accepted_hash": work["accepted_hash"],
            "stop_code": _safe_code(work.get("block_reason"))})
    capabilities = []
    if plan["status"] == "ready_to_continue" and plan["next_action"] == "continue":
        capabilities.append("continue")
    if plan["status"] == "budget_exhausted":
        capabilities.append("new_budget")
    delivered = (task["status"] == "delivered"
                 and task["active_revision_id"] == task["current_revision_id"])
    if delivered or (task["status"] not in {"cancelled", "failed"}
            and plan["status"] != "inspect_required"
            and not any(row["decision"] == "inspect" for row in plan["work_items"])):
        capabilities.append("new_revision")
    if task["status"] not in {"cancelled", "delivered", "failed"}:
        capabilities.append("cancel")
    preview = None
    if task["status"] in {"ready_to_preview", "awaiting_user", "delivered"}:
        try:
            identity, _raw = store.read_preview_candidate(task_id)
        except (store.HarnessConflict, store.HarnessValidationError):
            pass
        else:
            preview = identity | {"url": f"/api/v1/harness/tasks/{task_id}/preview"}
            capabilities.append("preview")
    reconcile = None
    owner = next((row for row in snapshot["attempts"]
                  if row["attempt_id"] == task["owner_attempt_id"]), None)
    if owner is not None and executor._harness_process_state(owner) == "dead":
        # Inspection offers a bounded reconciliation, never a retry/extra budget.
        # The H5 reconciler still rejects unclosed worker phases and unknown use.
        capabilities.append("reconcile")
        reconcile = {"attempt_id": owner["attempt_id"],
                     "expected_owner_epoch": owner["owner_epoch"]}
    terminal: dict[str, Any] = next((row["terminal"] for row in reversed(snapshot["attempts"])
                     if row["revision_id"] == task["current_revision_id"]
                     and row["budget_run_id"] == plan["budget_run_id"]
                     and row.get("terminal")), {})
    terminal_code = next((_safe_code(terminal.get(key))
        for key in ("stop_code", "reason_code", "stage_code")
        if _safe_code(terminal.get(key))), None)
    stop_code = terminal_code or _safe_code(plan["reason_code"])
    if task["status"] == "delivered":
        stop_code, next_step = None, "已确认的活动版本可用于阅读和答疑。"
    elif task["status"] == "cancelled":
        stop_code, next_step = "user_cancelled", "任务已取消；保留成果、未知用量与历史账本。"
    elif owner is not None:
        stop_code = "worker_interrupted_inspect" if reconcile else None
        next_step = ("旧进程已退出，可显式核对结算；未闭合活动区间将保留未知并阻断。"
                     if reconcile else "worker 持有执行权；等待进展或明确取消，不重复派发。")
    elif plan["status"] == "inspect_required":
        next_step = "完整性或结算状态无法证明，请检查运行记录；不能用重试或追加预算绕过。"
    elif "new_budget" in capabilities:
        next_step = "原额度耗尽；可明确授权活动时间增量，旧累计与局部计数保留。"
    elif preview:
        stop_code = None
        next_step = "候选已通过门槛；预览并明确确认后才切换活动版本，也可拒绝。"
    elif "continue" in capabilities:
        next_step = ("已按启动约定在首个合格小节提交后暂停；owner已释放，"
                     "可沿当前BudgetRun继续，已接受小节复核后继承。"
                     if terminal_code == "first_section_accepted_pause" else
                     "可使用当前 BudgetRun 剩余额度继续；已接受成果复核后继承。")
    else:
        next_step = "工作项受阻；核对停止原因及契约，补证或建立新版本，不能自动唤醒。"
    return {"task": _summary(task, snapshot["revision"]["revision_no"]),
        "contract": task["contract"], "plan": plan, "work_items": work_views,
        "resources": _resources(task, plan), "capabilities": capabilities,
        "stop_code": stop_code, "next_step": next_step, "preview": preview,
        "reconcile_attempt": reconcile, "research": _research_view(snapshot["work_items"]),
        "autonomy": _autonomy_view(snapshot),
        "execution_policy": snapshot["revision"]["manifest"].get("execution_policy")}


def _plan(task_id: str, request: HarnessPlanRequest | HarnessRevisionRequest) -> dict[str, Any]:
    if request.plan.task_id != task_id:
        raise HarnessAPIError("task_plan_mismatch", "恢复计划属于其他任务。")
    return request.plan.model_dump(mode="json")


def continue_task(task_id: str, request: HarnessPlanRequest) -> dict[str, Any]:
    plan = _plan(task_id, request)
    contract = store.get_task(task_id)["contract"]
    inputs = {"topic": contract["goal"], "subtopic": "；".join(contract["scope"]["included"]),
              "context": {"outline_topic": contract["goal"],
                  "prerequisites": [row["name"] for row in contract["prerequisites"]
                                    if row["status"] == "confirmed"],
                  "learning_contract": {key: value for key, value in contract.items()
                                        if key != "approval"}}}
    result = executor.start_harness_step(plan, idempotency_key=request.idempotency_key,
                                        research_inputs=inputs, run_to_preview=True)
    return _result(task_id, result, "已提交执行请求；重复请求不会派发第二个 worker。")


def new_budget(task_id: str, request: HarnessBudgetRequest) -> dict[str, Any]:
    result = runtime.authorize_new_budget_from_plan(_plan(task_id, request),
        authorized_by=request.authorized_by, authorization_reason=request.reason,
        active_time_increment_seconds=request.active_time_increment_seconds,
        idempotency_key=request.idempotency_key)
    return _result(task_id, result, "已明确追加活动时间；旧账本保留，请刷新后明确继续。")


def new_revision(task_id: str, request: HarnessRevisionRequest) -> dict[str, Any]:
    result = runtime.create_new_revision_from_plan(_plan(task_id, request),
        _confirmed_contract(request), authorized_by=request.confirmed_by,
        authorization_reason=request.reason, idempotency_key=request.idempotency_key)
    return _result(task_id, result, "已创建新契约版本；旧确认版仍可读，请刷新后明确继续。")


def cancel_task(task_id: str, request: HarnessCancelRequest) -> dict[str, Any]:
    result = executor.cancel_harness_task(task_id=task_id, **request.model_dump())
    return _result(task_id, result, "已撤销执行权；进程信号为尽力停止，未知用量保留。")


def reconcile_task(task_id: str, request: HarnessReconcileRequest) -> dict[str, Any]:
    result = executor.reconcile_harness_worker(task_id, **request.model_dump())
    return _result(task_id, result, "已核对中断结算；刷新后按服务端能力决定下一步。")


def decide_preview(task_id: str, request: HarnessPreviewDecision) -> dict[str, Any]:
    values = request.model_dump(exclude={"decision", "reason", "decided_by"})
    if request.decision == "confirmed":
        result = runtime.confirm_preview(task_id=task_id, confirmed_by=request.decided_by,
                                         reason=request.reason, **values)
        note = "已确认精确候选并切换活动版本。"
    else:
        result = runtime.reject_preview(task_id=task_id, decided_by=request.decided_by,
                                        reason=request.reason, **values)
        note = "已拒绝候选；旧确认版保持可用，可明确创建新契约版本。"
    return _result(task_id, result, note)
