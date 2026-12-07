"""课表路由:GET /api/v1/catalog(四泳道)+ POST /api/v1/catalog/action(记意图)。

点击动作只落「意图」(Option B):备课=P2、调研=P3 未建时先接住不造逻辑;
确认/忽略维护衍生候选池。都不碰只读 vault。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from app.core.catalog_store import record_action
from app.core.harness_store import HarnessStoreError
from app.routes.cost import _call as cost_call
from app.schemas.catalog import ActionResult, Catalog, CatalogAction
from app.schemas.cost import CostErrorResponse
from app.services import job_lifecycle
from app.services.catalog import build_catalog

router = APIRouter(prefix="/api/v1", tags=["catalog"])


@router.get("/courses/{course_id}", response_class=Response)
def read_course(course_id: str) -> Response:
    """Return the confirmed active artifact bytes, or an existing readable legacy course."""
    from app.services.course_reader import load_course_bytes

    try:
        raw = load_course_bytes(course_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "课件不存在") from exc
    except HarnessStoreError as exc:
        raise HTTPException(409, f"课程确认版本不可读取: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(422, "课件标识或内容无效") from exc
    return Response(raw, media_type="application/json", headers={"Cache-Control": "no-store"})


@router.get("/catalog", response_model=Catalog)
def catalog() -> Catalog:
    """学习指挥台:四泳道(在学 / 能学 / 想学 / 刚冒出)。"""
    return build_catalog()


@router.post("/catalog/action", response_model=ActionResult,
             responses={409: {"model": CostErrorResponse}})
def catalog_action(req: CatalogAction) -> ActionResult:
    """记录课表点击意图。备课/调研类(M5)顺手派后台任务,按钮即刻变真。"""
    if req.kind in ("request_prep", "request_research"):
        from app.services.executor import reconcile_job, start_job

        reconcile_job(req.kind, req.target)
        try:
            cost_call(lambda: job_lifecycle.require_queueable(req.kind, req.target))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        row = record_action(req.kind, req.target, req.label)
        if row["created"]:
            log = cost_call(lambda: start_job(req.kind, req.target, action_id=row["id"]))
            row["status"] = "running"
            row["detail"] = f"后台执行中,日志: {log}"
    else:
        row = record_action(req.kind, req.target, req.label)
    return ActionResult(**row)
