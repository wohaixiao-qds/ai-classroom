"""Versioned cross-stage learning contract for the unified Agent Harness."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class HarnessSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class HarnessFixedSources(HarnessSchema):
    mode: Literal["fixed_local"] = "fixed_local"
    bundle_ref: str = Field(min_length=1, max_length=250)
    bundle_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("bundle_ref")
    @classmethod
    def relative_bundle(cls, value: str) -> str:
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*\.json", value)
                or any(part in {"", ".", ".."} for part in value.split("/"))):
            raise ValueError("source bundle must be a relative JSON path under harness-inputs")
        return value


class HarnessExecutionPolicy(HarnessSchema):
    version: Literal["task-controls-v1"] = "task-controls-v1"
    sources: HarnessFixedSources | None = None
    pause_after_first_accepted_section: bool = Field(default=False, strict=True)


class LearningScope(HarnessSchema):
    included: list[str] = Field(min_length=1)
    excluded: list[str] = Field(default_factory=list)

    @field_validator("included", "excluded")
    @classmethod
    def unique_scope_items(cls, value: list[str]) -> list[str]:
        normalized = [_normalize(item) for item in value]
        if any(not item for item in normalized):
            raise ValueError("scope items must not be empty")
        if len(normalized) != len(set(normalized)):
            raise ValueError("scope items must be unique")
        return value

    @model_validator(mode="after")
    def included_excluded_do_not_overlap(self) -> LearningScope:
        included = {_normalize(item) for item in self.included}
        excluded = {_normalize(item) for item in self.excluded}
        overlap = sorted(included & excluded)
        if overlap:
            raise ValueError(f"included and excluded scope conflict: {', '.join(overlap)}")
        return self


class LearningOperation(HarnessSchema):
    id: str = Field(min_length=1)
    action: str = Field(min_length=1)
    evidence_of_mastery: str = Field(min_length=1)


class PassCriterion(HarnessSchema):
    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    required: bool = True


class Prerequisite(HarnessSchema):
    name: str = Field(min_length=1)
    status: Literal["confirmed", "unknown"]
    reason: str = Field(min_length=1)


class EvidenceRequirement(HarnessSchema):
    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    required: bool = True
    source_types: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class Applicability(HarnessSchema):
    conditions: list[str] = Field(min_length=1)
    limitations: list[str] = Field(default_factory=list)


class ContractApproval(HarnessSchema):
    confirmed_by: str = Field(min_length=1)
    confirmed_at: datetime
    contract_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("confirmed_at")
    @classmethod
    def confirmation_time_is_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("confirmed_at must include a timezone")
        return value


class LearningContract(HarnessSchema):
    """A draft is valid data, but it cannot authorize a Task without approval."""

    contract_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    goal: str = Field(min_length=1)
    scope: LearningScope
    operations: list[LearningOperation] = Field(min_length=1)
    pass_criteria: list[PassCriterion] = Field(min_length=1)
    depth: Literal["basic", "intermediate", "advanced"]
    prerequisites: list[Prerequisite] = Field(default_factory=list)
    evidence_requirements: list[EvidenceRequirement] = Field(min_length=1)
    applicability: Applicability
    approval: ContractApproval | None = None

    @field_validator("operations")
    @classmethod
    def unique_operation_ids(cls, value: list[LearningOperation]) -> list[LearningOperation]:
        _require_unique([item.id for item in value], "operation id")
        return value

    @field_validator("pass_criteria")
    @classmethod
    def unique_criterion_ids(cls, value: list[PassCriterion]) -> list[PassCriterion]:
        _require_unique([item.id for item in value], "pass criterion id")
        return value

    @field_validator("evidence_requirements")
    @classmethod
    def unique_evidence_requirement_ids(
        cls,
        value: list[EvidenceRequirement],
    ) -> list[EvidenceRequirement]:
        _require_unique([item.id for item in value], "evidence requirement id")
        for requirement in value:
            _require_unique(requirement.evidence_ids, "required evidence id")
        return value


class ContractValidationError(ValueError):
    """Stable failure boundary for invalid or unapproved contracts."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _require_unique(values: list[str], label: str) -> None:
    normalized = [_normalize(value) for value in values]
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"{label} values must be unique")


def contract_digest(contract: LearningContract) -> str:
    """Hash contract content independent of input key order and approval metadata."""
    from app.core.trace import digest

    return digest(contract.model_dump(mode="json", exclude={"approval"}))


def approve_contract(
    contract: LearningContract,
    *,
    confirmed_by: str,
    confirmed_at: datetime,
) -> LearningContract:
    approval = ContractApproval(
        confirmed_by=confirmed_by,
        confirmed_at=confirmed_at,
        contract_hash=contract_digest(contract),
    )
    return contract.model_copy(update={"approval": approval})


def require_approved_contract(contract: LearningContract) -> LearningContract:
    approval = contract.approval
    if approval is None:
        raise ContractValidationError(
            "contract_unapproved", "learning contract has not been confirmed"
        )
    if approval.contract_hash != contract_digest(contract):
        raise ContractValidationError(
            "contract_hash_mismatch", "approval does not match the current learning contract"
        )
    return contract


def requires_new_revision(previous: LearningContract, current: LearningContract) -> bool:
    """Any change to the confirmed contract is a new immutable Revision."""
    return contract_digest(previous) != contract_digest(current)
