"""Owner-bound Research recovery snapshots; candidates and review authority never transfer."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.core import harness_store
from app.core.artifacts import atomic_json
from app.core.call_budget import (
    RESEARCH_FORMAT_POLICY,
    HarnessExecutionIdentity,
    model_usage_complete,
)
from app.core.config import settings
from app.core.harness_resources import resource_policy
from app.core.llm import effective_model
from app.core.trace import digest
from app.services import research_cost, research_material_cost
from app.services.evidence_review import material_review_policy_binding
from app.services.research_progress import CheckpointCommitError, MaterialProgress

_STATE_KEYS = (
    "version", "pages", "points", "coverage_gaps", "excerpts", "validation_errors",
    "phase", "research_context_hash", "budget",
)
_POLICY_SOURCES = (
    "agent/research.py", "agent/tools.py", "services/research_progress.py",
    "services/evidence.py", "services/evidence_review.py", "core/llm.py",
    "core/prompts.py", "services/harness_research_checkpoint.py",
    "core/harness_sources.py", "core/cost_business.py", "services/research_cost.py",
    "services/research_material_cost.py", "schemas/harness_reports.py",
)
_IMPLEMENTATION_COMPATIBILITY = "research_implementation_compatibility"
_IMPLEMENTATION_REPAIRS = (
    {"services/harness_research_checkpoint.py"},
    {"services/research_progress.py"},
    {"services/research_material_cost.py"},
    {"services/research_progress.py", "services/harness_research_checkpoint.py"},
    {"agent/research.py", "services/harness_research_checkpoint.py"},
    {"services/evidence_review.py", "services/harness_research_checkpoint.py"},
    {"services/research_material_cost.py", "services/harness_research_checkpoint.py"},
    {"agent/research.py", "core/cost_business.py", "services/research_cost.py",
     "services/research_material_cost.py", "services/harness_research_checkpoint.py"},
)


def research_policy_hash(manifest: dict[str, Any] | None = None) -> str:
    """Bind actual source bytes and request/model policy, never patched callable identities."""
    return digest(research_policy_binding(manifest))


def research_policy_binding(manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """Expose the exact hashed policy for an explicit, evidence-bound implementation repair."""
    from app.core.harness_resources import COST_CONTROL, cost_control_enabled
    cost_control = cost_control_enabled(manifest)
    root = Path(__file__).resolve().parents[1]
    url = urlsplit(settings.llm_base_url)
    host = url.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if url.port is not None:
        host += f":{url.port}"
    endpoint = urlunsplit((url.scheme, host, url.path, "", ""))
    return {
        "version": "harness-research-checkpoint-v1",
        "sources": {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                    for name in _POLICY_SOURCES},
        "model": effective_model(),
        "review_model": effective_model(settings.evidence_review_model),
        "endpoint_hash": digest(endpoint),
        "material_review": material_review_policy_binding(cost_control=cost_control),
        "request_policy": {
            "client_timeout": 300, "client_retries": 0, "author_tokens": 32768,
            "ordinary_timeout": 110, "force_save_retry_timeout": 300,
            "review_timeout": 240, "review_retries": 0, "review_tokens": 16384,
        },
        "resource_policy": dict(COST_CONTROL) if cost_control else resource_policy(),
    }


def checkpoint_source(checkpoint: dict[str, Any] | None) -> str:
    """Only the registered checkpoint identity and exact bytes authorize recovery."""
    return digest(None if checkpoint is None else {
        key: checkpoint.get(key) for key in ("checkpoint_id", "artifact_ref", "artifact_hash")
    })


def _format_compatibility_path(work: dict[str, Any]) -> Path:
    return _safe_path(harness_store._ARTIFACT_ROOT,
        f"{work['task_id']}/{work['revision_id']}/{work['work_item_id']}/"
        "research-format-compatibility.json")


def _format_semantics() -> dict[str, Any]:
    from app.agent import research

    return {"author_prompt": digest(research._MATERIAL_PROMPT),
            "tools": digest(research.MATERIAL_TOOLS),
            "review_binding": material_review_policy_binding(),
            "model": effective_model(), "max_turns": research.MAX_TURNS}


def record_research_format_compatibility(
    *, work_item_id: str, expected_checkpoint_hash: str, expected_old_policy_hash: str,
    expected_semantics: dict[str, Any], failure_request: dict[str, Any],
    failure_response: dict[str, Any], expected_response_text_hash: str,
    authorized_by: str, authorization_reason: str,
) -> dict[str, Any]:
    """Record one explicit, exact checkpoint transition; never edits old evidence or SQLite."""
    from app.agent import research
    from app.core.prompts import parse_json_reply

    work = harness_store.get_work_item(work_item_id)
    latest = harness_store.read_latest_checkpoint(work_item_id)
    if latest is None:
        raise ValueError("Research format transition requires a registered checkpoint")
    work["task_id"] = latest["envelope"]["binding"]["task_id"]
    task = harness_store.get_task(work["task_id"])
    revision = harness_store.get_current_revision(work["task_id"])
    if (latest is None or latest["artifact_hash"] != expected_checkpoint_hash
            or latest["envelope"]["binding"]["policy_hash"] != expected_old_policy_hash
            or revision["revision_id"] != work["revision_id"]
            or task["active_budget_run"]["budget_run_id"]
            != latest["envelope"]["binding"]["budget_run_id"]
            or work["status"] != "retry_wait" or not authorized_by.strip()
            or not authorization_reason.strip()
            or revision["manifest"].get("research_format_policy") is not None):
        raise ValueError("Exact old Research checkpoint is not eligible for this transition")
    semantics = _format_semantics()
    if (any(expected_semantics.get(key) != value for key, value in semantics.items())
            or settings.evidence_review_model not in ("", settings.llm_model)):
        raise ValueError("Research author, tools, model or semantic review policy changed")
    envelope = latest["envelope"]
    state = _validated_state(envelope, policy_hash=expected_old_policy_hash)
    context, binding = envelope["context"], envelope["binding"]
    progress = MaterialProgress(None, binding["topic"], binding["subtopic"], context,
                                restored_state=state)
    material = progress.material()
    messages = failure_request.get("messages", [])
    if (failure_request.get("model") != settings.llm_model
            or failure_request.get("max_tokens") != 16384 or len(messages) != 1
            or set(failure_request) != {"model", "messages", "max_tokens"}):
        raise ValueError("Original failure request policy does not match Research")
    prompt = messages[0]["content"]
    constraints, _ = json.JSONDecoder().raw_decode(
        prompt.split("课程约束(程序注入的权威约定,不可改写):\n", 1)[1])
    points = [json.loads(match.group(2)) for line in prompt.splitlines()
              if (match := re.fullmatch(r"\[(g\d+p\d+)\] (.+)", line))]
    if (constraints != research._coverage_constraints(context)
            or points != research._coverage_points(material)):
        raise ValueError("Original request does not contain this exact contract and material")
    text = failure_response.get("final_text")
    diagnostic: dict[str, Any] = {}
    if (not isinstance(text, str)
            or hashlib.sha256(text.encode()).hexdigest() != expected_response_text_hash
            or failure_response.get("stop_reason") not in {"end_turn", "stop_sequence"}
            or failure_response.get("response_model") != settings.llm_model
            or not model_usage_complete(failure_response.get("usage_metadata", {}))
            or parse_json_reply(text, diagnostic=diagnostic) is not None
            or diagnostic.get("code") != "invalid_json"):
        raise ValueError("Captured response does not prove a complete JSON syntax failure")
    ledger_path = (settings.data_dir / "harness-ledgers" / task["task_id"]
                   / f"{binding['budget_run_id']}.json")
    ledger = json.loads(ledger_path.read_bytes())
    requests = [entry for entry in ledger["attempts"]
                if entry.get("request", {}).get("request_hash") == digest(failure_request)
                and entry.get("execution", {}).get("worker_attempt_id") == latest["attempt_id"]
                and entry.get("status") == "finished" and entry.get("usage_complete") is True
                and entry.get("usage") == failure_response["usage_metadata"]]
    if len(requests) != 1:
        raise ValueError("Captured request and complete usage do not match one original attempt")
    diagnostic.update(final_response_text=text[:24000], response_hash=digest(text),
                      truncated=len(text) > 24000)
    receipt = {"schema_version": 1, "kind": "research_format_compatibility",
        "task_id": task["task_id"], "revision_id": revision["revision_id"],
        "work_item_id": work_item_id, "budget_run_id": binding["budget_run_id"],
        "manifest_hash": revision["manifest_hash"], "from_checkpoint": {
            key: latest[key] for key in ("checkpoint_id", "artifact_ref", "artifact_hash")},
        "from_policy_hash": expected_old_policy_hash, "to_policy_hash": research_policy_hash(),
        "policy": RESEARCH_FORMAT_POLICY, "semantics": semantics,
        "source_pages_hash": digest(state["pages"]), "state_hash": digest(state),
        "material_hash": research._coverage_material_hash(material, context),
        "original_request_hash": digest(failure_request), "original_attempt_id": requests[0]["id"],
        "captured_response_text_sha256": expected_response_text_hash,
        "diagnostic_origin": (
            "explicitly imported captured final response; absent in old checkpoint"),
        "diagnostic": diagnostic, "authorized_by": authorized_by,
        "authorization_reason": authorization_reason}
    path = _format_compatibility_path(work)
    atomic_json(path, receipt, expected_hash="missing",
                binding={"kind": "harness_checkpoint", "target": work_item_id})
    return {"receipt": receipt, "receipt_hash": digest(receipt), "path": str(path)}


def record_research_author_continuation(
    *, work_item_id: str, expected_checkpoint_hash: str, expected_old_policy_hash: str,
    expected_semantics: dict[str, Any], authorized_by: str, authorization_reason: str,
) -> dict[str, Any]:
    """Bind the explicitly approved 16→20 continuation without rewriting old receipts."""
    latest = harness_store.read_latest_checkpoint(work_item_id)
    if latest is None or latest["artifact_hash"] != expected_checkpoint_hash:
        raise ValueError("Exact Research author continuation checkpoint changed")
    binding = latest["envelope"]["binding"]
    work = {**harness_store.get_work_item(work_item_id), "task_id": binding["task_id"]}
    task = harness_store.get_task(binding["task_id"])
    revision = harness_store.get_current_revision(binding["task_id"])
    state = _validated_state(latest["envelope"], policy_hash=expected_old_policy_hash)
    old_receipt_path = _format_compatibility_path(work)
    old_receipt = json.loads(old_receipt_path.read_bytes())
    if (work["status"] != "retry_wait" or task["status"] != "blocked"
            or revision["revision_id"] != binding["revision_id"]
            or task["active_budget_run"]["budget_run_id"] != binding["budget_run_id"]
            or revision["manifest_hash"] != old_receipt["manifest_hash"]
            or binding.get("format_compatibility_hash") != digest(old_receipt)
            or old_receipt["to_policy_hash"] != expected_old_policy_hash
            or state["budget"]["rounds"].get("main") != 16
            or state["budget"]["round_limits"].get("main") != 16
            or state["budget"].get("research_format_repairs") != 1
            or expected_semantics != _format_semantics()
            or old_receipt["semantics"] != expected_semantics
            or not authorized_by.strip() or not authorization_reason.strip()):
        raise ValueError("Research author continuation is not the authorized exact state")
    receipt = {"schema_version": 1, "kind": "research_author_continuation",
        "policy": RESEARCH_FORMAT_POLICY, "task_id": binding["task_id"],
        "revision_id": binding["revision_id"], "work_item_id": work_item_id,
        "budget_run_id": binding["budget_run_id"], "manifest_hash": revision["manifest_hash"],
        "from_checkpoint": {key: latest[key] for key in (
            "checkpoint_id", "artifact_ref", "artifact_hash")},
        "from_policy_hash": expected_old_policy_hash, "to_policy_hash": research_policy_hash(),
        "semantics": expected_semantics, "state_hash": digest(state),
        "source_pages_hash": digest(state["pages"]), "author_main_limit": 20,
        "previous_compatibility_hash": digest(old_receipt),
        "authorized_by": authorized_by, "authorization_reason": authorization_reason}
    path = old_receipt_path.with_name("research-author-continuation.json")
    atomic_json(path, receipt, expected_hash="missing",
                binding={"kind": "harness_checkpoint", "target": work_item_id})
    return {"receipt": receipt, "receipt_hash": digest(receipt), "path": str(path)}


def record_research_implementation_compatibility(
    *, work_item_id: str, expected_checkpoint_hash: str,
    previous_policy: dict[str, Any], previous_source_texts: dict[str, str],
    authorized_by: str, authorization_reason: str,
) -> dict[str, Any]:
    """Adopt one exact control-flow repair, preserving all state and granting no resources."""
    latest = harness_store.read_latest_checkpoint(work_item_id)
    if latest is None or latest["artifact_hash"] != expected_checkpoint_hash:
        raise ValueError("Research implementation repair checkpoint changed")
    binding = latest["envelope"]["binding"]
    work = {**harness_store.get_work_item(work_item_id), "task_id": binding["task_id"]}
    task = harness_store.get_task(binding["task_id"])
    revision = harness_store.get_current_revision(binding["task_id"])
    current = research_policy_binding(revision["manifest"])
    changed = {name for name in current["sources"]
               if previous_policy.get("sources", {}).get(name) != current["sources"][name]}
    if (work["status"] != "retry_wait" or task["status"] != "blocked"
            or revision["revision_id"] != binding["revision_id"]
            or task["active_budget_run"]["budget_run_id"] != binding["budget_run_id"]
            or digest(previous_policy) != binding["policy_hash"]
            or set(previous_policy.get("sources", {})) != set(current["sources"])
            or {key: value for key, value in previous_policy.items() if key != "sources"}
            != {key: value for key, value in current.items() if key != "sources"}
            or changed not in _IMPLEMENTATION_REPAIRS
            or set(previous_source_texts) != changed
            or any(hashlib.sha256(text.encode()).hexdigest()
                   != previous_policy["sources"][name]
                   for name, text in previous_source_texts.items())
            or not authorized_by.strip() or not authorization_reason.strip()):
        raise ValueError("Research implementation repair lost its exact unchanged policy evidence")
    state = _validated_state(latest["envelope"], policy_hash=binding["policy_hash"])
    receipt = {"schema_version": 1, "kind": _IMPLEMENTATION_COMPATIBILITY,
        **{key: binding[key] for key in ("task_id", "revision_id", "work_item_id",
            "budget_run_id", "input_fingerprint", "contract_hash", "context_hash")},
        "manifest_hash": revision["manifest_hash"],
        "from_checkpoint": {key: latest[key] for key in (
            "checkpoint_id", "artifact_ref", "artifact_hash")},
        "from_policy_hash": binding["policy_hash"], "to_policy_hash": digest(current),
        "previous_policy": previous_policy, "current_policy": current,
        "previous_source_texts": previous_source_texts, "changed_sources": sorted(changed),
        "state_hash": digest(state), "binding_hash": digest(binding),
        "grants": {}, "authorized_by": authorized_by,
        "authorization_reason": authorization_reason,
        "created_at": datetime.now(UTC).isoformat()}
    path = _implementation_compatibility_path(work)
    if path.exists() and json.loads(path.read_bytes())["to_policy_hash"] != digest(current):
        prior = _implementation_compatibility(
            work, revision, latest, digest(previous_policy), expected_policy=previous_policy)
        if prior is None:
            raise ValueError("Research implementation repair predecessor missing")
        receipt["prior_receipt_hash"] = digest(prior)
        path = _implementation_compatibility_path(work, digest(current))
    if path.exists():
        existing = _implementation_compatibility(work, revision, latest, digest(current))
        if existing is None or any(existing[key] != value for key, value in receipt.items()
                                   if key != "created_at"):
            raise ValueError("Research implementation repair receipt already binds another action")
        receipt = existing
    else:
        atomic_json(path, receipt, expected_hash="missing",
                    binding={"kind": "harness_checkpoint", "target": work_item_id})
    return {"receipt": receipt, "receipt_hash": digest(receipt), "path": str(path)}


def _implementation_compatibility_path(
    work: dict[str, Any], policy: str | None = None,
) -> Path:
    if policy is not None and re.fullmatch(r"[0-9a-f]{64}", policy) is None:
        raise ValueError("Invalid Research implementation policy hash")
    suffix = f"-{policy}" if policy is not None else ""
    return _format_compatibility_path(work).with_name(
        f"research-implementation-compatibility{suffix}.json")


def _implementation_compatibility(
    work: dict[str, Any], revision: dict[str, Any], latest: dict[str, Any], policy: str,
    *, expected_policy: dict[str, Any] | None = None, seen: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    if policy in seen:
        raise ValueError("Research implementation compatibility cycle")
    path = _implementation_compatibility_path(work, policy)
    successor = path.exists()
    if not successor:
        path = _implementation_compatibility_path(work)
    if not path.exists():
        return None
    receipt: dict[str, Any] = json.loads(path.read_bytes())
    origin = receipt["from_checkpoint"]
    raw = _safe_path(harness_store._ARTIFACT_ROOT, origin["artifact_ref"]).read_bytes()
    envelope = json.loads(raw)
    binding, current_binding = envelope["binding"], latest["envelope"]["binding"]
    previous = receipt["previous_policy"]
    current = (research_policy_binding(revision["manifest"])
               if expected_policy is None else expected_policy)
    changed = {name for name in current["sources"]
               if previous["sources"].get(name) != current["sources"][name]}
    state = _validated_state(envelope, policy_hash=receipt["from_policy_hash"])
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") != _IMPLEMENTATION_COMPATIBILITY
            or receipt.get("grants") != {}
            or not receipt.get("authorized_by") or not receipt.get("authorization_reason")
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or any(receipt[key] != work[key] for key in (
                "task_id", "revision_id", "work_item_id", "input_fingerprint"))
            or any(receipt[key] != binding[key] or current_binding.get(key) != binding[key]
                   for key in ("task_id", "revision_id", "work_item_id", "budget_run_id",
                               "input_fingerprint", "contract_hash", "context_hash"))
            or digest(envelope["context"]) != receipt["context_hash"]
            or digest(binding) != receipt["binding_hash"]
            or hashlib.sha256(raw).hexdigest() != origin["artifact_hash"]
            or digest(state) != receipt["state_hash"]
            or digest(previous) != receipt["from_policy_hash"]
            or receipt["current_policy"] != current or digest(current) != policy
            or receipt["to_policy_hash"] != policy
            or set(previous["sources"]) != set(current["sources"])
            or {key: value for key, value in previous.items() if key != "sources"}
            != {key: value for key, value in current.items() if key != "sources"}
            or changed != set(receipt["changed_sources"])
            or changed not in _IMPLEMENTATION_REPAIRS
            or set(receipt["previous_source_texts"]) != changed
            or any(hashlib.sha256(text.encode()).hexdigest() != previous["sources"][name]
                   for name, text in receipt["previous_source_texts"].items())):
        raise ValueError("Research implementation compatibility changed")
    if successor:
        prior = _implementation_compatibility(
            work, revision, {**origin, "envelope": envelope}, receipt["from_policy_hash"],
            expected_policy=previous, seen=seen | {policy})
        if prior is None or receipt.get("prior_receipt_hash") != digest(prior):
            raise ValueError("Research implementation compatibility predecessor changed")
    elif receipt.get("prior_receipt_hash") is not None:
        raise ValueError("Research implementation compatibility predecessor missing")
    if checkpoint_source(latest) != checkpoint_source(origin):
        if (current_binding.get("implementation_compatibility_hash") != digest(receipt)
                or current_binding["policy_hash"] != policy):
            raise ValueError("Research checkpoint is not an implementation receipt descendant")
        _monotonic(state, _validated_state(latest["envelope"], policy_hash=policy))
    return receipt


def _format_compatibility(
    work: dict[str, Any], revision: dict[str, Any], latest: dict[str, Any], policy: str,
) -> dict[str, Any] | None:
    from app.core import cost_checkpoint

    if latest["envelope"]["binding"].get("review_repair_authority_hash"):
        from app.core.research_repair_store import verify_checkpoint_authority

        verify_checkpoint_authority(work, revision, latest, policy)
        return None  # Exact new policy, with its own semantic handoff receipt.
    implementation = _implementation_compatibility(work, revision, latest, policy)
    if implementation is not None:
        return implementation
    resource = cost_checkpoint.compatibility(work, revision, latest, policy)
    if resource is not None:
        return resource
    path = _format_compatibility_path(work)
    author_path = path.with_name("research-author-continuation.json")
    if author_path.exists():
        path = author_path
    if not path.exists():
        return None
    receipt: dict[str, Any] = json.loads(path.read_bytes())
    binding = latest["envelope"]["binding"]
    root = receipt["from_checkpoint"]
    root_raw = _safe_path(harness_store._ARTIFACT_ROOT, root["artifact_ref"]).read_bytes()
    root_envelope = json.loads(root_raw)
    root_state = _validated_state(root_envelope, policy_hash=receipt["from_policy_hash"])
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") not in {
                "research_format_compatibility", "research_author_continuation"}
            or receipt.get("policy") != RESEARCH_FORMAT_POLICY
            or receipt["to_policy_hash"] != policy
            or any(receipt.get(key) != work[key] for key in (
                "task_id", "revision_id", "work_item_id"))
            or receipt["manifest_hash"] != revision["manifest_hash"]
            or receipt["budget_run_id"] != binding["budget_run_id"]
            or receipt["semantics"] != _format_semantics()
            or hashlib.sha256(root_raw).hexdigest() != root["artifact_hash"]
            or digest(root_state) != receipt["state_hash"]
            or digest(root_state["pages"]) != receipt["source_pages_hash"]
            or (checkpoint_source(latest) != checkpoint_source(root)
                and (binding.get("format_compatibility_hash") != digest(receipt)
                     or binding["policy_hash"] != policy))):
        raise ValueError("Explicit Research format transition changed or is not applicable")
    if receipt["kind"] == "research_author_continuation":
        prior = json.loads(_format_compatibility_path(work).read_bytes())
        if (receipt.get("author_main_limit") != 20
                or receipt.get("previous_compatibility_hash") != digest(prior)
                or root_envelope["binding"].get("format_compatibility_hash") != digest(prior)
                or root_state["budget"]["rounds"].get("main") != 16
                or root_state["budget"]["round_limits"].get("main") != 16
                or root_state["budget"].get("research_format_repairs") != 1):
            raise ValueError("Explicit Research author authorization changed")
    return receipt


def _research_checkpoint_state(
    latest: dict[str, Any], policy: str, compatibility: dict[str, Any] | None,
) -> dict[str, Any]:
    from app.core import cost_checkpoint

    envelope = latest["envelope"]
    if compatibility and compatibility.get("kind") == cost_checkpoint.MARKER:
        revision = harness_store.get_current_revision(envelope["binding"]["task_id"])
        work = harness_store.get_work_item(envelope["binding"]["work_item_id"])
        projected, _ = cost_checkpoint.projected(latest, revision, work, policy)
        return _validated_state(projected["envelope"], policy_hash=policy)
    if envelope["binding"]["policy_hash"] == policy:
        return _validated_state(envelope, policy_hash=policy)
    if compatibility is None:
        raise ValueError("Research checkpoint policy changed")
    state = _validated_state(envelope, policy_hash=compatibility["from_policy_hash"])
    if compatibility["kind"] == _IMPLEMENTATION_COMPATIBILITY:
        return state
    if compatibility["kind"] == "research_author_continuation":
        state["budget"]["research_author_round_limit"] = compatibility["author_main_limit"]
        state["budget"]["round_limits"]["main"] = compatibility["author_main_limit"]
        return state
    state["budget"].update(research_format_policy=RESEARCH_FORMAT_POLICY, research_format_repairs=0)
    state["review_failure"] = {"scope": "coverage", "category": "format", "complete": True,
        "input_hash": compatibility["material_hash"], "diagnostic": compatibility["diagnostic"]}
    return state


def _validated_state(
    envelope: dict[str, Any], *, policy_hash: str,
) -> dict[str, Any]:
    binding, context, state = (envelope[key] for key in ("binding", "context", "state"))
    if binding["policy_hash"] != policy_hash:
        raise ValueError("Research checkpoint policy changed")
    clean = {key: copy.deepcopy(state[key]) for key in _STATE_KEYS}
    for key in ("source_candidates", "review_failure", "material_review_receipt",
                "coverage_format_repair", "save_failures", "save_errors", "cost_policy_hash",
                "cost_continuation", "cost_action_progress", "coverage_review_receipt",
                "review_repair"):
        if key in state:
            clean[key] = copy.deepcopy(state[key])
    manifest = research_cost.manifest_for(envelope)
    MaterialProgress(None, binding["topic"], binding["subtopic"], context,
                     restored_state=clean, manifest=manifest)
    return clean


def enrich_research_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Inspect compatibility without changing SQLite, local checkpoints or the ledger."""
    if snapshot["revision"]["manifest"].get("artifact_type") == "system_outline":
        from app.services.harness_outline_research import enrich
        return enrich(snapshot)
    snapshot = copy.deepcopy(snapshot)
    policy = research_policy_hash(snapshot["revision"]["manifest"])
    format_policy = snapshot["revision"]["manifest"].get("research_format_policy")
    for item in snapshot["work_items"]:
        if item.get("kind") != "research":
            continue
        item["research_policy"] = policy
        item["research_format_policy"] = format_policy
        checkpoint = item.get("checkpoint")
        if checkpoint is None:
            continue
        reason: str | None = None
        if checkpoint.get("integrity") != "passed":
            reason = "research_checkpoint_integrity_failed"
        else:
            try:
                latest = harness_store.read_latest_checkpoint(item["work_item_id"])
                if latest is None or checkpoint_source(latest) != checkpoint_source(checkpoint):
                    raise ValueError("Checkpoint changed during inspection")
                compatibility = _format_compatibility(
                    {**item, "task_id": snapshot["task"]["task_id"]},
                    snapshot["revision"], latest, policy)
                if checkpoint.get("policy_hash") != policy and compatibility is None:
                    item["checkpoint_reason"] = "research_checkpoint_policy_changed"
                    continue
                state = _research_checkpoint_state(latest, policy, compatibility)
                implementation = bool(compatibility and compatibility.get("kind")
                                      == _IMPLEMENTATION_COMPATIBILITY)
                effective_policy = (compatibility["policy"]
                                    if compatibility and not implementation else format_policy)
                item["research_format_policy"] = effective_policy
                item["research_format_compatibility"] = (
                    digest(compatibility) if compatibility and not implementation else None)
                item["research_implementation_compatibility"] = (
                    digest(compatibility) if implementation else None)
                if state["budget"].get("research_format_policy") != effective_policy:
                    raise ValueError("Research format policy does not match Revision")
                if research_cost.enabled(state, snapshot["revision"]["manifest"]):
                    binding, context = latest["envelope"]["binding"], latest["envelope"]["context"]
                    progress = MaterialProgress(
                        None,
                        binding["topic"],
                        binding["subtopic"],
                        context,
                        restored_state=state,
                        manifest=snapshot["revision"]["manifest"],
                    )
                    item["local_resources"] = {"retry_policy": "cost-control-v1",
                        "blocking_reason": research_material_cost.review_recovery_reason(progress)}
                elif effective_policy == RESEARCH_FORMAT_POLICY:
                    item["local_resources"] = {
                        "retry_policy": effective_policy,
                        "blocking_reason": research_format_recovery_reason(
                            state, latest["envelope"]),
                    }
            except ValueError as error:
                reason = ("research_checkpoint_policy_changed"
                          if "policy" in str(error).lower()
                          or "authorization" in str(error).lower()
                          else "research_checkpoint_state_invalid")
            except (KeyError, TypeError, OSError, harness_store.HarnessStoreError):
                reason = "research_checkpoint_state_invalid"
        item["checkpoint_reason"] = reason
    return snapshot


