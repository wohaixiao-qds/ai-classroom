"""Registered Prep state for one Harness Plan or section, without a legacy binding."""
from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from app.core import harness_store
from app.core.artifacts import atomic_json
from app.core.call_budget import HarnessExecutionIdentity
from app.core.config import settings
from app.core.harness_resources import resource_policy
from app.core.llm import effective_model
from app.core.trace import digest
from app.services.harness_research_checkpoint import _safe_path, checkpoint_source
from app.services.research_progress import CheckpointCommitError


def _resource_continuation(
    path: Path, work: dict[str, Any], revision: dict[str, Any],
    latest: dict[str, Any], policy: str,
) -> dict[str, Any]:
    """Bind an explicit successor BudgetRun to its exact retained Plan checkpoint."""
    from app.services.evidence_review import plan_review_policy_binding

    receipt: dict[str, Any] = json.loads(path.read_bytes())
    root = receipt["from_checkpoint"]
    raw = _safe_path(harness_store._ARTIFACT_ROOT, root["artifact_ref"]).read_bytes()
    envelope = json.loads(raw)
    binding, state = envelope["binding"], envelope["state"]
    prior_raw = path.with_name("plan-budget-settlement.json").read_bytes()
    prior = json.loads(prior_raw)
    budget = next((item for item in harness_store.list_budget_runs(work["task_id"])
                   if item["budget_run_id"] == receipt["budget_run_id"]), None)
    source_root = Path(__file__).resolve().parents[1]
    is_root = checkpoint_source(latest) == checkpoint_source(root)
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") != "plan_resource_continuation"
            or receipt.get("to_policy_hash") != policy
            or any(receipt.get(key) != work[key] for key in (
                "task_id", "revision_id", "work_item_id"))
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or receipt["input_fingerprint"] != work["input_fingerprint"]
            or receipt["contract_hash"] != binding["contract_hash"]
            or receipt["from_policy_hash"] != binding["policy_hash"]
            or receipt["context_hash"] != digest(envelope["context"])
            or receipt["state_hash"] != digest(state)
            or receipt["review_policy"] != plan_review_policy_binding()
            or hashlib.sha256(raw).hexdigest() != root["artifact_hash"]
            or hashlib.sha256(prior_raw).hexdigest() != receipt["prior_receipt_sha256"]
            or digest(prior) != binding.get("budget_compatibility_hash")
            or prior["to_policy_hash"] != binding["policy_hash"]
            or receipt["previous_budget_run_id"] != binding["budget_run_id"]
            or budget is None
            or budget["authorization_hash"] != receipt["authorization_hash"]
            or budget["authorization"].get("recovery_basis") != receipt["recovery_basis"]
            or receipt["recovery_basis"]["budget_run_id"] != binding["budget_run_id"]
            or state["runtime"]["stop_code"] != "budget_exhausted"
            or state["runtime"]["resume_policy"] != "new_budget_required"
            or any(hashlib.sha256((source_root / name).read_bytes()).hexdigest() != value
                   for name, value in receipt["current_sources"].items())
            or (not is_root and (
                latest["envelope"]["binding"].get("budget_compatibility_hash") != digest(receipt)
                or latest["envelope"]["binding"]["budget_run_id"] != receipt["budget_run_id"]
                or latest["envelope"]["binding"]["policy_hash"] != policy))):
        raise ValueError("Explicit Plan resource continuation changed or is not applicable")
    _validate_state(state, envelope["context"])
    return receipt


def _author_continuation(
    path: Path, work: dict[str, Any], revision: dict[str, Any],
    latest: dict[str, Any], policy: str,
) -> dict[str, Any]:
    """Verify a user-authorized extra author turn against its exact retained draft."""
    from app.services.evidence_review import plan_review_policy_binding

    receipt: dict[str, Any] = json.loads(path.read_bytes())
    root = receipt["from_checkpoint"]
    raw = _safe_path(harness_store._ARTIFACT_ROOT, root["artifact_ref"]).read_bytes()
    envelope = json.loads(raw)
    binding, state = envelope["binding"], envelope["state"]
    prior_name = receipt.get("prior_receipt_name", "plan-resource-continuation.json")
    if (Path(prior_name).name != prior_name
            or not (prior_name == "plan-resource-continuation.json"
                    or prior_name == "plan-author-continuation.json"
                    or (prior_name.startswith("plan-author-continuation-")
                        and prior_name.endswith(".json")))):
        raise ValueError("Plan author continuation prior receipt is invalid")
    prior_raw = path.with_name(prior_name).read_bytes()
    runtime = state["runtime"]
    grant = receipt["author_grant"]
    source_root = Path(__file__).resolve().parents[1]
    is_root = checkpoint_source(latest) == checkpoint_source(root)
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") != "plan_author_continuation"
            or receipt.get("to_policy_hash") != policy
            or any(receipt.get(key) != work[key] for key in (
                "task_id", "revision_id", "work_item_id"))
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or receipt["input_fingerprint"] != work["input_fingerprint"]
            or receipt["contract_hash"] != binding["contract_hash"]
            or receipt["from_policy_hash"] != binding["policy_hash"]
            or receipt["budget_run_id"] != binding["budget_run_id"]
            or receipt["context_hash"] != digest(envelope["context"])
            or receipt["state_hash"] != digest(state)
            or receipt["review_policy"] != plan_review_policy_binding()
            or hashlib.sha256(raw).hexdigest() != root["artifact_hash"]
            or hashlib.sha256(prior_raw).hexdigest() != receipt["prior_receipt_sha256"]
            or digest(json.loads(prior_raw)) != binding.get("budget_compatibility_hash")
            or runtime["stop_code"] != receipt["authorization"].get(
                "previous_stop_code", "budget_exhausted")
            or runtime["resume_policy"] != receipt["authorization"].get(
                "previous_resume_policy", "new_budget_required")
            or runtime["stop_code"] not in {"budget_exhausted", "quality_rejected"}
            or receipt["authorization"]["previous_author_used"] != runtime["stage_calls"]["plan"]
            or receipt["authorization"]["previous_author_limit"] != (
                runtime["planning_policy"]["base_calls"]
                + len(runtime["planning_policy"]["grants"]))
            or receipt["authorization"]["additional_author_turns"] != 1
            or receipt["authorization"]["new_author_limit"] != runtime["stage_calls"]["plan"] + 1
            or grant["after_calls"] != runtime["stage_calls"]["plan"]
            or grant["review_hash"] != runtime["planning_draft"]["candidate_hash"]
            or grant["elapsed_s"] != runtime["elapsed_s"]
            or grant["authorization_hash"] != digest(receipt["authorization"])
            or not receipt["authorization"].get("reason")
            or any(hashlib.sha256((source_root / name).read_bytes()).hexdigest() != value
                   for name, value in receipt["current_sources"].items())
            or (not is_root and (
                latest["envelope"]["binding"].get("budget_compatibility_hash") != digest(receipt)
                or latest["envelope"]["binding"]["budget_run_id"] != receipt["budget_run_id"]
                or latest["envelope"]["binding"]["policy_hash"] != policy
                or latest["envelope"]["state"]["runtime"]["planning_policy"]["grants"][
                    len(runtime["planning_policy"]["grants"])] != grant))):
        raise ValueError("Explicit Plan author continuation changed or is not applicable")
    _validate_state(state, envelope["context"])
    return receipt


