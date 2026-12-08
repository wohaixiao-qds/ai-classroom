"""H6 HTTP application boundary over the existing deterministic H5 runtime.

No initialization, automatic recovery or model authorization is performed here.
All responses are projections; owner capabilities and source material stay local.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from typing import Any

from app.core import harness_store as store
from app.core.config import settings
from app.core.harness_policy import task_policy
from app.core.harness_resources import (
    COST_CONTROL,
    OUTLINE_MODEL_POLICY,
    select_policy,
)
from app.core.harness_sources import FixedSourcesError
from app.core.trace import digest
from app.schemas.harness import (
    Applicability,
    EvidenceRequirement,
    LearningContract,
    LearningOperation,
    LearningScope,
    PassCriterion,
    Prerequisite,
    approve_contract,
    contract_digest,
)
from app.schemas.jobs import (
    HarnessBudgetRequest,
    HarnessCancelRequest,
    HarnessConfirmation,
    HarnessPlanRequest,
    HarnessPreviewDecision,
    HarnessReconcileRequest,
    HarnessRevisionRequest,
    HarnessTaskCreate,
    OutlineProvenanceCorrection,
    SystemOutlineFeedbackSupplement,
    SystemOutlinePreviewDecision,
)
from app.schemas.outline_harness import (
    OutlineIntent,
    OutlineIntentPreview,
    OutlineModelPolicy,
    OutlineTaskCreate,
)
from app.services import executor
from app.services import harness_runtime as runtime


class HarnessAPIError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def review_contract(contract: LearningContract, policy_version: str = "legacy-default",
                    ) -> dict[str, Any]:
    draft = contract.model_copy(update={"approval": None})
    # Preview only: the exact cost hash is checked again when creating the Task.
    policy = (dict(COST_CONTROL)
              if policy_version == "cost-control-v1" else select_policy(policy_version))
    return {"contract": draft, "contract_hash": contract_digest(draft),
            "resource_policy": policy, "resource_policy_hash": digest(policy)}


def _policy_options() -> list[dict[str, Any]]:
    from app.core.harness_resources import selectable_policies

    return selectable_policies()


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
            "outline_decision_status": task.get("outline_decision_status"),
            "revision_id": task["current_revision_id"],
            "revision_no": revision_no if revision_no is not None else task["revision_no"],
            "active_revision_id": task.get("active_revision_id"),
            "contract_version": task["contract_version"],
            "artifact_type": task.get("artifact_type", "course"),
            "created_at": task["created_at"], "updated_at": task["updated_at"]}


def list_tasks(limit: int = 100) -> list[dict[str, Any]]:
    return [_summary(task) for task in store.list_tasks(limit)]


def _outline_contract(intent: OutlineIntent) -> LearningContract:
    topic_hash = digest({"topic": unicodedata.normalize("NFKC", intent.topic).casefold().strip()})
    conditions = [*intent.technical_versions, *intent.environment_conditions]
    if not conditions:
        conditions = [
            "目标版本与运行环境未限定；调研须记录公开资料可确认的适用条件和未知项。"
        ]
    return LearningContract(
        contract_id=f"outline-{topic_hash[:24]}",
        version=1,
        goal=intent.learning_goal,
        scope=LearningScope(included=intent.included, excluded=intent.excluded),
        operations=[LearningOperation(id=row.id, action=row.action,
            evidence_of_mastery=row.evidence_of_mastery) for row in intent.outcomes],
        pass_criteria=[PassCriterion(id=row.id, description=row.evidence_of_mastery)
                       for row in intent.outcomes],
        depth=intent.depth,
        prerequisites=[Prerequisite(name=row.name, status=row.status, reason=row.reason)
                       for row in intent.prerequisites],
        evidence_requirements=[EvidenceRequirement(
            id="public-source-support",
            description=("大纲事实和公开实践须能定位到真实公开来源、场景及已知版本限制；"
                         "未找到时保留具体缺口，不推断为已支持。"),
            required=True,
            source_types=["official_documentation", "public_engineering_experience"],
        )],
        applicability=Applicability(conditions=conditions, limitations=[
            "本 Task 只生成、审查和确认系统课程大纲，不生成整书正文、不发布课程、不写入外部知识库。"
        ]),
    )


def preview_outline_intent(intent: OutlineIntent, policy_version: str = "hy4-autonomy-v1",
                           ) -> dict[str, Any]:
    _outline_contract(intent)
    audience = intent.audience_background.strip() or "尚未限定的起点"
    outcome = intent.outcomes[0].action
    versions = "、".join(intent.technical_versions) or "由调研标记实际版本差异"
    suggestion = (f"建议定位：面向{audience}，围绕“{intent.topic}”达到“{outcome}”；"
                  f"版本范围{versions}。这是可编辑建议，确认目标后才创建系统课程任务。")
    policy = next(row for row in _policy_options() if row["version"] == policy_version)
    return OutlineIntentPreview(
        intent=intent,
        intent_hash=digest(intent.model_dump(mode="json")),
        suggested_positioning=suggestion,
        resource_policy=policy["policy"], resource_policy_hash=policy["policy_hash"],
        model_policy=OutlineModelPolicy(),
    ).model_dump(mode="json")


def create_outline_task(request: OutlineTaskCreate) -> dict[str, Any]:
    resources = select_policy(request.resource_policy_version,
                              request.expected_resource_policy_hash)
    intent = request.intent
    intent_hash = digest(intent.model_dump(mode="json"))
    if intent_hash != request.expected_intent_hash:
        raise HarnessAPIError("outline_intent_hash_mismatch",
                              "定位内容已变化，请重新预览并确认当前版本。")
    contract = _outline_contract(intent)
    contract = approve_contract(contract, confirmed_by=request.confirmed_by,
                                confirmed_at=datetime.now(UTC))
    project_hash = digest({"topic": unicodedata.normalize(
        "NFKC", intent.topic).casefold().strip()})
    try:
        result = runtime.start_approved_harness_task(
            project_key=f"system-outline-{project_hash[:24]}",
            contract=contract,
            authorized_by=request.confirmed_by,
            authorization_reason=(
                "用户在生成中心明确确认系统课程目标；仅授权大纲节点与单 Task 资源策略。"
            ),
            idempotency_key=request.idempotency_key,
            artifact_type="system_outline",
            outline_intent=intent.model_dump(mode="json"),
            model_policy=OUTLINE_MODEL_POLICY,
            resource_policy_override=resources,
        )
    except FixedSourcesError as error:
        raise HarnessAPIError(str(error), "任务输入校验失败，未创建任务。") from error
    return _result(result["task_id"], result,
                   "已按确认的定位创建系统课程大纲 Task；尚未派发模型请求。")


def _artifact_type(task_id: str) -> str:
    snapshot = store.get_runtime_snapshot(task_id)
    return str(snapshot["revision"]["manifest"].get("artifact_type", "course"))


def _require_course_task(task_id: str) -> None:
    if _artifact_type(task_id) != "course":
        raise HarnessAPIError("outline_action_not_available",
                              "系统课程大纲使用独立阶段入口；当前通用课程操作不可用。")


def _require_system_outline_task(task_id: str) -> None:
    if _artifact_type(task_id) != "system_outline":
        raise HarnessAPIError("system_outline_required", "该操作仅适用于系统课程大纲。")


def system_outline_preview(task_id: str) -> dict[str, Any]:
    """Read the exact accepted outline and contract mapping prepared for review."""
    _require_system_outline_task(task_id)
    try:
        return store.read_system_outline_preview(task_id)
    except (store.HarnessConflict, store.HarnessValidationError) as error:
        raise HarnessAPIError("outline_preview_unavailable", str(error)) from error


def decide_system_outline_preview(
    task_id: str, request: SystemOutlinePreviewDecision,
) -> dict[str, Any]:
    """Persist a human decision without publishing a course revision."""
    _require_system_outline_task(task_id)
    try:
        return store.decide_system_outline_preview(
            task_id=task_id,
            expected_revision_id=request.expected_revision_id,
            expected_owner_epoch=request.expected_owner_epoch,
            expected_preview_hash=request.expected_preview_hash,
            decision=request.decision,
            decided_by=request.decided_by,
            reason=request.reason,
            idempotency_key=request.idempotency_key,
            feedback=request.feedback.model_dump() if request.feedback is not None else None,
        )
    except (store.HarnessConflict, store.HarnessValidationError) as error:
        raise HarnessAPIError("outline_preview_decision_conflict", str(error)) from error


def outline_repair_feedback(task_id: str) -> dict[str, Any] | None:
    from app.services.system_outline import policy_hash

    feedback = store.read_system_outline_feedback(task_id, include_resolved=True)
    if feedback is None:
        return None
    snapshot = store.get_runtime_snapshot(task_id)
    compose = next(w for w in snapshot["work_items"] if w["work_key"] == "outline_compose")
    return {key: feedback[key] for key in (
        "decision_id", "reason", "decided_by", "feedback", "candidate_hash", "supplements",
    )} | {
        "expected_revision_id": snapshot["revision"]["revision_id"],
        "expected_owner_epoch": snapshot["task"]["owner_epoch"],
        "expected_policy_hash": policy_hash(),
        "can_append": (snapshot["task"]["owner_attempt_id"] is None
                       and compose["status"] == "needs_revision"
                       and compose["candidate_hash"] == feedback["candidate_hash"]
                       and not feedback["supplements"]),
    }


def append_outline_provenance(
    task_id: str, request: OutlineProvenanceCorrection,
) -> dict[str, Any]:
    from app.services import outline_provenance

    _require_system_outline_task(task_id)
    try:
        return outline_provenance.append(task_id, request.model_dump())
    except (store.HarnessConflict, store.HarnessValidationError) as error:
        raise HarnessAPIError("outline_provenance_conflict", str(error)) from error


def append_outline_feedback(
    task_id: str, request: SystemOutlineFeedbackSupplement,
) -> dict[str, Any]:
    _require_system_outline_task(task_id)
    try:
        return store.append_system_outline_feedback(task_id=task_id, **request.model_dump())
    except (store.HarnessConflict, store.HarnessValidationError) as error:
        raise HarnessAPIError("outline_feedback_supplement_conflict", str(error)) from error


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
    gaps = list(dict.fromkeys([*state.get("coverage_gaps", []),
                               *state.get("validation_errors", [])]))
    if len(saved_urls) >= 6:
        # A restricted save retains historical diagnostics. Do not present an
        # old source-count failure as the current count or as review acceptance.
        gaps = [(f"历史诊断（当前已保存{len(saved_urls)}个有效要点来源；数量不代替审查结论）：{gap}"
                 if gap.startswith("来源只有 ") else gap) for gap in gaps]
    return {"phase": state["phase"], "points": len(state["points"]),
        "gaps": gaps,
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
                              if request.execution_policy else None),
            resource_policy_override=select_policy(request.resource_policy_version,
                                                    request.expected_resource_policy_hash))
    except FixedSourcesError as error:
        raise HarnessAPIError(str(error), "冻结原文不可读或哈希不符，未创建任务。") from error
    return _result(result["task_id"], result, "已保存完整契约并创建任务；可明确开始执行。")


def _safe_code(value: Any) -> str | None:
    return (value if isinstance(value, str)
            and re.fullmatch(r"[a-z][a-z0-9_]{0,127}", value) else None)


def _resources(task: dict[str, Any], plan: dict[str, Any],
               policy: dict[str, Any]) -> dict[str, Any]:
    budgets = store.list_budget_runs(task["task_id"])
    is_cost = policy.get("version") == "cost-control-v1"
    views, logical, requests, reserved, unknown = [], 0, 0, 0.0, False
    model_requests = 0
    for budget in budgets:
        used = budget["used"]
        budget_is_cost = (budget["authorization"].get("resource_policy") or {}).get(
            "version") == "cost-control-v1"
        views.append({"budget_run_id": budget["budget_run_id"], "ordinal": budget["ordinal"],
            "status": budget["status"],
            "authority": "cost_accounts" if budget_is_cost else "legacy_runs",
            "authorized_seconds": None if budget_is_cost else budget["active_time_limit_seconds"],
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
    return {"authority": "cost_accounts" if is_cost else "legacy_runs",
        "resource_policy_version": policy.get("version", "legacy-default"),
        "current_budget_run_id": plan["budget_run_id"],
        "current_authorized_seconds": None if is_cost else plan["budget_time_limit_seconds"] or 0,
        "current_used_seconds": float(plan["budget_time_used_seconds"] or 0),
        "remaining_active_seconds": None if is_cost else float(plan["remaining_active_seconds"]),
        "task_authorized_seconds": None if is_cost else sum(
            row["authorized_seconds"] or 0 for row in views),
        "task_used_seconds": float(task["usage"]["active_time_seconds"]),
        "reserved_active_seconds": reserved, "logical_calls": logical,
        "request_attempts": requests, "model_request_attempts": model_requests,
        "usage_unknown": unknown,
        "balance_verified": not is_cost and plan["status"] != "inspect_required" and not unknown,
        "call_limit": None,
        "attempt_limit": None if is_cost else policy.get("model_attempts"),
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


@task_policy
def detail_task(task_id: str) -> dict[str, Any]:
    snapshot = store.get_runtime_snapshot(task_id)
    task = snapshot["task"]
    manifest = snapshot["revision"].get("manifest", {})
    task_view = _summary(task, snapshot["revision"]["revision_no"])
    task_view["artifact_type"] = manifest.get("artifact_type", "course")
    outline_decision = snapshot.get("system_outline_decision")
    task_view["outline_decision_status"] = outline_decision["status"] if outline_decision else None
    plan = runtime.recovery_plan_from_snapshot(snapshot)
    if (plan["expected_owner_epoch"] != task["owner_epoch"]
            or plan["revision_id"] != task["current_revision_id"]
            or plan["task_status"] != task["status"]):
        raise HarnessAPIError("view_changed", "运行状态正在变化，请刷新。")
    decisions = {row["work_item_id"]: row for row in plan["work_items"]}
    work_views = []
    for work in snapshot["work_items"]:
        decision = decisions[work["work_item_id"]]
        prior_attempt = next((row for row in reversed(snapshot["attempts"])
                              if row.get("work_item_id") == work["work_item_id"]
                              and row.get("terminal")), None)
        attempt_terminal = prior_attempt.get("terminal", {}) if prior_attempt else {}
        terminal_reason = next((attempt_terminal.get(key) for key in (
            "stop_code", "reason_code", "stage_code") if attempt_terminal.get(key)), None)
        work_views.append({"work_item_id": work["work_item_id"], "work_key": work["work_key"],
            "kind": work["kind"],
            "status": work["status"], "decision": decision["decision"],
            "inherit_reason": decision["reason_code"] or "accepted_bytes_and_receipts_verified",
            "candidate_hash": work["candidate_hash"], "accepted_hash": work["accepted_hash"],
            "stop_code": _safe_code(decision["reason_code"]),
            "reason_category": decision["reason_category"],
            "reason_sources": {**decision["reason_sources"],
                               "attempt_terminal": _safe_code(terminal_reason)}})
    capabilities = []
    artifact_type = str(snapshot["revision"]["manifest"].get("artifact_type", "course"))
    if (plan["status"] == "ready_to_continue" and plan["next_action"] == "continue"):
        capabilities.append("continue")
    from app.core import cost_store
    from app.core.cost_runtime import controlled

    if plan["status"] == "budget_exhausted" and not controlled():
        capabilities.append("new_budget")
    delivered = (task["status"] == "delivered"
                 and task["active_revision_id"] == task["current_revision_id"])
    if (artifact_type == "course" and not manifest.get("outline_course_handoff")) and (
            delivered or (task["status"] not in {"cancelled", "failed"}
            and plan["status"] != "inspect_required"
            and not any(row["decision"] == "inspect" for row in plan["work_items"]))):
        capabilities.append("new_revision")
    if task["status"] not in {"cancelled", "delivered", "failed"}:
        capabilities.append("cancel")
    preview = None
    system_outline_preview_view = None
    if artifact_type == "course" and task["status"] in {
            "ready_to_preview", "awaiting_user", "delivered"}:
        try:
            identity, _raw = store.read_preview_candidate(task_id)
        except (store.HarnessConflict, store.HarnessValidationError):
            pass
        else:
            preview = identity | {"url": f"/api/v1/harness/tasks/{task_id}/preview"}
            capabilities.append("preview")
    if artifact_type == "system_outline":
        try:
            system_outline_preview_view = system_outline_preview(task_id)
        except (HarnessAPIError, store.HarnessConflict, store.HarnessValidationError):
            system_outline_preview_view = None
        if system_outline_preview_view is not None:
            capabilities.append("outline_preview")
            if system_outline_preview_view.get("status") == "ready":
                capabilities.append("outline_decision")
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
    stop_code = (_safe_code(plan["reason_code"])
                 if plan["status"] in {"blocked", "inspect_required", "budget_exhausted"}
                 else terminal_code or _safe_code(plan["reason_code"]))
    if artifact_type == "system_outline":
        accepted_research = any(w["work_key"] == "curriculum_research"
                                and w["status"] == "accepted" for w in snapshot["work_items"])
        if task["status"] == "cancelled":
            stop_code, next_step = "user_cancelled", "任务已取消；保留调研成果与历史账本。"
        elif reconcile:
            stop_code = "worker_interrupted_inspect"
            next_step = "调研进程已退出，须先显式核对结算；不会显示为正在运行或自动重派。"
        elif owner is not None:
            stop_code = None
            next_step = "系统课程大纲正在执行；已保存目录可读，查看实际阶段与具名反馈。"
        elif any(w["work_key"] == "outline_review" and w["status"] == "accepted"
                 for w in snapshot["work_items"]):
            if (system_outline_preview_view is not None
                    and system_outline_preview_view["status"] == "confirmed"):
                stop_code = "outline_confirmed_handoff_not_implemented"
                next_step = ("大纲已确认，本期确认阶段完成；此精确版本的决定已持久保存。"
                             "可在目录第一课核对学习要求并独立授权生成；大纲确认不会自动出课或发布。")
            elif system_outline_preview_view is not None:
                stop_code = "outline_preview_ready"
                next_step = ("目录独立审查与单课契约映射已完成；可阅读精确版本摘要，"
                             "由用户决定确认或拒绝，本片不生成正文、不发布课程。")
            else:
                stop_code = "outline_contract_mapping_ready"
                next_step = ("目录独立审查与单课契约映射已完成；可阅读交接摘要，"
                             "审阅确认入口尚未就绪。")
        elif "continue" in capabilities:
            stop_code = None
            next_step = "可沿原报告、Task与共享预算继续大纲编排/独立审查/具名返修。"
        elif accepted_research:
            next_step = "系统课程大纲暂不可继续；已接受研究与已保存目录保留，检查具体停止原因。"
        else:
            next_step = "系统课程调研受阻；保留报告、来源与实际用量，请核对具体原因。"
    elif task["status"] == "delivered":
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
    curriculum_research, curriculum_error = None, None
    outline_candidate, outline_error = None, None
    outline_contract_mapping = None
    if artifact_type == "system_outline":
        try:
            curriculum_research = outline_research_view(task_id)
        except (ValueError, KeyError, store.HarnessValidationError) as error:
            curriculum_error = (
                "调研检查点完整性未通过，保留任务诊断并禁止据此继续：" + str(error)[:500])
        try:
            from app.services.system_outline import view

            outline_candidate = view(task_id)
        except (ValueError, KeyError, store.HarnessValidationError) as error:
            outline_error = "大纲候选完整性未通过：" + str(error)[:500]
        if outline_candidate and outline_candidate.get("outline"):
            from app.services.system_outline_contracts import project

            outline_contract_mapping = project(task_id)
    from app.services import outline_provenance

    return {"task": task_view,
        "contract": task["contract"], "plan": plan, "work_items": work_views,
        "resources": _resources(task, plan,
            snapshot["revision"]["resource_execution_policy"]["resource_policy"]),
        "capabilities": capabilities,
        "cost_view": (cost_store.scope_view("task:" + task_id).model_dump(mode="json")
            if cost_store.scope_exists("task:" + task_id) else None),
        "stop_code": stop_code, "next_step": next_step, "preview": preview,
        "reconcile_attempt": reconcile, "research": (None if artifact_type == "system_outline"
            else _research_view(snapshot["work_items"])),
        "curriculum_research": curriculum_research,
        "curriculum_research_error": curriculum_error,
        "outline_candidate": outline_candidate, "outline_candidate_error": outline_error,
        "outline_contract_mapping": outline_contract_mapping,
        "system_outline_preview": system_outline_preview_view,
        "outline_provenance": (outline_provenance.view(task_id)
            if artifact_type == "system_outline" else None),
        "outline_repair_feedback": (outline_repair_feedback(task_id)
            if artifact_type == "system_outline" else None),
        "autonomy": _autonomy_view(snapshot),
        "execution_policy": snapshot["revision"]["manifest"].get("execution_policy"),
        "artifact_type": artifact_type,
        "outline_intent": manifest.get("outline_intent")}


@task_policy
def outline_research_view(task_id: str) -> dict[str, Any] | None:
    from app.services.harness_outline_research import view
    return view(task_id)


@task_policy
def outline_snapshot(task_id: str, url: str, offset: int, length: int) -> dict[str, Any]:
    from app.services.evidence import snapshot_window
    from app.services.harness_outline_research import current_state
    if _artifact_type(task_id) != "system_outline":
        raise HarnessAPIError("outline_required", "该任务不是系统课程调研。")
    try:
        state = current_state(task_id)
    except (ValueError, KeyError, store.HarnessValidationError) as error:
        raise HarnessAPIError("curriculum_snapshot_integrity", "调研快照完整性未通过。") from error
    page = state["pages"].get(url) if state else None
    if page is None:
        raise HarnessAPIError("source_not_saved", "该来源尚无本任务已登记快照。")
    body = page["body"]
    start, end, _ = snapshot_window(body, offset, length)
    return {"url": url, "sha256": page["sha256"], "offset": start, "end": end,
            "total": len(body), "text": body[start:end],
            "capture_status": page["capture"].get("status", "unknown")}


def _plan(task_id: str, request: HarnessPlanRequest | HarnessRevisionRequest) -> dict[str, Any]:
    if request.plan.task_id != task_id:
        raise HarnessAPIError("task_plan_mismatch", "恢复计划属于其他任务。")
    # Preserve field presence: absent legacy fields are not null additions to
    # the content-addressed recovery plan; explicitly submitted cost=None stays.
    return request.plan.model_dump(mode="json", exclude_unset=True)


@task_policy
def continue_task(task_id: str, request: HarnessPlanRequest) -> dict[str, Any]:
    plan = _plan(task_id, request)
    snapshot = store.get_runtime_snapshot(task_id)
    manifest = snapshot["revision"]["manifest"]
    contract = store.get_task(task_id)["contract"]
    if manifest.get("artifact_type") == "system_outline":
        intent = manifest.get("outline_intent")
        if not isinstance(intent, dict):
            raise HarnessAPIError("outline_intent_missing", "系统课程定位产物缺失，不能继续。")
        inputs = {"topic": intent["topic"], "subtopic": "系统课程领域结构",
                  "context": {"outline_intent": intent,
                              "learning_goal": contract["goal"],
                              "scope": contract["scope"],
                              "harness_contract_ref": {
                                  "contract_id": manifest["contract_id"],
                                  "version": manifest["contract_version"],
                                  "contract_hash": manifest["contract_hash"],
                              }}}
        if manifest.get("outline_rerun"):
            from app.services.outline_provenance import effective

            inputs["context"]["effective_provenance"] = effective(task_id)
    else:
        inputs = {"topic": contract["goal"], "subtopic": "；".join(contract["scope"]["included"]),
                  "context": {"outline_topic": contract["goal"],
                      "prerequisites": [row["name"] for row in contract["prerequisites"]
                                        if row["status"] == "confirmed"],
                      "learning_contract": {key: value for key, value in contract.items()
                                            if key != "approval"}}}
    if manifest.get("outline_course_handoff"):
        inputs["context"]["outline_course_handoff"] = manifest["outline_course_handoff"]
        inputs["context"]["parent_sources_are_reference_only"] = True
    result = executor.start_harness_step(plan, idempotency_key=request.idempotency_key,
                                        research_inputs=inputs,
                                        run_to_preview=True)
    return _result(task_id, result, "已提交执行请求；重复请求不会派发第二个 worker。")


def new_budget(task_id: str, request: HarnessBudgetRequest) -> dict[str, Any]:
    _require_course_task(task_id)
    result = runtime.authorize_new_budget_from_plan(_plan(task_id, request),
        authorized_by=request.authorized_by, authorization_reason=request.reason,
        active_time_increment_seconds=request.active_time_increment_seconds,
        idempotency_key=request.idempotency_key)
    return _result(task_id, result, "已明确追加活动时间；旧账本保留，请刷新后明确继续。")


def new_revision(task_id: str, request: HarnessRevisionRequest) -> dict[str, Any]:
    _require_course_task(task_id)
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
    _require_course_task(task_id)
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
