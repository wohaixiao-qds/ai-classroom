"""Versioned deterministic Gate and semantic-review report contracts."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SHA256 = r"^[0-9a-f]{64}$"


class HarnessReportSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class DeterministicGateRecord(HarnessReportSchema):
    id: str = Field(min_length=1)
    code: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    input_hash: str = Field(pattern=_SHA256)
    result: Literal["passed", "blocked"]
    blocking_reason: str | None = Field(default=None, max_length=120,
                                        pattern=r"^[a-z0-9_.:-]+$")

    @model_validator(mode="after")
    def reason_matches_result(self) -> DeterministicGateRecord:
        if self.result == "blocked" and not self.blocking_reason:
            raise ValueError("blocked Gate records require a stable blocking reason")
        if self.result == "passed" and self.blocking_reason is not None:
            raise ValueError("passed Gate records cannot have a blocking reason")
        return self


class DeterministicGateReport(HarnessReportSchema):
    schema_version: Literal[1] = 1
    candidate_hash: str = Field(pattern=_SHA256)
    contract_hash: str = Field(pattern=_SHA256)
    gates: list[DeterministicGateRecord] = Field(min_length=1)
    report_hash: str = Field(pattern=_SHA256)

    @field_validator("gates")
    @classmethod
    def unique_gate_ids(cls, value: list[DeterministicGateRecord]) -> list[DeterministicGateRecord]:
        ids = [gate.id for gate in value]
        codes = [gate.code for gate in value]
        if len(ids) != len(set(ids)) or len(codes) != len(set(codes)):
            raise ValueError("Gate ids and codes must be unique within a report")
        return value


class SemanticReviewRecord(HarnessReportSchema):
    schema_version: Literal["evidence-review-v1"] = "evidence-review-v1"
    status: Literal["passed", "blocked", "partial", "failed", "not_run"]
    candidate_hash: str = Field(pattern=_SHA256)
    contract_hash: str = Field(pattern=_SHA256)
    material_hash: str = Field(pattern=_SHA256)
    required_scopes: list[Literal["blocks", "goals"]]
    claim_hashes: dict[str, str]
    input_hashes: dict[str, str | None]
    prompt_hashes: dict[str, str | None]
    rules_hash: str = Field(pattern=_SHA256)
    model_policy: str = Field(min_length=1)
    decisions_hash: str = Field(pattern=_SHA256)
    record_hash: str = Field(pattern=_SHA256)

    @field_validator("required_scopes")
    @classmethod
    def unique_scopes(cls, value: list[str]) -> list[str]:
        if not value or len(value) != len(set(value)):
            raise ValueError("semantic review must declare unique required scopes")
        return value

    @model_validator(mode="after")
    def scope_hashes_are_complete(self) -> SemanticReviewRecord:
        scopes = set(self.required_scopes)
        if set(self.claim_hashes) != scopes:
            raise ValueError("claim hashes must match required semantic review scopes")
        if set(self.input_hashes) != scopes or set(self.prompt_hashes) != scopes:
            raise ValueError("input and prompt hashes must match required review scopes")
        for claim_hash in self.claim_hashes.values():
            if not re.fullmatch(_SHA256, claim_hash):
                raise ValueError("semantic claim hashes must be SHA-256 digests")
        for optional_hash in (*self.input_hashes.values(), *self.prompt_hashes.values()):
            if optional_hash is not None and not re.fullmatch(_SHA256, optional_hash):
                raise ValueError("semantic input and prompt hashes must be SHA-256 digests")
        return self


class StageSemanticReviewRecord(HarnessReportSchema):
    """Review binding for stages whose claims do not use the course block schema."""

    status: Literal["passed", "blocked", "not_run"]
    candidate_hash: str = Field(pattern=_SHA256)
    context_hash: str = Field(pattern=_SHA256)
    material_hash: str = Field(pattern=_SHA256)
    claim_hashes: dict[str, str]
    input_hash: str | None = Field(default=None, pattern=_SHA256)
    prompt_hash: str | None = Field(default=None, pattern=_SHA256)
    rules_hash: str = Field(pattern=_SHA256)
    model_policy: str = Field(min_length=1)
    decisions_hash: str = Field(pattern=_SHA256)
    record_hash: str = Field(pattern=_SHA256)

    @model_validator(mode="after")
    def request_binding_matches_status(self) -> StageSemanticReviewRecord:
        if self.status == "not_run" and (
            self.input_hash is not None or self.prompt_hash is not None
        ):
            raise ValueError("not_run review cannot claim request input or prompt hashes")
        if self.status == "passed" and (self.input_hash is None or self.prompt_hash is None):
            raise ValueError("passed review requires input and prompt hashes")
        for claim_hash in self.claim_hashes.values():
            if not re.fullmatch(_SHA256, claim_hash):
                raise ValueError("claim hashes must be SHA-256 digests")
        return self


class CoverageRequirementDecision(HarnessReportSchema):
    id: str = Field(min_length=1)
    status: Literal["covered", "missing", "needs_revision"]
    reason: str = Field(min_length=1)
    point_ids: list[str]


class ResearchCoverageResponse(HarnessReportSchema):
    """The same raw response contract supplies the prompt and strict validation."""

    gaps: list[str]
    requirements: list[CoverageRequirementDecision] = Field(default_factory=list)


class ResearchCostFinding(HarnessReportSchema):
    """A concrete independent defect tied to a stable point or required goal field."""

    issue_key: str = Field(pattern=r"^[a-z][a-z0-9_-]{2,63}$")
    target_id: str = Field(min_length=1, max_length=160)
    target_field: Literal["requirement", "text", "quote", "source.url", "source.title"]
    original_text: str = Field(min_length=4, max_length=4000)
    defect: Literal["missing_evidence", "unsupported_claim", "wrong_attribution",
                    "missing_condition", "goal_mismatch"]
    repair_action: Literal["add_evidence", "narrow_claim", "correct_source", "cover_requirement"]
    reason: str = Field(min_length=1, max_length=2000)
    point_ids: list[str] = Field(default_factory=list, max_length=96)


class ResearchCostCoverageResponse(ResearchCoverageResponse):
    findings: list[ResearchCostFinding] = Field(max_length=96)


class ResearchCostCoverageProof(HarnessReportSchema):
    complete: bool
    stop_reason: Literal["end_turn", "stop_sequence"]
    response_hash: str = Field(pattern=_SHA256)
    findings: list[ResearchCostFinding] = Field(max_length=96)


class ResearchCoverageReceipt(HarnessReportSchema):
    """Request-bound coverage receipt; v2 also binds each contract decision."""

    schema_version: Literal[1, 2, 3] = 1
    required: bool
    status: Literal["passed", "blocked", "failed", "not_required"]
    context_hash: str = Field(pattern=_SHA256)
    material_hash: str = Field(pattern=_SHA256)
    input_hash: str = Field(pattern=_SHA256)
    prompt_hash: str = Field(pattern=_SHA256)
    request_hash: str = Field(pattern=_SHA256)
    rules_hash: str = Field(pattern=_SHA256)
    model_policy: str = Field(min_length=1)
    decision_count: int = Field(ge=0, le=96)
    decisions_hash: str = Field(pattern=_SHA256)
    requirement_ids: list[str] = Field(default_factory=list)
    requirement_decisions: list[CoverageRequirementDecision] = Field(default_factory=list)
    cost_review: ResearchCostCoverageProof | None = None

    @model_validator(mode="after")
    def skipped_review_must_be_explicit(self) -> ResearchCoverageReceipt:
        if self.schema_version < 3 and self.decision_count > 8:
            raise ValueError("legacy coverage gap count exceeds eight")
        if self.schema_version in {2, 3}:
            payload = self.model_dump(mode="json", include={
                "status", "decision_count", "requirement_decisions"})
            if self.schema_version == 3:
                payload["cost_review"] = (self.cost_review.model_dump(mode="json")
                                          if self.cost_review else None)
                if self.status in {"passed", "blocked"} and (
                        self.cost_review is None or not self.cost_review.complete
                        or len(self.cost_review.findings) != self.decision_count):
                    raise ValueError("cost coverage requires complete concrete feedback")
            expected = hashlib.sha256(json.dumps(
                payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            if self.decisions_hash != expected:
                raise ValueError("coverage decisions hash does not match requirement decisions")
        if self.requirement_ids:
            if self.schema_version not in {2, 3} or len(set(self.requirement_ids)) != len(
                self.requirement_ids
            ):
                raise ValueError("contract coverage requires a versioned unique requirement list")
        if self.status in {"passed", "blocked"}:
            decisions = self.requirement_decisions
            if ([decision.id for decision in decisions] != self.requirement_ids
                    or any(decision.status == "covered" and not decision.point_ids
                           for decision in decisions)):
                raise ValueError("coverage must decide every required contract item with evidence")
            if self.status == "passed" and any(d.status != "covered" for d in decisions):
                raise ValueError("passed coverage cannot omit or reject a required contract item")
        if ((self.required and self.status == "not_required")
                or (not self.required and self.status != "not_required")):
            raise ValueError("coverage receipt required flag and status disagree")
        if self.status == "passed" and self.decision_count != 0:
            raise ValueError("passed coverage review cannot contain gaps")
        if self.status == "blocked" and self.decision_count == 0:
            raise ValueError("blocked coverage review must identify a gap")
        return self


class StageAdmissionReport(HarnessReportSchema):
    """Immutable Gate and semantic-review result for a non-publication stage."""

    schema_version: Literal[1] = 1
    stage: Literal["research", "planning", "section", "curriculum_research"]
    candidate_hash: str = Field(pattern=_SHA256)
    context_hash: str = Field(pattern=_SHA256)
    material_hash: str = Field(pattern=_SHA256)
    gates: list[DeterministicGateRecord] = Field(min_length=1)
    semantic_review: StageSemanticReviewRecord
    admission_status: Literal["passed", "blocked"]
    report_hash: str = Field(pattern=_SHA256)

    @field_validator("gates")
    @classmethod
    def unique_stage_gate_ids(
        cls,
        value: list[DeterministicGateRecord],
    ) -> list[DeterministicGateRecord]:
        ids = [gate.id for gate in value]
        codes = [gate.code for gate in value]
        if len(ids) != len(set(ids)) or len(codes) != len(set(codes)):
            raise ValueError("stage Gate ids and codes must be unique")
        return value

    @model_validator(mode="after")
    def admission_requires_every_gate_and_review(self) -> StageAdmissionReport:
        passed = (all(gate.result == "passed" for gate in self.gates)
                  and self.semantic_review.status == "passed")
        if (self.admission_status == "passed") != passed:
            raise ValueError("stage admission must require every Gate and semantic review")
        if (self.semantic_review.candidate_hash != self.candidate_hash
                or self.semantic_review.context_hash != self.context_hash
                or self.semantic_review.material_hash != self.material_hash):
            raise ValueError("semantic review must bind the same stage inputs")
        return self

