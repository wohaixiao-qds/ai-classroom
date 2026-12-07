"""Local trusted cost operations; sync routes execute SQLite work in FastAPI's pool."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.core import cost_store, harness_store
from app.schemas.cost import CostAuthorizationRequest, CostScopeView

router = APIRouter(prefix="/api/v1/cost", tags=["cost"])


def _call[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except harness_store.HarnessNotFound as error:
        raise HTTPException(404, {"code": "cost_not_configured", "message": str(error)}) from error
    except harness_store.HarnessConflict as error:
        raise HTTPException(409, {"code": "cost_conflict", "message": str(error)}) from error
    except harness_store.HarnessValidationError as error:
        raise HTTPException(422, {"code": "cost_invalid", "message": str(error)}) from error
    except sqlite3.OperationalError as error:
        raise HTTPException(
            503, {"code": "ledger_busy", "message": "成本账暂不可用，请稍后刷新。"}
        ) from error


@router.get("/status")
def status() -> dict[str, Any]:
    def read() -> dict[str, Any]:
        with harness_store._read_connection() as db:
            return {
                "policy_version": cost_store.POLICY_VERSION,
                "enabled_scopes": db.execute(
                    "SELECT COUNT(*) FROM cost_scopes WHERE enabled=1"
                ).fetchone()[0],
                "accounts": [dict(row) for row in db.execute("SELECT * FROM cost_accounts")],
                "cash_status": "费用未知；现金硬控未启用",
                "coverage": "显式启用范围；不自动为旧任务或会话授予额度",
            }

    return _call(read)


@router.get("/scopes/{kind}/{scope_id}", response_model=CostScopeView)
def scope(
    kind: str, scope_id: str, history: bool = False, limit: int = Query(100, ge=1, le=200)
) -> CostScopeView:
    return _call(lambda: cost_store.scope_view(f"{kind}:{scope_id}", history=history, limit=limit))


@router.post("/accounts/{account_id}/authorizations")
def authorize(account_id: str, request: CostAuthorizationRequest) -> dict[str, Any]:
    # This app is local-only. Identity comes from the server, never from request text.
    return _call(
        lambda: cost_store.authorize_increment(
            account_id=account_id,
            increments={str(key): value for key, value in request.increments.items()},
            actor="self",
            idempotency_key=request.idempotency_key,
            reason=request.reason,
            expected_version=request.expected_version,
        )
    )
