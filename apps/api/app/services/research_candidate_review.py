"""Complete an expressly approved candidate's reviews without reopening its author."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from app.agent import research
from app.core import cost_runtime, cost_store, harness_store
from app.core import research_recovery_store as store
from app.core.artifacts import atomic_json
from app.core.config import settings
from app.core.harness_policy import task_policy
from app.core.trace import digest
from app.schemas.research_recovery import (
    ResearchCandidateReviewApproval,
    ResearchEvidenceRecoveryView,
)
from app.services import harness_research_checkpoint as checkpoints
from app.services import harness_runtime
from app.services.research_evidence_recovery import _execution
from app.services.research_progress import MaterialProgress

logger = logging.getLogger(__name__)


@task_policy
def preview(task_id: str) -> ResearchEvidenceRecoveryView:
    current = store.candidate_review_snapshot(task_id)
    binding = current["binding"]
    task = harness_store.get_task(task_id)
    decision = cost_store.evaluate_scope(binding["scope_key"], task_binding={
        "revision_id": task["current_revision_id"],
        "budget_run_id": task["active_budget_run"]["budget_run_id"],
        "owner_epoch": task["owner_epoch"],
        "resource_policy_hash": binding["resource_policy_hash"],
        "cost_policy_handoff_hash": binding["cost_policy_handoff_hash"],
    })["decision"]
    if current["receipt"] is None and any(decision[key] != binding[key] for key in (
            "work_version", "plan_version")):
        raise harness_store.HarnessConflict("candidate review cost plan changed during preview")
    if current["receipt"] is None and decision["account_versions"] != binding["accounts"]:
        raise harness_store.HarnessConflict("candidate review account snapshot changed")
    return ResearchEvidenceRecoveryView(**current, cost_decision=decision)


def _review(execution: harness_runtime.HarnessExecution, receipt: dict[str, Any],
            result: dict[str, Any]) -> None:
    identity, token = execution.identity, execution.owner_token
    approved = receipt["binding"]
    latest = harness_store.read_latest_checkpoint(identity.work_item_id)
    if latest is None or any(latest[k] != approved[k] for k in (
            "checkpoint_id", "artifact_hash")):
        raise harness_store.HarnessConflict("approved candidate changed after claim")
    revision = harness_store.get_current_revision(identity.task_id)
    work = harness_store.get_work_item(identity.work_item_id) | {"task_id": identity.task_id}
    compatibility = checkpoints._format_compatibility(
        work, revision, latest, approved["research_policy_hash"])
    state = checkpoints._research_checkpoint_state(
        latest, approved["research_policy_hash"], compatibility)
    original, previous = copy.deepcopy(state), copy.deepcopy(state)
    envelope = copy.deepcopy(latest["envelope"])
    envelope["binding"].update(attempt_id=identity.attempt_id, owner_epoch=identity.owner_epoch,
        policy_hash=approved["research_policy_hash"],
        candidate_review_authority_hash=digest(receipt))
    if compatibility is not None:
        envelope["binding"]["implementation_compatibility_hash"] = digest(compatibility)
    latest_id = latest["checkpoint_id"]
    filename = f"candidate-review-{identity.attempt_id}.checkpoint.json"
    path = settings.data_dir / "research" / filename

    def guard() -> None:
        cost_runtime.check_activity()
        harness_store.require_attempt_owner(attempt_id=identity.attempt_id, owner_token=token)
        if (store.execution_hash() != approved["execution_hash"] or
                checkpoints.research_policy_hash(revision["manifest"])
                != approved["research_policy_hash"]):
            raise harness_store.HarnessConflict("approved review implementation changed")

    def commit(saved_path: Path) -> None:
        nonlocal latest_id, previous
        guard()
        if saved_path != path:
            raise harness_store.HarnessConflict("unexpected candidate review checkpoint path")
        value = json.loads(path.read_bytes())
        # Reviews may append receipts/feedback and change phase. They cannot
        # edit evidence, spend author turns, or erase the original stagnant stop.
        if any(value.get(k) != original.get(k) for k in (
                "budget", "cost_action_progress", "pages", "excerpts", "points",
                "source_candidates")):
            raise harness_store.HarnessConflict("review-only cannot modify author state/evidence")
        envelope["state"] = value
        clean = checkpoints._validated_state(envelope, policy_hash=approved["research_policy_hash"])
        checkpoints._monotonic(previous, clean)
        envelope["state"] = clean
        raw = json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False).encode()
        content_hash = hashlib.sha256(raw).hexdigest()
        reference = (f"{identity.task_id}/{identity.revision_id}/{identity.work_item_id}/"
                     f"checkpoints/{identity.attempt_id}/{content_hash}.json")
        artifact = checkpoints._safe_path(harness_store._ARTIFACT_ROOT, reference)
        if artifact.exists():
            if artifact.read_bytes() != raw:
                raise harness_store.HarnessConflict("immutable review checkpoint bytes changed")
        else:
            atomic_json(artifact, envelope, before_commit=guard, expected_hash="missing",
                        binding={"kind": "harness_checkpoint", "target": reference})
        saved = harness_store.save_checkpoint(attempt_id=identity.attempt_id, owner_token=token,
            artifact_ref=reference, artifact_hash=content_hash,
            expected_latest_checkpoint_id=latest_id)
        latest_id, previous = saved["checkpoint_id"], clean
        result["checkpoint"] = {"checkpoint_id": latest_id, "artifact_ref": reference,
                                "artifact_hash": content_hash}

    progress = MaterialProgress(path, envelope["binding"]["topic"],
        envelope["binding"]["subtopic"], envelope["context"], restored_state=state,
        manifest=revision["manifest"], on_checkpoint=commit)

    def validator(candidate: dict[str, Any], fetched: set[str] | None) -> list[str]:
        errors = research.validate_material(candidate, fetched)
        return errors or research.review_material_coverage(candidate, progress.context)

    material: dict[str, Any] | None = None
    try:
        material = research._assemble_material(progress, validator, None)
        if material is not None:
            result["accepted"] = harness_runtime.accept_reviewed_research_material(
                execution=execution, owner_token=token, material=material)
            result["review_passed"] = True
    finally:
        result.update(coverage_review=copy.deepcopy(progress.state.get("coverage_review_receipt")),
            evidence_review=copy.deepcopy(progress.state.get("material_review_receipt")),
            validation_errors=copy.deepcopy(progress.state.get("validation_errors", [])),
            stagnant=progress.state["cost_action_progress"]["research_material"]["stagnant"])
        # An incomplete/rejected one-shot review cannot implicitly open the
        # generic author/continue path, even if it stopped in phase=review.
        if material is None:
            progress.state["phase"] = original["phase"]
            progress.persist()


@task_policy
def approve_and_execute(task_id: str, request: ResearchCandidateReviewApproval,
                        ) -> ResearchEvidenceRecoveryView:
    current = preview(task_id)
    approval = request.model_dump(mode="json") | {"candidate_review_only": True}
    if current.receipt is not None:
        if current.receipt["approval_hash"] != digest(approval):
            raise harness_store.HarnessConflict("candidate review permit already consumed")
        return current
    if (current.cost_decision.decision != "allow" or
            current.binding_hash != request.expected_binding_hash):
        raise harness_store.HarnessConflict("candidate review needs exact fresh cost allow")
    execution = _execution(task_id, request, current, candidate_review_only=True)
    receipt = store.candidate_review_snapshot(task_id)["receipt"]
    assert receipt is not None
    result: dict[str, Any] = {"review_passed": False}

    def failed(error: BaseException) -> None:
        logger.error("Candidate review stopped: %s", execution.identity.attempt_id, exc_info=error)
        result["error_type"] = type(error).__name__
        if isinstance(error, (harness_store.HarnessStoreError, ValueError)):
            result["error"] = str(error)
        if isinstance(error, cost_runtime.CostControlStop):
            result["cost_decision"] = error.decision.model_dump(mode="json")

    try:
        with execution:
            try:
                _review(execution, receipt, result)
            except (Exception, cost_runtime.CostControlStop) as error:
                failed(error)
            execution.complete("succeeded" if result["review_passed"] else "blocked",
                terminal={"stage_code": "research", "reason_code": (
                    "candidate_review_accepted" if result["review_passed"] else
                    "candidate_review_blocked"), **({"cost_decision": result["cost_decision"]}
                    if "cost_decision" in result else {})})
    except (Exception, cost_runtime.CostControlStop) as error:
        failed(error)
    store.finish(task_id, receipt, result)
    return preview(task_id).model_copy(update={"created": True})
