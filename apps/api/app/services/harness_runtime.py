"""Explicit worker boundary and deterministic recovery planning for Harness tasks."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import secrets
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app.core import cost_runtime, cost_store, harness_store
from app.core.artifacts import artifact_lock, file_hash
from app.core.call_budget import (
    PREP_REVIEW_RETRY_POLICY,
    RESEARCH_FORMAT_POLICY,
    BudgetExceeded,
    CallBudget,
    HarnessExecutionIdentity,
    HarnessLedger,
    active_span,
    budgeted,
    harness_budget_context,
    model_request_units,
    prep_local_budget_path,
)
from app.core.config import settings
from app.core.harness_policy import manifest_policy, resource_binding, task_policy
from app.core.harness_resources import (
    COST_CONTROL,
    cost_control_enabled,
    resource_policy,
    shared_capacity,
)
from app.core.harness_sources import FixedSourcesError, source_access, validate_execution_policy
from app.core.llm import effective_model
from app.core.trace import digest
from app.schemas.harness import LearningContract, contract_digest, require_approved_contract
from app.schemas.outline_harness import OutlineIntent, OutlineModelPolicy
from app.services.harness_plan_checkpoint import (
    effective_prep_state,
    enrich_plan_snapshot,
    initialize_plan_checkpoint,
    initialize_section_checkpoint,
    resumed_prep_state,
    section_resource_continuation,
)
from app.services.harness_research_checkpoint import (
    checkpoint_source,
    enrich_research_snapshot,
    initialize_research_checkpoint,
)
from app.services.harness_section_review import section_receipt_path

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID = re.compile(r"^[a-fA-F0-9-]{1,80}$")
_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
_TERMINAL_TASK_STATES = {"cancelled", "delivered", "failed"}


class RecoveryPlanError(RuntimeError):
    """A plan is incomplete, stale, or cannot safely authorize execution."""


def _reason_category(reason: str | None) -> str | None:
    if reason is None:
        return None
    if reason in {
        "local_author_request_unavailable", "local_review_identity_unknown",
        "local_review_previous_failure", "local_review_request_unresolved",
        "research_review_protocol_retries_exhausted", "research_review_not_recoverable",
        "review_unavailable",
    }:
        return "execution/protocol"
    if reason.startswith(("content_", "outline_no_progress")) or reason in {
        "no_progress", "candidate_unchanged", "curriculum_no_progress",
        "curriculum_duplicate_report", "curriculum_review_no_net_improvement",
        "research_review_repair_no_progress", "progress_required",
        "continuation_progress_required",
    }:
        return "content"
    if (reason.startswith(("cost_", "insufficient_", "continuation_resources_"))
            or reason in {
        "budget_exhausted", "shared_resource_exhausted", "resource_denied",
        "cost_permission_required", "local_budget_exhausted",
        "curriculum_author_turns_exhausted",
        "account_not_authorized", "period_not_authorized", "scope_not_enabled",
        "scope_binding_changed", "resource_policy_binding_changed",
        "completion_plan_stale", "completion_step_stale", "step_inflight",
        "dimension_not_authorized", "limit_exceeded", "activity_tail_unproven",
        "cash_currency_conflict", "cash_projection_stale", "future_cash_unknown",
        "upper_bound_invalid", "future_obligations_stale",
        "local_resource_exhausted", "local_section_time_exhausted",
        "local_review_retry_exhausted", "local_logical_calls_exhausted",
        "local_attempts_exhausted", "local_token_units_exhausted",
        "local_transport_retry_exhausted", "local_budget_integrity_unknown",
    }):
        return "cost/resource"
    if (reason in {
            "continuation_review_proof_required", "continuation_review_root_required",
            "complete_independent_review_first",
            "research_candidate_coverage_blocked", "outline_requires_revision",
            "outline_confirmed_handoff_not_implemented",
            "candidate_requires_gate_or_semantic_review", "gate_dependency_blocked",
            "work_item_dependency_not_accepted", "outline_delivered_dependency",
            "outline_awaiting_independent_review", "section_gate_failed",
            "section_review_blocked",
    } or reason == "quality_rejected"
            or reason.startswith(("gate_", "dependency_", "work_item_dependency_"))):
        return "gate/dependency"
    return "execution/protocol"


@dataclass(frozen=True)
class ExistingAttempt:
    """An idempotent replay result that must not start a second worker."""

    attempt: dict[str, Any]
    created: Literal[False] = False


@dataclass(frozen=True)
class WorkItemResult:
    """Explicit terminal result returned by one independent Agent loop."""

    value: Any
    outcome: Literal["succeeded", "failed", "blocked", "cancelled"] = "succeeded"
    terminal: dict[str, str] | None = None


@dataclass(frozen=True)
class HarnessStep:
    """One deterministic stage dispatch and its persisted Attempt result."""

    work_item: dict[str, Any]
    plan_hash: str
    result: WorkItemResult | ExistingAttempt


def _execution_ledger_root(revision: dict[str, Any], requested: Path | None = None) -> Path:
    handoff = revision.get("resource_execution_policy", {}).get("handoff_hash")
    return (settings.data_dir / "harness-cost-audit" / handoff if handoff
            else requested or (settings.data_dir / "harness-ledgers"))


def _safe_ledger_path(root: Path, task_id: str, budget_run_id: str) -> Path:
    if not _SAFE_ID.fullmatch(task_id) or not _SAFE_ID.fullmatch(budget_run_id):
        raise RecoveryPlanError("Harness identity is not a safe ledger path component")
    root = Path(root)
    if root.is_symlink():
        raise RecoveryPlanError("Harness ledger root cannot be a symbolic link")
    path = root / task_id / f"{budget_run_id}.json"
    if path.is_symlink():
        raise RecoveryPlanError("Harness ledger cannot be a symbolic link")
    parent = path.parent
    while parent != root and root in parent.parents:
        if parent.is_symlink():
            raise RecoveryPlanError("Harness ledger path cannot traverse symbolic links")
        parent = parent.parent
    return path


def _safe_artifact_path(root: Path, artifact_ref: str) -> Path:
    if not isinstance(artifact_ref, str) or "\\" in artifact_ref or ":" in artifact_ref:
        raise RecoveryPlanError("Harness artifact reference is not a safe relative path")
    path = Path(artifact_ref)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in artifact_ref.split("/")):
        raise RecoveryPlanError("Harness artifact reference is not a safe relative path")
    root = Path(root)
    if root.is_symlink():
        raise RecoveryPlanError("Harness artifact root cannot be a symbolic link")
    candidate = root.joinpath(*path.parts)
    try:
        candidate.resolve(strict=False).relative_to(root.resolve(strict=False))
    except ValueError as error:
        raise RecoveryPlanError("Harness artifact escapes its isolated root") from error
    current = candidate
    while current != root:
        if current.is_symlink():
            raise RecoveryPlanError("Harness artifact path cannot traverse symbolic links")
        current = current.parent
    return candidate


def _attempt_artifact_ref(identity: HarnessExecutionIdentity) -> str:
    """Give each owner attempt its own immutable staging path; failed writes stay orphaned."""
    return (
        f"{identity.task_id}/{identity.revision_id}/{identity.work_item_id}/"
        f"{identity.attempt_id}.json"
    )


def _load_ledger_snapshot(
    root: Path, task_id: str, budget_run_id: str, *, active_time_limit_seconds: int,
) -> tuple[dict[str, Any] | None, str | None]:
    path = _safe_ledger_path(root, task_id, budget_run_id)
    if not path.exists():
        return None, None
    try:
        ledger = HarnessLedger(
            path,
            task_id=task_id,
            budget_run_id=budget_run_id,
            active_time_limit_seconds=active_time_limit_seconds,
        )
        return ledger.snapshot(), None
    except (OSError, TypeError, ValueError):
        return None, "ledger_integrity_unknown"


def _safe_hash(value: Any) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _attempt_idempotency_key(
    *, task_id: str, work_item_id: str, recovery_plan_hash: str, request_key: str,
) -> str:
    return digest({
        "task_id": task_id,
        "work_item_id": work_item_id,
        "recovery_plan_hash": recovery_plan_hash,
        "request_key": request_key,
    })


def _initial_work_items(contract: LearningContract, *, artifact_type: str = "course",
                        outline_intent_hash: str | None = None) -> list[dict[str, Any]]:
    """Build the initial Research→Plan graph; later nodes follow the accepted plan."""
    contract_hash = contract_digest(contract)
    if artifact_type == "system_outline":
        if not _safe_hash(outline_intent_hash):
            raise RecoveryPlanError("system outline Task requires a confirmed intent hash")
        nodes: tuple[tuple[str, str, list[str], str], ...] = (
            ("curriculum_research", "research", [], "curriculum-research-v1"),
            ("outline_compose", "plan", ["curriculum_research"], "outline-compose-v1"),
            ("outline_review", "final_review", ["outline_compose"], "outline-review-v1"),
            ("outline_preview", "publication_preview", ["outline_review"], "outline-preview-v1"),
        )
        return [{
            "work_key": work_key,
            "kind": kind,
            "input_fingerprint": digest({"artifact_type": artifact_type,
                "work_key": work_key, "stage": stage, "contract_hash": contract_hash,
                "outline_intent_hash": outline_intent_hash,
                "rules": "system-outline-harness-v1"}),
            "depends_on": dependencies,
        } for work_key, kind, dependencies, stage in nodes]
    research_key = "research:material"
    plan_key = "prep:plan"
    specs: list[dict[str, Any]] = []

    def add(
        work_key: str,
        kind: str,
        dependency_keys: list[str],
        input_record: dict[str, Any],
    ) -> None:
        specs.append({
            "work_key": work_key,
            "kind": kind,
            "input_fingerprint": digest(input_record),
            "depends_on": dependency_keys,
        })

    add(
        research_key,
        "research",
        [],
        {
            "stage": "research-material-v1",
            "contract_hash": contract_hash,
            "scope": contract.scope.model_dump(mode="json"),
            "evidence_requirements": [
                item.model_dump(mode="json") for item in contract.evidence_requirements
            ],
            "applicability": contract.applicability.model_dump(mode="json"),
        },
    )
    add(
        plan_key,
        "plan",
        [research_key],
        {
            "stage": "prep-plan-v1",
            "contract_hash": contract_hash,
            "operations": [item.model_dump(mode="json") for item in contract.operations],
            "pass_criteria": [item.model_dump(mode="json") for item in contract.pass_criteria],
            "depth": contract.depth,
        },
    )
    return specs


def bind_research_context_to_contract(
    contract: LearningContract,
    context: dict[str, Any],
) -> dict[str, Any]:
    """Project one approved contract into Research's existing context schema."""
    require_approved_contract(contract)
    bound = dict(context)
    bound.update({
        "learning_goal": contract.goal,
        "scope": contract.scope.model_dump(mode="json"),
        "harness_contract": contract.model_dump(mode="json"),
        "harness_contract_ref": {
            "contract_id": contract.contract_id,
            "version": contract.version,
            "contract_hash": contract_digest(contract),
        },
    })
    return bound


def _require_material_contract_binding(
    material: dict[str, Any],
    contract: LearningContract,
) -> None:
    """Reject material whose Research context does not name the current approved contract."""
    try:
        require_approved_contract(contract)
    except ValueError as error:
        raise RecoveryPlanError("current Task LearningContract is not approved") from error
    context = material.get("research_context")
    if not isinstance(context, dict):
        raise RecoveryPlanError("Research candidate has no contract-bound context")
    expected_ref = {
        "contract_id": contract.contract_id,
        "version": contract.version,
        "contract_hash": contract_digest(contract),
    }
    if (
        context.get("harness_contract_ref") != expected_ref
        or context.get("harness_contract") != contract.model_dump(mode="json")
        or context.get("learning_goal") != contract.goal
        or context.get("scope") != contract.scope.model_dump(mode="json")
        or material.get("research_context_hash") != digest(context)
    ):
        raise RecoveryPlanError("Research context does not match the current LearningContract")


def _planned_course_work_items(
    contract: LearningContract,
    sections: list[dict[str, Any]],
    *,
    plan_work_key: str,
    plan_candidate_hash: str,
    admission_report_hash: str,
    research_candidate_hash: str,
    research_report_hash: str,
) -> list[dict[str, Any]]:
    """Expand a reviewed plan into section/final-review/preview WorkItems."""
    if not isinstance(sections, list) or not 3 <= len(sections) <= 9:
        raise RecoveryPlanError("accepted planning candidate must contain 3 to 9 sections")
    identities = [item.get("id") for item in sections if isinstance(item, dict)]
    if (
        len(identities) != len(sections)
        or any(not isinstance(value, str) or not value.strip() for value in identities)
        or len(identities) != len(set(identities))
    ):
        raise RecoveryPlanError("accepted planning candidate has invalid section identities")
    contract_hash = contract_digest(contract)
    section_keys = [
        f"prep:section:{digest({'section_id': identity})[:24]}"
        for identity in identities
    ]
    specs: list[dict[str, Any]] = []
    for section, section_key in zip(sections, section_keys, strict=True):
        specs.append({
            "work_key": section_key,
            "kind": "section",
            "input_fingerprint": digest({
                "stage": "prep-section-v1",
                "contract_hash": contract_hash,
                "plan_candidate_hash": plan_candidate_hash,
                "admission_report_hash": admission_report_hash,
                "research_candidate_hash": research_candidate_hash,
                "research_report_hash": research_report_hash,
                "section": section,
            }),
            "depends_on": [plan_work_key],
        })
    review_key = "review:final"
    specs.append({
        "work_key": review_key,
        "kind": "final_review",
        "input_fingerprint": digest({
            "stage": "final-review-v1",
            "contract_hash": contract_hash,
            "plan_candidate_hash": plan_candidate_hash,
            "admission_report_hash": admission_report_hash,
            "research_candidate_hash": research_candidate_hash,
            "research_report_hash": research_report_hash,
            "section_keys": section_keys,
            "pass_criteria": [item.model_dump(mode="json") for item in contract.pass_criteria],
        }),
        "depends_on": section_keys,
    })
    specs.append({
        "work_key": "publication:preview",
        "kind": "publication_preview",
        "input_fingerprint": digest({
            "stage": "publication-preview-v1",
            "contract_hash": contract_hash,
            "plan_candidate_hash": plan_candidate_hash,
            "admission_report_hash": admission_report_hash,
            "research_candidate_hash": research_candidate_hash,
            "research_report_hash": research_report_hash,
        }),
        "depends_on": [review_key],
    })
    return specs


