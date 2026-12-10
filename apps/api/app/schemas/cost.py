"""Cost contract. Amounts are integers; activity uses microseconds, cash micro-units."""

from __future__ import annotations

from typing import Annotated, Any, Literal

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
ResourcePolicyVersion = Literal["legacy-default", "hy4-autonomy-v1", "cost-control-v1"]


class CostActivityTailDiagnostic(BaseModel):
    request_id: str
    scope_key: str
    request_version: int
    source_task_id: str | None = None
    source_revision_id: str | None = None
    source_budget_run_id: str | None = None
    source_attempt_id: str | None = None
    source_task_status: str | None = None
    source_run_status: str | None = None
    missing_complete_final: bool
    request_path: str
    source_task_path: str | None = None
    reconciliation_path: str | None = None
    confirmed_evidence_event_key: str | None = None
    risk_snapshot_path: str | None = None
    risk_request_ids: list[str] = Field(default_factory=list)
    risk_unavailable_reason: str | None = None
    resolution: str


class CostBlocker(BaseModel):
    reason_code: str
    source_key: str | None = None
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
    activity_tail: CostActivityTailDiagnostic | None = None


class CostActivityTailCorrection(BaseModel):
    original_id: str
    request_id: str
    reason: str


class CostActivityTailRiskReceipt(BaseModel):
    event_key: str
    created: bool
    actor: str
    principal: Literal["self"]
    recorded_at: str
    task_id: str
    revision_id: str
    budget_run_id: str
    original_request_ids: list[str]
    request_ids: list[str]
    corrections: list[CostActivityTailCorrection]
    snapshot_hash: str
    # Explicit CAS bindings kept on the immutable receipt.  The nested maps
    # preserve the three account levels and the original cycle/request state
    # without making the receipt depend on a later scope rendering.
    child_work_version: int
    child_plan_version: int
    parent_task_id: str | None
    parent_revision_id: str | None
    parent_budget_run_id: str | None
    parent_work_version: int | None
    parent_plan_version: int | None
    account_versions: dict[str, dict[str, int]]
    original_period_snapshots: dict[str, list[dict[str, str]]]
    request_versions: dict[str, int]
    request_bindings: dict[str, dict[str, Any]]
    metering_generation: str
    reason: str
    semantics: str


class CostDecision(BaseModel):
    decision: Literal["allow", "wait", "replan", "deny"]
    evaluated_at: str
    policy_version: str
    scope_key: str | None = None
    request_hash: str | None = None
    work_version: int | None = None
    plan_version: int | None = None
    snapshot_version: int | None = None
    account_versions: dict[str, dict[str, int]] = Field(default_factory=dict)
    reservation: str | None = None
    blockers: list[CostBlocker] = Field(default_factory=list)
    retry: dict[str, Any] = Field(default_factory=dict)
    evaluation_complete: bool = True
    activity_tail_risk: CostActivityTailRiskReceipt | None = None


class CostEvaluation(BaseModel):
    decision: CostDecision
    authority_hash: str


Nonnegative = Annotated[int, Field(strict=True, ge=0)]
AccountLevel = Literal["deployment", "user", "scope"]


class CostBalanceView(BaseModel):
    dimension: Dimension
    allowance: int | None
    confirmed: int
    estimated: int
    inflight: int
    unknown: int
    protected: int
    available: int | None
    protection_fresh: bool
    unknown_ratio: float | None = None
    oldest_unknown_seconds: int | None = None
    pending_review_count: int = 0


class CostAuthorizationReceipt(BaseModel):
    authorization_id: str
    account_id: str
    increments: dict[Dimension, int]
    actor: str
    reason: str
    expected_version: int
    policy: str
    authorized_at: str
    created: bool


class CostAccountView(BaseModel):
    account_id: str
    level: AccountLevel
    subject: str
    cycle: Literal["day", "month", "lifetime"]
    period_start: str
    period_end: str
    timezone: str
    currency: str | None
    policy_version: str
    version: int
    obligation_version: int
    protection_version: int
    balances: list[CostBalanceView]
    authorizations: list[CostAuthorizationReceipt] = Field(default_factory=list)


class CostRequestDimensionView(BaseModel):
    dimension: Dimension
    reserved: int
    confirmed: int
    estimated: int
    unknown: int
    status: Literal["reserved", "confirmed", "estimated", "unknown", "released"]