def research_format_recovery_reason(
    state: dict[str, Any], envelope: dict[str, Any],
) -> str | None:
    """Read-only, action-specific format recovery; complete receipts need no request."""
    from app.agent.research import _coverage_material_hash
    from app.services.evidence import locate_material
    from app.services.evidence_review import (
        _cached_review_items,
        _review_batches,
        _review_prompt,
        material_review_claims,
        material_review_previous_attempt,
    )
    from app.services.research_progress import research_format_admission

    binding, context = envelope["binding"], envelope["context"]
    progress = MaterialProgress(None, binding["topic"], binding["subtopic"], context,
                                restored_state=state, manifest=research_cost.manifest_for(envelope))
    material = progress.material()
    failure = state.get("review_failure", {})
    if (failure.get("scope") == "coverage" and failure.get("category") == "format"
            and failure.get("input_hash") == _coverage_material_hash(material, context)):
        return research_format_admission(state, "coverage", failure["input_hash"],
                                         remaining_seconds=float("inf"))
    previous = state.get("material_review_receipt")
    if previous:
        material, errors = locate_material(material, progress.pages)
        if errors:
            return "research_review_inputs_invalid"
        claims = material_review_claims(material)
        cost_control = research_material_cost.marked(material)
        scope = "material_cost" if cost_control else "material"
        base = {"reviewer": material_review_policy_binding(cost_control=cost_control)["reviewer"],
                "prompt_hash": digest(_review_prompt(course_mode=False, review_scope=scope)),
                "input_hash": digest(claims)}
        cached = _cached_review_items(claims, previous, base, course_mode=False,
                                      review_scope=scope)
        for batch in _review_batches(claims, cached):
            prior = material_review_previous_attempt(previous, batch)
            if prior:
                if prior.get("category") != "format" or prior.get("complete") is not True:
                    return "research_review_not_recoverable"
                if state["budget"]["research_format_repairs"] != 0:
                    return "research_format_retry_exhausted"
    return None