def _admission_continuation(
    path: Path, work: dict[str, Any], revision: dict[str, Any],
    latest: dict[str, Any], policy: str,
) -> dict[str, Any]:
    """Bind a completed loop's exact audit to an explicit acceptance-only repair."""
    from app.services.evidence_review import plan_review_policy_binding

    receipt: dict[str, Any] = json.loads(path.read_bytes())
    root = receipt["from_checkpoint"]
    raw = _safe_path(harness_store._ARTIFACT_ROOT, root["artifact_ref"]).read_bytes()
    envelope = json.loads(raw)
    binding, state = envelope["binding"], envelope["state"]
    runtime = state["runtime"]
    prior_name = receipt["prior_receipt_name"]
    if Path(prior_name).name != prior_name:
        raise ValueError("Plan admission continuation prior receipt is invalid")
    prior_raw = path.with_name(prior_name).read_bytes()
    source_root = Path(__file__).resolve().parents[1]
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") != "plan_admission_continuation"
            or receipt["to_policy_hash"] != policy
            or any(receipt.get(key) != work[key] for key in (
                "task_id", "revision_id", "work_item_id"))
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or receipt["input_fingerprint"] != work["input_fingerprint"]
            or receipt["contract_hash"] != binding["contract_hash"]
            or receipt["budget_run_id"] != binding["budget_run_id"]
            or receipt["from_policy_hash"] != binding["policy_hash"]
            or receipt["context_hash"] != digest(envelope["context"])
            or receipt["state_hash"] != digest(state)
            or receipt["review_policy"] != plan_review_policy_binding()
            or hashlib.sha256(raw).hexdigest() != root["artifact_hash"]
            or hashlib.sha256(prior_raw).hexdigest() != receipt["prior_receipt_sha256"]
            or digest(json.loads(prior_raw)) != binding.get("budget_compatibility_hash")
            or runtime["phase"] != "plan_reviewed" or runtime["plan_errors"]
            or runtime["stop_code"] or runtime["candidate_plan"]["status"] != "accepted"
            or state["sections"] != runtime["candidate_plan"]["sections"]
            or hashlib.sha256(Path(runtime["plan_review_path"]).read_bytes()).hexdigest()
            != receipt["audit_sha256"]
            or any(hashlib.sha256((source_root / name).read_bytes()).hexdigest() != value
                   for name, value in receipt["current_sources"].items())
            or (checkpoint_source(latest) != checkpoint_source(root) and (
                latest["envelope"]["binding"].get("budget_compatibility_hash") != digest(receipt)
                or latest["envelope"]["binding"]["policy_hash"] != policy
                or latest["envelope"]["binding"]["budget_run_id"] != receipt["budget_run_id"]))):
        raise ValueError("Explicit Plan admission continuation changed or is not applicable")
    _validate_state(state, envelope["context"])
    return receipt


def _budget_compatibility(
    work: dict[str, Any], revision: dict[str, Any], latest: dict[str, Any], policy: str,
) -> dict[str, Any] | None:
    """Verify one explicitly authorized settlement against its immutable old checkpoint."""
    from app.core import cost_checkpoint

    resource = cost_checkpoint.compatibility(work, revision, latest, policy)
    if resource is not None:
        return resource
    path = (harness_store._ARTIFACT_ROOT / work["task_id"] / work["revision_id"]
            / work["work_item_id"] / "plan-budget-settlement.json")
    admission_path = path.with_name("plan-admission-continuation.json")
    if admission_path.exists():
        return _admission_continuation(admission_path, work, revision, latest, policy)
    author_path = path.with_name("plan-author-continuation.json")
    author_paths = list(path.parent.glob("plan-author-continuation-*.json"))
    if author_path.exists():
        author_paths.append(author_path)
    if author_paths:
        author_path = max(author_paths, key=lambda item: json.loads(item.read_bytes())[
            "from_checkpoint"]["checkpoint_id"])
        return _author_continuation(author_path, work, revision, latest, policy)
    resource_path = path.with_name("plan-resource-continuation.json")
    if resource_path.exists():
        return _resource_continuation(resource_path, work, revision, latest, policy)
    if not path.exists():
        return None
    from app.services.evidence_review import plan_review_policy_binding

    receipt: dict[str, Any] = json.loads(path.read_bytes())
    root = receipt["from_checkpoint"]
    raw = _safe_path(harness_store._ARTIFACT_ROOT, root["artifact_ref"]).read_bytes()
    envelope = json.loads(raw)
    binding, state = envelope["binding"], envelope["state"]
    runtime = state["runtime"]
    source_root = Path(__file__).resolve().parents[1]
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") != "plan_budget_settlement"
            or receipt.get("to_policy_hash") != policy
            or any(receipt.get(key) != work[key] for key in (
                "task_id", "revision_id", "work_item_id"))
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or receipt["budget_run_id"] != latest["envelope"]["binding"]["budget_run_id"]
            or receipt["from_policy_hash"] != binding["policy_hash"]
            or receipt["input_fingerprint"] != work["input_fingerprint"]
            or receipt["contract_hash"] != binding["contract_hash"]
            or receipt["context_hash"] != digest(envelope["context"])
            or receipt["state_hash"] != digest(state)
            or receipt["draft_hash"] != digest(runtime["planning_draft"])
            or receipt["review_policy"] != plan_review_policy_binding()
            or hashlib.sha256(raw).hexdigest() != root["artifact_hash"]
            or runtime["stop_code"] != "budget_exhausted"
            or runtime["resume_policy"] != "new_budget_required"
            or runtime["stage_calls"] != {"plan": 3}
            or runtime["planning_policy"]["grants"] != []
            or state.get("plan") is not None
            or not runtime["plan_review"].get("claims")
            or not receipt.get("settlement_evidence")
            or any(hashlib.sha256((source_root / name).read_bytes()).hexdigest() != value
                   for name, value in receipt["current_sources"].items())
            or (checkpoint_source(latest) != checkpoint_source(root)
                and (latest["envelope"]["binding"].get("budget_compatibility_hash")
                     != digest(receipt)
                     or latest["envelope"]["binding"]["policy_hash"] != policy))):
        raise ValueError("Explicit Plan budget settlement changed or is not applicable")
    _validate_state(state, envelope["context"])
    return receipt