class CostRequestAccountView(BaseModel):
    account_id: str
    level: AccountLevel
    period_start: str
    period_end: str
    currency: str | None


class CostEvidenceView(BaseModel):
    event_key: str
    created_at: str
    source: Literal["provider", "activity", "verified_adapter"]
    values: dict[Dimension, int]
    complete_dimensions: list[Dimension]
    not_sent_proven: bool = False


class CostRequestRouteView(BaseModel):
    model: str | None = None
    provider: str | None = None
    price_id: str | None = None
    currency: str | None = None
    charge_basis: str | None = None
    cash_status: Literal["known", "unknown"] = "unknown"


class CostRequestView(BaseModel):
    request_id: str
    scope_key: str
    logical_id: str
    kind: str
    state: Literal["reserved", "dispatching", "unknown", "settled", "released"]
    version: int
    created_at: str
    dispatched_at: str | None
    settled_at: str | None
    review_at: str | None
    review_due_at: str | None
    review_count: int
    unknown_since: str | None = None
    review_state: Literal["none", "scheduled", "pending_review", "resolved"] = "none"
    review_reason: str | None = None
    task_id: str | None = None
    revision_id: str | None = None
    attempt_id: str | None = None
    budget_run_id: str | None = None
    work_item_id: str | None = None
    activity_tail: CostActivityTailDiagnostic | None = None
    operation_id: str | None = None
    operation_version: int | None = None
    route: CostRequestRouteView
    dimensions: list[CostRequestDimensionView]
    accounts: list[CostRequestAccountView]
    evidence: list[CostEvidenceView] = Field(default_factory=list)


class CostCompletionStepView(BaseModel):
    step_key: str
    work_key: str
    amounts: dict[Dimension, int]
    estimated: bool = False
    single_request: bool = False
    claim_ids: list[str] = Field(default_factory=list)


class CostPlanBasisView(BaseModel):
    source: str = "unknown"
    unknown_candidate_estimates: list[str] = Field(default_factory=list)
    single_call_seconds_estimate: int | None = None


class CostCompletionPlanView(BaseModel):
    scope_key: str
    steps: list[CostCompletionStepView]
    basis: CostPlanBasisView
    policy_version: str
    work_version: int
    version: int


class CostMonitoringWindow(BaseModel):
    window: int
    complete: bool
    transactions: int
    busy: int
    failed: int
    busy_ratio: float | None
    wait_p95_ms: int | None
    wait_p95_censored: bool
    activity_slices: int
    activity_heartbeats: int
    activity_writes_per_second: float | None
    degraded: bool


class CostMonitoringView(BaseModel):
    source: Literal["shared_writer_since_process_start"]
    started_at: str
    threshold_status: Literal["initial_uncalibrated"]
    window_seconds: int
    minimum_transactions: int
    wait_p95_threshold_ms: int
    busy_ratio_threshold: float
    consecutive_windows: int
    alert: bool
    windows: list[CostMonitoringWindow]


class CostMeteringBoundary(BaseModel):
    generation_id: str
    cutover_at: str
    timezone: Literal["Asia/Shanghai"]
    cycle: Literal["month"]
    policy: Literal["exclude_pre_cutover"]
    note: str


class CostStatusView(BaseModel):
    policy_version: str
    enabled_scopes: int
    accounts: list[CostAccountView]
    history: bool = False
    metering: CostMeteringBoundary | None = None
    cash_status: str = "费用未知；现金硬控未启用"
    coverage: str = "显式配置/交接；创建范围或执行批次不会授予额度"
    monitoring: CostMonitoringView
    evidence_adapters: list[str] = Field(default_factory=list)


class CostStopEvent(BaseModel):
    cost_decision: CostDecision


class CostErrorDetail(BaseModel):
    code: str
    message: str
    cost_decision: CostDecision | None = None


class CostErrorResponse(BaseModel):
    detail: CostErrorDetail


class CostReconcileEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_event_key: str | None = Field(default=None, min_length=1, max_length=400)
    reference: str | None = Field(default=None, min_length=1, max_length=2000)
    note: str | None = Field(default=None, min_length=1, max_length=4000)