def start_approved_harness_task(
    *,
    project_key: str,
    contract: LearningContract,
    authorized_by: str,
    authorization_reason: str,
    idempotency_key: str,
    legacy_refs: list[dict[str, str]] | None = None,
    research_format_policy: str | None = None,
    execution_policy: dict[str, Any] | None = None,
    artifact_type: str = "course",
    outline_intent: dict[str, Any] | None = None,
    model_policy: dict[str, Any] | None = None,
    resource_policy_override: dict[str, Any] | None = None,
    outline_course_handoff: dict[str, Any] | None = None,
    outline_rerun: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically scaffold a new Task from a user-approved contract; never launch a worker."""
    resources = (resource_policy() if resource_policy_override is None
                 else resource_policy_override)
    if artifact_type == "system_outline":
        if outline_intent is None or model_policy is None:
            raise RecoveryPlanError(
                "system outline Task requires a confirmed intent and model policy"
            )
        intent = OutlineIntent.model_validate(outline_intent)
        model = OutlineModelPolicy.model_validate(model_policy)
        if model.model != "workbuddy/hy4flash-free":
            raise RecoveryPlanError("system outline model is outside its approved execution policy")
        model_policy = model.model_dump(mode="json")
        outline_intent = intent.model_dump(mode="json")
        from app.core.harness_resources import HY4_AUTONOMY

        if resources not in (HY4_AUTONOMY, COST_CONTROL):
            raise RecoveryPlanError(
                "system outline requires an explicitly selected supported resource policy"
            )
    elif artifact_type != "course" or outline_intent is not None:
        raise RecoveryPlanError("unsupported Task artifact type")
    elif outline_course_handoff is not None:
        from app.core.harness_resources import HY4_AUTONOMY, OUTLINE_MODEL_POLICY

        if resources not in (HY4_AUTONOMY, COST_CONTROL) or model_policy != OUTLINE_MODEL_POLICY:
            raise RecoveryPlanError("outline course requires its explicit single-Hy4 policy")
    elif model_policy is not None:
        raise RecoveryPlanError("course model policy requires an outline handoff")
    controls = validate_execution_policy(execution_policy)
    try:
        require_approved_contract(contract)
    except ValueError as error:
        raise RecoveryPlanError("Harness Task requires an approved LearningContract") from error
    task = harness_store.create_task(
        project_key=project_key,
        contract=contract,
        authorized_by=authorized_by,
        authorization_reason=authorization_reason,
        idempotency_key=idempotency_key,
        legacy_refs=legacy_refs,
        initial_work_items=_initial_work_items(
            contract,
            artifact_type=artifact_type,
            outline_intent_hash=(digest(outline_intent) if outline_intent is not None else None),
        ),
        research_format_policy=research_format_policy,
        resource_policy=resources,
        execution_policy=controls.model_dump(mode="json") if controls else None,
        artifact_type=artifact_type,
        outline_intent=outline_intent,
        model_policy=model_policy,
        outline_course_handoff=outline_course_handoff,
        outline_rerun=outline_rerun,
        active_time_limit_seconds=(
            1 if resources == COST_CONTROL else int(resources["active_seconds"])
        )
        if resources
        else 2700,
    )
    snapshot = harness_store.get_runtime_snapshot(str(task["task_id"]))
    return {
        "task_id": task["task_id"],
        "project_key": task["project_key"],
        "status": task["status"],
        "owner_epoch": task["owner_epoch"],
        "revision_id": task["current_revision_id"],
        "active_revision_id": task.get("active_revision_id"),
        "contract_hash": task["contract_hash"],
        "budget_run": task["active_budget_run"],
        "created": task["created"],
        "work_items": snapshot["work_items"],
    }


def accept_reviewed_research_material(
    *,
    execution: HarnessExecution,
    owner_token: str,
    material: dict[str, Any],
) -> dict[str, Any]:
    """Persist one exact Research candidate only after the current H4 admission passes."""
    from app.core.artifacts import atomic_json, file_hash
    from app.services.harness_reports import persist_stage_admission_report

    identity = execution.identity
    harness_store.require_attempt_owner(attempt_id=identity.attempt_id, owner_token=owner_token)
    task = harness_store.get_task(identity.task_id)
    if (
        task.get("owner_attempt_id") != identity.attempt_id
        or task.get("owner_epoch") != identity.owner_epoch
        or task.get("current_revision_id") != identity.revision_id
    ):
        raise harness_store.HarnessOwnerLost("Harness owner changed before Research acceptance")
    work = harness_store.get_work_item(identity.work_item_id)
    if work.get("kind") != "research" or work.get("status") != "running":
        raise RecoveryPlanError("selected WorkItem is not the active Research attempt")

    contract = LearningContract.model_validate(task["contract"])
    _require_material_contract_binding(material, contract)
    from app.agent.research import require_reviewed_material

    admission = require_reviewed_material(material)
    report = admission["report"]
    if report.get("admission_status") != "passed":
        raise RecoveryPlanError("Research candidate failed its deterministic Gate or review")
    report_path = persist_stage_admission_report(settings.data_dir / "research", report)
    artifact_ref = _attempt_artifact_ref(identity)
    artifact_path = _safe_artifact_path(harness_store._ARTIFACT_ROOT, artifact_ref)
    raw = json.dumps(material, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")

    def guard() -> None:
        harness_store.require_attempt_owner(
            attempt_id=identity.attempt_id, owner_token=owner_token,
        )

    if artifact_path.exists():
        try:
            existing = artifact_path.read_bytes()
        except OSError as error:
            raise RecoveryPlanError("existing Research candidate bytes are unreadable") from error
        if existing != raw:
            raise harness_store.HarnessConflict(
                "WorkItem candidate is immutable once saved"
            )
    else:
        atomic_json(artifact_path, material, before_commit=guard,
                    binding={"kind": "harness_candidate", "target": artifact_ref},
                    expected_hash="missing")
    candidate_hash = file_hash(artifact_path)
    saved = harness_store.save_candidate(
        attempt_id=identity.attempt_id,
        owner_token=owner_token,
        artifact_ref=artifact_ref,
        artifact_hash=candidate_hash,
    )
    semantic_hash = str(report["semantic_review"]["record_hash"])
    accepted = harness_store.accept_candidate(
        attempt_id=identity.attempt_id,
        owner_token=owner_token,
        gate_passed=True,
        gate_report_hash=str(report["report_hash"]),
        gate_candidate_hash=candidate_hash,
        semantic_verdict="supported",
        review_report_hash=semantic_hash,
        reviewed_candidate_hash=candidate_hash,
    )
    return {
        "work_item": accepted,
        "candidate_hash": candidate_hash,
        "admission_report_hash": report["report_hash"],
        "admission_report_path": report_path,
        "created": bool(saved.get("created") and accepted.get("created")),
    }


def review_saved_research_candidate(
    *, execution: HarnessExecution, owner_token: str,
) -> dict[str, Any]:
    """Re-admit saved Research bytes using existing review receipts, never author again."""
    if (execution.attempt.get("work_item_kind") != "research"
            or execution.work_plan.get("decision") != "review_only"):
        raise RecoveryPlanError("saved Research review requires a review_only decision")
    identity = execution.identity
    work, raw = harness_store.read_review_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token, expected_kind="research",
    )
    source_hashes = execution.work_plan["source_hashes"]
    if (work["input_fingerprint"] != source_hashes.get("input")
            or work["candidate_hash"] != source_hashes.get("candidate")
            or digest(work["dependencies"]) != source_hashes.get("dependencies")):
        raise RecoveryPlanError("saved Research candidate no longer matches the claimed plan")
    try:
        material = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as error:
        raise RecoveryPlanError("saved Research candidate is not UTF-8 JSON") from error
    if not isinstance(material, dict):
        raise RecoveryPlanError("saved Research candidate must be an object")
    task = harness_store.get_task(identity.task_id)
    contract = LearningContract.model_validate(task["contract"])
    _require_material_contract_binding(material, contract)
    from app.agent.research import require_reviewed_material

    admission = require_reviewed_material(material)
    report = admission["report"]
    if report.get("admission_status") != "passed":
        raise RecoveryPlanError("Research candidate failed its deterministic Gate or review")
    candidate_hash = str(work["candidate_hash"])
    accepted = harness_store.accept_candidate(
        attempt_id=identity.attempt_id,
        owner_token=owner_token,
        gate_passed=True,
        gate_report_hash=str(report["report_hash"]),
        gate_candidate_hash=candidate_hash,
        semantic_verdict="supported",
        review_report_hash=str(report["semantic_review"]["record_hash"]),
        reviewed_candidate_hash=candidate_hash,
    )
    return {
        "work_item": accepted,
        "candidate_hash": candidate_hash,
        "admission_report_hash": report["report_hash"],
        "admission_report_path": admission["path"],
        "created": bool(accepted.get("created")),
    }


def run_research_work_item(
    execution: HarnessExecution,
    owner_token: str,
    *,
    topic: str,
    subtopic: str,
    context: dict[str, Any],
    source: str = "harness",
) -> WorkItemResult:
    """Run or re-admit Research inside one claimed Harness Attempt.

    The Research Agent keeps its own prompt, tools, checkpoint and stopping
    policy.  This adapter only binds the approved contract context and routes
    the resulting material through the deterministic H4 admission boundary.
    """
    if execution.attempt.get("work_item_kind") != "research":
        raise RecoveryPlanError("Research adapter requires a research WorkItem")
    if execution._research_started:
        raise RecoveryPlanError("Research adapter already started in this Attempt")
    revision = harness_store.get_current_revision(execution.identity.task_id)
    if revision["manifest"].get("artifact_type") == "system_outline":
        return _run_system_curriculum_research(
            execution, owner_token, topic=topic, context=context,
        )
    if execution.work_plan.get("decision") == "review_only":
        execution._research_started = True
        return WorkItemResult(value=review_saved_research_candidate(
            execution=execution, owner_token=owner_token,
        ))
    if execution.work_plan.get("decision") != "revise":
        raise RecoveryPlanError("Research author loop requires a revise decision")
    if not isinstance(topic, str) or not topic.strip():
        raise RecoveryPlanError("Research topic must not be empty")
    if not isinstance(subtopic, str) or not subtopic.strip():
        raise RecoveryPlanError("Research subtopic must not be empty")
    if not isinstance(context, dict):
        raise RecoveryPlanError("Research context must be an object")
    task = harness_store.get_task(execution.identity.task_id)
    contract = LearningContract.model_validate(task["contract"])
    bound_context = bind_research_context_to_contract(contract, context)
    execution._research_started = True
    on_checkpoint = initialize_research_checkpoint(
        identity=execution.identity, owner_token=owner_token, work_plan=execution.work_plan,
        topic=topic, subtopic=subtopic, context=bound_context,
    )
    from app.agent.research import research_material

    material = research_material(
        topic,
        subtopic,
        source=source,
        research_context=bound_context,
        attempt_id=execution.identity.attempt_id,
        on_checkpoint=on_checkpoint,
    )
    acceptance = accept_reviewed_research_material(
        execution=execution,
        owner_token=owner_token,
        material=material,
    )
    return WorkItemResult(value=acceptance)


def _run_system_curriculum_research(
    execution: HarnessExecution, owner_token: str, *, topic: str, context: dict[str, Any],
) -> WorkItemResult:
    from app.services.curriculum_learning import finish
    from app.services.harness_outline_research import CurriculumCheckpoint

    checkpoint = CurriculumCheckpoint(execution.identity, owner_token, execution.work_plan, context)

    def archive(result: WorkItemResult, *, allow_model: bool = True) -> None:
        try:
            finish(checkpoint, outcome=result.outcome,
                failure_code=(result.terminal or {}).get("reason_code"),
                admission=result.value, allow_model=allow_model)
        except Exception as exc:
            # Archive/assessment failure must not rewrite a genuine business admission or stop.
            print(f"O2.1复盘归档失败，保留业务结果：{type(exc).__name__}: {exc}", flush=True)

    try:
        result = _produce_system_curriculum_report(execution, owner_token,
            topic=topic, context=context, checkpoint=checkpoint)
    except BaseException as exc:
        archive(WorkItemResult(value={"error_type": type(exc).__name__}, outcome="failed",
            terminal={"reason_code": "unexpected_execution_failure"}), allow_model=False)
        raise
    archive(result)
    return result


def _produce_system_curriculum_report(
    execution: HarnessExecution, owner_token: str, *, topic: str, context: dict[str, Any],
    checkpoint: Any,
) -> WorkItemResult:
    """Admit only an independent report with a complete, source-bound review."""
    from app.agent.curriculum_research import claims
    from app.agent.research import research_system_curriculum
    from app.core.artifacts import atomic_json
    from app.services.harness_outline_research import validate_report
    from app.services.harness_reports import (
        build_stage_admission_report,
        persist_stage_admission_report,
        required_gate_codes,
    )

    execution._research_started = True
    revision = harness_store.get_current_revision(execution.identity.task_id)
    intent = revision["manifest"].get("outline_intent")
    if not isinstance(intent, dict) or intent.get("topic") != topic:
        raise RecoveryPlanError("system curriculum intent is missing or changed")
    try:
        state = research_system_curriculum(intent, checkpoint=checkpoint)
    except Exception as error:
        import traceback

        from app.core.deadline import DeadlineExceeded
        from app.core.llm import describe_call_error
        diagnostic = describe_call_error(error)
        if (not isinstance(error, (ValueError, OSError, BudgetExceeded, DeadlineExceeded))
                and diagnostic is None):
            raise
        traceback.print_exc()
        reason = ("shared_resource_exhausted" if isinstance(error, BudgetExceeded) else
                  "upstream_unavailable" if diagnostic or isinstance(error, DeadlineExceeded) else
                  "no_progress" if "no_progress:" in str(error) else
                  "review_incomplete" if checkpoint.state.get("report") else "tool_protocol_error")
        return WorkItemResult(value={"issues": checkpoint.state["issues"]}, outcome="blocked",
            terminal={"reason_code": reason, "stop_code": reason,
                      "error_type": type(error).__name__})
    if state["phase"] != "completed":
        return WorkItemResult(value={"issues": state["issues"]}, outcome="blocked",
            terminal={"reason_code": "curriculum_research_incomplete",
                      "stop_code": "local_resource_exhausted"})
    errors = validate_report(state["report"], state, intent)
    if errors:
        raise RecoveryPlanError("curriculum research deterministic validation failed")
    artifact = {"artifact_type": "curriculum_research", "intent_hash": digest(intent),
                "report": state["report"], "report_hash": state["report_hash"],
                "source_snapshots": state["pages"], "excerpts": state["excerpts"],
                "research_context": context}
    artifact_ref = _attempt_artifact_ref(execution.identity)
    artifact_path = _safe_artifact_path(harness_store._ARTIFACT_ROOT, artifact_ref)
    atomic_json(artifact_path, artifact, expected_hash="missing", before_commit=checkpoint.guard)
    candidate_hash = file_hash(artifact_path)
    all_claims = claims(state, intent)
    report = build_stage_admission_report(stage="curriculum_research",
        candidate_hash=candidate_hash, context_hash=digest(context),
        material_hash=digest(state["pages"]), gates=[
            {"id": code, "code": code, "input_hash": digest(artifact), "result": "passed"}
            for code in sorted(required_gate_codes("curriculum_research"))],
        review_status="passed", claims=all_claims, review=state["review"])
    if report["admission_status"] != "passed":
        raise RecoveryPlanError("curriculum research complete admission report blocked")
    report_path = persist_stage_admission_report(harness_store._ARTIFACT_ROOT, report,
                                                before_commit=checkpoint.guard)
    harness_store.save_candidate(attempt_id=execution.identity.attempt_id, owner_token=owner_token,
        artifact_ref=artifact_ref, artifact_hash=candidate_hash)
    accepted = harness_store.accept_candidate(attempt_id=execution.identity.attempt_id,
        owner_token=owner_token, gate_passed=True, gate_report_hash=report["report_hash"],
        gate_candidate_hash=candidate_hash, semantic_verdict="supported",
        review_report_hash=report["semantic_review"]["record_hash"],
        reviewed_candidate_hash=candidate_hash)
    return WorkItemResult(value={"work_item": accepted, "candidate_hash": candidate_hash,
        "admission_report_hash": report["report_hash"], "admission_report_path": report_path})


def _plan_material(
    snapshot: dict[str, Any], work_item_id: str,
) -> tuple[dict[str, Any], LearningContract, dict[str, Any]]:
    contract = LearningContract.model_validate(snapshot["task"]["contract"])
    work = next(item for item in snapshot["work_items"] if item["work_item_id"] == work_item_id)
    dependencies = work["dependencies"]
    if len(dependencies) != 1:
        raise RecoveryPlanError("Plan must depend on exactly one accepted Research WorkItem")
    research: dict[str, Any] = next((item for item in snapshot["work_items"]
                                   if item["work_item_id"] == dependencies[0]), {})
    if (research.get("kind") != "research" or research.get("status") != "accepted"
            or research.get("artifact_integrity") != "passed"
            or research.get("accepted_ref") != research.get("candidate_ref")
            or research.get("accepted_hash") != research.get("candidate_hash")):
        raise RecoveryPlanError("Plan dependency is not a verified accepted Research result")
    path = _safe_artifact_path(harness_store._ARTIFACT_ROOT, research["accepted_ref"])
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != research["accepted_hash"]:
        raise RecoveryPlanError("Accepted Research bytes changed before planning")
    material = json.loads(raw)
    _require_material_contract_binding(material, contract)
    admission = _existing_research_admission(material)
    if (admission["report_hash"] != research["gate_report_hash"]
            or admission["semantic_review"]["record_hash"] != research["review_report_hash"]):
        raise RecoveryPlanError("Accepted Research admission changed before planning")
    return material, contract, research


def _plan_loop_completed(state: dict[str, Any] | None) -> bool:
    runtime = (state or {}).get("runtime", {})
    return (runtime.get("phase") == "plan_reviewed"
            and not runtime.get("plan_errors") and not runtime.get("halt_reason")
            and not runtime.get("stop_code")
            and runtime.get("candidate_plan", {}).get("status") == "accepted")


def run_plan_work_item(
    execution: HarnessExecution, owner_token: str, *, source: str = "harness",
) -> WorkItemResult:
    """Invoke Prep's actual planning loop, then accept its exact reviewed Plan."""
    if execution.attempt.get("work_item_kind") != "plan":
        raise RecoveryPlanError("Plan adapter requires a plan WorkItem")
    if execution._plan_started:
        raise RecoveryPlanError("Plan adapter already started in this Attempt")
    identity = execution.identity
    latest = harness_store.read_latest_checkpoint(identity.work_item_id)
    if execution.work_plan.get("decision") == "review_only":
        if latest is None:
            raise RecoveryPlanError("Saved Plan has no registered review audit reference")
        audit = latest["envelope"]["state"]["runtime"].get("plan_review_path")
        if not isinstance(audit, str) or not audit:
            raise RecoveryPlanError("Saved Plan has no registered review audit reference")
        execution._plan_started = True
        return WorkItemResult(value=review_saved_plan_candidate(
            execution=execution, owner_token=owner_token, review_audit_path=audit))
    if execution.work_plan.get("decision") != "revise":
        raise RecoveryPlanError("Plan author loop requires a revise decision")
    harness_store.require_attempt_owner(attempt_id=identity.attempt_id, owner_token=owner_token)
    snapshot = harness_store.get_runtime_snapshot(identity.task_id)
    material, contract, research = _plan_material(snapshot, identity.work_item_id)
    from app.agent.prep import run_prep
    from app.core.job_store import material_hash

    context = copy.deepcopy(material["research_context"])
    context.update(material_hash=material_hash(material),
                   research_candidate_hash=research["accepted_hash"])
    restored, commit = initialize_plan_checkpoint(
        identity=identity, owner_token=owner_token, work_plan=execution.work_plan,
        context=context)
    execution._plan_started = True
    if restored is not None and _plan_loop_completed(restored):
        # The independent loop already finished. Rebuild its exact audit instead
        # of issuing another review merely because Store acceptance was interrupted.
        commit(restored)
        return WorkItemResult(value=accept_reviewed_plan_candidate(
            execution=execution, owner_token=owner_token, sections=restored["sections"],
            review_audit_path=restored["runtime"]["plan_review_path"]))
    result = run_prep(material, learning_goal=contract.goal, source=source,
                      planning_only=True, planning_checkpoint=restored, on_checkpoint=commit)
    if not result["ok"]:
        code = str(result["stop_code"] or "quality_rejected")
        return WorkItemResult(value=result, outcome="blocked", terminal={
            "reason_code": code, "stop_code": code, "stage_code": "planning",
        })
    return WorkItemResult(value=accept_reviewed_plan_candidate(
        execution=execution, owner_token=owner_token, sections=result["sections"],
        review_audit_path=result["plan_review_path"]))


def _existing_research_admission(material: dict[str, Any]) -> dict[str, Any]:
    """Reconstruct Research admission without repairing a missing persisted credential."""
    from app.agent import research
    from app.services.evidence_review import material_review_policy_binding
    from app.services.harness_reports import (
        build_research_admission_report,
        verify_stage_admission_report,
    )
    from app.services.research_material_cost import marked

    context = material.get("research_context")
    try:
        structure_errors = research.validate_material(material)
    except (AttributeError, KeyError, TypeError, ValueError):
        structure_errors = ["research.material_structure.invalid"]
    try:
        report = build_research_admission_report(
            material, structure_errors=structure_errors,
            coverage_binding=research._coverage_review_binding(
                material, context if isinstance(context, dict) else {},
            ),
            evidence_review_binding=material_review_policy_binding(cost_control=marked(material)),
        )
        if not verify_stage_admission_report(
            report, stage="research", candidate_hash=report["candidate_hash"],
            context_hash=report["context_hash"], material_hash=report["material_hash"],
            require_passed=True,
        ):
            raise ValueError("Research admission is not passed")
        path = _safe_artifact_path(
            Path(settings.data_dir),
            f"research/harness-reports/research-{report['report_hash']}.json",
        )
        if json.loads(path.read_text(encoding="utf-8")) != report:
            raise ValueError("Research admission report differs from its inputs")
    except (OSError, TypeError, ValueError) as error:
        raise RecoveryPlanError(
            "accepted Research admission report is missing or invalid",
        ) from error
    return report


def _prep_inputs(execution: HarnessExecution) -> dict[str, Any]:
    """Resolve current-owner inputs using the same frozen reader as confirmation."""
    identity = execution.identity
    snapshot = harness_store.get_runtime_snapshot(identity.task_id)
    task = snapshot["task"]
    if (task.get("owner_attempt_id") != identity.attempt_id
            or task.get("owner_epoch") != identity.owner_epoch
            or task.get("current_revision_id") != identity.revision_id):
        raise harness_store.HarnessOwnerLost("Section owner or Revision changed")
    inputs = _frozen_prep_inputs(snapshot, identity.work_item_id)
    work = inputs["work"]
    if (work["input_fingerprint"] != execution.work_plan["source_hashes"]["input"]
            or digest(work["dependencies"])
            != execution.work_plan["source_hashes"]["dependencies"]):
        raise RecoveryPlanError("Section inputs changed after claim")
    return inputs


def _frozen_prep_inputs(snapshot: dict[str, Any], work_item_id: str) -> dict[str, Any]:
    """Read approved inputs without claiming an Attempt or creating resource state."""
    from app.core.job_store import material_hash
    from app.services.evidence import material_evidence
    from app.services.publication import verify_plan_review_audit

    task = snapshot["task"]
    if not _contract_is_valid(task, snapshot["revision"]):
        raise RecoveryPlanError("Section contract approval no longer matches")
    contract = LearningContract.model_validate(task["contract"])
    by_id = {w["work_item_id"]: {**w, "task_id": task["task_id"]}
             for w in snapshot["work_items"]}
    work = by_id.get(work_item_id)
    if work is None or work["kind"] not in {"section", "final_review", "publication_preview"}:
        raise RecoveryPlanError("Unknown frozen Prep WorkItem")

    def accepted(dependency_id: str, kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
        item = by_id.get(dependency_id, {})
        if (item.get("kind") != kind or item.get("status") != "accepted"
                or item.get("artifact_integrity") != "passed"
                or item.get("accepted_ref") != item.get("candidate_ref")
                or item.get("accepted_hash") != item.get("candidate_hash")
                or item.get("gate_passed") is not True
                or item.get("semantic_verdict") != "supported"):
            raise RecoveryPlanError(f"Section dependency is not an accepted {kind}")
        raw = _safe_artifact_path(
            harness_store._ARTIFACT_ROOT, item["accepted_ref"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != item["accepted_hash"]:
            raise RecoveryPlanError(f"Accepted {kind} bytes changed")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise RecoveryPlanError(f"Accepted {kind} is not an object")
        return item, value

    plans = [item for item in by_id.values() if item["kind"] == "plan"]
    if len(plans) != 1:
        raise RecoveryPlanError("Prep graph must contain exactly one Plan")
    plan_work, plan = accepted(plans[0]["work_item_id"], "plan")
    if len(plan_work["dependencies"]) != 1:
        raise RecoveryPlanError("Accepted Plan must have one Research dependency")
    research_work, material = accepted(plan_work["dependencies"][0], "research")
    _require_material_contract_binding(material, contract)
    research_report = _existing_research_admission(material)
    if (research_report["report_hash"] != research_work["gate_report_hash"]
            or research_report["semantic_review"]["record_hash"]
            != research_work["review_report_hash"]):
        raise RecoveryPlanError("Accepted Research report changed")
    checkpoint = harness_store.read_latest_checkpoint(plan_work["work_item_id"])
    if checkpoint is None:
        raise RecoveryPlanError("Accepted Plan has no registered local resource state")
    initial = checkpoint["envelope"]["state"]
    if (plan.get("learning_goal") != contract.goal
            or initial.get("sections") != plan.get("sections")):
        raise RecoveryPlanError("Accepted Plan checkpoint no longer matches its candidate")
    report = verify_plan_review_audit(
        initial["runtime"]["plan_review_path"], sections=plan["sections"],
        material=material, learning_goal=contract.goal,
        baseline=initial["runtime"].get("planning_draft", {}).get("baseline"))
    if (report["report_hash"] != plan_work["gate_report_hash"]
            or report["semantic_review"]["record_hash"] != plan_work["review_report_hash"]):
        raise RecoveryPlanError("Accepted Plan report changed")
    specs = _planned_course_work_items(
        contract, plan["sections"], plan_work_key=plan_work["work_key"],
        plan_candidate_hash=report["candidate_hash"], admission_report_hash=report["report_hash"],
        research_candidate_hash=research_work["accepted_hash"],
        research_report_hash=research_work["gate_report_hash"])
    spec = next((item for item in specs if item["work_key"] == work["work_key"]), None)
    by_key = {item["work_key"]: item for item in by_id.values()}
    if (spec is None or spec["input_fingerprint"] != work["input_fingerprint"]
            or sorted(by_id[dep]["work_key"] for dep in work["dependencies"])
            != sorted(spec["depends_on"])):
        raise RecoveryPlanError("WorkItem is not part of the accepted Plan graph")
    planned = next((part for part in plan["sections"] if work["work_key"] ==
                    f"prep:section:{digest({'section_id': part['id']})[:24]}"), None)
    if work["kind"] == "section" and planned is None:
        raise RecoveryPlanError("Section identity is not in the accepted Plan")
    context = copy.deepcopy(material["research_context"])
    context.update(material_hash=material_hash(material),
                   research_candidate_hash=research_work["accepted_hash"],
                   plan_candidate_hash=plan_work["accepted_hash"],
                   plan_sections_hash=digest(plan["sections"]))
    if planned is not None:
        context["section_id"] = planned["id"]
    course: dict[str, Any] = {
        "version": 2, "id": task["current_revision_id"],
        "title": material.get("subtopic") or material.get("topic") or contract.goal,
        "scenario": "自学", "meta": {
            "topic": material.get("topic"), "source_notes": [str(_safe_artifact_path(
                harness_store._ARTIFACT_ROOT, research_work["accepted_ref"]))], "depends_on": [],
            "publication_required": True, "sources": copy.deepcopy(material["sources"]),
            "evidence": material_evidence(material),
            "harness_task_id": task["task_id"], "harness_revision_id": task["current_revision_id"],
        }, "sections": [],
    }
    return {"work": work, "snapshot": snapshot, "material": material, "plan": plan["sections"],
            "planned": planned, "context": context, "initial_state": initial,
            "course": course, "learning_goal": contract.goal, "by_key": by_key, "specs": specs,
            "accepted": accepted}


def run_section_work_item(
    execution: HarnessExecution, owner_token: str, *, source: str = "harness",
) -> WorkItemResult:
    """Produce or review one section under its immutable accepted Plan."""
    from app.agent.prep import (
        FINALIZE_RESERVE_SECONDS,
        MAX_PREP_SECONDS,
        _section_budget,
        run_prep,
    )
    from app.core.artifacts import atomic_json
    from app.services.harness_section_review import (
        _gate_inputs,
        author_gate_feedback,
        review_section_candidate,
        section_revision_checkpoint,
    )

    if execution.attempt.get("work_item_kind") != "section" or execution._section_started:
        raise RecoveryPlanError("Section adapter requires one fresh section Attempt")
    if execution.work_plan["decision"] not in {"revise", "review_only"}:
        raise RecoveryPlanError("Section decision is not executable")
    from app.services.harness_section_cost import prepare_review_checkpoint

    inputs = _prep_inputs(execution)
    identity = execution.identity
    sid = inputs["planned"]["id"]
    if execution.work_plan["decision"] == "review_only":
        from app.services.harness_plan_feedback import return_plan_to_author

        work, raw = harness_store.read_review_candidate(
            attempt_id=identity.attempt_id, owner_token=owner_token, expected_kind="section")
        cached = review_section_candidate(course=inputs["course"], section=json.loads(raw),
            material=inputs["material"], plan=inputs["plan"], learning_goal=inputs["learning_goal"],
            candidate_hash=work["candidate_hash"], context_hash=digest(inputs["context"]),
            receipt_path=section_receipt_path(
                inputs["work"], work["candidate_hash"], inputs["plan"]),
            allow_model=False, before_commit=lambda: _require_review_owner(execution, owner_token))
        if return_plan_to_author(execution, inputs, cached) is not None:
            return WorkItemResult(cached, outcome="blocked", terminal={
                "reason_code": "accepted_plan_revision_required", "stage_code": "planning"})
    state = harness_store.read_latest_checkpoint(identity.work_item_id)
    saved = effective_prep_state(state,
        work={**inputs["work"], "task_id": identity.task_id},
        revision=inputs["snapshot"]["revision"], initial_state=inputs["initial_state"])
    if saved is None:
        raise RecoveryPlanError("Section has no checkpoint or accepted Plan state")
    if execution.work_plan["decision"] == "revise":
        saved = section_revision_checkpoint(
            saved, inputs, {**inputs["work"], "task_id": identity.task_id})
    budget = _section_budget(saved["runtime"], sid)
    spent = sum(float(item.get("active_time_seconds") or 0)
                for item in inputs["snapshot"]["attempts"]
                if item["work_item_id"] == identity.work_item_id)
    local_remaining = (saved["runtime"].get("prep_seconds", MAX_PREP_SECONDS)
                       - FINALIZE_RESERVE_SECONDS - saved["runtime"]["elapsed_s"])
    deadline = (None if cost_control_enabled() else time.perf_counter() + max(
        0.0, min(float(budget["seconds"]) - spent, local_remaining)))
    execution._section_started = True
    if execution.work_plan["decision"] == "revise":
        restored, commit = initialize_section_checkpoint(
            identity=identity, owner_token=owner_token, work_plan=execution.work_plan,
            context=inputs["context"], initial_state=inputs["initial_state"])
        restored = section_revision_checkpoint(
            restored, inputs, {**inputs["work"], "task_id": identity.task_id})
        result = run_prep(
            inputs["material"], learning_goal=inputs["learning_goal"], source=source,
            section_context={"plan": inputs["plan"], "course": inputs["course"], "section_id": sid},
            section_checkpoint=restored, on_checkpoint=commit, deadline=deadline)
        if not result["ok"]:
            code = result["stop_code"] or "section_budget_exhausted"
            return WorkItemResult(result, outcome="blocked", terminal={
                "reason_code": code, "stage_code": "writing"})
        if deadline is not None and result["deadline"] is not None:
            deadline = min(deadline, float(result["deadline"]))
        candidate = result["candidate_section"]
        ref = _attempt_artifact_ref(identity)
        path = _safe_artifact_path(harness_store._ARTIFACT_ROOT, ref)
        def guard() -> None:
            harness_store.require_attempt_owner(
                attempt_id=identity.attempt_id, owner_token=owner_token)
        atomic_json(path, candidate, before_commit=guard, expected_hash="missing")
        raw = path.read_bytes()
        harness_store.save_candidate(
            attempt_id=identity.attempt_id, owner_token=owner_token, artifact_ref=ref,
            artifact_hash=hashlib.sha256(raw).hexdigest())
    work, raw = harness_store.read_review_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token, expected_kind="section")
    if (execution.work_plan["decision"] == "review_only"
            and work["candidate_hash"] != execution.work_plan["source_hashes"]["candidate"]):
        raise RecoveryPlanError("Saved section changed after recovery planning")
    candidate = json.loads(raw)
    candidate_hash = hashlib.sha256(raw).hexdigest()

    def review_guard() -> None:
        current, current_raw = harness_store.read_review_candidate(
            attempt_id=identity.attempt_id, owner_token=owner_token, expected_kind="section")
        if current["candidate_hash"] != candidate_hash or current_raw != raw:
            raise RecoveryPlanError("Section candidate changed during review")

    receipt_path = section_receipt_path(inputs["work"], candidate_hash, inputs["plan"])
    checked = review_section_candidate(
        course=inputs["course"], section=candidate, material=inputs["material"],
        plan=inputs["plan"], learning_goal=inputs["learning_goal"], candidate_hash=candidate_hash,
        context_hash=digest(inputs["context"]), receipt_path=receipt_path,
        deadline=deadline, before_commit=review_guard)
    review_guard()
    if _prep_inputs(execution)["context"] != inputs["context"]:
        raise RecoveryPlanError("Section dependencies changed during review")
    report = checked["report"]
    if report["admission_status"] != "passed":
        check = inputs["planned"].get("goal_check")
        plan_issues = [issue for issue in checked.get("issues", [])
                       if issue.get("contract_hash") == digest(check)
                       and issue.get("issue_type") in {
                           "evidence_unsupported", "goal_mismatch", "missing_evidence"}
                       and issue.get("target_field") in {
                           "goal_check.question", "goal_check.pass_rule"}]
        if plan_issues:
            from app.services.harness_plan_feedback import return_plan_to_author

            return_plan_to_author(execution, inputs, checked)
            reason = "accepted_plan_revision_required"
        elif (all(gate["result"] == "passed" for gate in report["gates"])
                and checked.get("failure_type") == "content"):
            harness_store.require_section_revision(
                attempt_id=identity.attempt_id, owner_token=owner_token,
                candidate_hash=candidate_hash, gate_report_hash=report["report_hash"],
                review_report_hash=report["semantic_review"]["record_hash"],
                **prepare_review_checkpoint(inputs, work, candidate, candidate_hash, checked))
            reason = "section_content_rejected"
        elif checked.get("failure_type") == "section_gate_failed":
            _gates, errors, _claims, _planned = _gate_inputs(
                inputs["course"], candidate, inputs["material"], inputs["plan"],
                inputs["learning_goal"], candidate_hash, digest(inputs["context"]), deadline)
            reason = "section_gate_failed"
            if author_gate_feedback(errors) is not None:
                harness_store.require_section_revision(
                    attempt_id=identity.attempt_id, owner_token=owner_token,
                    candidate_hash=candidate_hash, gate_report_hash=report["report_hash"],
                    review_report_hash=report["semantic_review"]["record_hash"],
                    reason_code=reason, gate_passed=False, semantic_verdict=None)
        else:
            reason = str(checked.get("failure_type") or "section_review_blocked")
        return WorkItemResult(checked, outcome="blocked", terminal={
            "reason_code": reason, "stage_code": "writing"})
    accepted = harness_store.accept_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token,
        gate_passed=True, gate_report_hash=report["report_hash"],
        gate_candidate_hash=candidate_hash, semantic_verdict="supported",
        review_report_hash=report["semantic_review"]["record_hash"],
        reviewed_candidate_hash=candidate_hash,
        **prepare_review_checkpoint(inputs, work, candidate, candidate_hash, checked))
    return WorkItemResult({"work_item": accepted, "report": report,
                           "candidate_hash": candidate_hash})


@budgeted(material_index=1, final=True)
def _accepted_course(
    execution: HarnessExecution, material: dict[str, Any], inputs: dict[str, Any],
    *, deadline: float | None,
) -> dict[str, Any]:
    """Rebuild only accepted sections, replaying their actual admission receipts."""
    from app.services.harness_section_review import verify_section_candidate_receipt

    course: dict[str, Any] = copy.deepcopy(inputs["course"])
    for planned in inputs["plan"]:
        key = f"prep:section:{digest({'section_id': planned['id']})[:24]}"
        item = inputs["by_key"].get(key)
        if item is None:
            raise RecoveryPlanError("Final review is missing a planned section")
        item, section = inputs["accepted"](item["work_item_id"], "section")
        spec = next(part for part in inputs["specs"] if part["work_key"] == key)
        if (item["input_fingerprint"] != spec["input_fingerprint"]
                or sorted(inputs["by_key"][name]["work_item_id"] for name in spec["depends_on"])
                != sorted(item["dependencies"])):
            raise RecoveryPlanError("Accepted section is not bound to the frozen Plan")
        context = {**inputs["context"], "section_id": planned["id"]}
        receipt = section_receipt_path(item, item["accepted_hash"], inputs["plan"])
        checked = verify_section_candidate_receipt(
            course=inputs["course"], section=section, material=material,
            plan=inputs["plan"], learning_goal=inputs["learning_goal"],
            candidate_hash=item["accepted_hash"], context_hash=digest(context),
            receipt_path=receipt, deadline=deadline,
            before_commit=lambda: _require_review_owner(execution, execution.owner_token))
        report = checked["report"]
        if (report["admission_status"] != "passed"
                or report["report_hash"] != item["gate_report_hash"]
                or report["semantic_review"]["record_hash"] != item["review_report_hash"]):
            raise RecoveryPlanError("Accepted section admission is no longer valid")
        course["sections"].append(section)
    return course


def _final_inputs(
    execution: HarnessExecution,
) -> tuple[dict[str, Any], dict[str, Any], float | None]:
    from app.agent.prep import _prep_seconds

    inputs = _prep_inputs(execution)
    if cost_control_enabled():
        course = _accepted_course(execution, inputs["material"], inputs, deadline=None)
        return inputs, course, None
    prep_work_ids = {item["work_item_id"] for item in inputs["snapshot"]["work_items"]
                     if item["kind"] in {"plan", "section", "final_review"}}
    spent = sum(float(item.get("active_time_seconds") or 0)
                for item in inputs["snapshot"]["attempts"]
                if item["work_item_id"] in prep_work_ids)
    resource = section_resource_continuation(
        {**inputs["work"], "task_id": execution.identity.task_id},
        inputs["snapshot"]["revision"], None)
    prep_seconds = resource["prep_seconds"] if resource else _prep_seconds()
    remaining = min(prep_seconds - spent, execution.ledger.remaining_seconds())
    if remaining <= 0:
        raise RecoveryPlanError("Final review has no remaining active time")
    deadline = time.perf_counter() + remaining
    course = _accepted_course(execution, inputs["material"], inputs, deadline=deadline)
    return inputs, course, deadline


def _final_report_path(execution: HarnessExecution, inputs: dict[str, Any]) -> Path:
    return _course_report_path(inputs, _assembled_course(inputs))


def _assembled_course(inputs: dict[str, Any]) -> dict[str, Any]:
    course: dict[str, Any] = copy.deepcopy(inputs["course"])
    for planned in inputs["plan"]:
        key = f"prep:section:{digest({'section_id': planned['id']})[:24]}"
        _, section = inputs["accepted"](inputs["by_key"][key]["work_item_id"], "section")
        course["sections"].append(section)
    return course


def _course_report_path(inputs: dict[str, Any], course: dict[str, Any]) -> Path:
    from app.services.publication import content_hash

    final = inputs["by_key"]["review:final"]
    return (harness_store._ARTIFACT_ROOT / str(final["task_id"]) / str(final["revision_id"])
            / str(final["work_item_id"]) / "reviews" / f"course-{content_hash(course)}.json")


def _final_claims(inputs: dict[str, Any], course: dict[str, Any]) -> list[dict[str, Any]]:
    from app.services.evidence import material_evidence
    from app.services.publication import _section_claims

    evidence = {item["id"]: item for item in material_evidence(inputs["material"])}
    return [claim for section in course["sections"] for claim in _section_claims(
        course, section, evidence, planned=next(part for part in inputs["plan"]
                                              if part["id"] == section["id"]))]


def _final_review_previous(
    inputs: dict[str, Any], course: dict[str, Any], path: Path,
) -> dict[str, Any] | None:
    """Authenticate the unchanged original receipt before per-claim cache reuse."""
    from app.services import publication
    from app.services.evidence_review import _cached_review_items, _review_prompt
    from app.services.harness_reports import verify_gate_report

    if path.exists():
        value: dict[str, Any] = json.loads(path.read_bytes())
        return value
    work = inputs["by_key"]["review:final"]
    claims = _final_claims(inputs, course)
    base = {"reviewer": f"model:{effective_model(settings.evidence_review_model)}",
            "prompt_hash": digest(_review_prompt(course_mode=True, review_scope="block")),
            "retry_policy": PREP_REVIEW_RETRY_POLICY,
            "review_work_item_id": work["work_item_id"], "input_hash": digest(claims)}
    results: dict[str, dict[str, Any]] = {}
    provenance = []
    # A changed course gets a new receipt, while identical claims may retain
    # their independently recorded decisions under the same review policy.
    for source in sorted(path.parent.glob("course-*.checkpoint.json"),
                         key=lambda item: item.stat().st_mtime_ns, reverse=True):
        report_path = source.with_name(source.name.removesuffix(".checkpoint.json") + ".json")
        if not report_path.exists():
            continue
        raw = source.read_bytes()
        prior = json.loads(raw)
        report = json.loads(report_path.read_bytes())
        semantic = report["semantic_review_record"]
        normalized, _diagnostics = publication._normalize_model_review(prior, [
            {"id": item_id} for item_id in prior.get("claim_hashes", {})])
        if (report.get("material_hash") != inputs["context"]["material_hash"]
                or semantic.get("record_hash") != digest({key: value for key, value in
                    semantic.items() if key != "record_hash"})
                or semantic.get("candidate_hash") != report.get("content_hash")
                or semantic.get("input_hashes", {}).get("blocks") != prior.get("input_hash")
                or semantic.get("prompt_hashes", {}).get("blocks") != prior.get("prompt_hash")
                or semantic.get("decisions_hash") != digest({
                    "blocks": normalized["items"],
                    "goals": report.get("goal_review", {}).get("items", [])})
                or normalized != report.get("model_review")
                or not verify_gate_report(report.get("gate_report"),
                    candidate_hash=report["content_hash"], contract_hash=report["contract_hash"],
                    require_all_passed=True)):
            raise RecoveryPlanError("Previous final review provenance changed")
        compatible = _cached_review_items(claims, prior, base,
                                         course_mode=True, review_scope="block")
        for key, item in compatible.items():
            results.setdefault(key, item)
        if compatible:
            provenance.append({"artifact_ref": str(source.relative_to(
                                   harness_store._ARTIFACT_ROOT)),
                               "artifact_hash": hashlib.sha256(raw).hexdigest(),
                               "claim_ids": list(compatible)})
    if results:
        return {**base, "claim_hashes": {claim["id"]: digest(claim) for claim in claims},
                "items": list(results.values()), "reused_claim_inputs": provenance}
    resource = section_resource_continuation(work, inputs["snapshot"]["revision"], None)
    continuation = (resource or {}).get("final_continuation")
    if continuation is None:
        return None
    seed = continuation["final_review_seed"]
    raw = _safe_artifact_path(harness_store._ARTIFACT_ROOT, seed["artifact_ref"]).read_bytes()
    original = copy.deepcopy(inputs["course"])
    for origin in continuation["accepted_sections"]:
        data = _safe_artifact_path(
            harness_store._ARTIFACT_ROOT, origin["artifact_ref"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != origin["artifact_hash"]:
            raise RecoveryPlanError("Original final section artifact changed")
        original["sections"].append(json.loads(data))
    claims = _final_claims(inputs, original)
    value = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != seed["artifact_hash"]
            or not publication._publication_receipt_bound(value, claims, scope="block")
            or value.get("prompt_hash") != digest(
                _review_prompt(course_mode=True, review_scope="block"))
            or value.get("retry_policy") != PREP_REVIEW_RETRY_POLICY
            or value.get("review_work_item_id") != work["work_item_id"]
            or value.get("claim_hashes") != {claim["id"]: digest(claim) for claim in claims}):
        raise RecoveryPlanError("Original final receipt identity or policy changed")
    return value


def _return_final_section(
    execution: HarnessExecution, inputs: dict[str, Any], course: dict[str, Any],
    previous: dict[str, Any] | None,
) -> str | None:
    from app.core.artifacts import atomic_json
    from app.services.harness_section_review import section_review_policy_binding

    if previous is None or previous.get("input_hash") != digest(_final_claims(inputs, course)):
        return None
    from app.services.harness_section_cost import build_final_proof

    cost_proof = build_final_proof(inputs, course, previous)
    if cost_control_enabled(inputs["snapshot"]["revision"]["manifest"]) and cost_proof is None:
        return None
    if cost_proof is not None:
        previous = {**previous, "items": cost_proof["report"]["items"]}
    # A frozen question belongs to Plan. A section author must not silently
    # change it to satisfy a later final-review counterexample.
    for section in course["sections"]:
        planned = next(part for part in inputs["plan"] if part["id"] == section["id"])
        check = planned.get("goal_check")
        if not check:
            continue
        quiz_ids = {f"{section['id']}:{index}" for index, block in enumerate(section["blocks"], 1)
                    if block.get("type") == "quiz" and all(block.get(key) == check.get(key)
                        for key in ("question", "pass_rule"))}
        issues = [{**item, "contract_hash": digest(check),
                   "issue_type": "evidence_unsupported", "target_field": "goal_check.question"}
                  for item in previous.get("items", []) if item["id"] in quiz_ids
                  and item.get("verdict") in {"partial", "unsupported", "uncertain"}]
        if issues:
            from app.services.harness_plan_feedback import return_plan_to_author

            key = f"prep:section:{digest({'section_id': section['id']})[:24]}"
            return_plan_to_author(execution,
                {**inputs, "work": inputs["by_key"][key], "planned": planned},
                {"issues": issues, "report": previous})
            return "accepted_plan_revision_required"
    for section in course["sections"]:
        issues = [item for item in previous.get("items", [])
                  if item["id"].rsplit(":", 1)[0] == section["id"]
                  and item.get("verdict") in {"partial", "unsupported", "uncertain"}]
        if not issues:
            continue
        key = f"prep:section:{digest({'section_id': section['id']})[:24]}"
        work = inputs["by_key"][key]
        receipt = {
            "candidate_hash": work["accepted_hash"],
            "section_hash": digest(section),
            "context_hash": digest({**inputs["context"], "section_id": section["id"]}),
            "policy": section_review_policy_binding(),
            "issues": issues,
            "final_review_hash": digest(
                cost_proof["review"] if cost_proof is not None else previous
            ),
        }
        if cost_proof is not None:
            receipt["cost_final_proof"] = cost_proof
        receipt_hash = digest(receipt)
        path = (harness_store._ARTIFACT_ROOT / work["task_id"] / work["revision_id"]
                / work["work_item_id"] / "reviews" / f"final-{receipt_hash}.json")
        if path.exists():
            if json.loads(path.read_bytes()) != receipt:
                raise RecoveryPlanError("Final section diagnosis changed")
        else:
            def handback_owner() -> None:
                harness_store.require_attempt_owner(attempt_id=execution.identity.attempt_id,
                                                     owner_token=execution.owner_token)

            atomic_json(path, receipt, expected_hash="missing", before_commit=handback_owner)
        harness_store.return_final_section_revision(
            attempt_id=execution.identity.attempt_id, owner_token=execution.owner_token,
            section_work_item_id=work["work_item_id"], candidate_hash=work["accepted_hash"],
            gate_report_hash=work["gate_report_hash"], review_report_hash=receipt_hash)
        return "final_section_revision_required"
    return None


def _require_review_owner(execution: HarnessExecution, owner_token: str) -> None:
    """Check the finite pre-save or candidate-review capability, never grant author writes."""
    work = harness_store.get_work_item(execution.identity.work_item_id)
    if work["status"] == "running":
        harness_store.require_attempt_owner(
            attempt_id=execution.identity.attempt_id, owner_token=owner_token)
    else:
        harness_store.read_review_candidate(
            attempt_id=execution.identity.attempt_id, owner_token=owner_token,
            expected_kind=execution.attempt["work_item_kind"])


def _verify_final_candidate(
    execution: HarnessExecution, owner_token: str, inputs: dict[str, Any],
    expected_course: dict[str, Any], raw: bytes, report_path: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.services.publication import assert_publishable, content_hash

    candidate = json.loads(raw)
    if not isinstance(candidate, dict) or content_hash(candidate) != content_hash(expected_course):
        raise RecoveryPlanError("Final candidate differs from accepted section bytes")

    def owner_guard() -> None:
        _require_review_owner(execution, owner_token)

    assert_publishable(candidate, material=inputs["material"],
        frozen_contract={"sections": inputs["plan"], "learning_goal": inputs["learning_goal"]},
        isolated_report_path=report_path, before_commit=owner_guard)
    report = json.loads(report_path.read_bytes())
    if _prep_inputs(execution)["context"] != inputs["context"]:
        raise RecoveryPlanError("Final review dependencies changed")
    return candidate, report


def run_final_review_work_item(execution: HarnessExecution, owner_token: str) -> WorkItemResult:
    """Run the real final reviewer on isolated bytes; no public course projection."""
    from app.core.artifacts import atomic_json
    from app.services.publication import review_harness_course

    if execution.attempt.get("work_item_kind") != "final_review" or execution._final_started:
        raise RecoveryPlanError("Final reviewer requires one fresh final-review Attempt")
    if execution.work_plan["decision"] not in {"revise", "review_only"}:
        raise RecoveryPlanError("Final review decision is not executable")
    execution._final_started = True
    inputs, course, deadline = _final_inputs(execution)
    identity = execution.identity
    report_path = _final_report_path(execution, inputs)

    def owner_guard() -> None:
        harness_store.require_attempt_owner(attempt_id=identity.attempt_id, owner_token=owner_token)

    if execution.work_plan["decision"] == "revise":
        previous = _final_review_previous(
            inputs, course, report_path.with_suffix(".checkpoint.json"))
        handback = _return_final_section(execution, inputs, course, previous)
        if handback:
            return WorkItemResult({"reason": handback}, outcome="blocked",
                terminal={"reason_code": handback, "stage_code": "reviewing"})
        if previous is not None and not report_path.with_suffix(".checkpoint.json").exists():
            atomic_json(report_path.with_suffix(".checkpoint.json"), previous,
                        before_commit=owner_guard, expected_hash="missing")
        report = review_harness_course(course, inputs["material"],
            learning_goal=inputs["learning_goal"], deadline=deadline,
            frozen_contract={"sections": inputs["plan"], "learning_goal": inputs["learning_goal"]},
            isolated_report_path=report_path, before_commit=owner_guard)
        if report["publication_status"] != "allowed":
            previous = _final_review_previous(
                inputs, course, report_path.with_suffix(".checkpoint.json"))
            handback = _return_final_section(execution, inputs, course, previous)
            if handback:
                return WorkItemResult(report, outcome="blocked", terminal={
                    "reason_code": handback, "stage_code": "reviewing"})
            return WorkItemResult(report, outcome="blocked", terminal={
                "reason_code": "final_review_blocked", "stage_code": "reviewing"})
        ref = _attempt_artifact_ref(identity)
        path = _safe_artifact_path(harness_store._ARTIFACT_ROOT, ref)
        atomic_json(path, course, before_commit=owner_guard, expected_hash="missing")
        raw = path.read_bytes()
        harness_store.save_candidate(attempt_id=identity.attempt_id, owner_token=owner_token,
            artifact_ref=ref, artifact_hash=hashlib.sha256(raw).hexdigest())
    work, raw = harness_store.read_review_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token, expected_kind="final_review")
    if (execution.work_plan["decision"] == "review_only"
            and work["candidate_hash"] != execution.work_plan["source_hashes"]["candidate"]):
        raise RecoveryPlanError("Final candidate changed after recovery planning")
    _, report = _verify_final_candidate(execution, owner_token, inputs, course, raw, report_path)
    accepted = harness_store.accept_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token,
        gate_passed=True, gate_report_hash=report["gate_report"]["report_hash"],
        gate_candidate_hash=work["candidate_hash"], semantic_verdict="supported",
        review_report_hash=report["semantic_review_record"]["record_hash"],
        reviewed_candidate_hash=work["candidate_hash"])
    return WorkItemResult({"work_item": accepted, "report": report})


def run_publication_preview_work_item(
    execution: HarnessExecution, owner_token: str,
) -> WorkItemResult:
    """Revalidate the exact accepted final bytes; preview neither authors nor reviews."""
    if execution.attempt.get("work_item_kind") != "publication_preview" or execution._final_started:
        raise RecoveryPlanError("Preview requires one fresh publication-preview Attempt")
    if execution.work_plan["decision"] not in {"revise", "review_only"}:
        raise RecoveryPlanError("Preview decision is not executable")
    execution._final_started = True
    inputs, course, _ = _final_inputs(execution)
    identity = execution.identity
    final = inputs["by_key"]["review:final"]
    final, _ = inputs["accepted"](final["work_item_id"], "final_review")
    raw = _safe_artifact_path(harness_store._ARTIFACT_ROOT, final["accepted_ref"]).read_bytes()
    _, report = _verify_final_candidate(
        execution, owner_token, inputs, course, raw, _final_report_path(execution, inputs))
    if (final["gate_report_hash"] != report["gate_report"]["report_hash"]
            or final["review_report_hash"] != report["semantic_review_record"]["record_hash"]):
        raise RecoveryPlanError("Final acceptance no longer matches the real review report")
    if execution.work_plan["decision"] == "revise":
        harness_store.save_candidate(attempt_id=identity.attempt_id, owner_token=owner_token,
            artifact_ref=final["accepted_ref"], artifact_hash=final["accepted_hash"])
    work, preview_raw = harness_store.read_review_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token,
        expected_kind="publication_preview")
    if (preview_raw != raw or work["candidate_ref"] != final["accepted_ref"]
            or work["candidate_hash"] != final["accepted_hash"]):
        raise RecoveryPlanError("Preview does not reference the exact final candidate")
    accepted = harness_store.accept_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token, gate_passed=True,
        gate_report_hash=report["gate_report"]["report_hash"],
        gate_candidate_hash=work["candidate_hash"], semantic_verdict="supported",
        review_report_hash=report["semantic_review_record"]["record_hash"],
        reviewed_candidate_hash=work["candidate_hash"])
    return WorkItemResult({"work_item": accepted, "candidate_hash": final["accepted_hash"]})