def _section_author_continuation(
    path: Path, work: dict[str, Any], revision: dict[str, Any],
    latest: dict[str, Any] | None,
) -> dict[str, Any]:
    """Verify one finite author grant and exact implementation transition."""
    from app.services.harness_section_review import section_review_policy_binding

    receipt: dict[str, Any] = json.loads(path.read_bytes())
    origin = receipt["from_checkpoint"]
    raw = _safe_path(harness_store._ARTIFACT_ROOT, origin["artifact_ref"]).read_bytes()
    envelope = json.loads(raw)
    binding, state = envelope["binding"], envelope["state"]
    runtime = state["runtime"]
    sid = envelope["context"]["section_id"]
    grant = receipt["section_write_grants"][sid]
    authorization = receipt["authorization"]
    previous_grants = runtime.get("section_write_grants", {})
    previous_grant = previous_grants.get(sid, {})
    source_root = Path(__file__).resolve().parents[1]
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") != "section_author_continuation"
            or any(receipt.get(key) != work[key] for key in (
                "task_id", "revision_id", "work_item_id", "input_fingerprint"))
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or receipt["from_policy_hash"] != binding["policy_hash"]
            or receipt["to_policy_hash"] != plan_policy_hash()
            or any(receipt[key] != binding[key] for key in ("contract_hash", "budget_run_id"))
            or hashlib.sha256(raw).hexdigest() != origin["artifact_hash"]
            or receipt["state_hash"] != digest(state)
            or receipt["context_hash"] != digest(envelope["context"])
            or receipt["review_policy"] != section_review_policy_binding()
            or receipt["prep_seconds"] != runtime["prep_seconds"]
            or receipt["allocation_seconds"] != runtime["allocation_seconds"]
            or receipt.get("previous_write_grants", {}) != previous_grants
            or set(receipt["section_write_grants"]) != {sid}
            or grant != {"writes": previous_grant.get("writes", 0)
                         + authorization["additional_writes"],
                         "turns": previous_grant.get("turns", 0)
                         + authorization["additional_author_turns"],
                         "authorization_hash": digest(authorization)}
            or type(authorization["additional_writes"]) is not int
            or not 0 < authorization["additional_writes"] <= 2
            or type(authorization["additional_author_turns"]) is not int
            or not (authorization["additional_writes"]
                    <= authorization["additional_author_turns"] <= 3)
            or authorization["previous_author_used"] != runtime["stage_calls"][f"section:{sid}"]
            or authorization["previous_author_limit"] != runtime["section_budgets"][sid]["turns"]
            or not authorization.get("user_quote") or not authorization.get("reason")
            or any(hashlib.sha256((source_root / name).read_bytes()).hexdigest() != value
                   for name, value in receipt["current_sources"].items())):
        raise ValueError("Section author continuation changed its finite authorized scope")
    for dependency in receipt["accepted_dependencies"]:
        item = harness_store.get_work_item(dependency["work_item_id"])
        data = _safe_path(harness_store._ARTIFACT_ROOT, dependency["artifact_ref"]).read_bytes()
        if (item["status"] != "accepted" or item["accepted_ref"] != dependency["artifact_ref"]
                or item["accepted_hash"] != dependency["artifact_hash"]
                or hashlib.sha256(data).hexdigest() != dependency["artifact_hash"]):
            raise ValueError("Section author continuation accepted dependency changed")
    if latest is None:
        raise ValueError("Section author continuation requires its registered checkpoint")
    if checkpoint_source(latest) != checkpoint_source(origin):
        current = latest["envelope"]["binding"]
        if (current.get("budget_compatibility_hash") != digest(receipt)
                or current["policy_hash"] != receipt["to_policy_hash"]
                or current["budget_run_id"] != receipt["budget_run_id"]):
            raise ValueError("Section checkpoint is not a descendant of its author grant")
    return receipt


