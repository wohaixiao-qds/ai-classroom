"""生成任务的共享 HTTP 响应契约。"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.cost import CostEvaluation, CostScopeView, ResourcePolicyVersion
from app.schemas.harness import HarnessExecutionPolicy, LearningContract
from app.schemas.outline_harness import CurriculumResearchView, OutlineCandidateView, OutlineIntent

Kind = Literal["request_prep", "request_research", "outline_prep"]


class JobSummary(BaseModel):
    id: int
    kind: Kind
    target: str
    label: str | None
    status: str
    detail: str | None
    created_at: str
    course_id: str | None
    can_resume: bool
    phase: str | None = None
    stop_code: str | None = None
    resume_policy: str = "continue_checkpoint"
    issues: list[str] = Field(default_factory=list)
    artifact_locations: dict[str, str] = Field(default_factory=dict)
    remaining_budget: dict[str, int | float | bool | None] = Field(default_factory=dict)


class JobEvent(BaseModel):
    id: int
    action_id: int
    stage: str
    status: str
    detail: str
    created_at: str
    current: int | None
    total: int | None


class JobRunHistory(BaseModel):
    binding_id: str
    course_id: str
    last_action_id: int
    next_action_id: int
    archived_at: str


class JobDetail(BaseModel):
    job: JobSummary
    events: list[JobEvent]
    attempts: int
    history_recorded: bool
    previous_runs: list[JobRunHistory] = Field(default_factory=list)


class JobOperation(BaseModel):
    ok: bool
    status: str
    note: str
    action_id: int | None


# H6 exposes the existing H5 plan, not a second client-owned lifecycle. Its
# complete, content-addressed shape is round-tripped for idempotent retries.
class HarnessHTTPModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


HarnessHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
HarnessText = Annotated[str, Field(min_length=1, max_length=2000)]
HarnessKey = Annotated[str, Field(min_length=1, max_length=128)]
HarnessReasonCategory = Literal[
    "content", "cost/resource", "gate/dependency", "execution/protocol"
]


class HarnessWorkDecision(HarnessHTTPModel):
    work_item_id: str
    work_key_hash: str
    kind: str
    status: str
    decision: Literal["reuse", "review_only", "revise", "blocked", "inspect"]
    reason_code: str | None
    reason_category: HarnessReasonCategory | None
    reason_sources: dict[str, str | None]
    source_hashes: dict[str, str | None]
    local_resources: dict[str, Any] | None


class HarnessPlanAttempt(HarnessHTTPModel):
    attempt_id: str
    work_item_id: str
    status: str
    owner_epoch: int
    action_id: int | None
    usage_complete: bool | None
    active_time_seconds: float | None


class HarnessRecoveryPlan(HarnessHTTPModel):
    schema_version: Literal[1]
    task_id: str
    task_status: str
    revision_id: str
    active_revision_id: str | None
    contract_hash: str
    expected_owner_epoch: int
    legacy_action_id: int | None
    legacy_binding_id: str | None
    budget_run_id: str | None
    budget_time_limit_seconds: int | None
    # JSON.stringify drops the .0 suffix. Restore the Runtime's float-valued
    # time fields before verifying its canonical plan hash on a browser retry.
    budget_time_used_seconds: float | None
    remaining_active_seconds: float
    status: str
    next_action: str
    reason_code: str | None
    reason_category: HarnessReasonCategory | None
    local_budget: dict[str, Any] | None
    work_items: list[HarnessWorkDecision]
    attempts: list[HarnessPlanAttempt]
    snapshot_hash: str
    plan_hash: HarnessHash
    cost: CostEvaluation | None = None
    resource_policy_hash: HarnessHash | None = None
    cost_policy_handoff_hash: HarnessHash | None = None


class HarnessContractReview(HarnessHTTPModel):
    contract: LearningContract
    contract_hash: HarnessHash
    resource_policy: dict[str, Any] | None = None
    resource_policy_hash: HarnessHash | None = None


class HarnessConfirmation(HarnessHTTPModel):
    contract: LearningContract
    expected_contract_hash: HarnessHash
    confirmed: Literal[True]
    confirmed_by: HarnessText
    reason: HarnessText
    idempotency_key: HarnessKey


class HarnessTaskCreate(HarnessConfirmation):
    project_key: HarnessKey
    execution_policy: HarnessExecutionPolicy | None = None
    resource_policy_version: ResourcePolicyVersion = "legacy-default"
    expected_resource_policy_hash: HarnessHash | None = None


class HarnessPlanRequest(HarnessHTTPModel):
    plan: HarnessRecoveryPlan
    idempotency_key: HarnessKey


class HarnessBudgetRequest(HarnessPlanRequest):
    active_time_increment_seconds: int = Field(strict=True, gt=0)
    authorized_by: HarnessText
    reason: HarnessText
    confirmed: Literal[True]


class HarnessRevisionRequest(HarnessConfirmation):
    plan: HarnessRecoveryPlan


class HarnessCancelRequest(HarnessHTTPModel):
    expected_revision_id: HarnessKey
    expected_owner_epoch: int = Field(strict=True, ge=0)


class HarnessReconcileRequest(HarnessHTTPModel):
    attempt_id: HarnessKey
    expected_owner_epoch: int = Field(strict=True, ge=0)


class HarnessPreviewDecision(HarnessCancelRequest):
    expected_candidate_hash: HarnessHash
    decided_by: HarnessText
    idempotency_key: HarnessKey
    decision: Literal["confirmed", "rejected"]
    reason: HarnessText


class SystemOutlinePreviewView(HarnessHTTPModel):
    task_id: str
    revision_id: str
    owner_epoch: int
    work_item_id: str
    candidate_hash: HarnessHash
    outline_hash: HarnessHash
    review_report_hash: HarnessHash
    contract_mapping_hash: HarnessHash
    preview_hash: HarnessHash
    title: str
    status: Literal["ready", "confirmed", "rejected"]
    decided_at: str | None = None
    decided_by: str | None = None
    decision_reason: str | None = None


class SystemOutlineUserFeedback(HarnessHTTPModel):
    node_id: HarnessKey | None
    requirement_id: HarnessKey | None
    field: HarnessKey
    responsible_work_key: Literal["outline_compose"]
    instruction: HarnessText


class SystemOutlinePreviewDecision(HarnessHTTPModel):
    expected_revision_id: HarnessKey
    expected_owner_epoch: int = Field(strict=True, ge=0)
    expected_preview_hash: HarnessHash
    decided_by: HarnessText
    idempotency_key: HarnessKey
    decision: Literal["confirmed", "rejected"]
    reason: HarnessText
    feedback: SystemOutlineUserFeedback | None = None


class OutlineProvenanceCorrection(HarnessCancelRequest):
    expected_policy_hash: HarnessHash
    proposal_hash: HarnessHash
    authorized_by: HarnessText
    idempotency_key: HarnessKey


class OutlineProvenanceChange(HarnessHTTPModel):
    field: str
    value: Any
    value_hash: HarnessHash
    old_sources: list[dict[str, Any]]
    new_sources: list[dict[str, Any]]
    message_id: str
    message_text: str
    message_hash: HarnessHash
    response_hash: HarnessHash
    response_request_hash: HarnessHash
    response_attempt_hash: HarnessHash
    response_source: dict[str, Any]


class OutlineProvenanceProposal(HarnessHTTPModel):
    provenance: dict[str, Any]
    effective_hash: HarnessHash
    unchanged_fields: dict[str, HarnessHash]


class OutlineProvenanceView(HarnessHTTPModel):
    can_apply: bool
    expected_revision_id: str
    expected_owner_epoch: int
    expected_policy_hash: HarnessHash
    proposal_hash: HarnessHash | None
    proposal: OutlineProvenanceProposal | None
    changes: list[OutlineProvenanceChange]
    record: dict[str, Any] | None
    issue: str | None


class OutlineProvenanceResult(HarnessHTTPModel):
    created: bool
    receipt_hash: HarnessHash


class SystemOutlineFeedbackSupplement(HarnessCancelRequest):
    decision_id: HarnessKey
    expected_candidate_hash: HarnessHash
    expected_policy_hash: HarnessHash
    added_by: HarnessText
    conditions: list[HarnessText] = Field(min_length=1, max_length=20)
    idempotency_key: HarnessKey


class SystemOutlineFeedbackSupplementRecord(HarnessHTTPModel):
    supplement_id: str
    task_id: str
    revision_id: str
    expected_revision_id: str
    expected_owner_epoch: int
    decision_id: str
    expected_candidate_hash: HarnessHash
    expected_policy_hash: HarnessHash
    added_by: str
    conditions: list[str]
    created_at: str
    request_hash: HarnessHash
    original_receipt_hash: HarnessHash


class SystemOutlineFeedbackSupplementResult(HarnessHTTPModel):
    ok: Literal[True] = True
    created: bool
    record: SystemOutlineFeedbackSupplementRecord


class SystemOutlineRepairFeedbackView(HarnessHTTPModel):
    decision_id: str
    reason: str
    decided_by: str
    feedback: SystemOutlineUserFeedback
    candidate_hash: HarnessHash
    expected_revision_id: str
    expected_owner_epoch: int
    expected_policy_hash: HarnessHash
    can_append: bool
    supplements: list[SystemOutlineFeedbackSupplementRecord]


class SystemOutlinePreviewDecisionResult(HarnessHTTPModel):
    ok: Literal[True] = True
    created: bool
    task_id: str
    revision_id: str
    status: Literal["confirmed", "rejected"]
    decision_id: str
    preview_hash: HarnessHash
    active_revision_id: str | None
    decided_at: str


class HarnessTaskSummary(HarnessHTTPModel):
    task_id: str
    project_key: str
    goal: str
    outline_decision_status: Literal["confirmed", "rejected"] | None = None
    status: str
    revision_id: str
    revision_no: int
    active_revision_id: str | None
    contract_version: int
    artifact_type: Literal["course", "system_outline"] = "course"
    created_at: str
    updated_at: str


class HarnessWorkView(HarnessHTTPModel):
    work_item_id: str
    work_key: str
    kind: str
    status: str
    decision: str
    inherit_reason: str
    candidate_hash: str | None
    accepted_hash: str | None
    stop_code: str | None
    reason_category: HarnessReasonCategory | None
    reason_sources: dict[str, str | None]


class HarnessBudgetView(HarnessHTTPModel):
    budget_run_id: str
    ordinal: int
    status: str
    authority: Literal["cost_accounts", "legacy_runs"]
    authorized_seconds: int | None
    used_seconds: float
    unknown_worker_attempts: int


class HarnessResources(HarnessHTTPModel):
    authority: Literal["cost_accounts", "legacy_runs"]
    resource_policy_version: str
    current_budget_run_id: str | None
    current_authorized_seconds: int | None
    current_used_seconds: float
    remaining_active_seconds: float | None
    task_authorized_seconds: int | None
    task_used_seconds: float
    reserved_active_seconds: float
    logical_calls: int
    request_attempts: int
    model_request_attempts: int
    usage_unknown: bool
    balance_verified: bool
    # A policy may declare model attempts; global call/usage caps remain uncalibrated.
    call_limit: None = None
    attempt_limit: int | None = None
    budgets: list[HarnessBudgetView]


class HarnessPreviewView(HarnessHTTPModel):
    revision_id: str
    owner_epoch: int
    candidate_hash: str
    url: str


class HarnessResearchSource(HarnessHTTPModel):
    url: str
    characters: int
    capture_status: Literal["complete", "truncated", "unknown"]
    capture_reason: str
    has_saved_points: bool


class HarnessResearchRead(HarnessHTTPModel):
    url: str
    offset: int
    end: int
    total: int
    query: str | None
    repeated: bool
    instruction: str


class HarnessResearchView(HarnessHTTPModel):
    phase: str
    points: int
    gaps: list[str]
    sources: list[HarnessResearchSource]
    last_read: HarnessResearchRead | None


class HarnessAutonomyView(HarnessHTTPModel):
    policy_version: str
    plan_extensions: int
    section_extensions: int
    last_decisions: list[str]
    reserve_estimated: bool = True


class HarnessTaskDetail(HarnessHTTPModel):
    task: HarnessTaskSummary
    contract: LearningContract
    plan: HarnessRecoveryPlan
    work_items: list[HarnessWorkView]
    resources: HarnessResources
    cost_view: CostScopeView | None = None
    capabilities: list[Literal[
        "continue", "new_budget", "new_revision", "cancel", "reconcile", "preview",
        "outline_preview", "outline_decision",
    ]]
    stop_code: str | None
    next_step: str
    preview: HarnessPreviewView | None
    reconcile_attempt: HarnessReconcileRequest | None
    research: HarnessResearchView | None = None
    autonomy: HarnessAutonomyView | None = None
    execution_policy: HarnessExecutionPolicy | None = None
    artifact_type: Literal["course", "system_outline"] = "course"
    outline_intent: OutlineIntent | None = None
    curriculum_research: CurriculumResearchView | None = None
    curriculum_research_error: str | None = None
    outline_candidate: OutlineCandidateView | None = None
    outline_candidate_error: str | None = None
    outline_contract_mapping: SystemOutlineContractMappingView | None = None
    system_outline_preview: SystemOutlinePreviewView | None = None
    outline_repair_feedback: SystemOutlineRepairFeedbackView | None = None
    outline_provenance: OutlineProvenanceView | None = None


class SystemOutlineContractProvenance(HarnessHTTPModel):
    task_id: str
    revision_id: str
    node_id: str
    parent_id: str | None
    requirement_ids: list[str]
    prerequisite_course_ids: list[str]
    source_ids: list[str]
    operation_ids: list[str]
    pass_criterion_ids: list[str]
    evidence_requirement_ids: list[str]
    intent_hash: HarnessHash
    research_candidate_hash: HarnessHash
    research_report_hash: HarnessHash
    outline_hash: HarnessHash
    compose_candidate_hash: HarnessHash
    review_candidate_hash: HarnessHash
    effective_provenance_hash: HarnessHash | None = None
    mapping_rules_version: str
    mapping_rules_hash: HarnessHash
    contract_hash: HarnessHash | None


class SystemOutlineCourseContract(HarnessHTTPModel):
    node_id: str
    title: str
    contract: LearningContract | None
    contract_hash: HarnessHash | None
    provenance: SystemOutlineContractProvenance
    field_errors: list[str] = Field(default_factory=list)


class SystemOutlineContractMappingView(HarnessHTTPModel):
    status: Literal["not_ready", "blocked", "complete"]
    status_text: str
    task_id: str
    revision_id: str
    intent_hash: HarnessHash
    research_candidate_hash: HarnessHash | None
    research_report_hash: HarnessHash | None
    outline_hash: HarnessHash | None
    compose_candidate_hash: HarnessHash | None
    review_candidate_hash: HarnessHash | None
    effective_provenance_hash: HarnessHash | None = None
    mapping_rules_version: str
    mapping_rules_hash: HarnessHash
    issues: list[str] = Field(default_factory=list)
    contracts: list[SystemOutlineCourseContract] = Field(default_factory=list)


class HarnessOperationResult(HarnessHTTPModel):
    ok: bool = True
    created: bool
    task_id: str
    status: str
    note: str


class HarnessHTTPError(HarnessHTTPModel):
    code: str
    message: str
