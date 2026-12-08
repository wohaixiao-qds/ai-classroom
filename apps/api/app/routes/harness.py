"""Thin, synchronous H6 routes: SQLite/files/process work runs in FastAPI's pool."""
from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Response

from app.core import harness_store, outline_intent_store
from app.schemas.cost import ResourcePolicyVersion
from app.schemas.csl import CourseV2
from app.schemas.harness import ContractValidationError, LearningContract
from app.schemas.jobs import (
    HarnessBudgetRequest,
    HarnessCancelRequest,
    HarnessContractReview,
    HarnessOperationResult,
    HarnessPlanRequest,
    HarnessPreviewDecision,
    HarnessReconcileRequest,
    HarnessRecoveryPlan,
    HarnessRevisionRequest,
    HarnessTaskCreate,
    HarnessTaskDetail,
    HarnessTaskSummary,
    OutlineProvenanceCorrection,
    OutlineProvenanceResult,
    SystemOutlineFeedbackSupplement,
    SystemOutlineFeedbackSupplementResult,
    SystemOutlinePreviewDecision,
    SystemOutlinePreviewDecisionResult,
    SystemOutlinePreviewView,
)
from app.schemas.outline_course import OutlineCourseAuthorization, OutlineCourseView
from app.schemas.outline_harness import (
    CurriculumSnapshotView,
    OutlineChatConfirm,
    OutlineChatSend,
    OutlineChatSession,
    OutlineChatSessionCreate,
    OutlineIntentPreview,
    OutlineIntentPreviewRequest,
    OutlineTaskCreate,
    OutlineTaskCreated,
)
from app.schemas.outline_rerun import OutlineRerunAuthorization, OutlineRerunView
from app.schemas.research_recovery import (
    ResearchCandidateReviewApproval,
    ResearchEvidenceRecoveryApproval,
    ResearchEvidenceRecoveryView,
    ResearchReviewRepairApproval,
)
from app.services import harness_api as service
from app.services import (
    harness_runtime,
    outline_course,
    outline_intent,
    outline_rerun,
    research_candidate_review,
    research_evidence_recovery,
    research_review_repair,
)

router = APIRouter(prefix="/api/v1/harness", tags=["harness"])


@router.post("/outlines/chats", response_model=OutlineChatSession)
def outline_chat_create(request: OutlineChatSessionCreate) -> object:
    return _call(lambda: outline_intent.get_session(
        outline_intent_store.create(request.idempotency_key)))


@router.get("/outlines/chats/{session_id}", response_model=OutlineChatSession)
def outline_chat_read(session_id: str) -> object:
    return _call(lambda: outline_intent.get_session(session_id))


@router.post("/outlines/chats/{session_id}/confirm", response_model=OutlineChatSession)
def outline_chat_confirm(session_id: str, request: OutlineChatConfirm) -> object:
    return _call(lambda: outline_intent.confirm_session(session_id, request))


@router.post("/outlines/chats/{session_id}/messages", response_model=OutlineChatSession)
def outline_chat_send(session_id: str, request: OutlineChatSend,
                      background: BackgroundTasks) -> object:
    def send() -> OutlineChatSession:
        created, binding = outline_intent_store.begin(
            session_id, request.request_id, request.expected_version, request.text)
        if created:
            background.add_task(outline_intent.process, session_id, request.request_id, binding)
        return outline_intent.get_session(session_id)
    return _call(send)


@router.post("/outlines/chats/{session_id}/messages/{request_id}/stop",
             response_model=OutlineChatSession)
def outline_chat_stop(session_id: str, request_id: str) -> object:
    def stop() -> OutlineChatSession:
        outline_intent_store.cancel(session_id, request_id)
        return outline_intent.get_session(session_id)
    return _call(stop)


@router.get("/tasks/{task_id}/curriculum-snapshot", response_model=CurriculumSnapshotView)
def curriculum_snapshot(task_id: str, url: str = Query(min_length=1, max_length=2000),
                        offset: int = Query(default=0, ge=0),
                        length: int = Query(default=4000, ge=1, le=8000)) -> object:
    return _call(lambda: service.outline_snapshot(task_id, url, offset, length))


