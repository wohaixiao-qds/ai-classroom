"""Thin, synchronous H6 routes: SQLite/files/process work runs in FastAPI's pool."""
from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Query, Response

from app.core import harness_store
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
)
from app.services import harness_api as service
from app.services import harness_runtime

router = APIRouter(prefix="/api/v1/harness", tags=["harness"])


def _call[T](action: Callable[[], T]) -> T:
    try:
        return action()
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
def contract_preview(contract: LearningContract) -> object:
    return service.review_contract(contract)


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