def _plan_candidate_admission(
    *,
    execution: HarnessExecution,
    work: dict[str, Any],
    sections: list[dict[str, Any]],
    review_audit_path: str | Path,
    learning_goal: str | None = None,
) -> tuple[LearningContract, dict[str, Any], list[dict[str, Any]]]:
    """Read-only admission shared by authored and saved Plan candidates."""
    from app.core.job_store import material_hash
    from app.services.publication import verify_plan_review_audit

    identity = execution.identity
    snapshot = harness_store.get_runtime_snapshot(identity.task_id)
    task = snapshot["task"]
    if (
        task.get("owner_attempt_id") != identity.attempt_id
        or task.get("owner_epoch") != identity.owner_epoch
        or task.get("current_revision_id") != identity.revision_id
    ):
        raise harness_store.HarnessOwnerLost("Harness owner changed before plan acceptance")
    if not _contract_is_valid(task, snapshot["revision"]):
        raise RecoveryPlanError("Plan contract or Revision approval no longer matches")
    contract = LearningContract.model_validate(task["contract"])
    if learning_goal is not None and learning_goal != contract.goal:
        raise RecoveryPlanError("saved Plan learning goal does not match the approved contract")
    expected_candidate_hash = digest({
        "sections": sections,
        "learning_goal": contract.goal,
    })
    current_work = next(
        (item for item in snapshot["work_items"]
         if item["work_item_id"] == identity.work_item_id), None,
    )
    source_hashes = execution.work_plan["source_hashes"]
    if (current_work is None or current_work.get("kind") != "plan"
            or current_work.get("input_fingerprint") != source_hashes.get("input")
            or digest(current_work.get("dependencies")) != source_hashes.get("dependencies")
            or any(current_work.get(key) != work.get(key) for key in
                   ("work_key", "status", "input_fingerprint", "dependencies",
                    "candidate_ref", "candidate_hash"))):
        raise RecoveryPlanError("Plan inputs or candidate changed after the Attempt was claimed")
    dependencies = current_work.get("dependencies")
    if not isinstance(dependencies, list) or len(dependencies) != 1:
        raise RecoveryPlanError("Plan must depend on exactly one accepted Research WorkItem")
    research = next(
        (item for item in snapshot["work_items"]
         if item["work_item_id"] == dependencies[0]),
        None,
    )
    if not isinstance(research, dict) or (
        research.get("kind") != "research"
        or research.get("status") != "accepted"
        or research.get("gate_passed") is not True
        or research.get("semantic_verdict") != "supported"
        or research.get("artifact_integrity") != "passed"
        or research.get("accepted_ref") != research.get("candidate_ref")
        or research.get("accepted_hash") != research.get("candidate_hash")
        or not _safe_hash(research.get("candidate_hash"))
        or not _safe_hash(research.get("gate_report_hash"))
        or not _safe_hash(research.get("review_report_hash"))
    ):
        raise RecoveryPlanError("Plan dependency is not a verified accepted Research result")
    research_path = _safe_artifact_path(
        harness_store._ARTIFACT_ROOT, str(research.get("candidate_ref", ""))
    )
    try:
        research_bytes = research_path.read_bytes()
        if hashlib.sha256(research_bytes).hexdigest() != research["candidate_hash"]:
            raise RecoveryPlanError("accepted Research artifact hash does not match its bytes")
        research_material = json.loads(research_bytes.decode("utf-8"))
    except (OSError, ValueError) as error:
        raise RecoveryPlanError("accepted Research artifact is unreadable") from error
    if not isinstance(research_material, dict):
        raise RecoveryPlanError("accepted Research artifact has an invalid shape")
    _require_material_contract_binding(research_material, contract)
    research_report = _existing_research_admission(research_material)
    if (
        research_report.get("report_hash") != research.get("gate_report_hash")
        or research_report.get("semantic_review", {}).get("record_hash")
        != research.get("review_report_hash")
    ):
        raise RecoveryPlanError("accepted Research report no longer matches its candidate")
    checkpoint = harness_store.read_latest_checkpoint(identity.work_item_id)
    baseline = None
    if checkpoint is not None:
        saved = checkpoint["envelope"]["state"]
        if (saved.get("sections") != sections
                or saved["runtime"].get("plan_review_path") != str(review_audit_path)):
            raise RecoveryPlanError("Plan review inputs differ from their registered checkpoint")
        baseline = saved["runtime"].get("planning_draft", {}).get("baseline")
    try:
        report = verify_plan_review_audit(
            review_audit_path,
            sections=sections,
            material=research_material,
            learning_goal=contract.goal,
            baseline=baseline,
        )
    except (OSError, TypeError, ValueError) as error:
        raise RecoveryPlanError(
            "plan candidate lacks a reproducible passing H4 admission audit"
        ) from error
    if (
        report.get("candidate_hash") != expected_candidate_hash
        or report.get("context_hash")
        != digest({"learning_goal": contract.goal, "baseline": baseline})
        or report.get("material_hash") != material_hash(research_material)
        or report.get("admission_status") != "passed"
    ):
        raise RecoveryPlanError("plan candidate lacks a matching passing H4 admission audit")

    report_hash = str(report["report_hash"])
    downstream = _planned_course_work_items(
        contract,
        sections,
        plan_work_key=str(work["work_key"]),
        plan_candidate_hash=expected_candidate_hash,
        admission_report_hash=report_hash,
        research_candidate_hash=str(research["candidate_hash"]),
        research_report_hash=str(research["gate_report_hash"]),
    )
    return contract, report, downstream


