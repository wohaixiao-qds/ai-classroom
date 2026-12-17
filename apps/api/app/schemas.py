from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DraftItem(StrictModel):
    value: str | list[str] = ""
    origin: Literal["user", "assistant", "unknown"] = "unknown"
    quote: str = ""


class Draft(StrictModel):
    topic: DraftItem = Field(default_factory=DraftItem)
    goal: DraftItem = Field(default_factory=DraftItem)
    depth: DraftItem = Field(default_factory=DraftItem)
    basis: DraftItem = Field(default_factory=DraftItem)
    scope_in: DraftItem = Field(default_factory=lambda: DraftItem(value=[]))
    scope_out: DraftItem = Field(default_factory=lambda: DraftItem(value=[]))

    @model_validator(mode="after")
    def value_shapes(self) -> "Draft":
        for name in ("topic", "goal", "depth", "basis"):
            if not isinstance(getattr(self, name).value, str):
                raise ValueError(f"{name} 必须是文字")
        for name in ("scope_in", "scope_out"):
            value = getattr(self, name).value
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise ValueError(f"{name} 必须是文字列表")
        return self

    @field_validator("depth")
    @classmethod
    def valid_depth(cls, item: DraftItem) -> DraftItem:
        if item.value and item.value not in ["了解", "能上手", "能独立做项目", "精通"]:
            raise ValueError("depth 必须是了解、能上手、能独立做项目、精通之一")
        return item


class IntentOutput(StrictModel):
    reply: str = Field(min_length=1)
    asked: bool
    ready: bool
    draft: Draft

    @field_validator("draft", mode="before")
    @classmethod
    def all_draft_fields(cls, value: Any) -> Any:
        if isinstance(value, dict) and set(value) != set(Draft.model_fields):
            raise ValueError("草稿必须含全部六项")
        return value


class IntentResult(IntentOutput):
    ask_count: int


class RouteNode(StrictModel):
    key: str | None = None
    title: str = Field(min_length=1, max_length=16)
    goal: str = Field(min_length=1, max_length=34)
    kind: Literal["概念", "实操"]
    why: str = Field(min_length=1)
    keywords: list[str]
    basis: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("title", "goal", "why")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("文字不能为空白")
        return value


class RouteOutput(StrictModel):
    nodes: list[RouteNode] = Field(min_length=3, max_length=20)
    assumptions: list[str] = Field(default_factory=list, max_length=3)


class EvidenceInput(StrictModel):
    source_ids: list[str]
    quote: str


class InvalidEvidence(BaseModel):
    evidence_id: str
    reason: str


class EvidenceEntry(StrictModel):
    evidence: list[EvidenceInput] = Field(default_factory=list, max_length=3)
    evidence_ids: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    quote: str = ""
    id: str = ""
    review_verdict: str = ""
    review_reason: str = ""
    valid: bool | None = None
    invalid_evidence: list[InvalidEvidence] = Field(default_factory=list)


class Concept(EvidenceEntry):
    title: str
    body: str
    prerequisites: str = ""
    boundaries: str = ""
    tradeoffs: str = ""
    internals: str = ""

    @field_validator("title", "body")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("概念或实践的必填文字不能为空白")
        return value


class Practice(Concept):
    code: str = ""
    verify: str = ""


class Pitfall(EvidenceEntry):
    title: str = ""
    symptom: str = ""
    cause: str = ""
    fix: str = ""
    talk: str = ""


class Experience(EvidenceEntry):
    title: str = ""
    advice: str = ""
    applies_when: str = ""
    talk: str = ""


class Knowledge(StrictModel):
    concepts: list[Concept] = Field(min_length=1, max_length=6)
    practices: list[Practice] = Field(min_length=1, max_length=6)
    pitfalls: list[Pitfall] = Field(default_factory=list, max_length=6)
    experiences: list[Experience] = Field(default_factory=list, max_length=6)


class KnowledgeSupplement(Knowledge):
    concepts: list[Concept] = Field(default_factory=list, max_length=6)
    practices: list[Practice] = Field(default_factory=list, max_length=6)


class EvidenceRecord(BaseModel):
    source_id: int
    source_label: str
    quote: str
    quote_start: int
    quote_end: int
    source_hash: str
    site: str
    tier: str
    published_at: str | None
    valid: bool | None = None
    reason: str = ""


class ReviewItem(StrictModel):
    id: str
    verdict: Literal["supported", "partial", "unsupported", "uncertain"]
    reason: str = Field(min_length=1)


class ReviewOutput(StrictModel):
    items: list[ReviewItem]


class ReviewRecord(BaseModel):
    status: str
    reviewer: str = "model"
    reviewed_at: str = ""
    counts: dict[str, int] = Field(default_factory=dict)
    items: list[ReviewItem] = Field(default_factory=list)
    reason: str = ""
    input_hash: str = ""
    fields_version: str = ""


class SearchHit(BaseModel):
    title: str
    url: str
    snippet: str = ""
    published_at: str | None = None


class FetchedPage(BaseModel):
    status: Literal["ok", "unreachable", "blocked", "too_short", "unsupported"]
    detail: str = ""
    text: str = ""


class Link(BaseModel):
    n: int
    title: str
    url: str


class Message(BaseModel):
    id: int
    role: str
    content: str
    links: list[Link]
    error: str | None
    created_at: str


class Segment(BaseModel):
    markdown: str
    reveal: bool


class Slide(BaseModel):
    segments: list[Segment]
    notes: str


class Source(BaseModel):
    id: int
    node_id: int
    label: str | None
    url: str
    title: str
    site: str
    published_at: str | None
    snippet: str
    status: str
    detail: str
    chars: int
    fetched_at: str
    tier: str = "C"


class SourceDetail(Source):
    text: str


class GenerationProgress(BaseModel):
    phase: Literal["sources", "writing", "review", "supplement", "supplement_review", "slides"]
    round: int | None = None


class NodeSummary(RouteNode):
    id: int
    course_id: int
    key: str
    position: int
    status: str
    stage: str
    error: str | None
    content_stale: bool
    generation_progress: GenerationProgress | None = None
    source_capacity_full: bool = False


class NodeDetail(NodeSummary):
    knowledge: Knowledge | None
    dropped: dict[str, int] | None
    slides: list[Slide] | None
    sources: list[Source]
    evidence: dict[str, EvidenceRecord] | None = None
    review: ReviewRecord | None = None
    depth: str | None = None
    current_depth: str = "能上手"
    legacy: bool = False
    legacy_reason: str = ""


class Course(BaseModel):
    id: int
    title: str
    draft: Draft
    ask_count: int
    ready: bool
    route_version: int
    route_notice: str | None
    assumptions: list[str]
    research: list[SearchHit]
    nodes: list[NodeSummary]


class CourseSummary(BaseModel):
    id: int
    title: str
    created_at: str
    updated_at: str
    node_count: int
    ready_count: int


class TextInput(StrictModel):
    text: str = Field(min_length=1, max_length=8000)

    @field_validator("text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请输入内容")
        return value.strip()


class RouteResult(BaseModel):
    nodes: list[NodeSummary]
    assumptions: list[str]
    notice: str | None = None


class StatusResult(BaseModel):
    status: str


class GenerateRequest(StrictModel):
    source_url: str | None = None


class QueuedResult(BaseModel):
    queued: int


class Health(BaseModel):
    ok: bool
    mode: str
    llm_configured: bool
