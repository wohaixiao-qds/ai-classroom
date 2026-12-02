"""Bounded upstream feedback within one contract, using existing owners and loops."""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from app.core import harness_store as store
from app.core.artifacts import atomic_json
from app.core.trace import digest
from app.services.harness_plan_checkpoint import plan_policy_hash


def _require_owner(execution: Any) -> None:
    from app.services.harness_runtime import _require_review_owner

    _require_review_owner(execution, execution.owner_token)


def return_plan_to_author(execution: Any, inputs: dict[str, Any],
                          checked: dict[str, Any]) -> dict[str, Any] | None:
    """Persist exact independent feedback, then hand it to its authorized author."""
    planned = inputs["planned"]
    check = planned.get("goal_check")
    issues = [item for item in checked.get("issues", [])
              if item.get("contract_hash") == digest(check)
              and item.get("issue_type") in {
                  "evidence_unsupported", "goal_mismatch", "missing_evidence"}
              and item.get("target_field") in {
                  "goal_check.question", "goal_check.pass_rule"}]
    if not issues:
        return None
    snapshot = store.get_runtime_snapshot(execution.identity.task_id)
    plan = next(item for item in snapshot["work_items"] if item["kind"] == "plan")
    latest = store.read_latest_checkpoint(plan["work_item_id"])
    if latest is None or plan["status"] != "accepted":
        raise ValueError("Upstream repair requires a registered accepted Plan")
    section = store.get_work_item(inputs["work"]["work_item_id"])
    feedback = {"schema_version": 1, "kind": "accepted_plan_feedback",
                "task_id": execution.identity.task_id,
                "revision_id": execution.identity.revision_id,
                "section_work_item_id": section["work_item_id"],
                "section_id": planned["id"], "course": inputs["course"],
                "section_candidate_hash": section["candidate_hash"],
                "plan": plan, "plan_checkpoint": {key: latest[key] for key in (
                    "checkpoint_id", "artifact_ref", "artifact_hash")},
                "source_report": checked["report"], "issues": issues,
                "downstream": [item for item in snapshot["work_items"]
                               if item["kind"] in {
                                   "section", "final_review", "publication_preview"}]}
    raw = json.dumps(feedback, ensure_ascii=False, indent=2, allow_nan=False).encode()
    feedback_hash = hashlib.sha256(raw).hexdigest()
    ref = (f"{execution.identity.task_id}/{execution.identity.revision_id}/"
           f"{plan['work_item_id']}/upstream-feedback/{feedback_hash}.json")
    atomic_json(store._ARTIFACT_ROOT / ref, feedback, expected_hash="missing",
        before_commit=lambda: _require_owner(execution))
    envelope = copy.deepcopy(latest["envelope"])
    envelope["binding"]["policy_hash"] = plan_policy_hash()
    state = envelope["state"]
    old_sections = copy.deepcopy(state["sections"])
    runtime = state["runtime"]
    normalized = [{**item, "section_ids": [planned["id"]],
                   "failure_type": "evidence_unsupported"} for item in issues]
    # A rejected attribution may be repeated by this same section's objective.
    # Allow only that named objective to be checked; contract goals stay frozen.
    normalized.append({"id": f"{planned['id']}:upstream-goal",
        "section_ids": [planned["id"]], "target_field": "goal",
        "failure_type": "evidence_unsupported", "verdict": "partial",
        "original_text": planned.get("goal", ""),
        "reason": "核对本节目标是否重复同一被拒的归因断言；只收窄证据边界，保留整课必需操作。"
                  + "；".join(str(item.get("reason", "")) for item in issues)})
    runtime["plan_history"].append({"revision": runtime["plan_revision"],
        "sections": old_sections, "reason": "downstream_review_counterexample",
        "upstream_feedback": {"artifact_ref": ref, "artifact_hash": feedback_hash}})
    runtime["planning_draft"] = {"sections": old_sections,
        "candidate_hash": digest(old_sections), "baseline": old_sections,
        "issues": normalized, "lookup_evidence_ids": []}
    runtime["plan_errors"] = [str(item.get("reason", "")) for item in issues]
    from app.agent.prep import (
        _content_calls,
        _grant_plan_turn,
        _plan_call_limit,
        _planning_body_reserve,
    )

    # A new independently evidenced upstream error may use an existing spare
    # extension slot; it never resets calls or creates an unbounded repair pool.
    author_state = {**runtime, "planning_draft": runtime["planning_draft"]}
    policy = runtime["planning_policy"]
    if (runtime.get("autonomy")
            and _content_calls(author_state, "plan") == _plan_call_limit(author_state)):
        from app.core.call_budget import CallBudget, prep_local_budget_path
        from app.core.harness_resources import shared_capacity

        scope = (execution.identity.task_id, execution.identity.revision_id)
        budget = CallBudget(prep_local_budget_path(scope), harness_scope=scope,
            review_policy=snapshot["revision"]["manifest"].get("prep_review_retry_policy"))
        capacity = shared_capacity(execution.ledger.data)
        if not _grant_plan_turn(author_state, inputs["material"], budget=budget,
                available_seconds=capacity["seconds"], shared=capacity,
                alternative_evidence=feedback_hash):
            raise ValueError("upstream_plan_continuation_denied:" + policy["decision"])
    elif (_content_calls(author_state, "plan") == _plan_call_limit(author_state)
            and len(policy["grants"]) < policy["max_extra_calls"]):
        reserve, body_seconds = _planning_body_reserve(old_sections, inputs["material"])
        policy["grants"].append({"after_calls": _content_calls(author_state, "plan"),
            "review_hash": digest(old_sections), "elapsed_s": runtime["elapsed_s"],
            "reserve": reserve, "body_seconds": body_seconds,
            "authorization_hash": feedback_hash})
        policy["decision"] = "独立下游反例触发一次既有有界规划返修，原调用与总上限保留"
    runtime.update(phase="planning", halt_reason="", stop_code="",
                   resume_policy="continue_checkpoint")
    state["sections"] = None
    return store.return_section_plan_revision(
        attempt_id=execution.identity.attempt_id, owner_token=execution.owner_token,
        plan_work_item_id=plan["work_item_id"], accepted_plan_hash=plan["accepted_hash"],
        section_work_item_id=section["work_item_id"],
        candidate_hash=section["candidate_hash"], feedback_ref=ref,
        feedback_hash=feedback_hash, checkpoint=envelope,
        expected_checkpoint_id=latest["checkpoint_id"])


