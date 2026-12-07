"""Explicit, version-bound authorization of one course from a confirmed outline."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.harness import LearningContract


class OutlineCourseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OutlineCourseAuthorization(OutlineCourseModel):
    expected_handoff_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: Literal[True]
    confirmed_by: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)
    resource_policy_version: Literal["hy4-autonomy-v1", "cost-control-v1"] = "cost-control-v1"


class OutlineCourseView(OutlineCourseModel):
    parent_task_id: str
    node_id: str
    title: str
    binding: dict[str, Any]
    handoff_hash: str
    original_contract_hash: str
    contract_hash: str
    contract: LearningContract
    authorized_changes: list[str]
    model_policy: dict[str, Any]
    model_policy_hash: str
    resource_policy: dict[str, Any]
    resource_policy_hash: str
    child_task_id: str | None = None
    child_status: str | None = None
    created: bool = False
    dispatch: dict[str, Any] | None = None
    dispatch_error: str | None = None
