"""Normal owner/cost-bound Research repair and independent review, with explicit authority."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from app.agent import research
from app.core import cost_runtime, cost_store, harness_store
from app.core import research_recovery_store as recovery
from app.core import research_repair_store as store
from app.core.artifacts import atomic_json
from app.core.config import settings
from app.core.harness_policy import task_policy
from app.core.trace import digest, observed, run_context
from app.schemas.research_recovery import ResearchEvidenceRecoveryView, ResearchReviewRepairApproval
from app.services import harness_research_checkpoint as checkpoints
from app.services import harness_runtime
from app.services.research_evidence_recovery import _execution
from app.services.research_progress import MaterialProgress

logger = logging.getLogger(__name__)


def _view(task_id: str, current: dict[str, Any]) -> ResearchEvidenceRecoveryView:
    binding = current["binding"]
    task = harness_store.get_task(task_id)
    decision = cost_store.evaluate_scope(binding["scope_key"], task_binding={
        "revision_id": task["current_revision_id"],
        "budget_run_id": task["active_budget_run"]["budget_run_id"],
        "owner_epoch": task["owner_epoch"], "resource_policy_hash": binding["resource_policy_hash"],
        "cost_policy_handoff_hash": binding["cost_policy_handoff_hash"],
    })["decision"]
    if current["receipt"] is None and (decision["account_versions"] != binding["accounts"]
            or any(decision[key] != binding[key] for key in ("work_version", "plan_version"))):
        raise harness_store.HarnessConflict("repair cost snapshot changed; refresh")
    return ResearchEvidenceRecoveryView(**current, cost_decision=decision)


@task_policy
def preview(task_id: str) -> ResearchEvidenceRecoveryView:
    return _view(task_id, store.snapshot(task_id))


@observed("research")
def _repair(execution: harness_runtime.HarnessExecution, receipt: dict[str, Any],
            result: dict[str, Any]) -> None:
    identity, token = execution.identity, execution.owner_token
    approved = receipt["binding"]
    run_context(execution=identity.safe_record(), review_repair_authority_hash=digest(receipt))
    latest = harness_store.read_latest_checkpoint(identity.work_item_id)
    if latest is None or any(latest[key] != approved[key] for key in (
            "checkpoint_id", "artifact_hash")):
        raise harness_store.HarnessConflict("approved repair checkpoint changed after claim")
    revision = harness_store.get_current_revision(identity.task_id)
    envelope = copy.deepcopy(latest["envelope"])
    state = checkpoints._validated_state(envelope, policy_hash=approved["previous_policy_hash"])
    original = copy.deepcopy(state)
    previous = copy.deepcopy(state)
    # This is an expressly approved semantic/implementation handoff, not a claim
    # that the old and new policies were identical. The old artifact stays intact.
    repair_scope = approved["repair_scope"]
    history = state.setdefault("review_repair", {"repair_work_id": approved["repair_work_id"],
        "origin_review_hash": repair_scope["origin_review_hash"],
        "origin_receipt_hash": repair_scope["origin_receipt_hash"],
        "origin_checkpoint": repair_scope["origin_checkpoint"], "admissions": []})
    history["admissions"].append({"receipt_key": receipt["event_key"],
        "receipt_hash": digest(receipt), "attempt_id": identity.attempt_id,
        "policy_hash": approved["research_policy_hash"], "recorded_at": receipt["recorded_at"]})
    envelope["binding"].update(attempt_id=identity.attempt_id, owner_epoch=identity.owner_epoch,
        policy_hash=approved["research_policy_hash"], review_repair_authority_hash=digest(receipt))
    # Old compatibility is evidence about the old bytes, not the new approval.
    envelope["binding"].pop("implementation_compatibility_hash", None)
    path = settings.data_dir / "research" / f"review-repair-{identity.attempt_id}.checkpoint.json"
    latest_id = latest["checkpoint_id"]
    original_points = {p["id"]: p for p in original["points"]}
    editable = set(repair_scope["editable_point_ids"])

    def guard() -> None:
        cost_runtime.check_activity()
        harness_store.require_attempt_owner(attempt_id=identity.attempt_id, owner_token=token)
        if (recovery.execution_hash() != approved["execution_hash"] or
                checkpoints.research_policy_hash(revision["manifest"])
                != approved["research_policy_hash"]):
            raise harness_store.HarnessConflict("approved repair implementation changed")

    def commit(saved_path: Path) -> None:
        nonlocal latest_id, previous
        guard()
        if saved_path != path:
            raise harness_store.HarnessConflict("unexpected repair checkpoint path")
        value = json.loads(path.read_bytes())
        points = {p["id"]: p for p in value["points"]}
        if (any(value.get(key) != original.get(key) for key in ("pages", "source_candidates"))
                or value["cost_action_progress"]["research_material"]
                != original["cost_action_progress"]["research_material"]
                or value["budget"]["no_progress_turns"] != original["budget"]["no_progress_turns"]
                or any(value["budget"][key] != original["budget"][key]
                       for key in ("web_search", "fetch_page"))
                or any(points.get(pid) != point for pid, point in original_points.items()
                       if pid not in editable)):
            raise harness_store.HarnessConflict("repair exceeded its evidence/history authority")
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
                raise harness_store.HarnessConflict("immutable repair checkpoint bytes changed")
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
        manifest=revision["manifest"], on_checkpoint=commit, repair_authority=repair_scope)

    def validator(candidate: dict[str, Any], fetched: set[str] | None) -> list[str]:
        errors = research.validate_material(candidate, fetched)
        return errors or research.review_material_coverage(candidate, progress.context)

    prompt = research._MATERIAL_PROMPT.format(topic=progress.topic, subtopic=progress.subtopic,
        course_context=json.dumps(progress.context, ensure_ascii=False, indent=2))
    prompt += ("\n本次是已获精确授权的独立审查修订。仅处理repair_scope内findings和材料点。"
        "保留原契约、全部有效材料与来源;原stagnant=4是旧作者历史,不得清零。"
        "不外搜/抓新页;已有摘录不足可read_snapshot定位现有快照。"
        "目标大于中点的对称例子和无序反例若由一般规则推出,明确标为教学推导,"
        "不要声称原文给出了相同数字或实际学习者已作答。"
        "学习者作答/先修验证留在后续教学要求。语言API只保留本课内通用机制证据;"
        "不扩重复边界语义/工程实现/性能基准。"
        + json.dumps(repair_scope, ensure_ascii=False))
    try:
        progress.persist()
        material = research._material_loop(prompt, validator, progress.topic,
            f"material:{progress.subtopic}", research_context=progress.context,
            material_filename=None, max_turns=None, restored_progress=progress)
        result["accepted"] = harness_runtime.accept_reviewed_research_material(
            execution=execution, owner_token=token, material=material)
        result["review_passed"] = True
    finally:
        result.update(coverage_review=copy.deepcopy(progress.state.get("coverage_review_receipt")),
            evidence_review=copy.deepcopy(progress.state.get("material_review_receipt")),
            validation_errors=copy.deepcopy(progress.state.get("validation_errors", [])),
            repair_history=copy.deepcopy(progress.state.get("review_repair")),
            action_progress=copy.deepcopy(progress.state.get("cost_action_progress")),
            retained_original_stagnant=progress.state["cost_action_progress"][
                "research_material"]["stagnant"])


@task_policy
def approve_and_execute(task_id: str, request: ResearchReviewRepairApproval,
                        ) -> ResearchEvidenceRecoveryView:
    approval = request.model_dump(mode="json") | {"review_repair": True}
    prior = store.replay(request.work_item_id, request.idempotency_key)
    if prior is not None:
        if prior["receipt"]["binding"]["task_id"] != task_id or prior["receipt"][
                "approval_hash"] != digest(approval):
            raise harness_store.HarnessConflict("repair idempotency key binds a different approval")
        return _view(task_id, prior)
    current = preview(task_id)
    if (current.binding_hash != request.expected_binding_hash
            or current.cost_decision.decision != "allow"):
        raise harness_store.HarnessConflict("review repair needs exact fresh cost allow")
    if (current.binding["repair_phase"] != "review"
            and not current.binding["author_decision"]["allowed"]):
        raise harness_store.HarnessConflict("repair stopped: " +
            current.binding["author_decision"]["reason_code"])
    execution = _execution(task_id, request, current, review_repair=True)
    claimed = store.replay(request.work_item_id, request.idempotency_key)
    assert claimed is not None
    receipt = claimed["receipt"]
    result: dict[str, Any] = {"review_passed": False}

    def failed(error: BaseException) -> None:
        logger.error("Research review repair stopped: %s", execution.identity.attempt_id,
                     exc_info=error)
        result.update(error_type=type(error).__name__, error=str(error)[:2000])
        causes: list[dict[str, str]] = []
        cause = error.__cause__
        while cause is not None and len(causes) < 4:
            causes.append({"type": type(cause).__name__, "message": str(cause)[:1000]})
            cause = cause.__cause__
        result["error_causes"] = causes
        if isinstance(error, cost_runtime.CostControlStop):
            result["cost_decision"] = error.decision.model_dump(mode="json")

    try:
        with execution:
            try:
                _repair(execution, receipt, result)
            except (Exception, cost_runtime.CostControlStop) as error:
                failed(error)
            execution.complete("succeeded" if result["review_passed"] else "blocked",
                terminal={"stage_code": "research", "reason_code": (
                    "review_repair_accepted" if result["review_passed"]
                    else "review_repair_blocked"),
                    **({"cost_decision": result["cost_decision"]}
                       if "cost_decision" in result else {})})
    except (Exception, cost_runtime.CostControlStop) as error:
        failed(error)
    recovery.finish(task_id, receipt, result)
    saved = store.replay(request.work_item_id, request.idempotency_key)
    assert saved is not None
    return _view(task_id, saved).model_copy(update={"created": True})