def section_resource_continuation(
    work: dict[str, Any], revision: dict[str, Any], latest: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Verify the explicit writing-time grant without rewriting accepted evidence."""
    from app.core import cost_checkpoint

    resource = cost_checkpoint.compatibility(work, revision, latest, plan_policy_hash())
    if resource is not None:
        return resource
    if revision.get("resource_execution_policy", {}).get("handoff_hash"):
        # New work created after handoff cannot activate an old standalone grant.
        return None
    from app.services.section_final_continuation import load_continuation

    final_feedback = load_continuation(work, revision, latest)
    if final_feedback is not None:
        return final_feedback
    author_root = (harness_store._ARTIFACT_ROOT / work["task_id"] / work["revision_id"]
                   / work["work_item_id"])
    author_paths = list(author_root.glob("section-author-continuation*.json"))
    applicable = [path for path in author_paths if json.loads(path.read_bytes()).get(
        "input_fingerprint") == work["input_fingerprint"]]
    if applicable:
        author_path = max(applicable, key=lambda item: json.loads(item.read_bytes())[
            "from_checkpoint"]["checkpoint_id"])
        return _section_author_continuation(author_path, work, revision, latest)
    if latest is not None:
        envelope = latest["envelope"]
        rebases = [item["dependency_rebase"] for item in
                   envelope["state"]["runtime"].get("plan_history", [])
                   if item.get("dependency_rebase")]
        if rebases and envelope["binding"]["policy_hash"] == plan_policy_hash():
            current = rebases[-1]
            if (current["policy_hash"] != plan_policy_hash()
                    or current["plan_candidate_hash"]
                    != envelope["context"]["plan_candidate_hash"]):
                raise ValueError("Registered Plan dependency rebase changed")
            # Explicit grants are already realized in this registered state.
            # Their old accepted-Plan prerequisite must not be re-applied.
            return None
    path = (harness_store._ARTIFACT_ROOT / work["task_id"] / work["revision_id"]
            / "section-resource-continuation.json")
    successor = path.with_name("section-gate-continuation.json")
    prior = json.loads(path.read_bytes()) if successor.exists() else None
    if successor.exists():
        path = successor
    if not path.exists():
        return None
    receipt: dict[str, Any] = json.loads(path.read_bytes())
    root = receipt["from_checkpoint"]
    raw = _safe_path(harness_store._ARTIFACT_ROOT, root["artifact_ref"]).read_bytes()
    envelope = json.loads(raw)
    binding = envelope["binding"]
    source_root = Path(__file__).resolve().parents[1]
    implementation_path = path.with_name("section-implementation-continuation.json")
    implementation = (json.loads(implementation_path.read_bytes())
                      if implementation_path.exists() else None)
    cache_path = path.with_name("section-review-cache-continuation.json")
    cache = json.loads(cache_path.read_bytes()) if cache_path.exists() else None
    final_path = path.with_name("section-final-continuation.json")
    final = json.loads(final_path.read_bytes()) if final_path.exists() else None
    review_resource_path = path.with_name("section-final-resource-continuation.json")
    review_resource = (json.loads(review_resource_path.read_bytes())
                       if review_resource_path.exists() else None)
    effective = receipt
    retained_policies = {(receipt["to_policy_hash"], digest(effective))}
    if implementation is not None:
        from app.services.evidence_review import plan_review_policy_binding

        changes = {name for name in receipt["current_sources"]
                   if receipt["current_sources"][name]
                   != implementation["current_sources"].get(name)}
        if (implementation.get("schema_version") != 1
                or implementation.get("kind") != "section_feedback_wiring_continuation"
                or implementation.get("prior_receipt_hash") != digest(receipt)
                or implementation.get("from_policy_hash") != receipt["to_policy_hash"]
                or implementation.get("to_policy_hash") != (
                    cache.get("from_policy_hash") if cache else plan_policy_hash())
                or any(implementation.get(key) != receipt[key] for key in (
                    "task_id", "revision_id", "budget_run_id", "manifest_hash"))
                or set(implementation["current_sources"]) != set(receipt["current_sources"])
                or changes != {"services/harness_runtime.py",
                               "services/harness_section_review.py",
                               "services/harness_plan_checkpoint.py"}
                or implementation.get("review_policy") != plan_review_policy_binding()
                or not implementation.get("authorization", {}).get("user_quote")):
            raise ValueError("Section feedback continuation changed its authorized scope")
        for origin in implementation["from_checkpoints"].values():
            origin_raw = _safe_path(
                harness_store._ARTIFACT_ROOT, origin["artifact_ref"]).read_bytes()
            origin_binding = json.loads(origin_raw)["binding"]
            if (hashlib.sha256(origin_raw).hexdigest() != origin["artifact_hash"]
                    or origin_binding.get("budget_compatibility_hash") != digest(receipt)
                    or origin_binding["policy_hash"] != receipt["to_policy_hash"]
                    or any(origin_binding[key] != receipt[key] for key in (
                        "task_id", "revision_id", "budget_run_id"))):
                raise ValueError("Section feedback continuation checkpoint changed")
        effective = {**receipt, "to_policy_hash": implementation["to_policy_hash"],
                     "current_sources": implementation["current_sources"],
                     "implementation_continuation": implementation}
        retained_policies.add((effective["to_policy_hash"], digest(effective)))
    if cache is not None:
        from app.services.evidence_review import plan_review_policy_binding

        changes = {name for name in effective["current_sources"]
                   if effective["current_sources"][name] != cache["current_sources"].get(name)}
        grants = copy.deepcopy(effective["section_write_grants"])
        old_grant = grants["s1-role-boundary"]
        grants["s1-role-boundary"] = {
            "writes": old_grant["writes"] + 2, "turns": old_grant["turns"] + 2,
            "authorization_hash": digest(cache["authorization"])}
        if (implementation is None or cache.get("schema_version") != 1
                or cache.get("kind") != "section_review_cache_continuation"
                or cache.get("prior_receipt_hash") != digest(effective)
                or cache.get("from_policy_hash") != effective["to_policy_hash"]
                or cache.get("to_policy_hash") != (
                    final.get("from_policy_hash") if final else plan_policy_hash())
                or any(cache.get(key) != receipt[key] for key in (
                    "task_id", "revision_id", "budget_run_id", "manifest_hash"))
                or set(cache["current_sources"]) != set(effective["current_sources"])
                or changes != {"services/harness_runtime.py",
                               "services/harness_section_review.py",
                               "services/harness_plan_checkpoint.py"}
                or set(cache["from_checkpoints"]) != set(implementation["from_checkpoints"])
                or cache.get("review_policy") != plan_review_policy_binding()
                or cache.get("section_write_grants") != grants
                or not cache.get("authorization", {}).get("user_quote")):
            raise ValueError("Section review cache continuation changed its exact scope")
        for wid, origin in cache["from_checkpoints"].items():
            origin_raw = _safe_path(
                harness_store._ARTIFACT_ROOT, origin["artifact_ref"]).read_bytes()
            origin_binding = json.loads(origin_raw)["binding"]
            retained = checkpoint_source(origin) == checkpoint_source(
                implementation["from_checkpoints"][wid])
            if (hashlib.sha256(origin_raw).hexdigest() != origin["artifact_hash"]
                    or origin_binding["work_item_id"] != wid
                    or any(origin_binding[key] != receipt[key] for key in (
                        "task_id", "revision_id", "budget_run_id"))
                    or (not retained and (
                        origin_binding.get("budget_compatibility_hash") != digest(effective)
                        or origin_binding["policy_hash"] != effective["to_policy_hash"]))):
                raise ValueError("Section review cache continuation checkpoint changed")
        effective = {**effective, "to_policy_hash": cache["to_policy_hash"],
                     "current_sources": cache["current_sources"],
                     "section_write_grants": grants, "review_cache_continuation": cache}
        retained_policies.add((effective["to_policy_hash"], digest(effective)))
    if final is not None:
        from app.services.evidence_review import plan_review_policy_binding

        changes = {name for name in effective["current_sources"]
                   if effective["current_sources"][name] != final["current_sources"].get(name)}
        budget = next((item for item in harness_store.list_budget_runs(work["task_id"])
                       if item["budget_run_id"] == final["budget_run_id"]), None)
        if (cache is None or final.get("schema_version") != 1
                or final.get("kind") != "section_final_continuation"
                or final.get("prior_receipt_hash") != digest(effective)
                or final.get("from_policy_hash") != effective["to_policy_hash"]
                or final.get("to_policy_hash") != (
                    review_resource.get("from_policy_hash")
                    if review_resource else plan_policy_hash())
                or any(final.get(key) != receipt[key] for key in (
                    "task_id", "revision_id", "manifest_hash", "contract_hash"))
                or final.get("previous_budget_run_id") != receipt["budget_run_id"]
                or budget is None or budget["authorization_hash"] != final["authorization_hash"]
                or budget["authorization"].get("recovery_basis") != final["recovery_basis"]
                or final["recovery_basis"]["budget_run_id"] != receipt["budget_run_id"]
                or set(final["current_sources"]) != set(effective["current_sources"])
                or changes != {"core/harness_store.py", "services/publication.py",
                               "services/harness_runtime.py", "services/harness_section_review.py",
                               "services/harness_plan_checkpoint.py"}
                or set(final["from_checkpoints"]) != set(cache["from_checkpoints"])
                or final.get("review_policy") != plan_review_policy_binding()
                or final["prep_seconds"] < effective["prep_seconds"]
                or not final.get("authorization", {}).get("user_quote")):
            raise ValueError("Final section continuation changed its exact authorized scope")
        sections = final["accepted_sections"]
        if (len(sections) != len(final["from_checkpoints"])
                or {item["work_item_id"] for item in sections} != set(final["from_checkpoints"])):
            raise ValueError("Final continuation must retain the six exact original sections")
        for wid, origin in final["from_checkpoints"].items():
            origin_raw = _safe_path(
                harness_store._ARTIFACT_ROOT, origin["artifact_ref"]).read_bytes()
            origin_envelope = json.loads(origin_raw)
            origin_binding = origin_envelope["binding"]
            section = next(item for item in sections if item["work_item_id"] == wid)
            section_raw = _safe_path(
                harness_store._ARTIFACT_ROOT, section["artifact_ref"]).read_bytes()
            if (hashlib.sha256(origin_raw).hexdigest() != origin["artifact_hash"]
                    or origin_binding["work_item_id"] != wid
                    or any(origin_binding[key] != receipt[key] for key in (
                        "task_id", "revision_id", "budget_run_id", "contract_hash"))
                    or origin_binding["input_fingerprint"] != receipt["inputs"][wid]
                    or (origin_binding["policy_hash"],
                        origin_binding.get("budget_compatibility_hash")) not in retained_policies
                    or hashlib.sha256(section_raw).hexdigest() != section["artifact_hash"]
                    or json.loads(section_raw) != origin_envelope["state"]["candidate_section"]):
                raise ValueError("Final continuation original section or checkpoint changed")
        seed = final["final_review_seed"]
        seed_raw = _safe_path(harness_store._ARTIFACT_ROOT, seed["artifact_ref"]).read_bytes()
        if hashlib.sha256(seed_raw).hexdigest() != seed["artifact_hash"]:
            raise ValueError("Final continuation original review changed")
        effective = {**effective, "to_policy_hash": final["to_policy_hash"],
                     "current_sources": final["current_sources"],
                     "budget_run_id": final["budget_run_id"],
                     "prep_seconds": final["prep_seconds"], "final_continuation": final}
    if review_resource is not None:
        from app.core.call_budget import prep_local_budget_path
        from app.services.evidence_review import plan_review_policy_binding

        changes = {name for name in effective["current_sources"]
                   if effective["current_sources"][name]
                   != review_resource["current_sources"].get(name)}
        if (final is None or review_resource.get("schema_version") != 1
                or review_resource.get("kind") != "final_review_resource_continuation"
                or review_resource.get("prior_receipt_hash") != digest(effective)
                or review_resource.get("from_policy_hash") != effective["to_policy_hash"]
                or review_resource.get("to_policy_hash") != plan_policy_hash()
                or any(review_resource.get(key) != effective[key] for key in (
                    "task_id", "revision_id", "budget_run_id", "manifest_hash", "contract_hash"))
                or set(review_resource["current_sources"]) != set(effective["current_sources"])
                or changes != {"core/call_budget.py", "services/harness_plan_checkpoint.py"}
                or review_resource.get("review_policy") != plan_review_policy_binding()
                or not review_resource.get("authorization", {}).get("user_quote")):
            raise ValueError("Final resource continuation changed its exact authorized scope")
        sections = review_resource["accepted_sections"]
        if {item["work_item_id"] for item in sections} != set(final["from_checkpoints"]):
            raise ValueError("Final resource continuation changed its section set")
        for section in sections:
            item = harness_store.get_work_item(section["work_item_id"])
            section_raw = _safe_path(
                harness_store._ARTIFACT_ROOT, section["artifact_ref"]).read_bytes()
            if (item["status"] != "accepted" or item["accepted_ref"] != section["artifact_ref"]
                    or item["accepted_hash"] != section["artifact_hash"]
                    or hashlib.sha256(section_raw).hexdigest() != section["artifact_hash"]):
                raise ValueError("Final resource continuation accepted section changed")
        local = json.loads(prep_local_budget_path(
            (work["task_id"], work["revision_id"])).read_bytes())
        grant = review_resource["review_continuation"]
        attempts = [item for item in local["attempts"]
                    if item["logical_call_id"] == grant["previous_logical_id"]]
        if (grant["budget_run_id"] != effective["budget_run_id"]
                or grant["previous_attempts_hash"] != digest(attempts)
                or grant["authorization_hash"] != digest(review_resource["authorization"])
                or not any(grant in change.get("review_continuations", [])
                           for change in local.get("resource_adjustments", []))):
            raise ValueError("Final resource continuation local request grant changed")
        retained_policies.add((effective["to_policy_hash"], digest(effective)))
        effective = {**effective, "to_policy_hash": review_resource["to_policy_hash"],
                     "current_sources": review_resource["current_sources"],
                     "review_resource_continuation": review_resource}
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") not in {
                "section_resource_continuation", "section_gate_continuation"}
            or receipt["task_id"] != work["task_id"]
            or receipt["revision_id"] != work["revision_id"]
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or effective["to_policy_hash"] != plan_policy_hash()
            or receipt["inputs"].get(work["work_item_id"]) != work["input_fingerprint"]
            or receipt["contract_hash"] != binding["contract_hash"]
            or receipt["from_policy_hash"] != binding["policy_hash"]
            or receipt["budget_run_id"] != binding["budget_run_id"]
            or receipt["state_hash"] != digest(envelope["state"])
            or receipt["context_hash"] != digest(envelope["context"])
            or hashlib.sha256(raw).hexdigest() != root["artifact_hash"]
            or envelope["state"]["runtime"]["allocation_seconds"]
                != receipt["previous_allocation_seconds"]
            or (receipt["kind"] == "section_resource_continuation" and (
                receipt["allocation_seconds"] <= receipt["previous_allocation_seconds"]
                or receipt["prep_seconds"] <= receipt["previous_prep_seconds"]))
            or not receipt["authorization"].get("user_quote")
            or any(hashlib.sha256((source_root / name).read_bytes()).hexdigest() != value
                   for name, value in effective["current_sources"].items())):
        raise ValueError("Section resource continuation inputs or policy changed")
    if receipt["kind"] == "section_gate_continuation":
        candidate = receipt["from_candidate"]
        candidate_raw = _safe_path(
            harness_store._ARTIFACT_ROOT, candidate["artifact_ref"]).read_bytes()
        if (prior is None or receipt["prior_resource_hash"] != digest(prior)
                or binding.get("budget_compatibility_hash") != digest(prior)
                or binding["policy_hash"] != prior["to_policy_hash"]
                or binding["task_id"] != receipt["task_id"]
                or binding["revision_id"] != receipt["revision_id"]
                or receipt["prep_seconds"] != envelope["state"]["runtime"]["prep_seconds"]
                or receipt["allocation_seconds"] != receipt["previous_allocation_seconds"]
                or hashlib.sha256(candidate_raw).hexdigest() != candidate["artifact_hash"]
                or json.loads(candidate_raw) != envelope["state"].get("candidate_section")
                or not receipt.get("section_write_grants")):
            raise ValueError("Section Gate continuation changed its exact failed draft or grant")
    for dependency in receipt["accepted_dependencies"]:
        item = harness_store.get_work_item(dependency["work_item_id"])
        data = _safe_path(harness_store._ARTIFACT_ROOT, dependency["artifact_ref"]).read_bytes()
        if (item["status"] != "accepted" or item["accepted_ref"] != dependency["artifact_ref"]
                or item["accepted_hash"] != dependency["artifact_hash"]
                or hashlib.sha256(data).hexdigest() != dependency["artifact_hash"]):
            raise ValueError("Section resource grant accepted dependency changed")
    if latest is not None and checkpoint_source(latest) != checkpoint_source(root):
        current = latest["envelope"]["binding"]
        origins = final or cache or implementation
        retained = (origins is not None and checkpoint_source(latest) == checkpoint_source(
            origins["from_checkpoints"].get(work["work_item_id"])))
        retained_resource = (review_resource is not None and checkpoint_source(latest)
                             == checkpoint_source(review_resource["from_checkpoints"].get(
                                 work["work_item_id"]))
                             and (current["policy_hash"], current.get("budget_compatibility_hash"))
                             in retained_policies)
        if not retained and not retained_resource and (
                current.get("budget_compatibility_hash") != digest(effective)
                or current["policy_hash"] != effective["to_policy_hash"]
                or current["budget_run_id"] != effective["budget_run_id"]):
            raise ValueError("Section checkpoint is not a descendant of the authorized grant")
    return effective


def effective_prep_state(
    latest: dict[str, Any] | None, *, work: dict[str, Any], revision: dict[str, Any],
    initial_state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Project only the authorized old budget stop; preserve all drafts and counters."""
    from app.core import cost_checkpoint

    policy = plan_policy_hash()
    if latest is not None:
        projected = cost_checkpoint.project_state(latest, revision, work, policy)
        if projected is not None:
            return projected
    if work["kind"] == "section":
        compatibility = section_resource_continuation(work, revision, latest)
        original = latest["envelope"]["state"] if latest else initial_state
        if original is None:
            return None
        state: dict[str, Any] = copy.deepcopy(original)
        if compatibility is not None:
            if compatibility.get("kind") == "section_final_feedback_continuation":
                origin = compatibility["from_checkpoints"][work["work_item_id"]]
                if (latest and checkpoint_source(latest) == checkpoint_source(origin)
                        and work["work_item_id"] in compatibility["targets"]):
                    # No counters, allocations or grants change here. The
                    # section projection checks resources and the exact new
                    # counterexample; its normal owner commit consumes one grant.
                    state["runtime"].update(
                        halt_reason="", stop_code="", resume_policy="continue_checkpoint")
                return state
            from app.agent.prep import _allocate_sections

            state["runtime"]["prep_seconds"] = float(compatibility["prep_seconds"])
            state["runtime"]["allocation_seconds"] = float(compatibility["allocation_seconds"])
            grants = compatibility.get("section_write_grants", {})
            state["runtime"]["section_write_grants"] = copy.deepcopy(grants)
            state["runtime"]["section_budgets"] = _allocate_sections(
                state["sections"], compatibility["allocation_seconds"], grants)
            grant_origin = (compatibility.get("final_continuation")
                            or compatibility.get("review_cache_continuation", {})).get(
                "from_checkpoints", {}).get(work["work_item_id"], compatibility["from_checkpoint"])
            if latest and checkpoint_source(latest) == checkpoint_source(grant_origin):
                state["runtime"].update(
                    halt_reason="", stop_code="", resume_policy="continue_checkpoint")
                for sid in grants:
                    state["runtime"]["section_stops"].pop(sid, None)
        elif latest and latest["envelope"]["binding"]["policy_hash"] != policy:
            raise ValueError("Section checkpoint policy changed")
        return state
    if latest is None:
        return None
    compatibility = (_budget_compatibility(work, revision, latest, policy)
                     if work["kind"] == "plan" else None)
    state = copy.deepcopy(latest["envelope"]["state"])
    if (compatibility is not None
            and compatibility.get("kind") == "plan_author_continuation"
            and checkpoint_source(latest) == checkpoint_source(compatibility["from_checkpoint"])):
        state["runtime"]["planning_policy"]["grants"].append(compatibility["author_grant"])
        planning = state["runtime"]["planning_policy"]
        planning["max_extra_calls"] = max(planning["max_extra_calls"], len(planning["grants"]))
        state["runtime"]["planning_policy"]["decision"] = compatibility["authorization"]["reason"]
        state["runtime"].update(halt_reason="", stop_code="", resume_policy="continue_checkpoint")
    if latest["envelope"]["binding"]["policy_hash"] != policy:
        if compatibility is None:
            raise ValueError("Prep checkpoint policy changed")
        if compatibility.get("kind") not in {
                "plan_resource_continuation", "plan_author_continuation",
                "plan_admission_continuation"}:
            state["runtime"].update(stop_code="review_unavailable", resume_policy="retry_review",
                halt_reason="已结算临时共享预占;仅继续同一第三稿未完成审查,不增加作者机会")
    return state


def plan_policy_sources() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                    for name in ("agent/prep.py", "services/publication.py",
                                 "services/evidence.py", "services/evidence_review.py",
                                 "services/harness_plan_checkpoint.py", "core/llm.py",
                                 "services/harness_section_review.py",
                                 "services/harness_section_cost.py", "core/cost_business.py",
                                 "core/call_budget.py",
                                 "core/harness_resources.py",
                                 "services/section_final_continuation.py",
                                 "services/harness_plan_feedback.py",
                                 "schemas/harness_reports.py", "services/harness_reports.py")}


