"""Trusted local cost API; every write is explicit and versioned, never automatic."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from app.core import cost_pricing, cost_store, harness_store
from app.core.cost_runtime import CostControlStop
from app.schemas.cost import (
    CostActivityBoundReviewReceipt,
    CostActivityBoundReviewRequest,
    CostActivityTailRiskReceipt,
    CostActivityTailRiskRequest,
    CostActivityTailRiskSnapshot,
    CostAuthorizationReceipt,
    CostAuthorizationRequest,
    CostConfigureRequest,
    CostConfigureResult,
    CostEnableRequest,
    CostEnableResult,
    CostErrorDetail,
    CostErrorResponse,
    CostEvidenceImportReceipt,
    CostEvidenceImportRequest,
    CostFixedFeeReceipt,
    CostFixedFeeRequest,
    CostHistoryCoverage,
    CostLegacyImportReceipt,
    CostLegacyImportRequest,
    CostLegacyPreview,
    CostLegacyPreviewRequest,
    CostLegacyReconciliationReceipt,
    CostLegacyReconciliationRequest,
    CostLegacySourcePage,
    CostNativeLegacyImportReceipt,
    CostNativeLegacyPreview,
    CostOperationPage,
    CostOperationRecoveryRequest,
    CostOperationRecoveryResult,
    CostPolicyView,
    CostPriceReceipt,
    CostPriceRegistration,
    CostPriceView,
    CostProtectionRefreshRequest,
    CostReconcileReceipt,
    CostReconcileRequest,
    CostRequestView,
    CostResourceHandoffReceipt,
    CostResourceHandoffRequest,
    CostScopeView,
    CostStatusView,
    ScopeKind,
)

LOGGER = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/v1/cost",
    tags=["cost"],
    responses={code: {"model": CostErrorResponse} for code in (404, 409, 422, 503)},
)


def cost_http_error(error: CostControlStop) -> HTTPException:
    """Catch CostControlStop explicitly at each HTTP boundary (it is BaseException)."""
    detail = CostErrorDetail(
        code="cost_control_stop",
        message="成本控制暂停本次工作",
        cost_decision=error.decision,
    )
    return HTTPException(409, detail.model_dump(mode="json"))


def _call[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except CostControlStop as error:
        raise cost_http_error(error) from error
    except harness_store.HarnessNotFound as error:
        raise HTTPException(404, {"code": "cost_not_configured", "message": str(error)}) from error
    except harness_store.HarnessConflict as error:
        raise HTTPException(409, {"code": "cost_conflict", "message": str(error)}) from error
    except harness_store.HarnessValidationError as error:
        raise HTTPException(422, {"code": "cost_invalid", "message": str(error)}) from error
    except sqlite3.OperationalError as error:
        busy = "locked" in str(error).lower() or "busy" in str(error).lower()
        if not busy:
            LOGGER.exception("cost ledger unavailable")
        raise HTTPException(
            503,
            {
                "code": "ledger_busy" if busy else "ledger_unavailable",
                "message": "成本账忙，请稍后刷新。"
                if busy
                else "成本账暂不可读取，请查看服务日志。",
            },
        ) from error


@router.get("/status", response_model=CostStatusView)
def status(history: bool = False, limit: int = Query(100, ge=1, le=200)) -> CostStatusView:
    return _call(lambda: cost_store.status_view(history=history, limit=limit))


@router.get("/resource-policies", response_model=list[CostPolicyView])
def resource_policies() -> list[CostPolicyView]:
    from app.core.harness_resources import selectable_policies

    return [CostPolicyView.model_validate(row) for row in selectable_policies()]


@router.get("/scopes/{kind}/{scope_id}", response_model=CostScopeView)
def scope(
    kind: ScopeKind, scope_id: str, history: bool = False, limit: int = Query(100, ge=1, le=200)
) -> CostScopeView:
    return _call(lambda: cost_store.scope_view(f"{kind}:{scope_id}", history=history, limit=limit))


@router.post("/scopes/{kind}/{scope_id}/configuration", response_model=CostConfigureResult)
def configure(kind: ScopeKind, scope_id: str, request: CostConfigureRequest) -> CostConfigureResult:
    # This is explicit zero-authority configuration, not authorization or enable.
    return _call(
        lambda: CostConfigureResult.model_validate(
            cost_store.configure_scope(
                kind=kind,
                scope_id=scope_id,
                cycle=request.cycle,
                currency=request.currency,
            )
        )
    )


@router.post("/scopes/{kind}/{scope_id}/enable", response_model=CostEnableResult)
def enable(kind: ScopeKind, scope_id: str, request: CostEnableRequest) -> CostEnableResult:
    return _call(
        lambda: CostEnableResult.model_validate(
            cost_store.enable_scope(
                f"{kind}:{scope_id}",
                expected_work_version=request.expected_work_version,
                reason=request.reason,
                idempotency_key=request.idempotency_key,
            )
        )
    )


@router.post("/scopes/{kind}/{scope_id}/protection-refresh", response_model=CostScopeView)
def refresh_protection(
    kind: ScopeKind, scope_id: str, request: CostProtectionRefreshRequest,
) -> CostScopeView:
    from app.services import cost_estimation

    return _call(lambda: cost_estimation.refresh_protection(
        f"{kind}:{scope_id}", expected_work_version=request.expected_work_version,
        reason=request.reason))


@router.post("/accounts/{account_id}/authorizations", response_model=CostAuthorizationReceipt)
def authorize(account_id: str, request: CostAuthorizationRequest) -> CostAuthorizationReceipt:
    # The actor comes from the server's trusted local identity, never request text.
    return _call(lambda: cost_store.authorize_public(account_id, request))


@router.get("/requests/{request_id}", response_model=CostRequestView)
def request_detail(request_id: str) -> CostRequestView:
    return _call(lambda: cost_store.request_view(request_id))


@router.post("/requests/{request_id}/reconciliations", response_model=CostReconcileReceipt)
def reconcile(request_id: str, request: CostReconcileRequest) -> CostReconcileReceipt:
    return _call(lambda: cost_store.reconcile_public(request_id, request))


@router.post("/requests/{request_id}/activity-bound-reviews",
             response_model=CostActivityBoundReviewReceipt)
def review_activity_bound(
    request_id: str, request: CostActivityBoundReviewRequest,
) -> CostActivityBoundReviewReceipt:
    return _call(lambda: cost_store.review_activity_bound(request_id, request))


@router.get("/scopes/task/{task_id}/activity-tail-risk",
            response_model=CostActivityTailRiskSnapshot)
def activity_tail_risk_snapshot(
    task_id: str, revision_id: str, budget_run_id: str,
    request_ids: Annotated[list[str], Query(min_length=1, max_length=64)],
) -> CostActivityTailRiskSnapshot:
    from app.core import cost_tail_policy

    return _call(lambda: cost_tail_policy.snapshot(
        task_id, revision_id, budget_run_id, request_ids))


@router.post("/scopes/task/{task_id}/activity-tail-risk",
             response_model=CostActivityTailRiskReceipt)
def accept_activity_tail_risk(
    task_id: str, request: CostActivityTailRiskRequest,
) -> CostActivityTailRiskReceipt:
    from app.core import cost_tail_policy

    return _call(lambda: cost_tail_policy.record(task_id, request))


@router.post("/requests/{request_id}/evidence-imports", response_model=CostEvidenceImportReceipt)
def import_evidence(
    request_id: str, request: CostEvidenceImportRequest
) -> CostEvidenceImportReceipt:
    from app.core import cost_evidence

    return _call(lambda: cost_evidence.import_evidence(request_id, request))


@router.get("/operations", response_model=CostOperationPage)
def operations(
    limit: int = Query(50, ge=1, le=100), after_operation_id: str = Query("", max_length=128)
) -> CostOperationPage:
    from app.services import cost_recovery

    return _call(
        lambda: cost_recovery.operations(limit=limit, after_operation_id=after_operation_id)
    )


@router.post("/operations/{operation_id}/recovery", response_model=CostOperationRecoveryResult)
def recover_operation(
    operation_id: str, request: CostOperationRecoveryRequest
) -> CostOperationRecoveryResult:
    from app.services import cost_recovery

    return _call(lambda: cost_recovery.recover(operation_id, request))


@router.get("/prices", response_model=list[CostPriceView])
def prices(limit: int = Query(100, ge=1, le=200)) -> list[CostPriceView]:
    return _call(
        lambda: [CostPriceView.model_validate(row) for row in cost_pricing.contracts(limit=limit)]
    )


@router.post("/prices", response_model=CostPriceReceipt)
def register_price(request: CostPriceRegistration) -> CostPriceReceipt:
    # Source-backed evidence is an explicit trusted local operator assertion.
    # Registration never enables a cash cap or creates any resource allowance.
    return _call(lambda: CostPriceReceipt.model_validate(cost_pricing.register(request)))


@router.post("/fixed-fees", response_model=CostFixedFeeReceipt)
def record_fixed_fee(request: CostFixedFeeRequest) -> CostFixedFeeReceipt:
    from app.core import cost_fixed_fees

    return _call(lambda: CostFixedFeeReceipt.model_validate(cost_fixed_fees.record(request)))


@router.get("/history-coverage", response_model=CostHistoryCoverage)
def history_coverage(cycle: str = Query(pattern="^(day|month)$")) -> CostHistoryCoverage:
    from app.core import cost_history

    return _call(lambda: CostHistoryCoverage.model_validate(cost_history.coverage(cycle=cycle)))


@router.post("/native-legacy/outline/{session_id}/preview", response_model=CostNativeLegacyPreview)
def native_legacy_preview(session_id: str,
                          request: CostLegacyPreviewRequest) -> CostNativeLegacyPreview:
    from app.core import cost_native_legacy

    return _call(lambda: CostNativeLegacyPreview.model_validate(
        cost_native_legacy.preview(session_id, cycle=request.cycle)))


@router.post("/native-legacy/outline/{session_id}/import",
             response_model=CostNativeLegacyImportReceipt)
def native_legacy_import(session_id: str,
                         request: CostLegacyImportRequest) -> CostNativeLegacyImportReceipt:
    from app.core import cost_native_legacy

    return _call(lambda: CostNativeLegacyImportReceipt.model_validate(
        cost_native_legacy.import_known(session_id, **request.model_dump())))



@router.post("/legacy/{task_id}/preview", response_model=CostLegacyPreview)
def legacy_preview(task_id: str, request: CostLegacyPreviewRequest) -> CostLegacyPreview:
    from app.core import cost_legacy

    return _call(lambda: CostLegacyPreview.model_validate(
        cost_legacy.preview(task_id, cycle=request.cycle)))


@router.post("/legacy/{task_id}/import", response_model=CostLegacyImportReceipt)
def legacy_import(task_id: str, request: CostLegacyImportRequest) -> CostLegacyImportReceipt:
    from app.core import cost_legacy

    return _call(lambda: CostLegacyImportReceipt.model_validate(
        cost_legacy.import_known(task_id, **request.model_dump())))


@router.post("/legacy/{task_id}/handoff", response_model=CostResourceHandoffReceipt)
def legacy_handoff(task_id: str, request: CostResourceHandoffRequest) -> CostResourceHandoffReceipt:
    from app.core import cost_checkpoint, cost_legacy

    # The executed implementation hash is always recomputed on this server.
    return _call(lambda: CostResourceHandoffReceipt.model_validate(cost_legacy.handoff(
        task_id, behavior_hash=cost_checkpoint.behavior_hash(), **request.model_dump())))
@router.get("/legacy/{task_id}/sources", response_model=CostLegacySourcePage)
def legacy_sources(
    task_id: str,
    limit: int = Query(50, ge=1, le=100),
    after_source_key: str = Query("", max_length=64),
) -> CostLegacySourcePage:
    from app.core import cost_legacy_reconcile

    return _call(
        lambda: CostLegacySourcePage.model_validate(
            cost_legacy_reconcile.sources(task_id, limit=limit, after_source_key=after_source_key)
        )
    )


@router.post(
    "/legacy/{task_id}/sources/{source_key}/reconciliations",
    response_model=CostLegacyReconciliationReceipt,
)
def reconcile_legacy_source(
    task_id: str, source_key: str, request: CostLegacyReconciliationRequest
) -> CostLegacyReconciliationReceipt:
    from app.core import cost_legacy_reconcile

    return _call(
        lambda: CostLegacyReconciliationReceipt.model_validate(
            cost_legacy_reconcile.reconcile(task_id, source_key, **request.model_dump())
        )
    )


@router.get(
    "/legacy/{task_id}/reconciliations/{reconciliation_id}",
    response_model=CostLegacyReconciliationReceipt,
)
def legacy_reconciliation(task_id: str, reconciliation_id: str) -> CostLegacyReconciliationReceipt:
    from app.core import cost_legacy_reconcile

    return _call(
        lambda: CostLegacyReconciliationReceipt.model_validate(
            cost_legacy_reconcile.receipt(task_id, reconciliation_id)
        )
    )
