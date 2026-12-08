"""One expressly approved evidence save; this is not a general continuation grant."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.cost import CostDecision
from app.schemas.harness import HarnessSchema

ORACLE_EXCERPT = "excerpt-21d537481385dbc473e1c505"
ORACLE_FACT = "Collections.binarySearch用二分算法搜索目标"


class ResearchEvidenceRecoveryApproval(HarnessSchema):
    revision_id: str = Field(min_length=1, max_length=100)
    budget_run_id: str = Field(min_length=1, max_length=100)
    work_item_id: str = Field(min_length=1, max_length=100)
    checkpoint_id: int = Field(ge=1)
    artifact_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_binding_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    excerpt_id: Literal["excerpt-21d537481385dbc473e1c505"]
    fact: Literal["Collections.binarySearch用二分算法搜索目标"]
    confirmed: Literal[True]
    idempotency_key: str = Field(min_length=1, max_length=160)
    actor: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=4000)


class ResearchEvidenceRecoveryView(HarnessSchema):
    binding: dict[str, Any]
    binding_hash: str
    cost_decision: CostDecision
    receipt: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    attempt: dict[str, Any] | None = None
    pending_review: dict[str, Any] | None = None
    review_receipt: dict[str, Any] | None = None
    created: bool = False


class ResearchCandidateReviewApproval(HarnessSchema):
    """One complete review of a frozen candidate, without an author continuation."""
    revision_id: str = Field(min_length=1, max_length=100)
    budget_run_id: str = Field(min_length=1, max_length=100)
    work_item_id: str = Field(min_length=1, max_length=100)
    checkpoint_id: int = Field(ge=1)
    artifact_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    review_policy_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_binding_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: Literal[True]
    idempotency_key: str = Field(min_length=1, max_length=160)
    actor: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=4000)


class ResearchReviewRepairApproval(ResearchCandidateReviewApproval):
    """A distinct author repair, bound to independent findings and both policies."""
    repair_work_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    repair_policy_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