def accept_reviewed_plan_candidate(
    *,
    execution: HarnessExecution,
    owner_token: str,
    sections: list[dict[str, Any]],
    review_audit_path: str | Path,
) -> dict[str, Any]:
    """Accept the exact H4-reviewed Plan, then atomically create its real section graph."""
    from app.core.artifacts import atomic_json, file_hash

    identity = execution.identity
    harness_store.require_attempt_owner(attempt_id=identity.attempt_id, owner_token=owner_token)
    work = harness_store.get_work_item(identity.work_item_id)
    if work.get("kind") != "plan" or work.get("status") != "running":
        raise RecoveryPlanError("selected WorkItem is not the active plan attempt")
    contract, report, downstream = _plan_candidate_admission(
        execution=execution, work=work, sections=sections, review_audit_path=review_audit_path,
    )
    artifact_ref = _attempt_artifact_ref(identity)
    artifact_path = _safe_artifact_path(harness_store._ARTIFACT_ROOT, artifact_ref)
    artifact = {"learning_goal": contract.goal, "sections": sections}
    if artifact_path.exists():
        try:
            existing = json.loads(artifact_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RecoveryPlanError("existing plan candidate bytes are unreadable") from error
        if existing != artifact:
            raise harness_store.HarnessConflict(
                "WorkItem candidate is immutable once saved"
            )
    else:
        atomic_json(artifact_path, artifact, expected_hash="missing")
    candidate_hash = file_hash(artifact_path)
    saved = harness_store.save_candidate(
        attempt_id=identity.attempt_id,
        owner_token=owner_token,
        artifact_ref=artifact_ref,
        artifact_hash=candidate_hash,
    )
    from app.services.harness_plan_feedback import prepare_plan_rebases

    rebases = prepare_plan_rebases(execution, sections, candidate_hash)
    accepted = harness_store.accept_candidate(
        attempt_id=identity.attempt_id,
        owner_token=owner_token,
        gate_passed=True,
        gate_report_hash=str(report["report_hash"]),
        gate_candidate_hash=candidate_hash,
        semantic_verdict="supported",
        review_report_hash=str(report["semantic_review"]["record_hash"]),
        reviewed_candidate_hash=candidate_hash,
        downstream_work_items=downstream,
        downstream_rebases=rebases,
    )
    return {
        "work_item": accepted,
        "candidate_hash": candidate_hash,
        "plan_candidate_hash": report["candidate_hash"],
        "admission_report_hash": report["report_hash"],
        "admission_report_path": str(settings.data_dir / "research" / "harness-reports"
                                     / f"planning-{report['report_hash']}.json"),
        "work_items": harness_store.get_runtime_snapshot(identity.task_id)["work_items"],
        "created": bool(saved.get("created") and accepted.get("created")),
    }


def review_saved_plan_candidate(
    *, execution: HarnessExecution, owner_token: str, review_audit_path: str | Path,
) -> dict[str, Any]:
    """Re-admit registered Plan bytes with existing H4 credentials and no author call."""
    if (execution.attempt.get("work_item_kind") != "plan"
            or execution.work_plan.get("decision") != "review_only"):
        raise RecoveryPlanError("saved Plan review requires a review_only decision")
    identity = execution.identity
    work, raw = harness_store.read_review_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token, expected_kind="plan",
    )
    source_hashes = execution.work_plan["source_hashes"]
    if (work["input_fingerprint"] != source_hashes.get("input")
            or work["candidate_hash"] != source_hashes.get("candidate")
            or digest(work["dependencies"]) != source_hashes.get("dependencies")):
        raise RecoveryPlanError("saved Plan candidate no longer matches the claimed plan")
    try:
        candidate = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as error:
        raise RecoveryPlanError("saved Plan candidate is not UTF-8 JSON") from error
    if (not isinstance(candidate, dict) or set(candidate) != {"learning_goal", "sections"}
            or not isinstance(candidate["learning_goal"], str)
            or not isinstance(candidate["sections"], list)
            or any(not isinstance(section, dict) for section in candidate["sections"])):
        raise RecoveryPlanError("saved Plan candidate has an invalid shape")
    _, report, downstream = _plan_candidate_admission(
        execution=execution, work=work, sections=candidate["sections"],
        learning_goal=candidate["learning_goal"], review_audit_path=review_audit_path,
    )
    candidate_hash = str(work["candidate_hash"])
    from app.services.harness_plan_feedback import prepare_plan_rebases

    rebases = prepare_plan_rebases(execution, candidate["sections"], candidate_hash)
    accepted = harness_store.accept_candidate(
        attempt_id=identity.attempt_id, owner_token=owner_token,
        gate_passed=True, gate_report_hash=str(report["report_hash"]),
        gate_candidate_hash=candidate_hash, semantic_verdict="supported",
        review_report_hash=str(report["semantic_review"]["record_hash"]),
        reviewed_candidate_hash=candidate_hash, downstream_work_items=downstream,
        downstream_rebases=rebases,
    )
    return {
        "work_item": accepted, "candidate_hash": candidate_hash,
        "plan_candidate_hash": report["candidate_hash"],
        "admission_report_hash": report["report_hash"],
        "admission_report_path": str(settings.data_dir / "research" / "harness-reports"
                                     / f"planning-{report['report_hash']}.json"),
        "work_items": harness_store.get_runtime_snapshot(identity.task_id)["work_items"],
        "created": bool(accepted.get("created")),
    }


def _remaining_from_ledger(data: dict[str, Any]) -> float:
    active = float(data["active_time_seconds"])
    reserved = sum(
        float(item.get("reserved_active_seconds") or 0)
        for collection in (data["attempts"], data["tool_actions"])
        for item in collection
        if item.get("status") == "started"
    )
    return max(0.0, float(data["active_time_limit_seconds"]) - active - reserved)


def _contract_is_valid(task: dict[str, Any], revision: dict[str, Any]) -> bool:
    try:
        contract = LearningContract.model_validate(task.get("contract"))
        require_approved_contract(contract)
        contract_hash = contract_digest(contract)
        manifest = revision.get("manifest")
        if not isinstance(manifest, dict):
            return False
        validate_execution_policy(manifest.get("execution_policy"))
        from app.core.harness_resources import HY4_AUTONOMY, HY4_CALIBRATION
        artifact_type = manifest.get("artifact_type", "course")
        if artifact_type == "system_outline":
            from app.core.harness_resources import HY4_AUTONOMY, OUTLINE_MODEL_POLICY
            from app.schemas.outline_harness import OutlineIntent, OutlineModelPolicy

            if (manifest.get("resource_policy") not in (HY4_AUTONOMY, COST_CONTROL)
                    or manifest.get("model_policy") != OUTLINE_MODEL_POLICY):
                return False
            OutlineIntent.model_validate(manifest.get("outline_intent"))
            OutlineModelPolicy.model_validate(manifest.get("model_policy"))
        elif artifact_type != "course":
            return False
        elif manifest.get("outline_course_handoff"):
            from app.core.harness_resources import HY4_AUTONOMY, OUTLINE_MODEL_POLICY
            if (manifest.get("resource_policy") not in (HY4_AUTONOMY, COST_CONTROL)
                    or manifest.get("model_policy") != OUTLINE_MODEL_POLICY):
                return False
        elif manifest.get("model_policy") is not None:
            return False
        return (
            contract.contract_id == task.get("contract_id")
            and contract.version == task.get("contract_version")
            and contract_hash == task.get("contract_hash")
            and revision.get("contract_hash") == contract_hash
            and isinstance(manifest, dict)
            and manifest.get("prep_review_retry_policy") in (None, PREP_REVIEW_RETRY_POLICY)
            and manifest.get("research_format_policy") in (None, RESEARCH_FORMAT_POLICY)
            and (artifact_type == "system_outline"
                 or manifest.get("resource_policy") is None
                 or manifest["resource_policy"] in (
                     HY4_CALIBRATION, HY4_AUTONOMY,
                     COST_CONTROL))
            and manifest.get("contract_id") == contract.contract_id
            and manifest.get("contract_version") == contract.version
            and manifest.get("contract_hash") == contract_hash
            and revision.get("manifest_hash") == digest(manifest)
        )
    except (TypeError, ValueError):
        return False