def prepare_plan_rebases(execution: Any, sections: list[dict[str, Any]],
                         plan_candidate_hash: str) -> list[dict[str, Any]] | None:
    """Rebind saved bodies to the newly reviewed Plan without rewriting their bytes."""
    latest_plan = store.read_latest_checkpoint(execution.identity.work_item_id)
    if latest_plan is None:
        return None
    history = latest_plan["envelope"]["state"]["runtime"]["plan_history"]
    event = next((item for item in reversed(history) if item.get("upstream_feedback")), None)
    if event is None:
        return None
    pointer = event["upstream_feedback"]
    raw = store._verify_artifact(pointer["artifact_ref"], pointer["artifact_hash"])
    feedback = json.loads(raw)
    original = event["sections"]
    if [item["id"] for item in original] != [item["id"] for item in sections]:
        raise ValueError("Upstream repair cannot change section identities or order")
    from app.services.evidence import resolve_plan_evidence
    from app.services.harness_runtime import _plan_material

    snapshot = store.get_runtime_snapshot(execution.identity.task_id)
    material, contract, _research = _plan_material(snapshot, execution.identity.work_item_id)
    resolved, errors = resolve_plan_evidence(sections, material, require_explicit=True)
    if errors or resolved != sections:
        raise ValueError("Revised Plan evidence assignment does not match its material")
    named = {feedback["section_id"]}
    for old, new in zip(original, sections, strict=True):
        changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
        if changed and (old["id"] not in named
                        or changed - {"goal", "goal_check", "evidence_ids", "covers"}):
            raise ValueError("Upstream repair changed fields outside the exact diagnosis")
    result = []
    for item in snapshot["work_items"]:
        if item["kind"] not in {"section", "final_review", "publication_preview"}:
            continue
        work = {**item, "task_id": execution.identity.task_id}
        rebase: dict[str, Any] = {"work_item_id": item["work_item_id"], "previous": {
            key: item[key] for key in (
                "input_fingerprint", "candidate_hash", "accepted_hash", "status")}}
        checkpoint = store.read_latest_checkpoint(item["work_item_id"])
        if item["kind"] == "section" and checkpoint is not None:
            envelope = copy.deepcopy(checkpoint["envelope"])
            envelope["binding"]["policy_hash"] = plan_policy_hash()
            envelope["context"].update(plan_candidate_hash=plan_candidate_hash,
                                       plan_sections_hash=digest(sections))
            envelope["state"]["sections"] = copy.deepcopy(sections)
            envelope["state"]["runtime"]["plan_revision"] = (
                latest_plan["envelope"]["state"]["runtime"]["plan_revision"])
            envelope["state"]["runtime"]["plan_history"].append({
                "sections": original, "revision": envelope["state"]["runtime"]["plan_revision"],
                "dependency_rebase": {"plan_candidate_hash": plan_candidate_hash,
                                      "policy_hash": plan_policy_hash()}})
            envelope["state"]["runtime"].update(halt_reason="", stop_code="",
                                                resume_policy="continue_checkpoint")
            if item.get("candidate_ref"):
                envelope["state"]["candidate_section"] = json.loads(store._verify_artifact(
                    item["candidate_ref"], item["candidate_hash"]))
            rebase.update(checkpoint=envelope, checkpoint_id=checkpoint["checkpoint_id"])
            _seed_unchanged_review(execution, work, original, sections,
                checkpoint["envelope"]["context"], envelope["context"],
                feedback["course"], material, contract.goal)
        result.append(rebase)
    return result