def plan_policy_hash() -> str:
    return digest({
        "version": "harness-plan-checkpoint-v1",
        "sources": plan_policy_sources(),
        "model": effective_model(),
        "review_model": effective_model(settings.evidence_review_model),
        "endpoint_hash": digest(settings.llm_base_url),
        "resource_policy": resource_policy(),
    })


def _validate_state(
    state: dict[str, Any], context: dict[str, Any], *, kind: str = "plan",
) -> None:
    from app.agent.prep import _make_tools, _restore_runtime

    if (state.get("course_id") is not None
            or state.get("learning_goal") != context["learning_goal"]
            or state.get("material_hash") != context["material_hash"]):
        raise ValueError(f"{kind.title()} checkpoint inputs changed")
    if kind == "section":
        sections, target = state.get("sections"), context.get("section_id")
        candidate = state.get("candidate_section")
        if (not isinstance(target, str) or not target.strip()
                or not isinstance(sections, list)
                or sum(isinstance(item, dict) and item.get("id") == target
                       for item in sections) != 1
                or digest(sections) != context.get("plan_sections_hash")
                or not all(harness_store._is_sha256(context.get(key)) for key in (
                    "material_hash", "research_candidate_hash", "plan_candidate_hash",
                    "plan_sections_hash"))
                or (candidate is not None and (
                    not isinstance(candidate, dict) or candidate.get("id") != target))):
            raise ValueError("Section checkpoint plan or draft binding changed")
    _, _, restored = _make_tools([])
    restored["material_hash"] = context["material_hash"]
    _restore_runtime(restored, copy.deepcopy(state))