def _safe_path(root: Path, relative: str) -> Path:
    path = root / relative
    if (Path(relative).is_absolute() or "\\" in relative or ":" in relative
            or any(part in {"", ".", ".."} for part in relative.split("/"))
            or not path.resolve().is_relative_to(root.resolve())):
        raise ValueError("Research checkpoint path escapes its root")
    current = path
    while True:
        if current.is_symlink():
            raise ValueError("Research checkpoint path traverses a symbolic link")
        if current == root:
            break
        current = current.parent
    return path


def _monotonic(previous: dict[str, Any], state: dict[str, Any]) -> None:
    research_cost.validate(state, previous)
    if state.get("cost_policy_hash"):
        research_material_cost.validate_review_history(state, previous)
    prior_repair = previous.get("review_repair")
    if prior_repair is not None:
        current = state.get("review_repair", {})
        if (any(current.get(key) != value for key, value in prior_repair.items()
                if key != "admissions") or current.get("admissions", [
                ])[:len(prior_repair["admissions"])] != prior_repair["admissions"]):
            raise ValueError("Research repair authority/history cannot change or disappear")
    old, new = previous["budget"], state["budget"]
    if new.get("research_author_round_limit") != old.get("research_author_round_limit"):
        raise ValueError("Research author round authorization cannot change during execution")
    if old.get("research_format_policy") is not None:
        if (new.get("research_format_policy") != old["research_format_policy"]
                or new.get("research_format_repairs", -1) < old["research_format_repairs"]
                or old.get("research_format_claim_id") is not None
                and new.get("research_format_claim_id") != old["research_format_claim_id"]):
            raise ValueError("Research format opportunity cannot reset or be claimed twice")
    for key in ("web_search", "fetch_page", "read_snapshot", "repair_reads"):
        if new[key] < old[key]:
            raise ValueError("Research checkpoint budget cannot decrease")
    for key in ("rounds", "snapshot_reads"):
        if any(new[key].get(name, -1) < value for name, value in old[key].items()):
            raise ValueError("Research checkpoint counters cannot decrease")
    if any(name not in new["round_limits"] or new["round_limits"][name] > value
           for name, value in old["round_limits"].items()):
        raise ValueError("Research checkpoint limits cannot increase or disappear")
    if any(state["pages"].get(url) != page for url, page in previous["pages"].items()):
        raise ValueError("Research checkpoint source snapshots cannot change or disappear")


