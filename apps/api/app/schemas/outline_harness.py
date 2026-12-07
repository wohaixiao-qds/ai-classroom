"""Contracts for an explicitly confirmed system-course outline Task."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.cost import CostDecision, CostPolicyView
from app.schemas.harness import (
    Applicability,
    EvidenceRequirement,
    HarnessSchema,
    LearningOperation,
    LearningScope,
    PassCriterion,
    Prerequisite,
)


class OutlineOutcome(HarnessSchema):
    id: str = Field(min_length=1, max_length=128)
    action: str = Field(min_length=1, max_length=2000)
    evidence_of_mastery: str = Field(min_length=1, max_length=2000)


class OutlinePrerequisite(HarnessSchema):
    name: str = Field(min_length=1, max_length=500)
    status: Literal["confirmed", "unknown"]
    reason: str = Field(min_length=1, max_length=1000)


class OutlineIntent(HarnessSchema):
    topic: str = Field(min_length=1, max_length=300)
    learning_goal: str = Field(min_length=1, max_length=2000)
    audience_background: str = Field(default="", max_length=2000)
    included: list[str] = Field(min_length=1, max_length=40)
    excluded: list[str] = Field(default_factory=list, max_length=40)
    outcomes: list[OutlineOutcome] = Field(min_length=1, max_length=20)
    prerequisites: list[OutlinePrerequisite] = Field(default_factory=list, max_length=20)
    mainline_preference: str = Field(default="", max_length=2000)
    technical_versions: list[str] = Field(default_factory=list, max_length=20)
    environment_conditions: list[str] = Field(default_factory=list, max_length=20)
    depth: Literal["basic", "intermediate", "advanced"] = "intermediate"
    time_preference: str | None = Field(default=None, max_length=500)

    @field_validator("included", "excluded", "technical_versions", "environment_conditions")
    @classmethod
    def nonempty_unique_values(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values]
        if any(not value for value in cleaned) or len(cleaned) != len(set(cleaned)):
            raise ValueError("values must be non-empty and unique")
        return cleaned

    @field_validator("outcomes")
    @classmethod
    def unique_outcome_ids(cls, values: list[OutlineOutcome]) -> list[OutlineOutcome]:
        ids = [value.id for value in values]
        if len(ids) != len(set(ids)):
            raise ValueError("outcome ids must be unique")
        return values

    @model_validator(mode="after")
    def included_excluded_do_not_overlap(self) -> OutlineIntent:
        included = {value.casefold() for value in self.included}
        overlap = sorted(included.intersection(value.casefold() for value in self.excluded))
        if overlap:
            raise ValueError("included and excluded scope conflict")
        return self


class OutlineModelPolicy(HarnessSchema):
    version: Literal["magpie-hy4-single-v1"] = "magpie-hy4-single-v1"
    model: Literal["workbuddy/hy4flash-free"] = "workbuddy/hy4flash-free"
    application_backup: Literal["disabled"] = "disabled"
    cross_channel_fallback: Literal["disabled"] = "disabled"
    request_parameters: Literal["provider_defaults"] = "provider_defaults"


class OutlineIntentPreviewRequest(HarnessSchema):
    intent: OutlineIntent
    resource_policy_version: Literal["hy4-autonomy-v1", "cost-control-v1"] = "hy4-autonomy-v1"


class OutlineIntentPreview(HarnessSchema):
    intent: OutlineIntent
    intent_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    suggested_positioning: str
    resource_policy: dict[str, Any]
    resource_policy_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_policy: OutlineModelPolicy


class OutlineTaskCreate(HarnessSchema):
    intent: OutlineIntent
    expected_intent_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: Literal[True]
    confirmed_by: str = Field(min_length=1, max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=128)
    resource_policy_version: Literal["hy4-autonomy-v1", "cost-control-v1"] = "hy4-autonomy-v1"
    expected_resource_policy_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class OutlineTaskCreated(HarnessSchema):
    ok: Literal[True] = True
    created: bool
    task_id: str
    status: str
    note: str


IntentField = Literal[
    "topic", "learning_goal", "audience_background", "included", "excluded", "outcomes",
    "prerequisites", "mainline_preference", "technical_versions", "environment_conditions",
    "depth", "time_preference",
]


class OutlineIntentPatch(HarnessSchema):
    """Partial conversation state; no invented defaults from the final intent."""

    topic: str | None = Field(default=None, max_length=300)
    learning_goal: str | None = Field(default=None, max_length=2000)
    audience_background: str | None = Field(default=None, max_length=2000)
    included: list[str] | None = Field(default=None, max_length=40)
    excluded: list[str] | None = Field(default=None, max_length=40)
    outcomes: list[OutlineOutcome] | None = Field(default=None, max_length=20)
    prerequisites: list[OutlinePrerequisite] | None = Field(default=None, max_length=20)
    mainline_preference: str | None = Field(default=None, max_length=2000)
    technical_versions: list[str] | None = Field(default=None, max_length=20)
    environment_conditions: list[str] | None = Field(default=None, max_length=20)
    depth: Literal["basic", "intermediate", "advanced"] | None = None
    time_preference: str | None = Field(default=None, max_length=500)


class OutlineFieldSource(HarnessSchema):
    kind: Literal["user_statement", "assistant_suggestion", "unknown"]
    message_ids: list[str] = Field(min_length=1, max_length=40)


class OutlineDraftSource(OutlineFieldSource):
    value_hash: str


class OutlineChatReply(HarnessSchema):
    reply: str = Field(min_length=1, max_length=6000)
    patch: OutlineIntentPatch
    sources: dict[IntentField, OutlineFieldSource]
    ready: bool
    question: str | None = Field(max_length=1000)


class OutlineChatSessionCreate(HarnessSchema):
    idempotency_key: str = Field(min_length=1, max_length=128)


class OutlineChatSend(HarnessSchema):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=6000)


class OutlineChatConfirm(HarnessSchema):
    expected_version: int = Field(ge=1)
    expected_draft_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    idempotency_key: str = Field(min_length=1, max_length=128)
    confirmed: Literal[True]
    resource_policy_version: Literal["hy4-autonomy-v1", "cost-control-v1"] = "hy4-autonomy-v1"
    expected_resource_policy_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class OutlineChatConfirmation(HarnessSchema):
    idempotency_key: str
    version: int
    draft_hash: str
    confirmed_at: str
    task_id: str | None = None
    revision_id: str | None = None
    budget_run_id: str | None = None
    attempt_id: str | None = None
    pid: int | None = None
    status: Literal["creating", "created", "dispatching", "started", "failed"]
    error: str | None = None
    resource_policy_version: str = "hy4-autonomy-v1"
    resource_policy_hash: str | None = None


class OutlineChatPolicy(HarnessSchema):
    version: Literal["outline-intent-chat-v1"] = "outline-intent-chat-v1"
    model: Literal["workbuddy/hy4flash-free"] = "workbuddy/hy4flash-free"
    max_attempts_per_message: Literal[2] = 2
    timeout_seconds: Literal[240] = 240
    max_output_tokens: Literal[16384] = 16384
    max_context_characters: Literal[60000] = 60000
    sdk_retries: Literal[0] = 0
    application_backup: Literal["disabled"] = "disabled"
    cross_channel_fallback: Literal["disabled"] = "disabled"
    request_parameters: Literal["provider_defaults"] = "provider_defaults"


class OutlineChatUsage(HarnessSchema):
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None


class OutlineChatAttempt(HarnessSchema):
    number: int
    kind: Literal["normal", "format_correction"]
    model: str
    request_hash: str
    status: str
    active_seconds: float
    usage: OutlineChatUsage
    usage_complete: bool
    diagnostic: str | None = None
    response_hash: str | None = None
    response_text: str | None = None
    policy: OutlineChatPolicy = Field(default_factory=OutlineChatPolicy)


class OutlineChatMessage(HarnessSchema):
    request_id: str
    sequence: int
    text: str
    reply: str | None
    status: Literal["running", "correcting", "succeeded", "failed", "cancelled"]
    error: str | None
    attempts: list[OutlineChatAttempt]


class OutlineChatSession(HarnessSchema):
    session_id: str
    version: int
    draft: OutlineIntentPatch
    draft_hash: str
    sources: dict[IntentField, list[OutlineDraftSource]]
    question: str | None
    missing: list[str]
    ready: bool
    can_start: bool = False
    unavailable_reason: str
    confirmation: OutlineChatConfirmation | None = None
    task_resource_policy: dict[str, Any]
    task_resource_policies: list[CostPolicyView] = Field(default_factory=list)
    task_model_policy: OutlineModelPolicy = Field(default_factory=OutlineModelPolicy)
    policy: OutlineChatPolicy = Field(default_factory=OutlineChatPolicy)
    messages: list[OutlineChatMessage]
    cost_scope_key: str | None = None
    cost_decision: CostDecision | None = None


class CurriculumExperience(HarnessSchema):
    public_actor: str = Field(min_length=1, max_length=500)
    published_at: str = Field(min_length=1, max_length=200)
    scenario: str = Field(min_length=1, max_length=2000)
    action: str = Field(min_length=1, max_length=2000)
    result: str = Field(min_length=1, max_length=2000)
    limitations: str = Field(min_length=1, max_length=2000)


class CurriculumResearchEntry(HarnessSchema):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,79}$")
    kind: Literal["knowledge", "capability", "method", "experience"]
    statement: str = Field(min_length=1, max_length=3000)
    basis: Literal["source_fact", "design_judgment"]
    requirement_ids: list[str] = Field(min_length=1, max_length=60)
    prerequisite_ids: list[str] = Field(max_length=40)
    excerpt_ids: list[str] = Field(min_length=1, max_length=12)
    applicability: str = Field(min_length=1, max_length=1500)
    experience: CurriculumExperience | None


class CurriculumResearchReport(HarnessSchema):
    """Research reference structure, deliberately independent of a final course directory."""

    title: str = Field(min_length=1, max_length=300)
    overview: str = Field(min_length=1, max_length=4000)
    entries: list[CurriculumResearchEntry] = Field(min_length=1, max_length=60)
    known_gaps: list[str] = Field(max_length=40)
    version_conditions: list[str] = Field(min_length=1, max_length=40)


class CurriculumResearchSubmit(HarnessSchema):
    expected_report_hash: str | None
    report: CurriculumResearchReport


class OutlineArrangement(HarnessSchema):
    plan: str = Field(min_length=1, max_length=3000)
    research_entry_ids: list[str] = Field(max_length=60)
    delegated_to: list[str] = Field(max_length=40)


class OutlineNode(HarnessSchema):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,79}$")
    role: Literal["group", "course"]
    parent_id: str | None
    title: str = Field(min_length=1, max_length=300)
    goal: str = Field(min_length=1, max_length=2000)
    why: str = Field(min_length=1, max_length=2000)
    requirement_ids: list[str] = Field(min_length=1, max_length=60)
    scope: LearningScope
    prerequisite_ids: list[str] = Field(max_length=40)
    concepts: OutlineArrangement
    methods: OutlineArrangement
    experiences: OutlineArrangement
    source_ids: list[str] = Field(max_length=60, description="已接受报告中的entry ID")
    operations: list[LearningOperation] = Field(max_length=20)
    pass_criteria: list[PassCriterion] = Field(max_length=20)
    depth: Literal["basic", "intermediate", "advanced"]
    prerequisites: list[Prerequisite] = Field(max_length=20)
    evidence_requirements: list[EvidenceRequirement] = Field(max_length=20)
    applicability: Applicability
    known_gaps: list[str] = Field(max_length=20)


class SystemOutline(HarnessSchema):
    title: str = Field(min_length=1, max_length=300)
    overview: str = Field(min_length=1, max_length=4000)
    nodes: list[OutlineNode] = Field(min_length=1, max_length=60)
    reading_order: list[str] = Field(min_length=1, max_length=60)
    version_conditions: list[str] = Field(min_length=1, max_length=40)
    known_gaps: list[str] = Field(max_length=40)


class OutlineSubmit(HarnessSchema):
    expected_outline_hash: str | None
    outline: SystemOutline


class OutlineNodeFields(HarnessSchema):
    role: Literal["group", "course"] | None = None
    title: str | None = None
    goal: str | None = None
    why: str | None = None
    parent_id: str | None = None
    requirement_ids: list[str] | None = None
    scope: LearningScope | None = None
    prerequisite_ids: list[str] | None = None
    concepts: OutlineArrangement | None = None
    methods: OutlineArrangement | None = None
    experiences: OutlineArrangement | None = None
    source_ids: list[str] | None = None
    operations: list[LearningOperation] | None = None
    pass_criteria: list[PassCriterion] | None = None
    depth: Literal["basic", "intermediate", "advanced"] | None = None
    prerequisites: list[Prerequisite] | None = None
    evidence_requirements: list[EvidenceRequirement] | None = None
    applicability: Applicability | None = None
    known_gaps: list[str] | None = None


class OutlineNodeChange(HarnessSchema):
    id: str
    fields: OutlineNodeFields


class OutlinePatch(HarnessSchema):
    expected_outline_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    changes: list[OutlineNodeChange] = Field(default_factory=list, max_length=60)
    added: list[OutlineNode] = Field(default_factory=list, max_length=60)
    removed: list[str] = Field(default_factory=list, max_length=60)
    reading_order: list[str] | None = None
    overview: str | None = None
    title: str | None = None
    version_conditions: list[str] | None = None
    known_gaps: list[str] | None = None


class OutlineRead(HarnessSchema):
    node_id: str | None = None


class OutlineRepairBlocked(HarnessSchema):
    expected_outline_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(min_length=1, max_length=1200)
    missing_inputs: list[str] = Field(min_length=1, max_length=20)
    next_legal_action: str = Field(min_length=1, max_length=1200)


OUTLINE_FINDING_FIELDS = tuple(sorted(
    set(SystemOutline.model_fields) | set(OutlineNode.model_fields)
))
OUTLINE_FINDING_FIELD_PATTERN = r"^(" + "|".join(OUTLINE_FINDING_FIELDS) + r")(?:\..+)?$"


class OutlineFinding(HarnessSchema):
    issue_key: str = Field(min_length=1, max_length=160)
    node_id: str | None
    requirement_id: str | None
    field: str = Field(min_length=1, max_length=200, pattern=OUTLINE_FINDING_FIELD_PATTERN,
        description="当前大纲/节点字段，允许其点分子字段；不得定位只读研究上下文字段。")
    assertion: str = Field(min_length=1, max_length=3000)
    defect: Literal["evidence_missing", "factual_conflict", "applicability", "coverage",
                    "teaching_order", "scope", "method_detail"]
    evidence_ids: list[str] = Field(max_length=40)
    evidence_target: str = Field(min_length=1, max_length=1000)
    repair_action: Literal["bind_existing_evidence", "research_missing_evidence", "correct_claim",
        "clarify_applicability", "assign_goal", "revise_scope", "reorder_prerequisites",
        "clarify_teaching_plan", "specify_method", "align_operations_and_criteria"]
    repair_target: str = Field(min_length=1, max_length=200)
    responsible_work_key: Literal["curriculum_research", "outline_compose"]


class OutlineReviewItem(HarnessSchema):
    id: str
    verdict: Literal["supported", "partial", "unsupported", "uncertain"]
    reason: str = Field(min_length=1, max_length=4000)
    findings: list[OutlineFinding] = Field(max_length=20)


class OutlineReviewResponse(HarnessSchema):
    candidate_hash: str
    input_hash: str
    rules_version: str
    items: list[OutlineReviewItem]


class OutlineCandidateView(HarnessSchema):
    status: Literal["no_saved_outline", "composing", "submitted", "reviewing",
                    "needs_revision", "system_review_passed", "confirmed"]
    status_text: str
    outline: SystemOutline | None
    outline_hash: str | None
    candidate_hash: str | None
    research_candidate_hash: str
    review_items: list[OutlineReviewItem]
    findings: list[dict[str, Any]]
    issue_progress: list[dict[str, Any]]
    review_batches: list[dict[str, Any]]
    author_turns: int
    author_turn_limit: int
    observations: list[dict[str, Any]]
    issues: list[str]
    sources: list[dict[str, Any]]
    learning_history: list[dict[str, Any]] = Field(default_factory=list)
    confirmation_available: Literal[False] = False
    chapter_generation_available: Literal[False] = False
    contract_mapping_complete: Literal[False] = False


class CurriculumSearch(HarnessSchema):
    query: str = Field(min_length=1, max_length=500)


class CurriculumFetch(HarnessSchema):
    url: str = Field(min_length=1, max_length=2000)


class CurriculumRead(CurriculumFetch):
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=4000, ge=1, le=8000)
    query: str | None = Field(default=None, min_length=1, max_length=200,
        description="原文中的单个词或连续短语，按字面查找；不是语义检索或多个关键词AND。")


class CurriculumReviewFinding(HarnessSchema):
    issue_key: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,119}$")
    field: str = Field(min_length=1, max_length=200)
    assertion: str = Field(min_length=1, max_length=1500)
    defect: Literal["evidence_missing", "evidence_mismatch", "unsupported_assertion",
                    "coverage_gap", "scope_conflict", "prerequisite_gap", "applicability_gap"]
    evidence_ids: list[str] = Field(max_length=100)
    evidence_target: str = Field(min_length=1, max_length=500)
    repair_action: Literal["bind_excerpt", "read_source", "narrow_assertion",
                           "correct_mapping", "revise_design", "complete_example"]
    repair_target: str = Field(min_length=1, max_length=500)


class CurriculumReviewItem(HarnessSchema):
    id: str
    verdict: Literal["supported", "partial", "unsupported"]
    reason: str = Field(min_length=1, max_length=2500)
    field: str = Field(min_length=1, max_length=200)
    findings: list[CurriculumReviewFinding] = Field(default_factory=list, max_length=30)


class CurriculumReviewResponse(HarnessSchema):
    items: list[CurriculumReviewItem] = Field(min_length=1, max_length=140)


class CurriculumSourceView(HarnessSchema):
    url: str
    sha256: str
    characters: int
    capture_status: str


class CurriculumExcerptView(HarnessSchema):
    id: str
    url: str
    sha256: str
    start: int
    end: int


class CurriculumAdmissionView(HarnessSchema):
    status: str
    candidate_hash: str | None
    accepted_hash: str | None
    gate_passed: bool | None
    semantic_verdict: str | None
    gate_report_hash: str | None
    review_report_hash: str | None


class CurriculumReactStep(HarnessSchema):
    stage: str
    tool: str
    action: dict[str, str]
    error: str | None
    observation_preview: str


class CurriculumTurnProgress(HarnessSchema):
    turn: int
    tools: list[str]
    new_sources: int
    new_leads: int
    new_characters: int
    report_changed: bool
    source_count: int
    read_characters: int
    lead_count: int
    report_saved: bool
    next_action: str
    react_steps: list[CurriculumReactStep] = Field(default_factory=list)


class CurriculumLessonView(HarnessSchema):
    id: str
    text: str
    status: str
    failure_code: str
    origin: dict[str, Any]
    warning: str


class CurriculumLearningView(HarnessSchema):
    attempt_id: str | None = None
    status: str
    business_outcome: str
    failure_code: str | None
    facts: list[str]
    hypotheses: list[str]
    lesson_ids: list[str]
    episode_ref: str
    episode_hash: str
    reflection_ref: str
    reflection_hash: str
    request_receipts: list[dict[str, Any]]
    next_action: str | None = None
    applies_when: str | None = None
    not_applicable_when: str | None = None
    diagnostic: str | None = None
    response_hash: str | None = None


class CurriculumResearchView(HarnessSchema):
    phase: str
    report: CurriculumResearchReport | None
    report_hash: str | None
    sources: list[CurriculumSourceView]
    last_read: dict[str, Any] | None
    issues: list[str]
    review_items: list[CurriculumReviewItem]
    pending_review_count: int
    policy_compatible: bool
    excerpts: list[CurriculumExcerptView]
    admission: CurriculumAdmissionView
    author_turns: int
    author_turn_limit: int
    requirement_ids: list[str]
    progress_history: list[CurriculumTurnProgress]
    recalled_lessons: list[CurriculumLessonView] = Field(default_factory=list)
    learning: CurriculumLearningView | None = None
    learning_history: list[CurriculumLearningView] = Field(default_factory=list)
    issue_progress: list[dict[str, Any]] = Field(default_factory=list)
    review_batches: list[dict[str, Any]] = Field(default_factory=list)
    policy_correction: dict[str, Any] | None = None


class CurriculumSnapshotView(HarnessSchema):
    url: str
    sha256: str
    offset: int
    end: int
    total: int
    text: str
    capture_status: str