def _call[T](action: Callable[[], T]) -> T:
    from app.core.cost_runtime import CostControlStop

    try:
        return action()
    except CostControlStop as error:
        raise HTTPException(409, {"code": "cost_control_stop", "message": "成本控制暂停",
            "cost_decision": error.decision.model_dump(mode="json")}) from error
    except service.HarnessAPIError as error:
        raise HTTPException(409, {"code": error.code, "message": str(error)}) from error
    except harness_store.HarnessNotFound as error:
        raise HTTPException(404, {
            "code": "harness_not_found", "message": "任务或运行索引不存在；本接口不会自动迁移。",
        }) from error
    except harness_store.HarnessConflict as error:
        raise HTTPException(409, {
            "code": "state_conflict", "message": "状态或请求已冲突，请刷新；不会自动重提操作。",
        }) from error
    except ContractValidationError as error:
        raise HTTPException(422, {"code": error.code, "message": "学习契约确认无效。"}) from error
    except harness_store.HarnessValidationError as error:
        raise HTTPException(409, {
            "code": "invariant_blocked", "message": "身份、依赖或产物核验失败，请检查运行记录。",
        }) from error
    except harness_runtime.RecoveryPlanError as error:
        code = "stale_plan" if "stale" in str(error) else "operation_blocked"
        raise HTTPException(409, {"code": code,
            "message": "计划已过期，请刷新。" if code == "stale_plan"
            else "当前状态不允许此操作；未知结算必须先检查，不能用追加资源绕过。"}) from error
    except OSError as error:
        raise HTTPException(409, {
            "code": "local_io_unavailable", "message": "本地产物或进程操作暂不可用；请刷新并检查。",
        }) from error


@router.post("/contracts/preview", response_model=HarnessContractReview)
def contract_preview(contract: LearningContract,
                     resource_policy_version: ResourcePolicyVersion = "legacy-default") -> object:
    return _call(lambda: service.review_contract(contract, resource_policy_version))


@router.post("/outlines/intent-preview", response_model=OutlineIntentPreview)
def outline_intent_preview(request: OutlineIntentPreviewRequest) -> object:
    return service.preview_outline_intent(request.intent, request.resource_policy_version)


@router.post("/outlines/tasks", response_model=OutlineTaskCreated)
def outline_task_create(request: OutlineTaskCreate) -> object:
    return _call(lambda: service.create_outline_task(request))


@router.get("/tasks", response_model=list[HarnessTaskSummary])
def task_list(limit: int = Query(default=100, ge=1, le=200)) -> object:
    return _call(lambda: service.list_tasks(limit))


@router.post("/tasks", response_model=HarnessOperationResult)
def task_create(request: HarnessTaskCreate) -> object:
    return _call(lambda: service.create_task(request))


@router.get("/tasks/{task_id}", response_model=HarnessTaskDetail)
def task_detail(task_id: str) -> object:
    return _call(lambda: service.detail_task(task_id))


@router.get("/tasks/{task_id}/recovery-plan", response_model=HarnessRecoveryPlan)
def recovery_plan(task_id: str) -> object:
    return _call(lambda: harness_runtime.preview_recovery_plan(task_id))


@router.get("/tasks/{task_id}/research-evidence-recovery",
            response_model=ResearchEvidenceRecoveryView)
def research_evidence_recovery_preview(task_id: str) -> object:
    return _call(lambda: research_evidence_recovery.preview(task_id))


@router.post("/tasks/{task_id}/research-evidence-recovery",
             response_model=ResearchEvidenceRecoveryView)
def research_evidence_recovery_execute(
    task_id: str, request: ResearchEvidenceRecoveryApproval,
) -> object:
    return _call(lambda: research_evidence_recovery.approve_and_execute(task_id, request))


@router.post("/tasks/{task_id}/research-evidence-recovery/review",
             response_model=ResearchEvidenceRecoveryView)
def research_evidence_recovery_review(
    task_id: str, request: ResearchEvidenceRecoveryApproval,
) -> object:
    return _call(lambda: research_evidence_recovery.approve_unsent_review(task_id, request))


@router.get("/tasks/{task_id}/research-candidate-review",
            response_model=ResearchEvidenceRecoveryView)
def research_candidate_review_preview(task_id: str) -> object:
    return _call(lambda: research_candidate_review.preview(task_id))


@router.post("/tasks/{task_id}/research-candidate-review",
             response_model=ResearchEvidenceRecoveryView)
def research_candidate_review_execute(
    task_id: str, request: ResearchCandidateReviewApproval,
) -> object:
    return _call(lambda: research_candidate_review.approve_and_execute(task_id, request))


