"""Cost contract. Amounts are integers; activity uses microseconds, cash micro-units."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Dimension = Literal[
    "model_requests",
    "tool_requests",
    "active_microseconds",
    "cash_micros",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
]
ScopeKind = Literal["task", "conversation", "job"]


class CostBlocker(BaseModel):
    reason_code: str
    account_id: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    dimension: str | None = None
    unit: str | None = None
    limit: int | None = None
    confirmed: int | None = None
    estimated: int | None = None
    inflight: int | None = None
    unknown: int | None = None
    protected: int | None = None
    required: int | None = None
    available: int | None = None
    shortfall: int | None = None
    resolution: str


class CostDecision(BaseModel):
    decision: Literal["allow", "wait", "replan", "deny"]
    evaluated_at: str
    policy_version: str
    scope_key: str | None = None
    request_hash: str | None = None
    work_version: int | None = None
    plan_version: int | None = None
    snapshot_version: int | None = None
    reservation: str | None = None
    blockers: list[CostBlocker] = Field(default_factory=list)
    retry: dict[str, Any] = Field(default_factory=dict)
    evaluation_complete: bool = True


class CostAuthorizationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=4000)
    increments: dict[Dimension, int] = Field(min_length=1)
    expected_version: int = Field(ge=0)


class CostReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=200)
    expected_version: int = Field(ge=0)
    dimension: Dimension
    amount: int = Field(ge=0)
    disposition: Literal["confirmed", "estimated", "not_sent"]
    evidence: dict[str, Any] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=4000)


class CostScopeView(BaseModel):
    scope_key: str
    kind: ScopeKind
    scope_id: str
    actor: str
    policy_version: str
    enabled: bool
    work_version: int
    plan_version: int
    accounts: list[dict[str, Any]]
    requests: list[dict[str, Any]]
    authorizations: list[dict[str, Any]]
    completion_plan: dict[str, Any] | None = None
    cash_status: str = "费用未知；现金硬控未启用"
    coverage: str = "按显式账户/范围启用；未交接的旧任务不自动迁移"