def _local_prep_requirements(
    snapshot: dict[str, Any], work: dict[str, Any], *, has_budget: bool,
    budget: CallBudget,
) -> tuple[dict[str, int], str | None]:
    from app.services import evidence_review, publication
    from app.services.harness_section_review import (
        _gate_inputs,
        _load_receipt,
        author_gate_feedback,
        section_review_policy_binding,
        section_review_previous,
        section_revision_checkpoint,
    )

    empty = {key: 0 for key in ("logical_calls", "attempts", "token_units", "review_retries")}
    kind, status = work["kind"], work["status"]
    if cost_control_enabled(snapshot["revision"]["manifest"]):
        return empty, None
    if kind not in {"plan", "section", "final_review"} or status == "accepted":
        return empty, None
    # Plan/final saved candidates are verified offline, never regenerated or re-reviewed.
    if kind in {"plan", "final_review"} and status in {"candidate_saved", "awaiting_review"}:
        return empty, None
    if kind == "section" and status in {"candidate_saved", "awaiting_review"} and has_budget:
        inputs = _frozen_prep_inputs(snapshot, work["work_item_id"])
        raw = _safe_artifact_path(harness_store._ARTIFACT_ROOT, work["candidate_ref"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != work["candidate_hash"]:
            raise RecoveryPlanError("Section candidate changed during resource inspection")
        section = json.loads(raw)
        gates, errors, claims, _planned = _gate_inputs(
            inputs["course"], section, inputs["material"], inputs["plan"],
            inputs["learning_goal"], work["candidate_hash"], digest(inputs["context"]), None)
        if any(errors.values()):
            return empty, (None if author_gate_feedback(errors) is not None
                           else "local_review_inputs_invalid")
        binding = {"candidate_hash": work["candidate_hash"],
                   "context_hash": digest(inputs["context"]),
                   "material_hash": inputs["context"]["material_hash"],
                   "section_hash": digest(section),
                   "course_meta_hash": digest({key: inputs["course"].get(key) for key in
                       ("id", "title", "version", "scenario", "meta")}),
                   "plan_hash": digest(inputs["plan"]),
                   "learning_goal_hash": digest(inputs["learning_goal"])}
        path = section_receipt_path({**work, "task_id": snapshot["task"]["task_id"]},
                                    work["candidate_hash"], inputs["plan"])
        previous, _fingerprint, error = _load_receipt(
            path, binding, claims, section_review_policy_binding())
        if error == "section.review_receipt.integrity_failed":
            return empty, "local_review_receipt_integrity_failed"
        previous = section_review_previous(
            receipt_path=path, binding=binding, claims=claims,
            policy=section_review_policy_binding(), previous=previous,
            course=inputs["course"], section=section, material=inputs["material"],
            plan=inputs["plan"], learning_goal=inputs["learning_goal"])
        return evidence_review.review_resource_requirements(
            claims, course_mode=True, previous=previous, budget=budget,
            work_item_id=work["work_item_id"]), None
    if kind == "plan" and has_budget and work.get("checkpoint"):
        latest = harness_store.read_latest_checkpoint(work["work_item_id"])
        state = effective_prep_state(latest,
            work={**work, "task_id": snapshot["task"]["task_id"]},
            revision=snapshot["revision"]) or {}
        runtime = state.get("runtime", {})
        # A persisted quality stop is a real terminal decision, not a missing
        # author request.  Continuation receipts may clear it; otherwise expose
        # the exact reason to recovery planning.
        if runtime.get("stop_code") == "quality_rejected" and runtime.get("halt_reason"):
            return empty, "quality_rejected:" + str(runtime["halt_reason"])
        if _plan_loop_completed(state):
            material, contract, _research = _plan_material(snapshot, work["work_item_id"])
            runtime = state["runtime"]
            publication.verify_plan_review_audit(runtime["plan_review_path"],
                sections=state["sections"], material=material, learning_goal=contract.goal,
                baseline=runtime.get("planning_draft", {}).get("baseline"))
            return empty, None
        previous = state.get("runtime", {}).get("plan_review", {})
        if (state.get("runtime", {}).get("stop_code") == "review_unavailable"
                and previous.get("claims")):
            return evidence_review.review_resource_requirements(previous["claims"],
                course_mode=True, review_scope="plan", previous=previous, budget=budget,
                work_item_id=work["work_item_id"]), None
    if kind == "section" and has_budget:
        # Resolve the same frozen dependency reader before admitting a new author request.
        inputs = _frozen_prep_inputs(snapshot, work["work_item_id"])
        latest = harness_store.read_latest_checkpoint(work["work_item_id"])
        section_state = effective_prep_state(latest,
            work={**work, "task_id": snapshot["task"]["task_id"]},
            revision=snapshot["revision"], initial_state=inputs["initial_state"])
        if section_state is None:
            return empty, "local_author_request_unavailable"
        allocation = section_state["runtime"]["section_budgets"][inputs["planned"]["id"]]
        spent = sum(float(item.get("active_time_seconds") or 0)
                    for item in snapshot["attempts"]
                    if item["work_item_id"] == work["work_item_id"])
        if (float(allocation["seconds"]) <= spent
                and not section_state["runtime"].get("autonomy")):
            return empty, "local_section_time_exhausted"
    if kind == "final_review" and has_budget:
        inputs = _frozen_prep_inputs(snapshot, work["work_item_id"])
        course = copy.deepcopy(inputs["course"])
        for planned in inputs["plan"]:
            key = f"prep:section:{digest({'section_id': planned['id']})[:24]}"
            item = inputs["by_key"][key]
            _, section = inputs["accepted"](item["work_item_id"], "section")
            course["sections"].append(section)
        from app.services.evidence import material_evidence

        evidence = {item["id"]: item for item in material_evidence(inputs["material"])}
        claims = [claim for section in course["sections"] for claim in publication._section_claims(
            course, section, evidence, planned=next(part for part in inputs["plan"]
                                                  if part["id"] == section["id"]))]
        path = _course_report_path(inputs, course).with_suffix(".checkpoint.json")
        previous = _final_review_previous(inputs, course, path)
        if previous is not None and previous.get("input_hash") == digest(claims) and any(
                item.get("verdict") in {"partial", "unsupported", "uncertain"}
                for item in previous.get("items", [])):
            return empty, None  # Exact diagnosis handback needs no model or local quota.
        required = evidence_review.review_resource_requirements(
            claims, course_mode=True, previous=previous, budget=budget, final=True,
            work_item_id=work["work_item_id"])
        if inputs["learning_goal"]:
            goals = [{"id": "course:goals", "learning_goal": inputs["learning_goal"],
                      "plan": {"sections": inputs["plan"],
                               "learning_goal": inputs["learning_goal"]},
                      "text": json.dumps([{"id": part["id"], "heading": part["heading"],
                          "blocks": [{"id": claim["id"], "text": claim["text"]}
                                     for claim in claims
                                     if claim["id"].rsplit(":", 1)[0] == part["id"]]}
                          for part in course["sections"]], ensure_ascii=False)}]
            previous_goals, _complete = publication._publication_receipt(
                path.with_name(path.name.removesuffix(".checkpoint.json") + ".goals.json"),
                goals, scope="goals")
            followup = evidence_review.review_resource_requirements(
                goals, course_mode=True, review_scope="goals", previous=previous_goals,
                budget=budget, final=True, work_item_id=work["work_item_id"])
            required = {key: value + followup[key] for key, value in required.items()}
        return required, None
    from app.agent.prep import project_harness_author_request

    latest = harness_store.read_latest_checkpoint(work["work_item_id"]) if has_budget else None
    checkpoint = resumed_prep_state(
        effective_prep_state(latest,
            work={**work, "task_id": snapshot["task"]["task_id"]},
            revision=snapshot["revision"]),
        previous_budget_run_id=latest["envelope"]["binding"]["budget_run_id"] if latest else None,
        budget_run_id=snapshot["task"]["active_budget_run"]["budget_run_id"])
    if kind == "plan":
        material, contract, _research = _plan_material(snapshot, work["work_item_id"])
        context = None
        goal = contract.goal
    else:
        inputs = _frozen_prep_inputs(snapshot, work["work_item_id"])
        material, goal = inputs["material"], inputs["learning_goal"]
        context = {"plan": inputs["plan"], "course": inputs["course"],
                   "section_id": inputs["planned"]["id"]}
        checkpoint = checkpoint or effective_prep_state(None,
            work={**work, "task_id": snapshot["task"]["task_id"]},
            revision=snapshot["revision"], initial_state=inputs["initial_state"])
        if checkpoint is None:
            return empty, "local_author_request_unavailable"
        checkpoint = section_revision_checkpoint(
            checkpoint, inputs, {**work, "task_id": snapshot["task"]["task_id"]})
    try:
        shared = snapshot["task"]["active_budget_run"]
        shared_ledger, shared_error = _load_ledger_snapshot(
            settings.data_dir / "harness-ledgers", snapshot["task"]["task_id"],
            shared["budget_run_id"],
            active_time_limit_seconds=shared["active_time_limit_seconds"])
        if shared_error:
            return empty, shared_error
        capacity = shared_capacity(shared_ledger) if (shared_ledger is not None
            and shared_ledger.get("resource_policy")) else None
        projection = project_harness_author_request(
            material, goal, checkpoint=checkpoint, section_context=context, budget=budget,
            shared_resources=capacity,
            shared_remaining_seconds=max(0.0, float(shared["active_time_limit_seconds"])
                - float(shared.get("used", {}).get("active_time_seconds", 0))))
    except ValueError as exc:
        return empty, "prep_projection_error:" + str(exc)
    request = projection["request"]
    work["local_request_hash"] = digest(request)
    work["local_request_reserve"] = projection["reserve"]
    return {**empty, "logical_calls": 1, "attempts": 1,
            "token_units": model_request_units(request)}, None


def _local_prep_resources(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Read the existing Revision budget; do not create a budget, charge, or change policy."""
    scope = (snapshot["task"]["task_id"], snapshot["revision"]["revision_id"])
    path = prep_local_budget_path(scope)
    if cost_control_enabled(snapshot["revision"]["manifest"]):
        return {"fingerprint": file_hash(path), "scope": {"task_id": scope[0],
                "revision_id": scope[1]}, "disabled": True, "authority": "sqlite"}
    policy = snapshot["revision"]["manifest"].get("prep_review_retry_policy")
    try:
        budget = CallBudget(path, harness_scope=scope, review_policy=policy)
        budget.require_review_policy(policy)
        if file_hash(path) != budget.fingerprint:
            raise RecoveryPlanError("Prep local budget changed during inspection")
        resource = {"fingerprint": budget.fingerprint, "scope": {
            "task_id": scope[0], "revision_id": scope[1]},
            "remaining": budget.remaining(), "final_remaining": budget.remaining(final=True),
            "limits": budget.snapshot()["limits"],
            "usage_complete": budget.snapshot()["usage_complete"]}
        resource["review_retry_policy"] = policy
    except (OSError, TypeError, ValueError, RecoveryPlanError):
        resource = {"fingerprint": file_hash(path), "error": "local_budget_integrity_unknown"}
    by_id = {work["work_item_id"]: work for work in snapshot["work_items"]}
    for work in snapshot["work_items"]:
        if (work["kind"] not in {"plan", "section", "final_review"}
                or work["status"] == "accepted"
                or any(by_id.get(key, {}).get("status") != "accepted"
                       for key in work["dependencies"])
                or work.get("checkpoint_reason") and work["status"] not in {
                    "candidate_saved", "awaiting_review"}):
            continue
        error = resource.get("error")
        requirements: dict[str, int] = {}
        try:
            if not error:
                requirements, error = _local_prep_requirements(
                    snapshot, work, has_budget=resource["fingerprint"] != "missing", budget=budget)
                remaining = resource["final_remaining" if work["kind"] == "final_review"
                                     else "remaining"]
                for key, code in (("review_retries", "local_review_retry_exhausted"),
                                  ("logical_calls", "local_logical_calls_exhausted"),
                                  ("attempts", "local_attempts_exhausted"),
                                  ("token_units", "local_token_units_exhausted")):
                    reserved = work.get("local_request_reserve", {}).get(key, 0)
                    if requirements.get(key, 0) > remaining[key] - reserved:
                        error = code
                        break
        except BudgetExceeded as exc:
            error = str(exc)
        except (OSError, KeyError, TypeError):
            error = "local_review_inputs_invalid"
        except ValueError as exc:
            error = "prep_state_invalid:" + str(exc)
        except RecoveryPlanError as exc:
            error = "prep_recovery_invalid:" + str(exc)
        work["local_resources"] = {"required": requirements, "blocking_reason": error,
            "request_hash": work.get("local_request_hash"),
            "reserve": work.get("local_request_reserve", {}), "retry_policy": policy}
    return resource


def _outline_local_resources(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Outline runs do not consume the legacy Prep local budget.

    Keep only the file identity needed by the common recovery CAS check; the
    100/112/4M Prep projection is deliberately not exposed for outline work.
    """
    scope = (snapshot["task"]["task_id"], snapshot["revision"]["revision_id"])
    path = prep_local_budget_path(scope)
    return {
        "fingerprint": file_hash(path),
        "scope": {"task_id": scope[0], "revision_id": scope[1]},
        "disabled": True,
        "reason": "system_outline_uses_shared_harness_budget_only",
    }


def _work_item_decisions(
    work_items: list[dict[str, Any]], *, inspection_reason: str | None,
) -> list[dict[str, Any]]:
    by_id = {str(item.get("work_item_id")): item for item in work_items}
    results: list[dict[str, Any]] = []
    for item in work_items:
        identity = str(item.get("work_item_id", ""))
        source_hashes = {
            "input": item.get("input_fingerprint"),
            "candidate": item.get("candidate_hash"),
            "accepted": item.get("accepted_hash"),
            "gate_report": item.get("gate_report_hash"),
            "review_report": item.get("review_report_hash"),
            "dependencies": digest(item.get("dependencies", [])),
            "checkpoint": checkpoint_source(item.get("checkpoint")),
            "checkpoint_reason": item.get("checkpoint_reason"),
            "inspection_reason": inspection_reason,
            "content_continuation": digest(item.get("content_continuation")),
            "business_continuation": digest(item.get("business_continuation")),
            "research_policy": item.get("research_policy"),
            "research_format_policy": item.get("research_format_policy"),
            "research_format_compatibility": item.get("research_format_compatibility"),
            "research_implementation_compatibility": item.get(
                "research_implementation_compatibility"),
            "plan_policy": item.get("plan_policy"),
            "plan_budget_compatibility": item.get("plan_budget_compatibility"),
            "section_policy": item.get("section_policy"),
            "outline_policy": item.get("outline_policy"),
            "outline_dependency_hash": item.get("outline_dependency_hash"),
            "outline_delivery_hash": item.get("outline_delivery_hash"),
            "outline_request_hash": item.get("outline_request_hash"),
        }
        reason = inspection_reason
        decision = "inspect" if reason else "blocked"
        dependencies = item.get("dependencies")
        if not isinstance(dependencies, list):
            reason = "work_item_dependencies_invalid"
        elif any(
            dependency not in by_id or (by_id[dependency].get("status") != "accepted"
                and item.get("outline_delivered_dependency") != dependency)
            for dependency in dependencies
        ):
            reason = "work_item_dependency_not_accepted"
        elif item.get("artifact_integrity") == "failed":
            reason = "candidate_artifact_integrity_failed"
        elif item.get("status") == "accepted":
            accepted_is_bound = (
                item.get("accepted_ref") == item.get("candidate_ref")
                and item.get("accepted_hash") == item.get("candidate_hash")
                and _safe_hash(item.get("candidate_hash"))
                and item.get("gate_passed") is True
                and item.get("semantic_verdict") == "supported"
                and _safe_hash(item.get("gate_report_hash"))
                and _safe_hash(item.get("review_report_hash"))
            )
            if accepted_is_bound and item.get("artifact_integrity") == "passed":
                decision, reason = "reuse", None
            else:
                decision, reason = "inspect", "accepted_evidence_binding_incomplete"
        elif (item.get("work_key") == "outline_compose"
                and item.get("status") == "awaiting_review"):
            decision, reason = "blocked", "outline_awaiting_independent_review"
        elif item.get("status") in ("candidate_saved", "awaiting_review"):
            if (
                item.get("artifact_integrity") == "passed"
                and _safe_hash(item.get("candidate_hash"))
            ):
                decision, reason = "review_only", "candidate_requires_gate_or_semantic_review"
            else:
                decision, reason = "inspect", "candidate_artifact_unavailable"
        elif item.get("checkpoint_reason"):
            decision, reason = "inspect", item["checkpoint_reason"]
        elif item.get("status") == "needs_revision":
            decision, reason = "revise", "candidate_requires_revision"
        elif item.get("status") in ("pending", "retry_wait"):
            decision, reason = "revise", "work_item_not_yet_accepted"
        elif item.get("status") == "blocked":
            decision, reason = "blocked", "work_item_blocked"
        elif item.get("status") == "invalidated":
            decision, reason = "inspect", "work_item_invalidated"
        elif item.get("status") == "running":
            decision, reason = "inspect", "work_item_owner_unknown"
        else:
            decision, reason = "inspect", "work_item_status_unknown"
        if item.get("domain_unavailable"):
            decision, reason = "blocked", str(
                item.get("domain_block_reason") or "curriculum_stage_not_implemented"
            )
        if item.get("work_key") == "outline_preview":
            # The stable outline preview node represents a human decision,
            # never a model-dispatchable publication stage.
            decision, reason = "blocked", "awaiting_user_confirmation"
        local = item.get("local_resources")
        if (decision in {"revise", "review_only"} and isinstance(local, dict)
                and local.get("blocking_reason")):
            reason = local["blocking_reason"]
            decision = "inspect" if reason == "local_author_request_unavailable" else "blocked"
        if item.get("kind") == "research" and item.get("status") != "accepted":
            from app.core.research_recovery_store import candidate_review_status

            review_status = candidate_review_status(identity)
            if review_status is not None:
                source_hashes["candidate_review_authority"] = review_status["authority_hash"]
                review_status_reason = review_status["reason_code"]
                if decision in {"revise", "review_only"} or reason == "content_no_progress":
                    decision, reason = "blocked", review_status["reason_code"]
            else:
                review_status_reason = None
        else:
            review_status_reason = None
        # Domain stop detail and account admission are separate evidence. Keep
        # the domain decision under its own key; expose only actual resource
        # admission failures as cost reasons.
        continuation = (item.get("content_continuation")
                        or item.get("business_continuation") or {})
        local_resources = item.get("local_resources") or {}
        local_reason = local_resources.get("blocking_reason")
        cost_reason = item.get("cost_reason_code")
        if not cost_reason and _reason_category(local_reason) == "cost/resource":
            cost_reason = local_reason
        if not cost_reason and continuation.get("mode") in {"cost", "resource", "deny"}:
            cost_reason = continuation.get("reason_code")
        results.append({
            "work_item_id": identity,
            "work_key_hash": digest(item.get("work_key")),
            "kind": item.get("kind"),
            "status": item.get("status"),
            "decision": decision,
            "reason_code": reason,
            "reason_category": _reason_category(reason),
            "reason_sources": {
                "checkpoint": item.get("checkpoint_reason"),
                "inspection": inspection_reason,
                "gate": item.get("block_reason"),
                "domain": item.get("domain_block_reason"),
                "content": ((continuation.get("reason_code")
                             if continuation.get("mode") != "cost" else None)
                            or review_status_reason),
                "cost": cost_reason,
                "dependency": ("work_item_dependency_not_accepted"
                               if reason == "work_item_dependency_not_accepted"
                               else item.get("dependency_block_reason")),
                "execution": (local_reason
                              if _reason_category(local_reason) == "execution/protocol"
                              else None),
            },
            "source_hashes": source_hashes,
            "local_resources": local,
        })
    return results


def _plan_digest(payload: dict[str, Any]) -> str:
    stable = copy.deepcopy({key: value for key, value in payload.items() if key != "plan_hash"})
    cost = stable.get("cost")
    if isinstance(cost, dict) and isinstance(cost.get("decision"), dict):
        cost["decision"].pop("evaluated_at", None)
    return digest(stable)


def build_recovery_plan(
    snapshot: dict[str, Any],
    *,
    ledger: dict[str, Any] | None = None,
    ledger_error: str | None = None,
) -> dict[str, Any]:
    """Return a deterministic, side-effect-free plan from a consistent entity snapshot."""
    task = snapshot.get("task")
    revision = snapshot.get("revision")
    work_items = snapshot.get("work_items")
    attempts = snapshot.get("attempts")
    if not all(isinstance(value, dict) for value in (task, revision)) or not all(
        isinstance(value, list) for value in (work_items, attempts)
    ):
        raise RecoveryPlanError("Harness recovery snapshot is incomplete")
    assert isinstance(task, dict) and isinstance(revision, dict)
    assert isinstance(work_items, list) and isinstance(attempts, list)

    task_id = str(task.get("task_id", ""))
    revision_id = str(revision.get("revision_id", ""))
    epoch = task.get("owner_epoch")
    contract_valid = _contract_is_valid(task, revision)
    action_ids = snapshot.get("legacy_action_ids", [])
    binding_ids = snapshot.get("legacy_binding_ids", [])
    legacy_refs = task.get("legacy_refs", [])
    action_id: int | None = None
    action_mapping_invalid = False
    if isinstance(action_ids, list) and action_ids:
        try:
            action_id = int(action_ids[-1])
        except (TypeError, ValueError):
            action_mapping_invalid = True
        if action_id is not None and action_id < 1:
            action_mapping_invalid = True
    elif action_ids:
        action_mapping_invalid = True
    active_budget = task.get("active_budget_run")
    if not isinstance(active_budget, dict):
        active_budget = None
    budget_id = str(active_budget.get("budget_run_id", "")) if active_budget else ""
    budget_limit = active_budget.get("active_time_limit_seconds") if active_budget else None
    budget_used = active_budget.get("used", {}) if active_budget else {}
    db_used = budget_used.get("active_time_seconds", 0) if isinstance(budget_used, dict) else None
    if isinstance(db_used, (int, float)) and not isinstance(db_used, bool):
        valid_db_used = True
        db_used_value = float(db_used)
    else:
        valid_db_used = False
        db_used_value = 0.0
    budget_limit_value = float(budget_limit) if isinstance(budget_limit, int) else 0.0
    ledger_reason: str | None = ledger_error
    try:
        validate_execution_policy(revision.get("manifest", {}).get("execution_policy"))
    except FixedSourcesError as error:
        ledger_reason = ledger_reason or str(error)

    if not task_id or not revision_id or type(epoch) is not int or epoch < 0:
        ledger_reason = ledger_reason or "runtime_identity_incomplete"
    elif task.get("current_revision_id") != revision_id:
        ledger_reason = ledger_reason or "current_revision_mismatch"
    elif revision.get("status") != "current":
        ledger_reason = ledger_reason or "revision_not_current"
    elif not contract_valid:
        ledger_reason = ledger_reason or "approved_contract_or_revision_manifest_invalid"
    elif action_mapping_invalid or (legacy_refs and action_id is None):
        ledger_reason = ledger_reason or "legacy_action_mapping_missing_or_invalid"
    elif task.get("owner_attempt_id") is not None:
        ledger_reason = ledger_reason or "task_has_active_owner"
    elif task.get("status") not in {
        "ready", "running", "blocked", "ready_to_preview", "awaiting_user",
    }:
        ledger_reason = ledger_reason or "task_status_not_resumable"
    elif not isinstance(active_budget, dict) or active_budget.get("status") != "active":
        ledger_reason = ledger_reason or "active_budget_run_missing"
    elif type(budget_limit) is not int or budget_limit <= 0:
        ledger_reason = ledger_reason or "budget_authorization_invalid"
    elif not valid_db_used or not math.isfinite(db_used_value) or db_used_value < 0:
        ledger_reason = ledger_reason or "budget_usage_invalid"

    is_cost = cost_control_enabled(revision.get("manifest", {}))
    legacy_cost_handoff = not is_cost and cost_store.control_active()
    cost_view: dict[str, Any] | None = None
    if is_cost:
        ledger_reason = None if ledger_reason == ledger_error else ledger_reason
        cost_view = cost_store.evaluate_scope("task:" + task_id, task_binding={
            "revision_id": revision_id, "owner_epoch": epoch, "budget_run_id": budget_id,
            **resource_binding()})
    if not is_cost and ledger_reason is None and ledger is None:
        prior_worker_attempts = int(budget_used.get("worker_attempts", 0))
        if prior_worker_attempts or db_used_value > 0:
            ledger_reason = "budget_ledger_missing_after_execution"
    if not is_cost and ledger_reason is None and ledger is not None:
        identity = ledger.get("identity")
        if (
            ledger.get("schema_version") != 1
            or not isinstance(identity, dict)
            or identity.get("task_id") != task_id
            or identity.get("budget_run_id") != budget_id
            or ledger.get("active_time_limit_seconds") != budget_limit
        ):
            ledger_reason = "budget_ledger_identity_or_authorization_mismatch"
        elif ledger.get("status") not in {"active", "exhausted"}:
            ledger_reason = "budget_ledger_not_active"
        elif any(
            attempt.get("status") == "started"
            for attempt in ledger.get("attempts", [])
            if isinstance(attempt, dict)
        ) or any(
            action.get("status") == "started"
            for action in ledger.get("tool_actions", [])
            if isinstance(action, dict)
        ):
            ledger_reason = "ledger_has_unresolved_request_reservation"
        elif any(
            sum(span.get("logical_call_id") == logical.get("id")
                for span in ledger.get("phase_spans", [])) != 1
            for logical in ledger.get("logical_calls", [])
            if logical.get("operation") == "worker_attempt"
        ):
            ledger_reason = "unclosed_worker_phase"
        elif type(ledger.get("active_time_seconds")) not in (int, float) or not math.isfinite(
            float(ledger["active_time_seconds"])
        ):
            ledger_reason = "budget_ledger_usage_invalid"
        elif abs(float(ledger["active_time_seconds"]) - db_used_value) > 0.05:
            ledger_reason = "sqlite_and_file_ledger_usage_mismatch"
        elif ledger.get("status") == "exhausted" and _remaining_from_ledger(ledger) > 0:
            ledger_reason = "budget_ledger_status_mismatch"

    work_decisions = _work_item_decisions(work_items, inspection_reason=ledger_reason)
    db_remaining = max(0.0, budget_limit_value - db_used_value)
    ledger_remaining = (
        _remaining_from_ledger(ledger) if ledger and not ledger_reason else db_remaining
    )
    remaining = min(db_remaining, ledger_remaining)
    task_status = str(task.get("status", "unknown"))
    artifact_type = str(revision.get("manifest", {}).get("artifact_type", "course"))
    outline_decision = snapshot.get("system_outline_decision")
    if artifact_type == "system_outline" and isinstance(outline_decision, dict):
        for item in work_decisions:
            if item.get("work_key_hash") == digest("outline_preview"):
                item["reason_code"] = (
                    "outline_confirmed_handoff_not_implemented"
                    if outline_decision.get("status") == "confirmed"
                    else "outline_requires_revision"
                )
            item["reason_category"] = _reason_category(item["reason_code"])
    outline_preview_waiting = (
        artifact_type == "system_outline"
        and task.get("owner_attempt_id") is None
        and any(
            item.get("work_key") == "outline_review" and item.get("status") == "accepted"
            for item in work_items
        )
        and any(
            item.get("work_key_hash") == digest("outline_preview")
            and item.get("decision") == "blocked"
            and item.get("reason_code") == "awaiting_user_confirmation"
            for item in work_decisions
        )
    )
    allowed_work = [
        item for item in work_decisions
        if item["decision"] in {"revise", "review_only"}
    ]

    if task_status in _TERMINAL_TASK_STATES:
        status, next_action, reason = "blocked", "inspect", "task_terminal"
        work_decisions = [
            {**item, "decision": "blocked", "reason_code": "task_terminal",
             "reason_category": _reason_category("task_terminal")}
            for item in work_decisions
        ]
    elif legacy_cost_handoff and task_status not in {"ready_to_preview", "awaiting_user"}:
        status, next_action, reason = "inspect_required", "inspect", "cost_handoff_required"
        work_decisions = [
            {**item, "decision": "blocked", "reason_code": "cost_handoff_required",
             "reason_category": _reason_category("cost_handoff_required")}
            if item["decision"] in {"revise", "review_only"} else item
            for item in work_decisions
        ]
    elif ledger_reason is not None:
        status, next_action, reason = "inspect_required", "inspect", ledger_reason
    elif (artifact_type == "system_outline" and isinstance(outline_decision, dict)
            and outline_decision.get("status") == "confirmed"):
        status, next_action, reason = (
            "blocked", "inspect", "outline_confirmed_handoff_not_implemented"
        )
    elif task_status in {"ready_to_preview", "awaiting_user"}:
        status, next_action, reason = "awaiting_user", "await_user_confirmation", None
    elif outline_preview_waiting:
        # The final-review graph is complete. The remaining outline preview
        # is a human-only decision boundary, never a generic continuation.
        status, next_action, reason = "awaiting_user", "await_user_confirmation", None
    elif cost_view and cost_view["decision"]["decision"] in {"wait", "deny"}:
        blockers = cost_view["decision"].get("blockers", [])
        cost_reason = next((row.get("reason_code") for row in blockers
                            if row.get("reason_code")), "cost_permission_required")
        status, next_action, reason = "blocked", "inspect", cost_reason
        work_decisions = [
            ({**item, "decision": "blocked", "reason_code": cost_reason,
              "reason_category": _reason_category(cost_reason),
              "reason_sources": {**item["reason_sources"], "cost": cost_reason}}
             if item["decision"] in {"revise", "review_only"} else item)
            for item in work_decisions
        ]
    elif not is_cost and remaining <= 0:
        status, next_action, reason = "budget_exhausted", "new_budget_required", "budget_exhausted"
        work_decisions = [
            {**item, "decision": "blocked", "reason_code": "budget_exhausted",
             "reason_category": _reason_category("budget_exhausted")}
            if item["decision"] in {"revise", "review_only"} else item
            for item in work_decisions
        ]
    elif not work_items:
        status, next_action, reason = "inspect_required", "inspect", "revision_has_no_work_items"
    elif allowed_work:
        status, next_action, reason = "ready_to_continue", "continue", None
    elif all(item["decision"] == "reuse" for item in work_decisions):
        status, next_action, reason = "ready_to_preview", "await_user_confirmation", None
    else:
        local_reason = next((item["reason_code"] for item in work_decisions
                             if str(item.get("reason_code", "")).startswith("local_")), None)
        status, next_action = "blocked", "inspect"
        reason = local_reason or next((
            item["reason_code"] for item in work_decisions
            if item.get("decision") in {"blocked", "inspect"}
            and item.get("reason_code")
            and item.get("reason_code") != "work_item_dependency_not_accepted"
        ), None) or next((item["reason_code"] for item in work_decisions
                          if item.get("decision") in {"blocked", "inspect"}
                          and item.get("reason_code")), None) or "no_dispatchable_work_item"
    # Keep category paired with the final public reason after top-level status
    # precedence has rewritten individual work decisions.
    for item in work_decisions:
        item["reason_category"] = _reason_category(item.get("reason_code"))

    payload = {
        "schema_version": 1,
        **(resource_binding() if is_cost else {}),
        "cost": cost_view,
        "task_id": task_id,
        "task_status": task_status,
        "revision_id": revision_id,
        "active_revision_id": task.get("active_revision_id"),
        "contract_hash": task.get("contract_hash"),
        "expected_owner_epoch": epoch,
        "legacy_action_id": action_id,
        "legacy_binding_id": binding_ids[-1] if isinstance(binding_ids, list) and binding_ids
        else None,
        "budget_run_id": budget_id or None,
        "budget_time_limit_seconds": budget_limit,
        "budget_time_used_seconds": db_used,
        "remaining_active_seconds": round(remaining, 6),
        "local_budget": snapshot.get("local_budget"),
        "status": status,
        "next_action": next_action,
        "reason_code": reason,
        "reason_category": _reason_category(reason),
        "work_items": work_decisions,
        "attempts": [
            {
                "attempt_id": item.get("attempt_id"),
                "work_item_id": item.get("work_item_id"),
                "status": item.get("status"),
                "owner_epoch": item.get("owner_epoch"),
                "action_id": item.get("action_id"),
                "usage_complete": item.get("usage_complete"),
                "active_time_seconds": item.get("active_time_seconds"),
            }
            for item in attempts
        ],
        "snapshot_hash": digest({
            "task": {
                "task_id": task_id,
                "status": task_status,
                "current_revision_id": task.get("current_revision_id"),
                "contract_hash": task.get("contract_hash"),
                "owner_epoch": epoch,
                "owner_attempt_id": task.get("owner_attempt_id"),
                "usage": task.get("usage"),
            },
            "revision": {
                "revision_id": revision_id,
                "manifest_hash": revision.get("manifest_hash"),
                "resource_execution_policy": revision.get("resource_execution_policy"),
                "status": revision.get("status"),
            },
            "active_revision_id": task.get("active_revision_id"),
            "system_outline_decision": outline_decision,
            "work_items": work_decisions,
            "budget_run_id": budget_id,
            "budget_status": active_budget.get("status") if active_budget else None,
            "budget_authorization_hash": (
                active_budget.get("authorization_hash") if active_budget else None
            ),
            "budget_limit": budget_limit,
            "budget_used": db_used,
            "ledger_hash": digest(ledger) if ledger and not is_cost else None,
            "local_budget": snapshot.get("local_budget"),
            "ledger_error": ledger_reason,
            "legacy_action_ids": action_ids,
            "legacy_binding_ids": binding_ids,
            "attempts": [
                {
                    "attempt_id": item.get("attempt_id"),
                    "status": item.get("status"),
                    "owner_epoch": item.get("owner_epoch"),
                    "action_id": item.get("action_id"),
                    "usage_complete": item.get("usage_complete"),
                    "active_time_seconds": item.get("active_time_seconds"),
                }
                for item in attempts
            ],
        }),
    }
    return {**payload, "plan_hash": _plan_digest(payload)}


def recovery_plan_from_snapshot(
    snapshot: dict[str, Any], *, ledger_root: Path | None = None,
) -> dict[str, Any]:
    """Project one caller-owned snapshot under that exact revision's policy."""
    task, revision = snapshot["task"], snapshot["revision"]
    if (task["current_revision_id"] != revision["revision_id"]
            or task["task_id"] != revision["task_id"]):
        raise RecoveryPlanError("Recovery snapshot revision identity changed")
    with manifest_policy(revision["manifest"], revision.get("resource_execution_policy")):
        snapshot = enrich_plan_snapshot(enrich_research_snapshot(snapshot))
        snapshot["local_budget"] = (
            _outline_local_resources(snapshot)
            if revision["manifest"].get("artifact_type") == "system_outline"
            else _local_prep_resources(snapshot)
        )
        budget = snapshot["task"].get("active_budget_run")
        ledger: dict[str, Any] | None = None
        ledger_error: str | None = None
        if isinstance(budget, dict) and not cost_control_enabled(revision["manifest"]):
            limit = budget.get("active_time_limit_seconds")
            if type(limit) is int:
                root = ledger_root or (settings.data_dir / "harness-ledgers")
                ledger, ledger_error = _load_ledger_snapshot(
                    root,
                    task["task_id"],
                    str(budget.get("budget_run_id", "")),
                    active_time_limit_seconds=limit,
                )
        return build_recovery_plan(snapshot, ledger=ledger, ledger_error=ledger_error)


@task_policy
def preview_recovery_plan(
    task_id: str, *, ledger_root: Path | None = None,
) -> dict[str, Any]:
    """Load read-only entity/ledger snapshots; this function never claims or writes."""
    return recovery_plan_from_snapshot(
        harness_store.get_runtime_snapshot(task_id), ledger_root=ledger_root)


class HarnessExecution:
    """One explicitly claimed worker Attempt running inside the shared H3 context."""

    def __init__(
        self,
        *,
        attempt: dict[str, Any],
        owner_token: str,
        ledger: HarnessLedger,
        identity: HarnessExecutionIdentity,
        active_time_before: float,
        work_plan: dict[str, Any],
    ) -> None:
        self.attempt = attempt
        self._owner_token = owner_token
        self.ledger = ledger
        self.identity = identity
        self._active_time_before = active_time_before
        self._work_plan = copy.deepcopy(work_plan)
        self._research_started = False
        self._requested_outcome: str | None = None
        self._plan_started = False
        self._section_started = False
        self._final_started = False
        self._terminal: dict[str, Any] | None = None
        self._settled: dict[str, Any] | None = None
        self._stack: ExitStack | None = None

    @property
    def work_plan(self) -> dict[str, Any]:
        """Return the immutable dispatch decision captured before this claim."""
        return copy.deepcopy(self._work_plan)

    @property
    def owner_token(self) -> str:
        """The process-local capability needed by the stage's submit helpers."""
        return self._owner_token

    @property
    def settlement(self) -> dict[str, Any] | None:
        """Return the persisted terminal state once this worker boundary has closed."""
        return None if self._settled is None else dict(self._settled)

    def __enter__(self) -> HarnessExecution:
        self._stack = ExitStack()
        try:
            revision = harness_store.get_current_revision(self.identity.task_id)
            if revision["revision_id"] != self.identity.revision_id:
                raise RecoveryPlanError("Prep review policy Revision changed after claim")
            from app.core import cost_legacy

            cost_legacy.require_binding(revision, self.identity.safe_record())
            self._stack.enter_context(manifest_policy(
                revision["manifest"], revision.get("resource_execution_policy")))
            policy = revision["manifest"].get("prep_review_retry_policy")
            if (revision["manifest"].get("artifact_type") != "system_outline"
                    and not cost_control_enabled(revision["manifest"])
                    and self.attempt.get("work_item_kind") in {"plan", "section", "final_review"}
                    and (self._work_plan.get("local_resources") or {}).get("retry_policy")
                    != policy):
                raise RecoveryPlanError("Prep review policy changed after claim")
            self._stack.enter_context(
                harness_budget_context(self.ledger, identity=self.identity,
                    prep_review_policy=revision["manifest"].get("prep_review_retry_policy"),
                    model_policy=revision["manifest"].get("model_policy"))
            )
            self._stack.enter_context(source_access(
                validate_execution_policy(revision["manifest"].get("execution_policy"))))
            self._stack.enter_context(active_span(
                stage=str(self.attempt.get("work_item_kind", "runtime")),
                operation="worker_attempt",
            ))
        except BaseException as error:
            self._stack.close()
            self._stack = None
            outcome = "blocked" if type(error).__name__ in {
                "BudgetExceeded", "DeadlineExceeded", "CheckpointCommitError", "CostControlStop",
            } else "failed"
            self._settled = self._settle(
                outcome, {"error_type": type(error).__name__, **(
                    {"cost_decision": error.decision.model_dump(mode="json")}
                    if isinstance(error, cost_runtime.CostControlStop) else {})}
            )
            raise
        return self

    def complete(
        self,
        outcome: Literal["succeeded", "failed", "blocked", "cancelled"] = "succeeded",
        *,
        terminal: dict[str, Any] | None = None,
    ) -> None:
        """Request settlement after caller has saved/accepted any candidate."""
        if self._stack is None or self._settled is not None:
            raise RuntimeError("Harness Attempt is not active")
        if outcome not in {"succeeded", "failed", "blocked", "cancelled"}:
            raise ValueError("unsupported Harness worker outcome")
        safe_terminal = dict(terminal or {})
        decision = safe_terminal.pop("cost_decision", None)
        if decision is not None:
            from app.schemas.cost import CostDecision

            decision = CostDecision.model_validate(decision).model_dump(mode="json")
        allowed = {"reason_code", "stage_code", "error_type", "stop_code"}
        if set(safe_terminal) - allowed or any(
            not isinstance(value, str) or len(value) > 120
            for value in safe_terminal.values()
        ):
            raise ValueError("terminal metadata contains unsupported or unsafe fields")
        self._requested_outcome = outcome
        self._terminal = safe_terminal | ({"cost_decision": decision} if decision else {})

    def __exit__(
        self, exc_type: Any, exc: BaseException | None, tb: Any,
    ) -> Literal[False]:
        assert self._stack is not None
        span_error: BaseException | None = None
        try:
            self._stack.__exit__(exc_type, exc, tb)
        except BaseException as error:
            span_error = error
        self._stack = None
        raised = exc or span_error
        terminal: dict[str, Any] | None
        if raised is not None:
            outcome = "blocked" if type(raised).__name__ in {
                "BudgetExceeded", "DeadlineExceeded", "CheckpointCommitError", "CostControlStop",
            } else "failed"
            terminal = {"error_type": type(raised).__name__, **(
                {"cost_decision": raised.decision.model_dump(mode="json")}
                if isinstance(raised, cost_runtime.CostControlStop) else {})}
        else:
            outcome = self._requested_outcome or "interrupted"
            terminal = self._terminal or (
                {"stop_code": "attempt_context_exited_without_completion"}
                if self._requested_outcome is None else None
            )
        self._settled = self._settle(outcome, terminal)
        if span_error is not None and exc is None:
            raise span_error
        return False

    def _settle(self, outcome: str, terminal: dict[str, Any] | None) -> dict[str, Any]:
        snapshot = self.ledger.snapshot()
        attempt_id = self.identity.attempt_id
        logicals = [
            item for item in snapshot["logical_calls"]
            if item.get("execution", {}).get("worker_attempt_id") == attempt_id
        ]
        attempts = [
            item for item in snapshot["attempts"]
            if item.get("execution", {}).get("worker_attempt_id") == attempt_id
        ]
        model_attempts = [item for item in attempts if item.get("kind") == "model"]
        usage_complete = all(bool(item.get("usage_complete")) for item in model_attempts)
        usage: dict[str, Any] = {
            key: (
                sum(int(item["usage"][key]) for item in model_attempts)
                if usage_complete else None
            )
            for key in _USAGE_KEYS
        }
        usage.update({
            "logical_calls": len(logicals),
            "request_attempts": len(attempts),
            "model_request_attempts": len(model_attempts),
            "tool_request_attempts": sum(item.get("kind") != "model" for item in attempts),
            "ledger_position": {"sha256": self.ledger.fingerprint,
                "model_request_attempts": sum(
                    item.get("kind") == "model" for item in snapshot["attempts"]),
                "request_attempts": len(snapshot["attempts"]),
                "active_time_seconds": snapshot["active_time_seconds"]},
        })
        active_seconds = max(
            0.0,
            float(snapshot.get("active_time_seconds", 0)) - self._active_time_before,
        )
        revision = harness_store.get_current_revision(self.identity.task_id)
        if cost_control_enabled(revision["manifest"]):
            measured = cost_store.attempt_usage(self.identity.safe_record())
            active_seconds, usage, usage_complete = (measured["active_time_seconds"],
                measured["usage"], measured["usage_complete"])
        work = harness_store.get_work_item(self.identity.work_item_id)
        local_revision = (
            outcome == "blocked" and terminal is not None
            and terminal.get("reason_code") in {"section_content_rejected", "section_gate_failed"}
            and work["kind"] == "section" and work["status"] == "needs_revision"
            and ((work.get("gate_passed") is True
                  and terminal.get("reason_code") == "section_content_rejected")
                 or (work.get("gate_passed") is False
                     and terminal.get("reason_code") == "section_gate_failed"))
            and _safe_hash(work.get("review_report_hash"))
        )
        final_handback = (
            outcome == "blocked" and terminal is not None
            and terminal.get("reason_code") == "final_section_revision_required"
            and work["kind"] == "final_review"
            and any(item["work_item_id"] in work["dependencies"]
                    and item["status"] == "needs_revision"
                    and item.get("block_reason") == "final_section_content_rejected"
                    for item in harness_store.get_runtime_snapshot(
                        self.identity.task_id)["work_items"])
        )
        plan_handback = (outcome == "blocked" and terminal is not None
            and terminal.get("reason_code") == "accepted_plan_revision_required"
            and any(item["kind"] == "plan" and item["status"] == "needs_revision"
                    for item in harness_store.get_runtime_snapshot(
                        self.identity.task_id)["work_items"]))
        outline_handback = (outcome == "blocked" and terminal is not None
            and terminal.get("reason_code") == "outline_named_revision_required"
            and work["work_key"] == "outline_review")
        if (not cost_control_enabled(revision["manifest"])
                and snapshot.get("resource_policy", {}).get("version") == "hy4-autonomy-v1"
                and (local_revision or final_handback or plan_handback)):
            pending = enrich_plan_snapshot(enrich_research_snapshot(
                harness_store.get_runtime_snapshot(self.identity.task_id)))
            # The current span is closed but not settled in SQLite yet. Use its
            # measured charge in this private projection, never write usage twice.
            for row in pending["attempts"]:
                if row["attempt_id"] == attempt_id:
                    row["active_time_seconds"] = active_seconds
            _local_prep_resources(pending)
            choices = _work_item_decisions(pending["work_items"], inspection_reason=None)
            if not any(row["decision"] in {"revise", "review_only"} for row in choices):
                local_revision = final_handback = plan_handback = False
                reason = next((row["reason_code"] for row in choices
                    if row["work_item_id"] == self.identity.work_item_id), "") or ""
                category = _reason_category(reason)
                stop_code = {
                    "content": "content_no_progress",
                    "cost/resource": "continuation_resources_insufficient",
                    "gate/dependency": "gate_dependency_blocked",
                    "execution/protocol": "execution_protocol_blocked",
                }.get(category or "execution/protocol", "execution_protocol_blocked")
                terminal = {**(terminal or {}),
                            "reason_code": reason or "autonomy_no_dispatchable_work",
                            "stop_code": stop_code}
        return harness_store.finish_attempt(
            attempt_id=attempt_id,
            owner_token=self._owner_token,
            outcome=outcome,
            active_time_seconds=active_seconds,
            usage=usage,
            usage_complete=usage_complete,
            terminal=terminal,
            next_task_status=("running" if local_revision or final_handback or plan_handback
                              or outline_handback
                              else None),
        )


@task_policy
def start_planned_attempt(
    plan: dict[str, Any],
    work_item_id: str,
    *,
    idempotency_key: str,
    owner_token: str | None = None,
    trace_run_id: str | None = None,
    pid: int | None = None,
    ledger_root: Path | None = None,
    defer_pid_registration: bool = False,
) -> HarnessExecution | ExistingAttempt:
    """Recheck a read-only plan, CAS-claim exactly one item, then bind its shared ledger."""
    for value, label in ((idempotency_key, "idempotency_key"), (work_item_id, "work_item_id")):
        if not isinstance(value, str) or not value.strip():
            raise RecoveryPlanError(f"{label} must not be empty")
    task_id = str(plan.get("task_id", ""))
    if not task_id:
        raise RecoveryPlanError("recovery plan has no Task identity")

    supplied_plan_hash = plan.get("plan_hash")
    if not _safe_hash(supplied_plan_hash):
        raise RecoveryPlanError("recovery plan hash is missing or invalid")
    claim_key = _attempt_idempotency_key(
        task_id=task_id,
        work_item_id=work_item_id,
        recovery_plan_hash=str(supplied_plan_hash),
        request_key=idempotency_key,
    )
    prior = harness_store.get_attempt_by_idempotency_key(task_id, claim_key)
    if prior is not None:
        same_request = (
            prior.get("work_item_id") == work_item_id
            and prior.get("revision_id") == plan.get("revision_id")
            and prior.get("budget_run_id") == plan.get("budget_run_id")
            and prior.get("action_id") == plan.get("legacy_action_id")
            and prior.get("owner_epoch") == int(plan.get("expected_owner_epoch", -1)) + 1
            and prior.get("trace_run_id") == trace_run_id
        )
        if not same_request:
            raise harness_store.HarnessConflict(
                "Attempt idempotency key was reused with different recovery input"
            )
        from app.core import cost_legacy

        cost_legacy.require_replay_binding(prior["attempt_id"], plan)
        return ExistingAttempt(prior)

    fresh = preview_recovery_plan(task_id, ledger_root=ledger_root)
    if fresh.get("plan_hash") != plan.get("plan_hash"):
        raise RecoveryPlanError("recovery plan is stale; refresh before dispatch")
    if fresh.get("status") != "ready_to_continue" or fresh.get("next_action") != "continue":
        raise RecoveryPlanError(
            f"recovery plan does not authorize continuation: {fresh.get('reason_code')}")
    work_plan = next(
        (item for item in fresh["work_items"] if item["work_item_id"] == work_item_id), None
    )
    if work_plan is None or work_plan["decision"] not in {"revise", "review_only"}:
        reason = work_plan.get("reason_code") if work_plan else "work_item_missing"
        raise RecoveryPlanError(f"selected WorkItem is not dispatchable: {reason}")
    snapshot = harness_store.get_runtime_snapshot(task_id)
    task = snapshot["task"]
    budget = task["active_budget_run"]
    item = next(item for item in snapshot["work_items"] if item["work_item_id"] == work_item_id)
    assert isinstance(budget, dict)
    root = _execution_ledger_root(snapshot["revision"], ledger_root)
    path = _safe_ledger_path(root, task_id, str(budget["budget_run_id"]))
    ledger = HarnessLedger(
        path,
        task_id=task_id,
        budget_run_id=str(budget["budget_run_id"]),
        revision_id=str(fresh["revision_id"]),
        work_item_id=work_item_id,
        active_time_limit_seconds=int(budget["active_time_limit_seconds"]),
    )
    if ledger.data.get("active_time_limit_seconds") != budget["active_time_limit_seconds"]:
        raise RecoveryPlanError("shared ledger authorization does not match active BudgetRun")
    active_time_before = float(ledger.data.get("active_time_seconds", 0))
    token = owner_token or secrets.token_hex(32)
    local_path = prep_local_budget_path((task_id, str(fresh["revision_id"])))
    local_lock = artifact_lock(local_path) if item["kind"] in {
        "plan", "section", "final_review"} else nullcontext()
    with local_lock:
        if file_hash(local_path) != fresh["local_budget"]["fingerprint"]:
            raise RecoveryPlanError("local budget changed; recovery plan is stale")
        attempt = harness_store.claim_attempt(
            task_id=task_id,
            work_item_id=work_item_id,
            budget_run_id=str(budget["budget_run_id"]),
            expected_owner_epoch=int(fresh["expected_owner_epoch"]),
            owner_token=token,
            idempotency_key=claim_key,
            action_id=(
                int(fresh["legacy_action_id"])
                if fresh.get("legacy_action_id") is not None else None
            ),
            trace_run_id=trace_run_id,
            pid=None if defer_pid_registration else (pid if pid is not None else os.getpid()),
            allow_blocked=task.get("status") == "blocked",
            resource_policy_hash=fresh.get("resource_policy_hash"),
            cost_policy_handoff_hash=fresh.get("cost_policy_handoff_hash"),
        )
    if not attempt.get("created"):
        return ExistingAttempt(attempt)

    identity = HarnessExecutionIdentity(
        task_id=task_id,
        revision_id=str(fresh["revision_id"]),
        work_item_id=work_item_id,
        budget_run_id=str(budget["budget_run_id"]),
        attempt_id=str(attempt["attempt_id"]),
        owner_epoch=int(attempt["owner_epoch"]),
        action_id=(
            int(fresh["legacy_action_id"])
            if fresh.get("legacy_action_id") is not None else None
        ),
        trace_run_id=trace_run_id,
        recovery_plan_hash=str(fresh["plan_hash"]),
        resource_policy_hash=fresh.get("resource_policy_hash"),
        cost_policy_handoff_hash=fresh.get("cost_policy_handoff_hash"),
    )
    ledger_attempt = attempt
    ledger_attempt["work_item_kind"] = item["kind"]
    return HarnessExecution(
        attempt=ledger_attempt,
        owner_token=token,
        ledger=ledger,
        identity=identity,
        active_time_before=active_time_before,
        work_plan=work_plan,
    )


@task_policy
def attach_harness_execution(
    payload: dict[str, Any], *, pid: int, ledger_root: Path,
) -> HarnessExecution:
    """Attach the parent's exact claim after its one-time PID registration."""
    if payload.get("schema_version") != 1 or set(payload) != {
        "schema_version", "attempt_id", "owner_token", "plan", "research_inputs",
    }:
        raise RecoveryPlanError("Unsupported Harness handoff payload")
    plan = payload["plan"]
    if (not isinstance(plan, dict) or plan.get("plan_hash")
            != _plan_digest(plan)):
        raise RecoveryPlanError("Handoff recovery plan fingerprint changed")
    attempt = harness_store.require_attached_attempt(
        attempt_id=payload["attempt_id"], owner_token=payload["owner_token"], pid=pid)
    snapshot = enrich_plan_snapshot(enrich_research_snapshot(
        harness_store.get_runtime_snapshot(attempt["task_id"])))
    from app.core import cost_legacy

    cost_legacy.require_binding(snapshot["revision"], plan)
    cost_legacy.require_replay_binding(attempt["attempt_id"], plan)
    task = snapshot["task"]
    budget = task["active_budget_run"]
    if (not _contract_is_valid(task, snapshot["revision"])
            or attempt["task_id"] != plan.get("task_id")
            or attempt["revision_id"] != plan.get("revision_id")
            or attempt["budget_run_id"] != plan.get("budget_run_id")
            or attempt["owner_epoch"] != plan.get("expected_owner_epoch", -2) + 1
            or not isinstance(budget, dict) or budget["status"] != "active"
            or budget["active_time_limit_seconds"] != plan.get("budget_time_limit_seconds")
            or budget["used"].get("active_time_seconds", 0)
            != plan.get("budget_time_used_seconds")):
        raise RecoveryPlanError("Handoff identity, approval or resource state changed")
    local_path = prep_local_budget_path((attempt["task_id"], attempt["revision_id"]))
    if file_hash(local_path) != (plan.get("local_budget") or {}).get("fingerprint"):
        raise RecoveryPlanError("Handoff local budget state changed")
    original = {item["work_item_id"]: item for item in plan["work_items"]}
    if snapshot["revision"]["manifest"].get("artifact_type") == "system_outline":
        _outline_local_resources(snapshot)
    else:
        _local_prep_resources(snapshot)
    attached_work = next(item for item in snapshot["work_items"]
                         if item["work_item_id"] == attempt["work_item_id"])
    if (attached_work.get("local_resources")
            != original[attempt["work_item_id"]].get("local_resources")):
        raise RecoveryPlanError("Handoff next request or local resources changed")
    current = _work_item_decisions(snapshot["work_items"], inspection_reason=None)
    if (set(original) != {item["work_item_id"] for item in current}
            or any(item["source_hashes"] != original[item["work_item_id"]]["source_hashes"]
                   for item in current)):
        raise RecoveryPlanError("Handoff frozen inputs or candidate bytes changed")
    work_plan = original.get(attempt["work_item_id"])
    if work_plan is None or work_plan["decision"] not in {"revise", "review_only"}:
        raise RecoveryPlanError("Handoff WorkItem was not authorized for execution")
    ledger = HarnessLedger(
        _safe_ledger_path(_execution_ledger_root(snapshot["revision"], ledger_root),
                          attempt["task_id"], attempt["budget_run_id"]),
        task_id=attempt["task_id"], budget_run_id=attempt["budget_run_id"],
        revision_id=attempt["revision_id"], work_item_id=attempt["work_item_id"],
        active_time_limit_seconds=budget["active_time_limit_seconds"])
    if not cost_control_enabled(snapshot["revision"]["manifest"]) and (
        ledger.data["active_time_seconds"] != plan["budget_time_used_seconds"]
        or any(
            item.get("status") == "started"
            for collection in (ledger.data["attempts"], ledger.data["tool_actions"])
            for item in collection
        )
    ):
        raise RecoveryPlanError("Handoff shared ledger has unresolved or changed usage")
    identity = HarnessExecutionIdentity(
        task_id=attempt["task_id"], revision_id=attempt["revision_id"],
        work_item_id=attempt["work_item_id"], budget_run_id=attempt["budget_run_id"],
        attempt_id=attempt["attempt_id"], owner_epoch=attempt["owner_epoch"],
        action_id=attempt["action_id"], trace_run_id=attempt["trace_run_id"],
        recovery_plan_hash=plan["plan_hash"],
        resource_policy_hash=plan.get("resource_policy_hash"),
        cost_policy_handoff_hash=plan.get("cost_policy_handoff_hash"))
    attempt["work_item_kind"] = work_plan["kind"]
    return HarnessExecution(attempt=attempt, owner_token=payload["owner_token"], ledger=ledger,
        identity=identity, active_time_before=float(ledger.data["active_time_seconds"]),
        work_plan=work_plan)


def _archive_curriculum_success(execution: HarnessExecution, outcome: str | None) -> None:
    if outcome != "succeeded":
        return
    revision = harness_store.get_current_revision(execution.identity.task_id)
    if revision["manifest"].get("artifact_type") != "system_outline":
        return
    from app.services.curriculum_learning import archive_outline_success, archive_settled_success

    try:
        work = harness_store.get_work_item(execution.identity.work_item_id)
        if work["work_key"] == "curriculum_research":
            archive_settled_success(execution.identity.task_id, execution.identity.attempt_id)
        else:
            archive_outline_success(execution.identity.task_id, execution.identity.attempt_id)
    except Exception as exc:
        print(f"O2.1成功归档失败，已结算结果不变：{type(exc).__name__}: {exc}", flush=True)


def _run_outline_stage(execution: HarnessExecution) -> WorkItemResult:
    work = harness_store.get_work_item(execution.identity.work_item_id)
    if work["work_key"] not in {"outline_compose", "outline_review"}:
        raise RecoveryPlanError("system outline preview requires an explicit user decision")
    from app.agent.system_outline import compose, review
    from app.core import harness_outline_store
    from app.core.artifacts import atomic_json
    from app.core.deadline import DeadlineExceeded
    from app.core.llm import describe_call_error
    from app.services.curriculum_learning import finish
    from app.services.system_outline import OutlineCheckpoint

    if work["work_key"] == "outline_compose" and work["status"] == "candidate_saved":
        receipt = harness_outline_store.deliver(attempt_id=execution.identity.attempt_id,
                                                owner_token=execution.owner_token)
        return WorkItemResult(value=receipt,
            terminal={"stage_code": "outline_delivery_resumed_without_model"})
    cp = OutlineCheckpoint(execution.identity, execution.owner_token, execution.work_plan)
    try:
        if harness_store.get_work_item(execution.identity.work_item_id)["status"] == "running":
            cp.persist()
        if cp.role == "outline_compose":
            state = compose(cp)
            artifact = {"artifact_type": "system_outline", "outline": state["outline"],
                        "outline_hash": state["outline_hash"], "inputs": cp.inputs}
            reference = _attempt_artifact_ref(execution.identity)
            path = _safe_artifact_path(harness_store._ARTIFACT_ROOT, reference)
            atomic_json(path, artifact, expected_hash="missing", before_commit=cp.guard)
            harness_store.save_candidate(attempt_id=execution.identity.attempt_id,
                owner_token=execution.owner_token, artifact_ref=reference,
                artifact_hash=file_hash(path))
            receipt = harness_outline_store.deliver(attempt_id=execution.identity.attempt_id,
                                                    owner_token=execution.owner_token)
            return WorkItemResult(value=receipt,
                terminal={"stage_code": "outline_delivered_for_review"})
        if cp.role != "outline_review":
            raise RecoveryPlanError("outline preview/confirmation is not implemented in this slice")
        producer, artifact = harness_outline_store.read_inputs(
            attempt_id=execution.identity.attempt_id, owner_token=execution.owner_token)
        report = review(cp, artifact, producer["candidate_hash"])
        reference = _attempt_artifact_ref(execution.identity)
        path = _safe_artifact_path(harness_store._ARTIFACT_ROOT, reference)
        atomic_json(path, report, expected_hash="missing", before_commit=cp.guard)
        if cp.state["findings"]:
            finish(cp, outcome="blocked", failure_code="content_needs_revision", admission={
                "candidate_hash": producer["candidate_hash"], "report_hash": file_hash(path),
                "findings": cp.state["findings"]})
        result = harness_outline_store.complete_review(attempt_id=execution.identity.attempt_id,
            owner_token=execution.owner_token, expected_candidate_hash=producer["candidate_hash"],
            report_ref=reference, report_hash=file_hash(path))
        if result["passed"]:
            return WorkItemResult(value=result, terminal={"stage_code": "outline_review_passed"})
        latest = cp.state["issue_progress"][-1]
        no_progress = latest["no_progress"] >= 2 or bool(latest["recurred"] or latest["regressed"])
        return WorkItemResult(value=result, outcome="blocked", terminal={
            "reason_code": "no_progress" if no_progress else "outline_named_revision_required",
            "stop_code": "no_progress" if no_progress else "content_needs_revision"})
    except Exception as exc:
        diagnostic = describe_call_error(exc)
        reason = ("shared_resource_exhausted" if isinstance(exc, BudgetExceeded) else
            "upstream_unavailable" if diagnostic or isinstance(exc, DeadlineExceeded) else
            "no_progress" if "no_progress:" in str(exc) else
            "local_resource_exhausted" if "local_resource_exhausted:" in str(exc) else
            "review_incomplete" if "review_incomplete:" in str(exc) else "tool_protocol_error")
        cp.state["issues"].append(reason + ":" + str(exc)[:2000])
        if harness_store.get_work_item(execution.identity.work_item_id)["status"] == "running":
            cp.persist()
        try:
            finish(cp, outcome="blocked", failure_code=reason, admission={"error": str(exc)[:2000]},
                   allow_model=reason not in {"upstream_unavailable", "shared_resource_exhausted"})
        except Exception as archive_error:
            print(f"大纲复盘失败，原业务停止保留：{type(archive_error).__name__}", flush=True)
        return WorkItemResult(value={"issues": cp.state["issues"]}, outcome="blocked",
            terminal={"reason_code": reason, "stop_code": reason, "error_type": type(exc).__name__})


def _execute_harness_step(
    execution: HarnessExecution, research_inputs: dict[str, Any] | None,
) -> dict[str, Any]:
    """Execute the claimed kind; all Agent policies stay in their own loops."""
    kind = execution.attempt["work_item_kind"]
    workers = {"plan": run_plan_work_item, "section": run_section_work_item,
               "final_review": run_final_review_work_item,
               "publication_preview": run_publication_preview_work_item}
    with execution:
        revision = harness_store.get_current_revision(execution.identity.task_id)
        if revision["manifest"].get("artifact_type") == "system_outline" and kind != "research":
            result = _run_outline_stage(execution)
        elif kind == "research":
            inputs = research_inputs
            if not isinstance(inputs, dict) or set(inputs) != {"topic", "subtopic", "context"}:
                raise RecoveryPlanError("Research handoff requires explicit scoped inputs")
            result = run_research_work_item(execution, execution.owner_token,
                topic=inputs["topic"], subtopic=inputs["subtopic"], context=inputs["context"])
        else:
            worker = workers.get(kind)
            if worker is None:
                raise RecoveryPlanError("No independent loop for the claimed WorkItem")
            result = worker(execution, execution.owner_token)
        execution.complete(result.outcome, terminal=result.terminal)
    settled = execution.settlement
    if settled is None:
        raise RecoveryPlanError("Worker exited without persisting its Attempt outcome")
    _archive_curriculum_success(execution, settled.get("status"))
    return settled


@task_policy
def run_attached_harness_step(payload: dict[str, Any], *, ledger_root: Path) -> dict[str, Any]:
    """Execute one finite kind branch using the existing independent loops."""
    execution = attach_harness_execution(payload, pid=os.getpid(), ledger_root=ledger_root)
    return _execute_harness_step(execution, payload["research_inputs"])


@task_policy
def run_attached_harness_chain(payload: dict[str, Any], *, ledger_root: Path) -> dict[str, Any]:
    """Advance the deterministic DAG until preview or a global stop, never retry a stop."""
    execution = attach_harness_execution(payload, pid=os.getpid(), ledger_root=ledger_root)
    task_id = execution.identity.task_id
    first_attempt_id = execution.identity.attempt_id
    revision_id = execution.identity.revision_id
    budget_run_id = execution.identity.budget_run_id
    while True:
        settled = _execute_harness_step(execution, payload["research_inputs"])
        task = harness_store.get_task(task_id)
        # A content rejection may explicitly leave Task running so other first
        # drafts can proceed. Any global stop requires a new human operation.
        if (task["status"] != "running" or task.get("owner_attempt_id") is not None
                or task["current_revision_id"] != revision_id
                or not isinstance(task.get("active_budget_run"), dict)
                or task["active_budget_run"]["budget_run_id"] != budget_run_id):
            return settled
        plan = preview_recovery_plan(task_id, ledger_root=ledger_root)
        if (plan["status"] != "ready_to_continue" or plan["next_action"] != "continue"
                or plan["revision_id"] != revision_id or plan["budget_run_id"] != budget_run_id):
            return settled
        work = next_dispatchable_work_item(plan)
        next_execution = start_planned_attempt(plan, work["work_item_id"],
            idempotency_key=f"worker-chain:{first_attempt_id}", ledger_root=ledger_root)
        if isinstance(next_execution, ExistingAttempt):
            # Replayed dispatches cannot become a polling/retry loop.
            return next_execution.attempt
        execution = next_execution


def reconcile_interrupted_harness_attempt(
    *, task_id: str, attempt_id: str, expected_owner_epoch: int,
    require_worker_dead: Callable[[], None], ledger_root: Path | None = None,
) -> dict[str, Any]:
    """Settle only durable, closed worker phases after an exact process death check.

    An open phase has an unknowable active-time tail. Its reservations stay
    untouched for inspection; a request timeout is not evidence for its parent.
    """
    snapshot = harness_store.get_runtime_snapshot(task_id)
    attempt = next((a for a in snapshot["attempts"] if a["attempt_id"] == attempt_id), None)
    if attempt is None:
        raise harness_store.HarnessNotFound("Harness Attempt not found")
    if attempt["owner_epoch"] != expected_owner_epoch:
        raise harness_store.HarnessConflict("Interrupted Attempt epoch changed")
    if attempt["status"] != "running" and type(attempt["pid"]) is int:
        # Cost-only daemon recovery neither changes terminal business state nor
        # acquires the current owner's dispatch/content capability.
        from app.core import cost_legacy

        require_worker_dead()
        with cost_store.transaction("recover_terminal_task_costs") as db:
            policy = cost_legacy._event_payload(db, "attempt-cost-binding:" + attempt_id)
            if policy is not None:
                binding = {key: attempt[key] for key in (
                    "task_id", "revision_id", "work_item_id", "budget_run_id", "owner_epoch")}
                binding.update(policy, worker_attempt_id=attempt_id)
                recovered = cost_store.recover_requests(
                    "task:" + task_id, binding=binding, expected_pid=attempt["pid"],
                    require_stopped=require_worker_dead, connection=db)
                measured = cost_store.attempt_usage(binding, connection=db)
                return dict(attempt) | {key: measured[key] for key in (
                    "active_time_seconds", "usage", "usage_complete")
                } | {"created": bool(recovered)}
    if (attempt["status"] == "interrupted"
            and (attempt.get("terminal") or {}).get("reconciliation_hash")):
        return dict(attempt) | {"created": False}
    task = snapshot["task"]
    budget = task.get("active_budget_run")
    if (attempt["status"] != "running" or task["owner_attempt_id"] != attempt_id
            or task["owner_epoch"] != expected_owner_epoch
            or task["current_revision_id"] != attempt["revision_id"]
            or not isinstance(budget, dict) or budget["status"] != "active"
            or budget["budget_run_id"] != attempt["budget_run_id"]
            or type(attempt["pid"]) is not int):
        raise harness_store.HarnessOwnerLost("Interrupted worker no longer owns this Task")
    require_worker_dead()
    if snapshot["revision"]["resource_execution_policy"]["resource_policy"] == COST_CONTROL:
        binding = {key: attempt[key] for key in (
            "task_id", "revision_id", "work_item_id", "budget_run_id", "owner_epoch")}
        binding["worker_attempt_id"] = attempt_id
        from app.core import cost_legacy

        binding.update(cost_legacy.policy_binding(snapshot["revision"]))
        with cost_store.transaction("recover_task_attempt") as db:
            cost_store.recover_requests(
                "task:" + task_id, binding=binding, expected_pid=attempt["pid"],
                require_stopped=require_worker_dead, connection=db)
            measured = cost_store.attempt_usage(binding, connection=db)
            return harness_store.settle_interrupted_attempt(
                task_id=task_id, attempt_id=attempt_id,
                expected_owner_epoch=expected_owner_epoch, expected_pid=attempt["pid"],
                active_time_seconds=measured["active_time_seconds"], usage=measured["usage"],
                usage_complete=measured["usage_complete"], source_hash=measured["source_hash"],
                before_commit=require_worker_dead, connection=db)
    root = ledger_root or settings.data_dir / "harness-ledgers"
    path = _safe_ledger_path(root, task_id, attempt["budget_run_id"])
    with artifact_lock(path):
        if not path.is_file():
            raise RecoveryPlanError("Interrupted worker has no durable ledger; inspect required")
        ledger = HarnessLedger(path, task_id=task_id, budget_run_id=attempt["budget_run_id"],
            active_time_limit_seconds=budget["active_time_limit_seconds"])
        data = ledger.snapshot()
        logicals = [item for item in data["logical_calls"]
                    if item.get("execution", {}).get("worker_attempt_id") == attempt_id]
        roots = [item for item in logicals if item["operation"] == "worker_attempt"]
        if (len(roots) != 1 or sum(item["logical_call_id"] == roots[0]["id"]
                for item in data["phase_spans"]) != 1):
            raise RecoveryPlanError("unclosed_worker_phase: active-time tail requires inspection")
        if any(item.get("status") == "started" for collection in
               (data["attempts"], data["tool_actions"]) for item in collection):
            raise RecoveryPlanError("Interrupted ledger has unresolved request reservations")
        identity = roots[0]["execution"]
        if any(identity.get(key) != attempt[field] for key, field in {
            "task_id": "task_id", "revision_id": "revision_id", "work_item_id": "work_item_id",
            "budget_run_id": "budget_run_id", "worker_attempt_id": "attempt_id",
            "owner_epoch": "owner_epoch",
        }.items()):
            raise RecoveryPlanError("Interrupted worker phase identity changed")
        if (data["active_time_limit_seconds"] != budget["active_time_limit_seconds"]
                or not math.isfinite(float(data["active_time_seconds"]))
                or float(data["active_time_seconds"]) < budget["used"]["active_time_seconds"]):
            raise RecoveryPlanError("Interrupted ledger usage or authorization changed")
        rows = [item for item in data["attempts"]
                if item.get("execution", {}).get("worker_attempt_id") == attempt_id]
        models = [item for item in rows if item.get("kind") == "model"]
        complete = all(bool(item.get("usage_complete")) for item in models)
        usage = {key: sum(int(item["usage"][key]) for item in models) if complete else None
                 for key in _USAGE_KEYS}
        usage.update(logical_calls=len(logicals), request_attempts=len(rows),
                     model_request_attempts=len(models),
                     tool_request_attempts=sum(item.get("kind") != "model" for item in rows))
        fingerprint = file_hash(path)
        snapshot_hash = digest(snapshot)
        source_hash = digest({"ledger_hash": fingerprint, "snapshot_hash": snapshot_hash})

        def require_unchanged() -> None:
            require_worker_dead()
            if file_hash(path) != fingerprint or digest(
                    harness_store.get_runtime_snapshot(task_id)) != snapshot_hash:
                raise RecoveryPlanError("Interrupted worker evidence changed during settlement")

        return harness_store.settle_interrupted_attempt(
            task_id=task_id, attempt_id=attempt_id, expected_owner_epoch=expected_owner_epoch,
            expected_pid=attempt["pid"], active_time_seconds=(
                float(data["active_time_seconds"]) - budget["used"]["active_time_seconds"]),
            usage=usage, usage_complete=complete, source_hash=source_hash,
            before_commit=require_unchanged)


def run_claimed_work_item(
    plan: dict[str, Any],
    work_item_id: str,
    *,
    worker: Callable[[HarnessExecution, str], WorkItemResult],
    idempotency_key: str,
    owner_token: str | None = None,
    trace_run_id: str | None = None,
    pid: int | None = None,
    ledger_root: Path | None = None,
) -> WorkItemResult | ExistingAttempt:
    """Run one independent stage loop inside the shared Harness boundary.

    The callback owns its prompt, tool list, message replay and termination
    policy.  This helper only supplies the claimed identity/capability and
    settles the shared Attempt after the callback reports an explicit outcome;
    it never dispatches another Agent or decides a semantic result.
    """
    execution = start_planned_attempt(
        plan,
        work_item_id,
        idempotency_key=idempotency_key,
        owner_token=owner_token,
        trace_run_id=trace_run_id,
        pid=pid,
        ledger_root=ledger_root,
    )
    if isinstance(execution, ExistingAttempt):
        return execution
    with execution:
        result = worker(execution, execution.owner_token)
        if not isinstance(result, WorkItemResult):
            raise TypeError("Harness WorkItem worker must return WorkItemResult")
        execution.complete(result.outcome, terminal=result.terminal)
    settlement = execution.settlement
    if settlement is None:
        raise RuntimeError("Harness Attempt exited without a persisted terminal result")
    _archive_curriculum_success(execution, settlement.get("status"))
    settled_outcome = settlement.get("status")
    if settled_outcome not in {"succeeded", "failed", "blocked", "cancelled"}:
        raise RuntimeError("Harness Attempt has an invalid terminal result")
    if settled_outcome == result.outcome:
        return result
    terminal = settlement.get("terminal")
    return WorkItemResult(
        value=result.value,
        outcome=settled_outcome,
        terminal=terminal if isinstance(terminal, dict) else None,
    )


def next_dispatchable_work_item(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Select the first eligible WorkItem without changing Harness state.

    Ordering is the persisted DAG order.  The function deliberately exposes a
    single-step decision rather than a loop over Agents: the caller supplies
    the independent stage callback and may stop, pause, or ask for a new
    recovery plan after every Attempt.
    """
    if plan.get("status") != "ready_to_continue" or plan.get("next_action") != "continue":
        raise RecoveryPlanError(
            "recovery plan does not authorize a WorkItem dispatch "
            f"(status={plan.get('status')}, action={plan.get('next_action')}, "
            f"reason={plan.get('reason_code')})"
        )
    work_items = plan.get("work_items")
    if not isinstance(work_items, list):
        raise RecoveryPlanError("recovery plan has no WorkItem list")
    eligible = []
    for item in work_items:
        if not isinstance(item, dict):
            raise RecoveryPlanError("recovery plan contains an invalid WorkItem")
        if item.get("decision") in {"revise", "review_only"}:
            eligible.append(item)
    if eligible:
        # Frozen section allocations give every section a first draft before a
        # rejected section consumes its bounded revision allowance.
        first = eligible[0]
        if first.get("kind") == "section" and first.get("status") == "needs_revision":
            return next((item for item in eligible
                         if item.get("kind") == "section" and item.get("status") == "pending"),
                        first)
        return first
    status = plan.get("status")
    next_action = plan.get("next_action")
    raise RecoveryPlanError(
        f"recovery plan has no dispatchable WorkItem (status={status}, action={next_action})"
    )


def run_next_work_item(
    task_id: str,
    *,
    workers: Mapping[str, Callable[[HarnessExecution, str], WorkItemResult]],
    idempotency_key: str,
    trace_run_id: str | None = None,
    pid: int | None = None,
    ledger_root: Path | None = None,
) -> HarnessStep:
    """Dispatch exactly one DAG step through its owning independent loop.

    This is a deterministic connector, not a cross-Agent loop.  It refreshes
    the plan before every dispatch, requires a callback for the selected
    WorkItem kind, and returns after that Attempt settles.
    """
    if not isinstance(task_id, str) or not task_id.strip():
        raise RecoveryPlanError("task_id must not be empty")
    plan = preview_recovery_plan(task_id, ledger_root=ledger_root)
    if plan.get("task_status") == "blocked":
        raise RecoveryPlanError(
            "blocked Task requires an explicit continuation plan before dispatch"
        )
    work_item = next_dispatchable_work_item(plan)
    kind = work_item.get("kind")
    worker = workers.get(kind) if isinstance(kind, str) else None
    if worker is None:
        raise RecoveryPlanError(f"no independent worker is registered for WorkItem kind {kind}")
    result = run_claimed_work_item(
        plan,
        str(work_item["work_item_id"]),
        worker=worker,
        idempotency_key=idempotency_key,
        trace_run_id=trace_run_id,
        pid=pid,
        ledger_root=ledger_root,
    )
    return HarnessStep(work_item=work_item, plan_hash=str(plan["plan_hash"]), result=result)


def cancel_harness_attempt(
    *, task_id: str, attempt_id: str, expected_owner_epoch: int,
) -> dict[str, Any]:
    """Revoke the current owner; a late worker can no longer commit its result."""
    return harness_store.revoke_current_owner(
        task_id=task_id,
        attempt_id=attempt_id,
        expected_owner_epoch=expected_owner_epoch,
    )


def prepare_preview(
    *,
    task_id: str,
    expected_revision_id: str,
    expected_owner_epoch: int,
    preview_candidate_hash: str | None = None,
) -> dict[str, Any]:
    """Expose the deterministic preview gate through the runtime service boundary."""
    return harness_store.mark_ready_to_preview(
        task_id=task_id,
        expected_revision_id=expected_revision_id,
        expected_owner_epoch=expected_owner_epoch,
        preview_candidate_hash=preview_candidate_hash,
    )


def confirm_preview(
    *,
    task_id: str,
    expected_revision_id: str,
    expected_owner_epoch: int,
    expected_candidate_hash: str,
    confirmed_by: str,
    idempotency_key: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Switch the active Revision only after an exact user confirmation."""
    from app.services.publication import assert_publishable, content_hash

    snapshot = harness_store.get_runtime_snapshot(task_id)
    task = snapshot["task"]
    if (task["current_revision_id"] != expected_revision_id
            or task.get("owner_attempt_id") is not None
            or task["status"] not in {"ready_to_preview", "awaiting_user", "delivered"}
            or (task["status"] != "delivered"
                and task["owner_epoch"] != expected_owner_epoch)):
        raise harness_store.HarnessConflict("Preview identity changed before confirmation")
    previews = [w for w in snapshot["work_items"] if w["kind"] == "publication_preview"]
    if len(previews) != 1 or previews[0].get("accepted_hash") != expected_candidate_hash:
        raise RecoveryPlanError("Confirmation requires the exact accepted preview")

    # All local receipts/checkpoints live under this Revision. Fingerprint before
    # validation and again inside the SQLite transaction; this does not claim
    # cross-media atomicity or permit later readers to skip byte verification.
    revision_root = _safe_artifact_path(
        harness_store._ARTIFACT_ROOT, f"{task_id}/{expected_revision_id}")
    research = next(w for w in snapshot["work_items"] if w["kind"] == "research")
    research_report = _safe_artifact_path(Path(settings.data_dir),
        f"research/harness-reports/research-{research['gate_report_hash']}.json")
    planning = next(w for w in snapshot["work_items"] if w["kind"] == "plan")
    checkpoint = harness_store.read_latest_checkpoint(planning["work_item_id"])
    if checkpoint is None:
        raise RecoveryPlanError("Preview Plan has no registered review reference")
    try:
        audit_ref = Path(checkpoint["envelope"]["state"]["runtime"]["plan_review_path"]
                         ).relative_to(settings.data_dir).as_posix()
    except (KeyError, TypeError, ValueError) as error:
        raise RecoveryPlanError("Preview Plan review reference is invalid") from error
    plan_audit = _safe_artifact_path(Path(settings.data_dir), audit_ref)
    plan_report = _safe_artifact_path(Path(settings.data_dir),
        f"research/harness-reports/planning-{planning['gate_report_hash']}.json")

    def fingerprints() -> dict[str, str]:
        paths = [research_report, plan_audit, plan_report]
        for path in revision_root.rglob("*"):
            if path.is_symlink():
                raise RecoveryPlanError("Preview files cannot traverse symbolic links")
            if path.is_file():
                paths.append(path)
        try:
            return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
        except OSError as error:
            raise RecoveryPlanError("Preview inputs or review files are unreadable") from error

    before = fingerprints()
    try:
        inputs = _frozen_prep_inputs(snapshot, previews[0]["work_item_id"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RecoveryPlanError("Preview frozen inputs or admission reports are invalid") from error
    assembled = copy.deepcopy(inputs["course"])
    for planned in inputs["plan"]:
        key = f"prep:section:{digest({'section_id': planned['id']})[:24]}"
        item = inputs["by_key"][key]
        item, section = inputs["accepted"](item["work_item_id"], "section")
        spec = next(part for part in inputs["specs"] if part["work_key"] == key)
        if (item["input_fingerprint"] != spec["input_fingerprint"]
                or sorted(inputs["by_key"][name]["work_item_id"] for name in spec["depends_on"])
                != sorted(item["dependencies"])):
            raise RecoveryPlanError("Preview section differs from the frozen Plan graph")
        assembled["sections"].append(section)
    final, candidate = inputs["accepted"](
        inputs["by_key"]["review:final"]["work_item_id"], "final_review")
    preview, _ = inputs["accepted"](previews[0]["work_item_id"], "publication_preview")
    if (final["accepted_ref"] != preview["accepted_ref"]
            or final["accepted_hash"] != expected_candidate_hash
            or content_hash(candidate) != content_hash(assembled)):
        raise RecoveryPlanError("Preview differs from the exact accepted final course")
    report_path = _course_report_path(inputs, assembled)
    assert_publishable(candidate, material=inputs["material"],
        frozen_contract={"sections": inputs["plan"], "learning_goal": inputs["learning_goal"]},
        isolated_report_path=report_path)
    report = json.loads(report_path.read_bytes())
    for item in (final, preview):
        if (item["gate_report_hash"] != report["gate_report"]["report_hash"]
                or item["review_report_hash"] != report["semantic_review_record"]["record_hash"]):
            raise RecoveryPlanError("Preview acceptance differs from its verified report")

    def require_unchanged_files() -> None:
        if (fingerprints() != before
                or digest(harness_store.get_runtime_snapshot(task_id)) != digest(snapshot)):
            raise RecoveryPlanError("Preview inputs or review files changed during confirmation")

    require_unchanged_files()
    return harness_store.confirm_preview(
        task_id=task_id,
        expected_revision_id=expected_revision_id,
        expected_owner_epoch=expected_owner_epoch,
        expected_candidate_hash=expected_candidate_hash,
        confirmed_by=confirmed_by,
        idempotency_key=idempotency_key,
        reason=reason,
        before_commit=require_unchanged_files,
    )


def reject_preview(
    *,
    task_id: str,
    expected_revision_id: str,
    expected_owner_epoch: int,
    expected_candidate_hash: str,
    decided_by: str,
    reason: str,
    idempotency_key: str,
) -> dict[str, Any]:
    """Record a user rejection without changing the active Revision pointer."""
    return harness_store.reject_preview(
        task_id=task_id,
        expected_revision_id=expected_revision_id,
        expected_owner_epoch=expected_owner_epoch,
        expected_candidate_hash=expected_candidate_hash,
        decided_by=decided_by,
        reason=reason,
        idempotency_key=idempotency_key,
    )


def authorize_new_budget_from_plan(
    plan: dict[str, Any],
    *,
    authorized_by: str,
    authorization_reason: str,
    active_time_increment_seconds: int,
    idempotency_key: str,
    ledger_root: Path | None = None,
) -> dict[str, Any]:
    """Apply an explicit new-budget authorization only against the current exhausted plan."""
    task_id = str(plan.get("task_id", ""))
    if not task_id:
        raise RecoveryPlanError("recovery plan has no Task identity")
    if plan.get("plan_hash") != _plan_digest(plan):
        raise RecoveryPlanError("recovery plan fingerprint changed")
    prior = harness_store.get_budget_run_by_idempotency_key(task_id, idempotency_key)
    if prior is not None:
        return harness_store.authorize_budget_run(task_id=task_id,
            authorized_by=authorized_by, authorization_reason=authorization_reason,
            active_time_increment_seconds=active_time_increment_seconds,
            idempotency_key=idempotency_key,
            expected_owner_epoch=plan.get("expected_owner_epoch"),
            expected_budget_run_id=plan.get("budget_run_id"),
            recovery_plan_hash=plan["plan_hash"])
    fresh = preview_recovery_plan(task_id, ledger_root=ledger_root)
    if fresh.get("plan_hash") != plan.get("plan_hash"):
        raise RecoveryPlanError("recovery plan is stale; refresh before authorizing a BudgetRun")
    if (
        fresh.get("status") != "budget_exhausted"
        or fresh.get("next_action") != "new_budget_required"
        or not fresh.get("budget_run_id")
        or type(fresh.get("expected_owner_epoch")) is not int
    ):
        raise RecoveryPlanError("recovery plan does not authorize a new BudgetRun")
    return harness_store.authorize_budget_run(
        task_id=task_id,
        authorized_by=authorized_by,
        authorization_reason=authorization_reason,
        active_time_increment_seconds=active_time_increment_seconds,
        idempotency_key=idempotency_key,
        expected_owner_epoch=int(fresh["expected_owner_epoch"]),
        expected_budget_run_id=str(fresh["budget_run_id"]),
        recovery_plan_hash=fresh["plan_hash"],
    )


def create_new_revision_from_plan(
    plan: dict[str, Any],
    contract: LearningContract,
    *,
    authorized_by: str,
    authorization_reason: str,
    idempotency_key: str,
    ledger_root: Path | None = None,
) -> dict[str, Any]:
    """Create a user-authorized contract Revision without reusing the previous Revision."""
    task_id = str(plan.get("task_id", ""))
    if not task_id:
        raise RecoveryPlanError("recovery plan has no Task identity")
    if plan.get("plan_hash") != _plan_digest(plan):
        raise RecoveryPlanError("recovery plan fingerprint changed")
    try:
        require_approved_contract(contract)
    except ValueError as error:
        raise RecoveryPlanError("new Revision requires a user-approved LearningContract") from error
    prior = harness_store.get_revision_by_idempotency_key(task_id, idempotency_key)
    if prior is not None:
        return harness_store.create_revision(task_id=task_id, contract=contract,
            expected_revision_id=str(plan.get("revision_id", "")),
            expected_owner_epoch=int(plan.get("expected_owner_epoch", -1)),
            authorized_by=authorized_by, authorization_reason=authorization_reason,
            idempotency_key=idempotency_key, initial_work_items=_initial_work_items(contract))
    fresh = preview_recovery_plan(task_id, ledger_root=ledger_root)
    if fresh.get("plan_hash") != plan.get("plan_hash"):
        raise RecoveryPlanError("recovery plan is stale; refresh before creating a Revision")
    snapshot = harness_store.get_runtime_snapshot(task_id)
    task_status = snapshot["task"].get("status")
    can_rebuild_after_delivery = (
        task_status == "delivered"
        and snapshot["task"].get("active_revision_id") == fresh.get("revision_id")
    )
    if ((fresh.get("status") == "inspect_required" or task_status in {"cancelled", "failed"})
            and not can_rebuild_after_delivery):
        raise RecoveryPlanError("recovery plan does not authorize a Revision change")
    return harness_store.create_revision(
        task_id=task_id,
        contract=contract,
        expected_revision_id=str(fresh.get("revision_id", "")),
        expected_owner_epoch=int(fresh.get("expected_owner_epoch", -1)),
        authorized_by=authorized_by,
        authorization_reason=authorization_reason,
        idempotency_key=idempotency_key,
        initial_work_items=_initial_work_items(contract),
    )