def initialize_research_checkpoint(
    *, identity: HarnessExecutionIdentity, owner_token: str, work_plan: dict[str, Any],
    topic: str, subtopic: str, context: dict[str, Any],
) -> Callable[[Path], None]:
    """Restore only registered state into a fresh Attempt, then return its commit hook."""
    from app.agent.research import material_filename
    from app.core.cost_runtime import check_activity

    try:
        check_activity()
        context = copy.deepcopy(context)
        if work_plan.get("decision") != "revise":
            raise ValueError("Research author loop requires a revise decision")
        revision = harness_store.get_current_revision(identity.task_id)
        policy = research_policy_hash(revision["manifest"])
        if work_plan["source_hashes"].get("research_policy") != policy:
            raise ValueError("Research policy changed after planning")
        work = harness_store.get_work_item(identity.work_item_id)
        task = harness_store.get_task(identity.task_id)
        revision = harness_store.get_current_revision(identity.task_id)
        owner = harness_store.require_attempt_owner(
            attempt_id=identity.attempt_id, owner_token=owner_token)
        if any(owner.get(key) != getattr(identity, key) for key in (
            "task_id", "revision_id", "work_item_id", "budget_run_id", "owner_epoch",
        )) or work["input_fingerprint"] != work_plan["source_hashes"]["input"]:
            raise ValueError("Research Attempt identity changed")
        check_activity()
        contract = revision["manifest"]["contract"]
        format_policy = revision["manifest"].get("research_format_policy")
        if (revision["revision_id"] != identity.revision_id
                or task["contract_hash"] != revision["contract_hash"]
                or context.get("learning_goal") != contract["goal"]
                or context.get("scope") != contract["scope"]
                or context.get("harness_contract_ref") != {
                    "contract_id": revision["manifest"]["contract_id"],
                    "version": revision["manifest"]["contract_version"],
                    "contract_hash": revision["contract_hash"],
                }):
            raise ValueError("Research context does not match the approved contract")
        binding = {
            "task_id": identity.task_id, "revision_id": identity.revision_id,
            "work_item_id": identity.work_item_id, "attempt_id": identity.attempt_id,
            "budget_run_id": identity.budget_run_id, "owner_epoch": identity.owner_epoch,
            "input_fingerprint": work["input_fingerprint"],
            "contract_hash": task["contract_hash"], "context_hash": digest(context),
            "topic": topic, "subtopic": subtopic, "policy_hash": policy,
        }
        latest = harness_store.read_latest_checkpoint(identity.work_item_id)
        if checkpoint_source(latest) != work_plan["source_hashes"].get("checkpoint"):
            raise ValueError("Research checkpoint changed after planning")
        latest_id = latest["checkpoint_id"] if latest else None
        compatibility = (_format_compatibility({**work, "task_id": identity.task_id},
            revision, latest, policy) if latest is not None else None)
        from app.core import cost_checkpoint

        cost_checkpoint.bind(binding, compatibility)
        implementation = bool(compatibility and compatibility.get("kind")
                              == _IMPLEMENTATION_COMPATIBILITY)
        if compatibility and implementation:
            binding["implementation_compatibility_hash"] = digest(compatibility)
        elif compatibility:
            format_policy = compatibility["policy"]
            binding["format_compatibility_hash"] = digest(compatibility)
        if (format_policy != work_plan["source_hashes"].get("research_format_policy")
                or (digest(compatibility) if compatibility and not implementation else None)
                != work_plan["source_hashes"].get("research_format_compatibility")
                or (digest(compatibility) if implementation else None)
                != work_plan["source_hashes"].get("research_implementation_compatibility")):
            raise ValueError("Research format authorization changed after planning")
        check_activity()
        previous: dict[str, Any] | None = None
        if latest is not None:
            envelope = latest["envelope"]
            if (envelope["context"] != context or any(
                envelope["binding"].get(key) != binding[key]
                for key in ("task_id", "revision_id", "work_item_id", "input_fingerprint",
                            "contract_hash", "context_hash", "topic", "subtopic")
            )):
                raise ValueError("Research checkpoint input or context changed")
            previous = _research_checkpoint_state(latest, policy, compatibility)
            if previous["budget"].get("research_format_policy") != format_policy:
                raise ValueError("Research format authorization does not match checkpoint")
        elif (
            research_cost.enabled({}, revision["manifest"])
            or format_policy == RESEARCH_FORMAT_POLICY
        ):
            previous = MaterialProgress(None, topic, subtopic, context,
                                        manifest=revision["manifest"]).state
            if format_policy == RESEARCH_FORMAT_POLICY:
                previous["budget"].update(research_format_policy=RESEARCH_FORMAT_POLICY,
                                          research_format_repairs=0)

        root = settings.data_dir / "research"
        filename = material_filename(topic, subtopic, attempt_id=identity.attempt_id)
        material_path = _safe_path(root, filename)
        checkpoint_path = _safe_path(root, filename.removesuffix(".json") + ".checkpoint.json")
        paths = [material_path, checkpoint_path, *(
            _safe_path(root, filename.removesuffix(".json") + suffix)
            for suffix in (".pending_review.json", ".draft.json")
        )]
        if any(path.exists() for path in paths):
            raise ValueError("New Research Attempt has an unregistered local artifact")

        def guard() -> None:
            check_activity()
            harness_store.require_attempt_owner(
                attempt_id=identity.attempt_id, owner_token=owner_token)
            if research_policy_hash(revision["manifest"]) != policy:
                raise ValueError("Research policy changed during execution")
            cost_checkpoint.guard(revision, work, binding)
            if compatibility is not None:
                current = harness_store.read_latest_checkpoint(identity.work_item_id)
                if current is None or _format_compatibility(
                        {**work, "task_id": identity.task_id}, revision, current, policy
                ) != compatibility:
                    raise ValueError("Research format compatibility changed during execution")
            check_activity()

        if previous is not None:
            atomic_json(checkpoint_path, previous, before_commit=guard,
                        binding={"kind": "harness_checkpoint", "target": identity.attempt_id},
                        expected_hash="missing")
        lock = threading.Lock()

        def commit(path: Path) -> None:
            nonlocal latest_id, previous
            try:
                with lock:
                    guard()
                    if path != checkpoint_path or _safe_path(root, path.name) != path:
                        raise ValueError("Unexpected Research checkpoint callback path")
                    state = json.loads(path.read_bytes())
                    envelope = {"schema_version": 1, "kind": "research",
                                "binding": binding, "context": context, "state": state}
                    clean = _validated_state(envelope, policy_hash=policy)
                    if previous is not None:
                        _monotonic(previous, clean)
                    envelope["state"] = clean
                    raw = json.dumps(envelope, ensure_ascii=False, indent=2,
                                     allow_nan=False).encode("utf-8")
                    content_hash = hashlib.sha256(raw).hexdigest()
                    reference = (f"{identity.task_id}/{identity.revision_id}/"
                                 f"{identity.work_item_id}/checkpoints/"
                                 f"{identity.attempt_id}/{content_hash}.json")
                    artifact = _safe_path(harness_store._ARTIFACT_ROOT, reference)
                    if artifact.exists():
                        if artifact.read_bytes() != raw:
                            raise ValueError("Immutable Research checkpoint bytes changed")
                    else:
                        atomic_json(artifact, envelope, before_commit=guard,
                                    binding={"kind": "harness_checkpoint", "target": reference},
                                    expected_hash="missing")
                    check_activity()
                    saved = harness_store.save_checkpoint(
                        attempt_id=identity.attempt_id, owner_token=owner_token,
                        artifact_ref=reference, artifact_hash=content_hash,
                        expected_latest_checkpoint_id=latest_id)
                    latest_id, previous = saved["checkpoint_id"], clean
            except CheckpointCommitError:
                raise
            except Exception as error:
                raise CheckpointCommitError("Research checkpoint registration failed") from error

        return commit
    except Exception as error:
        raise CheckpointCommitError("Research checkpoint initialization refused") from error