@router.get("/tasks/{task_id}/research-review-repair",
            response_model=ResearchEvidenceRecoveryView)
def research_review_repair_preview(task_id: str) -> object:
    return _call(lambda: research_review_repair.preview(task_id))


@router.post("/tasks/{task_id}/research-review-repair",
             response_model=ResearchEvidenceRecoveryView)
def research_review_repair_execute(task_id: str, request: ResearchReviewRepairApproval) -> object:
    return _call(lambda: research_review_repair.approve_and_execute(task_id, request))


@router.post("/tasks/{task_id}/continue", response_model=HarnessOperationResult)
def task_continue(task_id: str, request: HarnessPlanRequest) -> object:
    return _call(lambda: service.continue_task(task_id, request))


@router.post("/tasks/{task_id}/new-budget", response_model=HarnessOperationResult)
def task_budget(task_id: str, request: HarnessBudgetRequest) -> object:
    return _call(lambda: service.new_budget(task_id, request))


@router.post("/tasks/{task_id}/new-revision", response_model=HarnessOperationResult)
def task_revision(task_id: str, request: HarnessRevisionRequest) -> object:
    return _call(lambda: service.new_revision(task_id, request))


@router.post("/tasks/{task_id}/cancel", response_model=HarnessOperationResult)
def task_cancel(task_id: str, request: HarnessCancelRequest) -> object:
    return _call(lambda: service.cancel_task(task_id, request))


@router.post("/tasks/{task_id}/reconcile", response_model=HarnessOperationResult)
def task_reconcile(task_id: str, request: HarnessReconcileRequest) -> object:
    return _call(lambda: service.reconcile_task(task_id, request))


@router.get("/tasks/{task_id}/preview", response_model=CourseV2)
def task_preview(task_id: str) -> Response:
    selection, raw = _call(lambda: harness_store.read_preview_candidate(task_id))
    return Response(raw, media_type="application/json", headers={"Cache-Control": "no-store",
        "ETag": f'"{selection["candidate_hash"]}"'})


@router.post("/tasks/{task_id}/preview-decision", response_model=HarnessOperationResult)
def preview_decision(task_id: str, request: HarnessPreviewDecision) -> object:
    return _call(lambda: service.decide_preview(task_id, request))


@router.post("/tasks/{task_id}/outline-provenance-corrections",
             response_model=OutlineProvenanceResult)
def outline_provenance_correction(task_id: str, request: OutlineProvenanceCorrection) -> object:
    return _call(lambda: service.append_outline_provenance(task_id, request))


@router.post("/tasks/{task_id}/outline-feedback-supplements",
             response_model=SystemOutlineFeedbackSupplementResult)
def outline_feedback_supplement(
    task_id: str, request: SystemOutlineFeedbackSupplement,
) -> object:
    return _call(lambda: service.append_outline_feedback(task_id, request))


@router.get("/tasks/{task_id}/outline-preview", response_model=SystemOutlinePreviewView)
def system_outline_preview(task_id: str) -> object:
    return _call(lambda: service.system_outline_preview(task_id))


@router.post("/tasks/{task_id}/outline-preview-decision",
             response_model=SystemOutlinePreviewDecisionResult)
def system_outline_preview_decision(
    task_id: str, request: SystemOutlinePreviewDecision,
) -> object:
    return _call(lambda: service.decide_system_outline_preview(task_id, request))


@router.get("/tasks/{task_id}/outline-course", response_model=OutlineCourseView)
def outline_course_read(task_id: str, resource_policy_version: ResourcePolicyVersion =
                        "cost-control-v1") -> object:
    return _call(lambda: outline_course.describe(task_id, resource_policy_version))


@router.post("/tasks/{task_id}/outline-course", response_model=OutlineCourseView)
def outline_course_authorize(task_id: str, request: OutlineCourseAuthorization) -> object:
    return _call(lambda: outline_course.authorize(task_id, request))


@router.get("/tasks/{task_id}/outline-rerun", response_model=OutlineRerunView)
def outline_rerun_read(task_id: str) -> object:
    return _call(lambda: outline_rerun.describe(task_id))


@router.post("/tasks/{task_id}/outline-rerun", response_model=OutlineRerunView)
def outline_rerun_authorize(task_id: str, request: OutlineRerunAuthorization) -> object:
    return _call(lambda: outline_rerun.authorize(task_id, request))