class CostReconcileReceipt(BaseModel):
    reconciliation_id: str
    created: bool
    disposition: Literal["confirmed", "estimated", "not_sent"]
    affects_all_dimensions: bool
    request: CostRequestView


class CostEvidenceImportRequest(BaseModel):
    """A provider reference, not client-supplied usage or a not-sent assertion."""

    model_config = ConfigDict(extra="forbid")
    adapter: str = Field(min_length=1, max_length=120)
    external_reference: str = Field(min_length=1, max_length=400)
    expected_version: Nonnegative
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=4000)


class CostEvidenceImportReceipt(BaseModel):
    evidence_event_key: str
    created: bool
    request_id: str
    request_version: int
    values: dict[Dimension, int]
    not_sent_proven: bool
    source_ref: str
    source_sha256: str


class CostConfigureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cycle: Literal["day", "month"]
    currency: str | None = Field(default=None, min_length=1, max_length=12, pattern=r"^[A-Z]+$")


class CostConfigureResult(BaseModel):
    scope_key: str
    accounts: dict[AccountLevel, str]
    enabled: bool


class CostEnableRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_work_version: Nonnegative
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=4000)


class CostEnableResult(BaseModel):
    enabled: bool
    created: bool


class CostProtectionRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_work_version: Nonnegative
    reason: str = Field(min_length=1, max_length=4000)


class CostAuthorizationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=4000)
    increments: dict[Dimension, Nonnegative] = Field(min_length=1)
    expected_version: Nonnegative


class CostReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=200)
    expected_version: Nonnegative
    dimension: Dimension
    amount: Nonnegative
    disposition: Literal["confirmed", "estimated", "not_sent"]
    evidence: CostReconcileEvidence
    reason: str = Field(min_length=1, max_length=4000)


class CostActivityBoundReviewRequest(BaseModel):
    """Explicit operator review; it changes no measured amounts or allowances."""

    model_config = ConfigDict(extra="forbid")
    breach_event_key: str = Field(min_length=1, max_length=400)
    expected_event_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expected_version: Nonnegative
    correction: Literal[
        "half-slice-renewal-v2", "installed-plan-renewal-v3", "independent-activity-stop-v4",
        "activity-preflight-stop-v5", "activity-checkpoint-stop-v6",
        "durable-activity-partial-v7",
    ]
    actor: Literal["self", "Codex 代理（获用户授权）"] = "self"
    reason: str = Field(min_length=1, max_length=4000)


class CostActivityBoundReviewReceipt(BaseModel):
    event_key: str
    created: bool
    request_id: str
    request_version: Nonnegative
    actor: str = "self"
    principal: Literal["self"] = "self"
    recorded_at: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)


class CostActivityTailRiskSnapshot(BaseModel):
    task_id: str
    revision_id: str
    budget_run_id: str
    request_ids: list[str]
    snapshot_hash: str
    evidence: dict[str, Any]


class CostActivityTailRiskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=200)
    revision_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    budget_run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    request_ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]] = Field(
        min_length=1, max_length=64)
    original_request_ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        min_length=1, max_length=64)
    snapshot_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    actor: Literal["Codex 代理（获用户授权）"]
    authorization: str = Field(min_length=1, max_length=2000)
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
    plan_valid: bool = False
    accounts: list[CostAccountView]
    requests: list[CostRequestView]
    authorizations: list[CostAuthorizationReceipt]
    completion_plan: CostCompletionPlanView | None = None
    history: bool = False
    metering: CostMeteringBoundary | None = None
    request_limit: int = 100
    cash_status: str = "费用未知；现金硬控未启用"
    coverage: str = "按显式账户/范围启用；未交接的旧任务不自动迁移"
    legacy_pending: list[CostBlocker] = Field(default_factory=list)
    activity_tail_risk: CostActivityTailRiskReceipt | None = None

class CostOperationView(BaseModel):
    operation_id: str
    scope_key: str
    operation: str
    operation_version: int
    binding_version: int | None
    input_hash: str
    status: str
    input_ref: dict[str, Any]
    result: dict[str, Any] | None
    parent_operation_id: str | None
    created_at: str
    ended_at: str | None
    pending_requests: int
    process_state: Literal["dead", "live_or_reused", "unknown", "no_owner"]
    recovery_supported: bool
    resolution: str


