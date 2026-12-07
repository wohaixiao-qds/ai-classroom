"""One immutable, user-authorized final counterexample handoff; reads never consume it."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from app.core import harness_store
from app.core.trace import digest
from app.services.harness_research_checkpoint import _safe_path, checkpoint_source

_NAME = "section-final-feedback-continuation.json"
_PROBLEMS = {"partial", "unsupported", "uncertain"}


def _read(proof: dict[str, Any]) -> dict[str, Any]:
    raw = _safe_path(harness_store._ARTIFACT_ROOT, proof["artifact_ref"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != proof["artifact_hash"]:
        raise ValueError("Final counterexample evidence bytes changed")
    value: dict[str, Any] = json.loads(raw)
    return value


def _final_review(receipt: dict[str, Any], material_hash: str) -> dict[str, Any]:
    from app.core.call_budget import PREP_REVIEW_RETRY_POLICY
    from app.services.evidence_review import _review_prompt
    from app.services.harness_reports import verify_gate_report
    from app.services.harness_section_review import section_review_policy_binding
    from app.services.publication import _normalize_model_review

    prior = _read(receipt["final_checkpoint"])
    report = _read(receipt["final_report"])
    semantic = report["semantic_review_record"]
    normalized, _diagnostics = _normalize_model_review(prior, [
        {"id": key} for key in prior["claim_hashes"]])
    if (digest(prior) != receipt["final_review_hash"]
            or prior["review_work_item_id"] != receipt["final_work_item_id"]
            or prior["reviewer"] != section_review_policy_binding()["reviewer"]
            or prior["prompt_hash"] != digest(_review_prompt(
                course_mode=True, review_scope="block"))
            or prior["retry_policy"] != PREP_REVIEW_RETRY_POLICY
            or len(prior["items"]) != len(prior["claim_hashes"])
            or {item["id"] for item in prior["items"]} != set(prior["claim_hashes"])
            or any(item["verdict"] not in {"supported", "partial", "unsupported",
                                          "uncertain", "not_applicable"}
                   for item in normalized["items"])
            or report["material_hash"] != material_hash
            or semantic["contract_hash"] != report["contract_hash"]
            or semantic["record_hash"] != digest({key: value for key, value in semantic.items()
                                                  if key != "record_hash"})
            or semantic["candidate_hash"] != report["content_hash"]
            or semantic["input_hashes"]["blocks"] != prior["input_hash"]
            or semantic["prompt_hashes"]["blocks"] != prior["prompt_hash"]
            or semantic["decisions_hash"] != digest({"blocks": normalized["items"],
                "goals": report.get("goal_review", {}).get("items", [])})
            or normalized != report["model_review"]
            or not verify_gate_report(report["gate_report"],
                candidate_hash=report["content_hash"], contract_hash=report["contract_hash"],
                require_all_passed=True)):
        raise ValueError("Independent final counterexample provenance changed")
    return prior


def _section_claims(inputs: dict[str, Any], section: dict[str, Any]) -> list[dict[str, Any]]:
    from app.services.evidence import material_evidence
    from app.services.publication import _section_claims as claims_for_section

    return claims_for_section(inputs["course"], section,
        {item["id"]: item for item in material_evidence(inputs["material"])},
        planned=next(part for part in inputs["plan"] if part["id"] == section["id"]))


def _validate_target(target: dict[str, Any], inputs: dict[str, Any],
                     prior: dict[str, Any], policy: dict[str, str]) -> None:
    section = _read(target["candidate"])
    accepted = _read(target["accepted_review"])
    claims = _section_claims(inputs, section)
    ids = {item["id"] for item in claims}
    items = accepted["review"]["items"]
    issues = [item for item in prior["items"]
              if item["id"] in ids and item["verdict"] in _PROBLEMS]
    binding = accepted["binding"]
    course_meta = {key: inputs["course"].get(key) for key in
                   ("id", "title", "version", "scenario", "meta")}
    if (accepted.get("schema_version") != 1 or accepted.get("kind") != "section_review"
            or accepted["receipt_hash"] != digest({key: value for key, value in accepted.items()
                                                    if key != "receipt_hash"})
            or accepted["policy"] != policy or accepted["claims"] != claims
            or binding["candidate_hash"] != target["candidate"]["artifact_hash"]
            or binding["section_hash"] != digest(section)
            or binding["context_hash"] != digest(inputs["context"])
            or binding["material_hash"] != inputs["context"]["material_hash"]
            or binding["course_meta_hash"] != digest(course_meta)
            or binding["plan_hash"] != digest(inputs["plan"])
            or binding["learning_goal_hash"] != digest(inputs["learning_goal"])
            or section["id"] != inputs["planned"]["id"]
            or len(items) != len(ids) or {item["id"] for item in items} != ids
            or any(item["verdict"] not in {"supported", "exemplary"} for item in items)
            or not issues or issues != target["issues"]
            or any(prior["claim_hashes"].get(claim["id"]) != digest(claim)
                   for claim in claims)):
        raise ValueError("Final repair must bind an accepted exact section and new issues")


def load_continuation(work: dict[str, Any], revision: dict[str, Any],
                      latest: dict[str, Any] | None) -> dict[str, Any] | None:
    """Authenticate only this local policy transition; retain original counters/limits."""
    from app.services.harness_plan_checkpoint import plan_policy_hash, plan_policy_sources
    from app.services.harness_runtime import _frozen_prep_inputs
    from app.services.harness_section_review import section_review_policy_binding

    path = (harness_store._ARTIFACT_ROOT / work["task_id"] / work["revision_id"] / _NAME)
    if not path.exists():
        return None
    receipt: dict[str, Any] = json.loads(path.read_bytes())
    snapshot = harness_store.get_runtime_snapshot(work["task_id"])
    task = snapshot["task"]
    by_id = {item["work_item_id"]: item for item in snapshot["work_items"]}
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") != "section_final_feedback_continuation"
            or any(receipt[key] != work[key] for key in ("task_id", "revision_id"))
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or receipt["contract_hash"] != task["contract_hash"]
            or receipt["budget_run_id"] != task["active_budget_run"]["budget_run_id"]
            or receipt["to_policy_hash"] != plan_policy_hash()
            or receipt["review_policy"] != section_review_policy_binding()
            or receipt["resource_policy"] != revision["manifest"]["resource_policy"]
            or receipt["prep_seconds"] != revision["manifest"]["resource_policy"]["prep_seconds"]
            or receipt["inputs"] != {key: item["input_fingerprint"] for key, item in by_id.items()
                                     if item["kind"] in {"section", "final_review",
                                                         "publication_preview"}}
            or set(receipt["from_checkpoints"]) != {key for key, item in by_id.items()
                                                    if item["kind"] == "section"}
            or not receipt["targets"]
            or not set(receipt["targets"]).issubset(receipt["from_checkpoints"])
            or not receipt["authorization"]["user_quote"]
            or receipt["authorization"]["writes_per_feedback"] != 1
            or receipt["authorization"]["budget_increase"] is not False):
        raise ValueError("Final feedback continuation identity or authorization changed")
    if receipt["current_sources"] != plan_policy_sources():
        raise ValueError("Final feedback continuation implementation changed")
    inputs_by_id = {}
    for wid, origin in receipt["from_checkpoints"].items():
        envelope = _read(origin)
        binding = envelope["binding"]
        if (any(binding[key] != receipt[key] for key in (
                "task_id", "revision_id", "budget_run_id", "contract_hash"))
                or binding["work_item_id"] != wid
                or binding["policy_hash"] != receipt["from_policy_hash"]
                or binding["input_fingerprint"] != receipt["inputs"][wid]
                or binding["context_hash"] != digest(envelope["context"])):
            raise ValueError("Final feedback original checkpoint changed")
        if wid in receipt["targets"]:
            original_inputs = _frozen_prep_inputs(snapshot, wid)
            if envelope["context"] != original_inputs["context"]:
                raise ValueError("Final feedback dependencies changed")
            inputs_by_id[wid] = original_inputs
    sample = next(iter(inputs_by_id.values()))
    prior = _final_review(receipt, sample["context"]["material_hash"])
    for wid, target in receipt["targets"].items():
        _validate_target(target, inputs_by_id[wid], prior, receipt["review_policy"])
        origin = _read(receipt["from_checkpoints"][wid])
        if origin["state"]["candidate_section"] != _read(target["candidate"]):
            raise ValueError("Final feedback checkpoint no longer identifies its accepted draft")
    if latest is not None:
        origin = receipt["from_checkpoints"][work["work_item_id"]]
        if checkpoint_source(latest) != checkpoint_source(origin):
            binding = latest["envelope"]["binding"]
            if (binding.get("budget_compatibility_hash") != digest(receipt)
                    or binding["policy_hash"] != receipt["to_policy_hash"]
                    or binding["budget_run_id"] != receipt["budget_run_id"]):
                raise ValueError("Final feedback checkpoint is not its authorized descendant")
    return receipt


def pending_final_sections(inputs: dict[str, Any], work: dict[str, Any]) -> set[str]:
    receipt = load_continuation(work, inputs["snapshot"]["revision"], None)
    if receipt is None:
        return set()
    prior = _read(receipt["final_checkpoint"])
    pending = set()
    for item in inputs["snapshot"]["work_items"]:
        if item["kind"] != "section" or not item.get("candidate_ref"):
            continue
        section = _read({"artifact_ref": item["candidate_ref"],
                         "artifact_hash": item["candidate_hash"]})
        claims = {claim["id"]: digest(claim) for claim in _section_claims(inputs, section)}
        if any(finding["verdict"] in _PROBLEMS
               and claims.get(finding["id"]) == prior["claim_hashes"].get(finding["id"])
               for finding in prior["items"]):
            pending.add(item["work_item_id"])
    return pending


def final_feedback_alternative(state: dict[str, Any], inputs: dict[str, Any],
                               work: dict[str, Any]) -> str | None:
    """A normal owner checkpoint persists the grant; repeated reads return the same token."""
    receipt = load_continuation(work, inputs["snapshot"]["revision"], None)
    if receipt is None or work["work_item_id"] not in receipt["targets"]:
        return None
    target = receipt["targets"][work["work_item_id"]]
    sid = inputs["planned"]["id"]
    feedback = state["runtime"]["feedback"].get(sid, {})
    token = digest({"continuation_hash": digest(receipt), "target": target})
    grants = state["runtime"]["autonomy"]["section_grants"].get(sid, [])
    if any(grant["decision"].get("alternative_evidence") == token for grant in grants):
        return None
    if (work["candidate_hash"] != target["candidate"]["artifact_hash"]
            or feedback.get("issues") != target["issues"]
            or feedback.get("rejected_section") != _read(target["candidate"])):
        return None
    return token
