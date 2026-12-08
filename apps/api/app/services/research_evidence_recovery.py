"""Deterministic one-point recovery, with the usual owner/cost/checkpoint boundaries."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import secrets
from typing import Any

from app.core import cost_runtime, cost_store, harness_store
from app.core import research_recovery_store as store
from app.core.artifacts import atomic_json
from app.core.call_budget import HarnessExecutionIdentity, HarnessLedger
from app.core.harness_policy import task_policy
from app.core.trace import digest
from app.schemas.research_recovery import (
    ORACLE_EXCERPT,
    ORACLE_FACT,
    ResearchCandidateReviewApproval,
    ResearchEvidenceRecoveryApproval,
    ResearchEvidenceRecoveryView,
    ResearchReviewRepairApproval,
)
from app.services import evidence_review, harness_runtime, research_material_cost
from app.services import harness_research_checkpoint as checkpoints
from app.services.evidence import locate_material
from app.services.research_progress import MaterialProgress, research_review_context

logger = logging.getLogger(__name__)


class RestrictedReviewStopped(RuntimeError):
    """The permit cannot admit a second provider request or a different claim."""


@task_policy
def preview(task_id: str) -> ResearchEvidenceRecoveryView:
    current = store.snapshot(task_id)
    task = harness_store.get_task(task_id)
    binding = current["binding"]
    decision = cost_store.evaluate_scope(binding["scope_key"], task_binding={
        "revision_id": task["current_revision_id"],
        "budget_run_id": task["active_budget_run"]["budget_run_id"],
        "owner_epoch": task["owner_epoch"],
        "resource_policy_hash": binding["resource_policy_hash"],
        "cost_policy_handoff_hash": binding["cost_policy_handoff_hash"],
    })["decision"]
    if current["receipt"] is None and (
        decision["account_versions"] != binding["accounts"]
        or decision["work_version"] != binding["work_version"]
        or decision["plan_version"] != binding["plan_version"]
    ):
        raise harness_store.HarnessConflict("cost state changed during restricted recovery preview")
    return ResearchEvidenceRecoveryView(**current, cost_decision=decision)


def _execution(task_id: str,
               approved: ResearchEvidenceRecoveryApproval | ResearchCandidateReviewApproval
               | ResearchReviewRepairApproval,
               current: ResearchEvidenceRecoveryView, *, review_only: bool = False,
               candidate_review_only: bool = False,
               review_repair: bool = False,
               ) -> harness_runtime.HarnessExecution:
    binding = current.binding
    revision = harness_store.get_current_revision(task_id)
    task = harness_store.get_task(task_id)
    budget = task["active_budget_run"]
    ledger = HarnessLedger(harness_runtime._safe_ledger_path(
        harness_runtime._execution_ledger_root(revision), task_id, binding["budget_run_id"]),
        task_id=task_id, budget_run_id=binding["budget_run_id"],
        revision_id=binding["revision_id"], work_item_id=binding["work_item_id"],
        active_time_limit_seconds=budget["active_time_limit_seconds"])
    token = secrets.token_hex(32)
    attempt = harness_store.claim_attempt(task_id=task_id,
        work_item_id=binding["work_item_id"], budget_run_id=binding["budget_run_id"],
        expected_owner_epoch=binding["owner_epoch"], owner_token=token,
        idempotency_key="research-evidence:" + digest(approved.idempotency_key),
        pid=os.getpid(), allow_blocked=True,
        resource_policy_hash=binding["resource_policy_hash"],
        cost_policy_handoff_hash=binding["cost_policy_handoff_hash"],
        research_evidence_recovery=approved.model_dump(mode="json") | (
            {"review_repair": True} if review_repair else
            {"candidate_review_only": True} if candidate_review_only else
            {"review_only": True} if review_only else {}))
    identity = HarnessExecutionIdentity(task_id=task_id, revision_id=binding["revision_id"],
        work_item_id=binding["work_item_id"], budget_run_id=binding["budget_run_id"],
        attempt_id=attempt["attempt_id"], owner_epoch=attempt["owner_epoch"],
        recovery_plan_hash=current.binding_hash,
        resource_policy_hash=binding["resource_policy_hash"],
        cost_policy_handoff_hash=binding["cost_policy_handoff_hash"])
    return harness_runtime.HarnessExecution(attempt={**attempt, "work_item_kind": "research"},
        owner_token=token, ledger=ledger, identity=identity,
        active_time_before=float(ledger.data.get("active_time_seconds", 0)),
        work_plan={"decision": ("review_repair" if review_repair else
                                "review_only" if candidate_review_only else
                                "restricted_evidence_save"), "authority": current.binding_hash})


def _save_and_review(execution: harness_runtime.HarnessExecution,
                     receipt: dict[str, Any], result: dict[str, Any]) -> None:
    identity, token = execution.identity, execution.owner_token
    approved = receipt["binding"]
    latest = harness_store.read_latest_checkpoint(identity.work_item_id)
    if latest is None or any(latest[k] != approved[k] for k in (
            "checkpoint_id", "artifact_hash")):
        raise harness_store.HarnessConflict("approved checkpoint changed after claim")
    revision = harness_store.get_current_revision(identity.task_id)
    work = harness_store.get_work_item(identity.work_item_id) | {"task_id": identity.task_id}
    compatibility = checkpoints._format_compatibility(
        work, revision, latest, approved["research_policy_hash"])
    state = checkpoints._research_checkpoint_state(
        latest, approved["research_policy_hash"], compatibility)
    original = copy.deepcopy(state)
    envelope = copy.deepcopy(latest["envelope"])
    envelope["binding"].update(attempt_id=identity.attempt_id, owner_epoch=identity.owner_epoch,
        policy_hash=approved["research_policy_hash"])
    if compatibility is not None:
        envelope["binding"]["implementation_compatibility_hash"] = digest(compatibility)
    progress = MaterialProgress(None, envelope["binding"]["topic"],
        envelope["binding"]["subtopic"], envelope["context"], restored_state=state,
        manifest=revision["manifest"])
    previous = copy.deepcopy(original)
    latest_id = latest["checkpoint_id"]

    def guard() -> None:
        cost_runtime.check_activity()
        harness_store.require_attempt_owner(attempt_id=identity.attempt_id, owner_token=token)
        if (store.execution_hash() != approved["execution_hash"]
                or checkpoints.research_policy_hash(revision["manifest"])
                != approved["research_policy_hash"]):
            raise harness_store.HarnessConflict("restricted recovery implementation changed")

    def commit() -> None:
        nonlocal latest_id, previous
        guard()
        # A successful deterministic save is not an author turn: retain every
        # observation and stagnant counter, including the original stop.
        if (progress.state["budget"] != original["budget"]
                or progress.state.get("cost_action_progress")
                != original.get("cost_action_progress")
                or progress.state.get("cost_continuation") != original.get("cost_continuation")
                or progress.state["pages"] != original["pages"]
                or progress.state["excerpts"] != original["excerpts"]
                or progress.state["points"][:len(original["points"])] != original["points"]
                or len(progress.state["points"]) != len(original["points"]) + (
                    0 if approved.get("save_already_completed") else 1)
                or progress.state["phase"] != original["phase"]):
            raise harness_store.HarnessConflict(
                "restricted recovery cannot change author authority or other evidence")
        envelope["state"] = copy.deepcopy(progress.state)
        clean = checkpoints._validated_state(envelope, policy_hash=approved["research_policy_hash"])
        checkpoints._monotonic(previous, clean)
        envelope["state"] = clean
        raw = json.dumps(envelope, ensure_ascii=False, indent=2, allow_nan=False).encode()
        content_hash = hashlib.sha256(raw).hexdigest()
        reference = (f"{identity.task_id}/{identity.revision_id}/{identity.work_item_id}/"
                     f"checkpoints/{identity.attempt_id}/{content_hash}.json")
        path = checkpoints._safe_path(harness_store._ARTIFACT_ROOT, reference)
        atomic_json(path, envelope, before_commit=guard, expected_hash="missing",
                    binding={"kind": "harness_checkpoint", "target": reference})
        saved = harness_store.save_checkpoint(attempt_id=identity.attempt_id, owner_token=token,
            artifact_ref=reference, artifact_hash=content_hash,
            expected_latest_checkpoint_id=latest_id)
        latest_id, previous = saved["checkpoint_id"], clean
        result["checkpoint"] = {"checkpoint_id": latest_id, "artifact_hash": content_hash,
                                "artifact_ref": reference}

    if approved.get("save_already_completed"):
        result["save_already_completed"] = True
        point_id = approved["saved_point_id"]
    else:
        save = progress.save_points({"points": [{"heading": "Java标准库中的二分搜索",
            "text": ORACLE_FACT, "excerpt_id": ORACLE_EXCERPT}]})
        result["save"] = save
        if not save["ok"] or len(save["saved_ids"]) != 1 or not save["batch_saved"]:
            raise harness_store.HarnessConflict("the single approved point could not be saved")
        commit()
        point_id = save["saved_ids"][0]
    located, errors = locate_material(progress.material(), progress.pages)
    if errors:
        raise harness_store.HarnessConflict("saved material failed normal quote validation")
    claims = [c for c in evidence_review.material_review_claims(located)
              if c["stable_point_id"] == point_id]
    if len(claims) != 1:
        raise harness_store.HarnessConflict("restricted review must bind exactly the saved point")
    old_review = copy.deepcopy(progress.state.get("material_review_receipt", {}))
    old_attempts = len(old_review.get("attempts", []))

    def review_checkpoint(value: dict[str, Any]) -> None:
        # review_claims checkpoints before each provider dispatch. Stop a
        # protocol repair before it sends; this permit covers one request only.
        if (len(value["attempts"]) > old_attempts + 1 or value.get("claims") != claims):
            raise RestrictedReviewStopped("restricted independent review attempt exhausted")
        preserved = {item["id"]: item for item in old_review.get("items", [])}
        preserved.update({item["id"]: item for item in value.get("items", [])})
        progress.state["material_review_receipt"] = copy.deepcopy(value) | {
            "items": list(preserved.values()), "claim_hashes": {
                **old_review.get("claim_hashes", {}), **value.get("claim_hashes", {})}}
        progress.persist()
        commit()

    with research_review_context(progress):
        review = evidence_review.review_claims(claims, previous=old_review or None,
            review_scope="material_cost", checkpoint=review_checkpoint)
    result["review"] = review
    item = review["items"][0]
    result["review_passed"] = (item["verdict"] == "supported"
        and research_material_cost.point_receipt_valid(item, claims[0], review["prompt_hash"]))
    result["stagnant"] = progress.state["cost_action_progress"]["research_material"]["stagnant"]
    result["points"] = len(progress.state["points"])
    result["sources"] = len(progress.material()["sources"])


@task_policy
def approve_and_execute(task_id: str, request: ResearchEvidenceRecoveryApproval,
                        ) -> ResearchEvidenceRecoveryView:
    current = preview(task_id)
    if current.receipt is not None:
        if current.receipt["approval_hash"] != digest(request.model_dump(mode="json")):
            raise harness_store.HarnessConflict("restricted recovery permit already consumed")
        return current
    if (current.cost_decision.decision != "allow"
            or request.expected_binding_hash != current.binding_hash):
        raise harness_store.HarnessConflict("restricted recovery needs exact fresh cost allow")
    execution = _execution(task_id, request, current)
    receipt = store.snapshot(task_id)["receipt"]
    assert receipt is not None
    return _run(task_id, execution, receipt, current.binding["stagnant"])


def _run(task_id: str, execution: harness_runtime.HarnessExecution,
         receipt: dict[str, Any], stagnant: int) -> ResearchEvidenceRecoveryView:
    result: dict[str, Any] = {"review_passed": False, "stagnant": stagnant}

    def failed(error: BaseException) -> None:
        logger.error("Restricted research recovery stopped: %s", execution.identity.attempt_id,
                     exc_info=error)
        result["error_type"] = type(error).__name__
        if isinstance(error, (harness_store.HarnessStoreError, RestrictedReviewStopped)):
            result["error"] = str(error)
        if isinstance(error, cost_runtime.CostControlStop):
            result["cost_decision"] = error.decision.model_dump(mode="json")

    try:
        with execution:
            try:
                _save_and_review(execution, receipt, result)
            except (Exception, cost_runtime.CostControlStop) as error:
                failed(error)
            execution.complete("blocked", terminal={"stage_code": "research",
                "reason_code": ("restricted_evidence_reviewed" if result["review_passed"]
                                else "restricted_evidence_review_failed"),
                **({"cost_decision": result["cost_decision"]}
                   if "cost_decision" in result else {})})
    except (Exception, cost_runtime.CostControlStop) as error:
        failed(error)
    store.finish(task_id, receipt, result)
    return preview(task_id).model_copy(update={"created": True})


@task_policy
def approve_unsent_review(task_id: str, request: ResearchEvidenceRecoveryApproval,
                          ) -> ResearchEvidenceRecoveryView:
    current = preview(task_id)
    payload = request.model_dump(mode="json") | {"review_only": True}
    if current.review_receipt is not None:
        if current.review_receipt["approval_hash"] != digest(payload):
            raise harness_store.HarnessConflict("restricted review permit already consumed")
        return current
    pending = current.pending_review
    if pending is None or current.cost_decision.decision != "allow":
        raise harness_store.HarnessConflict("no exact unsent review with fresh cost allow")
    binding = pending["binding"]
    if (request.expected_binding_hash != pending["binding_hash"]
            or current.cost_decision.account_versions != binding["accounts"]
            or current.cost_decision.work_version != binding["work_version"]
            or current.cost_decision.plan_version != binding["plan_version"]):
        raise harness_store.HarnessConflict("unsent review snapshot changed before approval")
    execution = _execution(task_id, request, current.model_copy(update=pending), review_only=True)
    receipt = store.snapshot(task_id)["review_receipt"]
    assert receipt is not None
    return _run(task_id, execution, receipt, binding["stagnant"])