class CostOperationPage(BaseModel):
    operations: list[CostOperationView]
    next_operation_id: str
    scan_complete: bool


class CostOperationRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: Nonnegative
    binding_version: Nonnegative
    input_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: str = Field(min_length=1, max_length=200)
    after_request_id: str = Field(default="", max_length=128)
    limit: int = Field(default=50, ge=1, le=100, strict=True)


class CostOperationRecoveryResult(BaseModel):
    created: bool
    operation: CostOperationView
    recovery_receipt: str
    recovered: list[str]
    next_request_id: str
    scan_complete: bool


class CostPriceItem(BaseModel):
    """One inclusive billed component; no approximate token conversion is implied."""

    model_config = ConfigDict(extra="forbid")
    item_id: str = Field(min_length=1, max_length=120)
    dimension: Literal[
        "model_requests", "tool_requests", "input_tokens", "output_tokens",
        "cache_read_tokens", "cache_write_tokens",
    ]
    micros_numerator: int = Field(ge=0, le=9_223_372_036_854_775_807, strict=True)
    units_denominator: int = Field(gt=0, le=9_223_372_036_854_775_807, strict=True)


class CostFixedFeeTerms(BaseModel):
    """One actual supplier subscription period; no price, period or payment defaults."""

    model_config = ConfigDict(extra="forbid")
    subscription_id: str = Field(min_length=1, max_length=200)
    period_start: str
    period_end: str
    cash_micros: int = Field(ge=0, le=9_223_372_036_854_775_807, strict=True)


class CostPriceContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=200)
    kind: Literal["model", "tool"]
    route: dict[str, str] = Field(min_length=1)
    provider_account: str = Field(min_length=1, max_length=200)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    charge_basis: Literal[
        "payg", "free", "fixed_unlimited", "quota_no_overage", "quota_overage", "unknown"
    ]
    effective_start: str
    effective_end: str
    all_billable_items_covered: bool = False
    no_additional_charges: bool = False
    no_automatic_overage: bool = False
    rounding: Literal["ceil_total_micros", "ceil_each_item_micros"]
    items: list[CostPriceItem] = Field(min_length=1, max_length=100)
    fixed_fee: CostFixedFeeTerms | None = None


class CostPriceEvidence(BaseModel):
    """Local operator assertion only; fields do not independently verify a provider fact."""

    model_config = ConfigDict(extra="forbid")
    source_ref: str = Field(min_length=1, max_length=4000)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    verified_by: Literal["self"]
    reason: str = Field(min_length=1, max_length=4000)


class CostPriceRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=200)
    contract: CostPriceContract
    evidence: CostPriceEvidence


class CostPriceBound(BaseModel):
    """Only a trusted provider adapter may supply bounds for the exact final request."""

    model_config = ConfigDict(extra="forbid")
    request_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_ref: str = Field(min_length=1, max_length=4000)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    estimator_version: str = Field(min_length=1, max_length=200)
    route_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    dimensions: dict[
        Dimension, Annotated[int, Field(ge=0, le=9_223_372_036_854_775_807, strict=True)]
    ] = Field(min_length=1)


class CostCashVerification(BaseModel):
    status: Literal["unverified", "verified"]
    reason_code: str
    purpose: Literal["contract", "fixed_payment"]
    identity_hash: str
    provider_account: str | None = None
    external_fact_key: str | None = None
    source_ref: str | None = None
    source_sha256: str | None = None
    verifier: str | None = None
    verifier_version: str | None = None


class CostPriceView(BaseModel):
    price_id: str
    created_at: str
    contract: CostPriceContract
    evidence: CostPriceEvidence
    verification: CostCashVerification


class CostPriceReceipt(BaseModel):
    price_id: str
    created: bool

class CostPolicyView(BaseModel):
    version: str
    policy: dict[str, Any]
    policy_hash: str
    grants_on_creation: bool



class CostFixedFeeRequest(BaseModel):
    """Record a real evidenced payment once; does not authorize purchase or renewal."""

    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=200)
    price_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    paid_at: str
    payer_level: Literal["deployment", "user"]
    evidence: CostPriceEvidence


class CostFixedFeeReceipt(BaseModel):
    receipt_id: str
    created: bool
    recorded_at: str
    provider_account: str
    subscription_id: str
    currency: str
    period_start: str
    period_end: str
    paid_at: str
    cash_micros: int
    payer_level: Literal["deployment", "user"]
    account_ids: list[str]
    evidence_hash: str
    provider_verification: CostCashVerification



class CostLegacyPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cycle: Literal["day", "month"]


class CostLegacyDimension(BaseModel):
    status: Literal["confirmed", "estimated", "unknown"]
    amount: Nonnegative | None
    reason_code: str | None = None


class CostLegacySource(BaseModel):
    source_key: str
    task_id: str
    budget_run_id: str
    kind: str
    original_id: str
    record_hash: str
    dimensions: dict[Dimension, CostLegacyDimension]
    periods: dict[str, list[str]]


class CostLegacyObservation(BaseModel):
    budget_run_id: str
    bytes: Nonnegative
    sha256: str
    workers_hash: str
    authorization_hash: str
    used_hash: str


class CostLegacyPending(BaseModel):
    reason_code: str
    source_key: str | None = None
    source_id: str | None = None
    budget_run_id: str | None = None
    account_id: str | None = None
    dimension: Dimension | None = None
    dimensions: list[Dimension] = Field(default_factory=list)
    periods: dict[str, list[str]] = Field(default_factory=dict)


class CostLegacyCheckpointRef(BaseModel):
    checkpoint_id: Nonnegative
    artifact_ref: str
    artifact_hash: str


class CostLegacyCheckpointRoot(BaseModel):
    kind: str
    work_key: str
    input_fingerprint: str
    from_checkpoint: CostLegacyCheckpointRef
    budget_run_id: str
    from_policy_hash: str
    to_policy_hash: str
    state_hash: str
    context_hash: str
    binding_hash: str
    research_format_policy: dict[str, Any] | None
    legacy_execution_mode: str


class CostLegacyPreview(BaseModel):
    version: Literal["legacy-import-v1"]
    task_id: str
    revision_id: str
    manifest_hash: str
    expected_owner_epoch: Nonnegative
    cycle: Literal["day", "month"]
    database_version_hash: str
    observations: list[CostLegacyObservation]
    sources: list[CostLegacySource]
    blockers: list[CostLegacyPending]
    behavior_hash: str
    checkpoint_roots: dict[str, CostLegacyCheckpointRoot]
    checkpoint_roots_hash: str
    preview_hash: str


class CostLegacyImportRequest(CostLegacyPreviewRequest):
    expected_preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=4000)
    idempotency_key: str = Field(min_length=1, max_length=200)


class CostLegacyImportReceipt(BaseModel):
    intent: dict[str, Any]
    scope_key: str
    snapshot: CostLegacyPreview
    imported_source_keys: list[str]
    pending: list[CostLegacyPending]
    grants: dict[str, int]
    enabled: bool
    created_at: str
    receipt_key: str
    receipt_hash: str
    created: bool


class CostNativeLegacySource(BaseModel):
    source_key: str
    source_kind: Literal["outline_positioning"]
    scope_key: str
    session_id: str
    request_id: str
    kind: str
    original_id: str
    record_hash: str
    dimensions: dict[Dimension, CostLegacyDimension]
    periods: dict[str, list[str]]


class CostNativeLegacyObservation(BaseModel):
    session_id: str
    request_id: str
    scope_key: str
    status: str
    pending: bool
    created_at: str
    confirmed_at: str | None
    periods: dict[str, list[str]]
    evidence_hash: str


class CostNativeActivityEnvelope(BaseModel):
    """Advisory group estimate; never imported as measured activity or applied implicitly."""

    basis: Literal["confirmed_serial_session_wall_envelope"]
    available: bool
    approved: Literal[False]
    includes_human_wait: Literal[True]
    request_ids: list[str]
    started_at_lower_bound: str | None
    ended_at_exclusive_upper_bound: str | None
    total_activity_microseconds_upper_bound: Nonnegative | None
    unmeasured_activity_microseconds_upper_bound: Nonnegative | None
    reason_code: str
    evidence_hash: str