def _seed_unchanged_review(execution: Any, work: dict[str, Any],
                           old_plan: list[dict[str, Any]], plan: list[dict[str, Any]],
                           old_context: dict[str, Any], context: dict[str, Any],
                           course: dict[str, Any], material: dict[str, Any],
                           learning_goal: str) -> None:
    from app.services.harness_section_review import (
        _gate_inputs,
        _load_receipt,
        section_receipt_path,
        section_review_policy_binding,
    )

    if not work.get("candidate_hash"):
        return
    section = json.loads(store._verify_artifact(work["candidate_ref"], work["candidate_hash"]))
    _gates, errors, old_claims, _part = _gate_inputs(course, section,
        material, old_plan, learning_goal, work["candidate_hash"],
        digest(old_context), None)
    if any(errors.values()):
        return
    old_path = section_receipt_path(work, work["candidate_hash"], old_plan)
    if not old_path.exists():
        return
    stored = json.loads(old_path.read_bytes())
    policy = section_review_policy_binding()
    previous, _fingerprint, error = _load_receipt(old_path, stored["binding"], old_claims, policy)
    if error or previous is None or stored["binding"]["context_hash"] != digest(old_context):
        return
    _gates, errors, claims, _part = _gate_inputs(course, section,
        material, plan, learning_goal, work["candidate_hash"],
        digest(context), None)
    # Reuse complete exact claims only. A changed assignment or question stays unreviewed.
    if any(errors.values()) or claims != old_claims:
        return
    payload = {key: copy.deepcopy(stored[key]) for key in ("schema_version", "kind", "policy")}
    payload.update(binding={**stored["binding"], "context_hash": digest(context),
                            "plan_hash": digest(plan)}, claims=claims, review=previous,
                   rebound_from={"artifact_ref": str(old_path.relative_to(store._ARTIFACT_ROOT)),
                                 "artifact_hash": hashlib.sha256(
                                     old_path.read_bytes()).hexdigest()})
    path = section_receipt_path(work, work["candidate_hash"], plan)
    if not path.exists():
        atomic_json(path, {**payload, "receipt_hash": digest(payload)}, expected_hash="missing",
            before_commit=lambda: _require_owner(execution))