def enrich_plan_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    if snapshot["revision"]["manifest"].get("artifact_type") == "system_outline":
        from app.services.system_outline import enrich

        return enrich(copy.deepcopy(snapshot))
    snapshot = copy.deepcopy(snapshot)
    policy = plan_policy_hash()
    for item in snapshot["work_items"]:
        kind = item.get("kind")
        work = {**item, "task_id": snapshot["task"]["task_id"]}
        if kind in {"section", "final_review", "publication_preview"}:
            try:
                latest = (harness_store.read_latest_checkpoint(item["work_item_id"])
                          if kind == "section" else None)
                item["plan_budget_compatibility"] = digest(
                    section_resource_continuation(work, snapshot["revision"], latest))
            except (KeyError, TypeError, ValueError, OSError, harness_store.HarnessStoreError):
                item["checkpoint_reason"] = "section_resource_continuation_invalid"
                continue
        if kind not in ("plan", "section"):
            continue
        item[f"{kind}_policy"] = policy
        checkpoint = item.get("checkpoint")
        if checkpoint is None:
            continue
        reason = None
        if checkpoint.get("integrity") != "passed":
            reason = f"{kind}_checkpoint_integrity_failed"
        else:
            try:
                latest = harness_store.read_latest_checkpoint(item["work_item_id"])
                if latest is None or checkpoint_source(latest) != checkpoint_source(checkpoint):
                    raise ValueError("Prep checkpoint changed during inspection")
                envelope = latest["envelope"]
                _validate_state(envelope["state"], envelope["context"], kind=kind)
                from app.core.harness_resources import cost_control_enabled

                if (kind in {"plan", "section"}
                        and cost_control_enabled(snapshot["revision"]["manifest"])):
                    from app.core.cost_business import prep_decision_for_state

                    work = {**item, "task_id": snapshot["task"]["task_id"]}
                    projected = effective_prep_state(
                        latest, work=work, revision=snapshot["revision"])
                    runtime = (projected or envelope["state"])["runtime"]
                    stage = ("plan" if kind == "plan" else
                             "section:" + str(envelope["context"]["section_id"]))
                    content = prep_decision_for_state(runtime, stage)
                    item["content_continuation"] = content
                    if not content["allowed"]:
                        reason = content["reason_code"]
                work = {**item, "task_id": snapshot["task"]["task_id"]}
                compatibility = (_budget_compatibility(work, snapshot["revision"], latest, policy)
                                 if kind == "plan" else section_resource_continuation(
                                     work, snapshot["revision"], latest))
                item["plan_budget_compatibility"] = digest(compatibility)
                if checkpoint.get("policy_hash") != policy and compatibility is None:
                    reason = f"{kind}_checkpoint_policy_changed"
            except (KeyError, TypeError, ValueError, OSError, harness_store.HarnessStoreError):
                reason = f"{kind}_checkpoint_state_invalid"
        item["checkpoint_reason"] = reason
    # Store canonicalizes graph keys/dependencies; their hash order is not the
    # teaching order. Derive section dispatch order from the accepted Plan's
    # exact bytes, without persisting another mutable ordering authority.
    for item in snapshot["work_items"]:
        if item.get("kind") != "plan" or item.get("status") != "accepted":
            continue
        try:
            raw = _safe_path(harness_store._ARTIFACT_ROOT, item["accepted_ref"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != item["accepted_hash"]:
                raise ValueError("Accepted Plan bytes changed")
            sections = json.loads(raw)["sections"]
            order = {f"prep:section:{digest({'section_id': part['id']})[:24]}": index
                     for index, part in enumerate(sections)}
            slots = [index for index, work in enumerate(snapshot["work_items"])
                     if work.get("kind") == "section"]
            ordered = sorted((snapshot["work_items"][index] for index in slots),
                             key=lambda work: order[work["work_key"]])
        except (KeyError, TypeError, ValueError, OSError):
            item["artifact_integrity"] = "failed"
            continue
        for index, work in zip(slots, ordered, strict=True):
            snapshot["work_items"][index] = work
    return snapshot


def initialize_plan_checkpoint(
    *, identity: HarnessExecutionIdentity, owner_token: str, work_plan: dict[str, Any],
    context: dict[str, Any],
) -> tuple[dict[str, Any] | None, Callable[[dict[str, Any]], None]]:
    """Return only registered state and an owner-checked immutable commit callback."""
    return _initialize_prep_checkpoint(
        kind="plan", identity=identity, owner_token=owner_token, work_plan=work_plan,
        context=context, initial_state=None)


def initialize_section_checkpoint(
    *, identity: HarnessExecutionIdentity, owner_token: str, work_plan: dict[str, Any],
    context: dict[str, Any], initial_state: dict[str, Any],
) -> tuple[dict[str, Any], Callable[[dict[str, Any]], None]]:
    """Restore registered section state, or inherit the accepted Plan's local counters."""
    previous, commit = _initialize_prep_checkpoint(
        kind="section", identity=identity, owner_token=owner_token, work_plan=work_plan,
        context=context, initial_state=initial_state)
    assert previous is not None
    return previous, commit


def _require_monotonic(
    previous: dict[str, Any], state: dict[str, Any], *, kind: str, restored: bool,
) -> None:
    from app.core import cost_business

    old, new = previous["runtime"], state["runtime"]
    cost_business.validate(new, old)
    for key in ("stage_calls", "write_attempts", "transport_retries", "protocol_retries"):
        if any(new[key].get(name, -1) < count for name, count in old[key].items()):
            raise ValueError(f"{kind.title()} checkpoint counters cannot decrease")
    grants = old["planning_policy"]["grants"]
    if new["planning_policy"]["grants"][:len(grants)] != grants:
        raise ValueError(f"{kind.title()} checkpoint local resource grants changed")
    old_autonomy, new_autonomy = old.get("autonomy", {}), new.get("autonomy", {})
    if old_autonomy:
        if old_autonomy["policy"] != new_autonomy.get("policy"):
            raise ValueError("Autonomous authorization cannot change on recovery")
        for key in ("section_reviews", "section_grants"):
            for sid, records in old_autonomy[key].items():
                if new_autonomy[key].get(sid, [])[:len(records)] != records:
                    raise ValueError("Autonomous history or grants cannot decrease")
    if kind == "section":
        if old.get("section_write_grants", {}) != new.get("section_write_grants", {}):
            raise ValueError("Section checkpoint explicit write grants changed")
        # elapsed_s includes the in-flight reservation. Settling a completed call
        # may release it; restore must instead charge an unknown prior request.
        old_reserved = old.get("reserved_time_s", 0.0)
        new_reserved = new.get("reserved_time_s", 0.0)
        old_elapsed = old.get("elapsed_s", 0.0)
        new_elapsed = new.get("elapsed_s", 0.0)
        unknown_floor = old.get("charged_unknown_time_s", 0.0)
        if restored:
            unknown_floor += old_reserved
        if (new_elapsed - new_reserved < old_elapsed - (0 if restored else old_reserved)
                or new.get("charged_unknown_time_s", 0.0) < unknown_floor):
            raise ValueError("Section checkpoint consumed or unknown time cannot decrease")


def resumed_prep_state(
    previous: dict[str, Any] | None, *, previous_budget_run_id: str | None,
    budget_run_id: str,
) -> dict[str, Any] | None:
    """Project the existing explicit BudgetRun transition without changing counters."""
    resumed = copy.deepcopy(previous)
    if (previous_budget_run_id is not None and resumed is not None
            and previous_budget_run_id != budget_run_id
            and resumed["runtime"]["stop_code"] == "budget_exhausted"
            and resumed["runtime"]["resume_policy"] == "new_budget_required"):
        # Only the global stop is released. Unknown time and local counters remain.
        resumed["runtime"].update(halt_reason="", stop_code="",
                                  resume_policy="continue_checkpoint")
    return resumed


def _initialize_prep_checkpoint(
    *, kind: Literal["plan", "section"], identity: HarnessExecutionIdentity,
    owner_token: str, work_plan: dict[str, Any], context: dict[str, Any],
    initial_state: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, Callable[[dict[str, Any]], None]]:
    label = kind.title()
    try:
        context = copy.deepcopy(context)
        policy = plan_policy_hash()
        if (work_plan.get("decision") != "revise"
                or work_plan["source_hashes"].get(f"{kind}_policy") != policy):
            raise ValueError(f"{label} checkpoint requires the current author plan and policy")
        owner = harness_store.require_attempt_owner(
            attempt_id=identity.attempt_id, owner_token=owner_token)
        if any(owner.get(key) != getattr(identity, key) for key in (
                "task_id", "revision_id", "work_item_id", "budget_run_id", "owner_epoch")):
            raise ValueError(f"{label} checkpoint owner changed")
        work = {**harness_store.get_work_item(identity.work_item_id),
                "task_id": identity.task_id}
        if work["kind"] != kind:
            raise ValueError(f"{label} checkpoint WorkItem kind changed")
        task = harness_store.get_task(identity.task_id)
        binding = {
            "task_id": identity.task_id, "revision_id": identity.revision_id,
            "work_item_id": identity.work_item_id, "attempt_id": identity.attempt_id,
            "budget_run_id": identity.budget_run_id, "owner_epoch": identity.owner_epoch,
            "input_fingerprint": work["input_fingerprint"],
            "contract_hash": task["contract_hash"], "context_hash": digest(context),
            "policy_hash": policy,
        }
        if work["input_fingerprint"] != work_plan["source_hashes"]["input"]:
            raise ValueError(f"{label} checkpoint input changed after planning")
        latest = harness_store.read_latest_checkpoint(identity.work_item_id)
        if checkpoint_source(latest) != work_plan["source_hashes"].get("checkpoint"):
            raise ValueError(f"{label} checkpoint changed after planning")
        latest_id = latest["checkpoint_id"] if latest else None
        previous = None
        revision = harness_store.get_current_revision(identity.task_id)
        compatibility = (section_resource_continuation(work, revision, latest)
                         if kind == "section" else None)
        if (kind == "section" and work_plan["source_hashes"].get(
                "plan_budget_compatibility") != digest(compatibility)):
            raise ValueError("Section resource grant changed after planning")
        if compatibility is not None:
            binding["budget_compatibility_hash"] = digest(compatibility)
        if latest is not None:
            envelope = latest["envelope"]
            compatibility = (_budget_compatibility(work, revision, latest, policy)
                             if kind == "plan" else compatibility)
            if (envelope["context"] != context
                    or (envelope["binding"]["policy_hash"] != policy
                        and compatibility is None)
                    or (kind == "plan" and work_plan["source_hashes"].get(
                        "plan_budget_compatibility") != digest(compatibility))):
                raise ValueError(f"{label} checkpoint context or policy changed")
            _validate_state(envelope["state"], context, kind=kind)
            previous = effective_prep_state(latest, work=work, revision=revision)
            if compatibility is not None:
                binding["budget_compatibility_hash"] = digest(compatibility)
        elif initial_state is not None:
            _validate_state(initial_state, context, kind=kind)
            previous = effective_prep_state(
                None, work=work, revision=revision, initial_state=initial_state)
        from app.core import cost_checkpoint

        cost_checkpoint.bind(binding, compatibility)
        restored = previous is not None

        def commit(state: dict[str, Any]) -> None:
            nonlocal latest_id, previous, restored
            try:
                harness_store.require_attempt_owner(
                    attempt_id=identity.attempt_id, owner_token=owner_token)
                if plan_policy_hash() != policy:
                    raise ValueError(f"{label} policy changed during execution")
                cost_checkpoint.guard(revision, work, binding)
                if binding.get("budget_compatibility_hash"):
                    if kind == "plan":
                        assert latest is not None
                        current = _budget_compatibility(work, revision, latest, policy)
                    else:
                        current = section_resource_continuation(work, revision, latest)
                    if digest(current) != binding["budget_compatibility_hash"]:
                        raise ValueError("Plan budget settlement changed during execution")
                _validate_state(state, context, kind=kind)
                if previous is not None:
                    _require_monotonic(previous, state, kind=kind, restored=restored)
                envelope = {"schema_version": 1, "kind": kind, "binding": binding,
                            "context": context, "state": state}
                raw = json.dumps(envelope, ensure_ascii=False, indent=2,
                                 allow_nan=False).encode("utf-8")
                content_hash = hashlib.sha256(raw).hexdigest()
                reference = (f"{identity.task_id}/{identity.revision_id}/"
                             f"{identity.work_item_id}/checkpoints/"
                             f"{identity.attempt_id}/{content_hash}.json")
                path = _safe_path(harness_store._ARTIFACT_ROOT, reference)

                def guard() -> None:
                    harness_store.require_attempt_owner(
                        attempt_id=identity.attempt_id, owner_token=owner_token)
                    cost_checkpoint.guard(revision, work, binding)

                if path.exists():
                    if path.read_bytes() != raw:
                        raise ValueError(f"Registered {label} checkpoint bytes changed")
                else:
                    atomic_json(path, envelope, before_commit=guard, expected_hash="missing")
                saved = harness_store.save_checkpoint(
                    attempt_id=identity.attempt_id, owner_token=owner_token,
                    artifact_ref=reference, artifact_hash=content_hash,
                    expected_latest_checkpoint_id=latest_id)
                latest_id, previous = saved["checkpoint_id"], copy.deepcopy(state)
                restored = False
            except CheckpointCommitError:
                raise
            except Exception as error:
                raise CheckpointCommitError(f"{label} checkpoint registration failed") from error

        resumed = resumed_prep_state(previous, budget_run_id=identity.budget_run_id,
            previous_budget_run_id=(latest["envelope"]["binding"]["budget_run_id"]
                                    if latest else None))
        return resumed, commit
    except CheckpointCommitError:
        raise
    except Exception as error:
        raise CheckpointCommitError(f"{label} checkpoint initialization refused") from error