class CostNativeLegacyPreview(BaseModel):
    version: Literal["native-outline-import-v1"]
    session_id: str
    scope_key: str
    cycle: Literal["day", "month"]
    observations: list[CostNativeLegacyObservation]
    sources: list[CostNativeLegacySource]
    blockers: list[CostLegacyPending]
    activity_coverage: Literal["sdk_call_intervals_only"]
    activity_complete: Literal[False]
    recorded_activity_microseconds_lower_bound: Nonnegative
    unmeasured_operation_activity_microseconds: None
    activity_envelope: CostNativeActivityEnvelope
    preview_hash: str


class CostNativeLegacyImportReceipt(BaseModel):
    intent: dict[str, Any]
    scope_key: str
    snapshot: CostNativeLegacyPreview
    imported_source_keys: list[str]
    pending: list[CostLegacyPending]
    grants: dict[str, int]
    enabled: bool
    created_at: str
    receipt_key: str
    receipt_hash: str
    created: bool


class CostHistoryCoverageItem(BaseModel):
    source_kind: Literal["harness", "outline_positioning"]
    identity: str
    scope_key: str
    task_id: str | None
    evidence_hash: str
    periods: dict[str, list[str]]
    coverage_recorded: bool
    import_receipt_key: str | None
    reason_code: str | None


class CostUnmeteredEvidence(BaseModel):
    source_kind: Literal["turns", "learning_grades"]
    first_id: int | str
    last_id: int | str
    records: Nonnegative
    evidence_hash: str
    resolution: str


class CostHistoryCoverage(BaseModel):
    metering: CostMeteringBoundary | None = None
    cycle: Literal["day", "month"]
    period: list[str]
    items: list[CostHistoryCoverageItem]
    unmetered_evidence: list[CostUnmeteredEvidence]
    coverage_complete: Literal[False]
    limitations: list[str]
    coverage_hash: str


class CostResourceHandoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    import_receipt_key: str = Field(min_length=1, max_length=200)
    expected_receipt_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_owner_epoch: Nonnegative
    expected_manifest_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_behavior_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=4000)
    idempotency_key: str = Field(min_length=1, max_length=200)


class CostResourceHandoffReceipt(BaseModel):
    intent: dict[str, Any]
    task_id: str
    revision_id: str
    budget_run_id: str
    manifest_hash: str
    behavior_hash: str
    checkpoint_roots: dict[str, CostLegacyCheckpointRoot]
    checkpoint_roots_hash: str
    from_resource_policy: dict[str, Any] | None
    to_resource_policy: dict[str, Any]
    preserved: dict[str, str]
    scope_key: str
    owner_epoch_before: Nonnegative
    owner_epoch_after: Nonnegative
    grants: dict[str, int]
    enabled: bool
    created_at: str
    receipt_key: str
    receipt_hash: str
    created: bool
LegacyResolutionAction = Literal["server_observation", "keep_estimate"]


class CostLegacyProjectionView(BaseModel):
    account_id: str
    level: AccountLevel
    period_start: str
    period_end: str
    dimension: Dimension
    amount: Nonnegative
    status: Literal["confirmed", "estimated"]


class CostLegacyResolutionOption(BaseModel):
    action: LegacyResolutionAction
    dimensions: list[Dimension]
    description: str


class CostLegacySourceView(BaseModel):
    source_key: str
    version_hash: str
    original: CostLegacySource
    effective: CostLegacySource
    observed: CostLegacySource | None
    projections: list[CostLegacyProjectionView]
    options: list[CostLegacyResolutionOption]
    blockers: list[CostLegacyPending]
    latest_reconciliation_id: str | None


class CostLegacySourcePage(BaseModel):
    task_id: str
    cycle: Literal["day", "month"]
    preview_hash: str
    import_receipt_key: str
    import_receipt_hash: str
    items: list[CostLegacySourceView]
    next_source_key: str | None


class CostLegacyReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    action: LegacyResolutionAction
    dimensions: list[Dimension] = Field(min_length=1, max_length=8)
    reason: str = Field(min_length=1, max_length=4000)
    idempotency_key: str = Field(min_length=1, max_length=200)


class CostLegacyReconciliationReceipt(BaseModel):
    reconciliation_id: str
    receipt_hash: str
    created: bool
    task_id: str
    scope_key: str
    source_key: str
    action: LegacyResolutionAction
    dimensions: list[Dimension]
    reason: str
    actor: Literal["self"]
    created_at: str
    before_hash: str
    after_hash: str
    source: CostLegacySource
    projections: list[CostLegacyProjectionView]
