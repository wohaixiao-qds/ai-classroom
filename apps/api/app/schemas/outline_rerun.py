"""Explicit rerun of confirmed outline requirements, without a resource grant."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.harness import HarnessSchema, LearningContract


class OutlineRerunAuthorization(HarnessSchema):
    source_revision_id: str = Field(min_length=1, max_length=100)
    expected_binding_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: Literal[True]
    authorized_by: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)


class OutlineRerunView(HarnessSchema):
    source_task_id: str
    source_revision_id: str
    topic: str
    binding: dict[str, Any]
    binding_hash: str
    contract: LearningContract
    provenance: dict[str, Any]
    model_policy: dict[str, Any]
    resource_policy: dict[str, Any]
    project_key: str
    rerun_task_id: str | None = None
    rerun_status: str | None = None
    created: bool = False
