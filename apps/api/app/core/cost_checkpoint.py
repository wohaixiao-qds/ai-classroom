"""Exact checkpoint roots for an explicit legacy -> SQLite resource-policy handoff.

This never grants resources, accepts content, resets counters, or rewrites an
artifact. A projected root is a view until a normal owned checkpoint commits it.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from app.core import harness_store as store
from app.core.harness_policy import manifest_policy
from app.core.harness_resources import COST_CONTROL
from app.core.trace import digest

MARKER = "resource_policy_handoff"


def behavior_hash() -> str:
    root = Path(__file__).resolve().parents[1]
    return digest({str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in sorted(root.rglob("*.py")) if path.is_file()})


def _projection(revision: dict[str, Any]) -> dict[str, Any]:
    return {"resource_policy": dict(COST_CONTROL),
            "resource_policy_hash": digest(COST_CONTROL), "handoff_hash": None,
            "original_manifest_hash": revision["manifest_hash"]}


def target_policy(work: dict[str, Any], revision: dict[str, Any]) -> str:
    """Derive server-owned policy with the *separate* resource projection active."""
    with manifest_policy(revision["manifest"], _projection(revision)):
        if revision["manifest"].get("artifact_type") == "system_outline":
            if work["work_key"] == "curriculum_research":
                from app.services.harness_outline_research import policy_hash
            else:
                from app.services.system_outline import policy_hash
            return policy_hash()
        if work["kind"] == "research":
            from app.services.harness_research_checkpoint import research_policy_hash
            return research_policy_hash(revision["manifest"])
        if work["kind"] in {"plan", "section", "final_review"}:
            from app.services.harness_plan_checkpoint import plan_policy_hash
            return plan_policy_hash()
    raise store.HarnessValidationError("resource_handoff_checkpoint_kind_unsupported")


def snapshot(db: sqlite3.Connection, database: dict[str, Any]) -> dict[str, Any]:
    """Called outside the SQLite writer; verify every root and the target sources."""
    revision = database["revision"]
    roots: dict[str, Any] = {}
    for work in database["work_items"]:
        candidates = [row for row in database["checkpoints"]
                      if row["work_item_id"] == work["work_item_id"]]
        if not candidates:
            continue
        row = max(candidates, key=lambda value: value["checkpoint_id"])
        envelope = store._verified_checkpoint(db, row, work)
        binding, state = envelope["binding"], envelope["state"]
        # A handoff adopts the exact state that is actually registered. Old
        # standalone grants/format corrections are retained as evidence, never
        # replayed into new allowances or silently projected into this root.
        roots[work["work_item_id"]] = {
            "kind": work["kind"], "work_key": work["work_key"],
            "input_fingerprint": work["input_fingerprint"],
            "from_checkpoint": {key: row[key] for key in
                                ("checkpoint_id", "artifact_ref", "artifact_hash")},
            "budget_run_id": binding["budget_run_id"],
            "from_policy_hash": binding["policy_hash"],
            "to_policy_hash": target_policy(work, revision),
            "state_hash": digest(state), "context_hash": digest(envelope["context"]),
            "binding_hash": digest(binding),
            "research_format_policy": state.get("budget", {}).get("research_format_policy"),
            "legacy_execution_mode": "registered-state-only; no standalone legacy grant replay",
        }
    return {"behavior_hash": behavior_hash(), "checkpoint_roots": roots,
            "checkpoint_roots_hash": digest(roots)}


def _receipt(revision: dict[str, Any]) -> dict[str, Any] | None:
    from app.core.cost_legacy import _event_payload, effective_policy
    with store._read_connection() as db:
        receipt = _event_payload(db, "cost-handoff:" + revision["task_id"] + ":" +
                                 revision["revision_id"])
        if receipt is not None:
            effective_policy(revision, db)
    return receipt


def compatibility(work: dict[str, Any], revision: dict[str, Any],
                  latest: dict[str, Any] | None, policy: str) -> dict[str, Any] | None:
    """Only exact roots or their explicitly marked descendants can cross policies."""
    receipt = _receipt(revision)
    if receipt is None:
        return None
    roots = receipt["checkpoint_roots"]
    root = roots.get(work["work_item_id"])
    if root is None:
        if latest is not None and latest["envelope"]["binding"]["policy_hash"] != policy:
            raise ValueError("resource_handoff_has_no_exact_checkpoint_root")
        return None
    if latest is None:
        raise ValueError("resource_handoff_checkpoint_root_disappeared")
    envelope = latest["envelope"]
    binding, state, context = (envelope[name] for name in ("binding", "state", "context"))
    expected = {"task_id": revision["task_id"], "revision_id": revision["revision_id"],
                "work_item_id": work["work_item_id"],
                "input_fingerprint": work["input_fingerprint"]}
    if (receipt["manifest_hash"] != revision["manifest_hash"]
            or receipt["checkpoint_roots_hash"] != digest(roots)
            or root["input_fingerprint"] != work["input_fingerprint"]
            or root["to_policy_hash"] != policy
            or any(binding.get(key) != value for key, value in expected.items())
            or digest(context) != root["context_hash"]):
        raise ValueError("resource_handoff_checkpoint_policy_or_input_changed")
    marker = {"receipt_hash": digest(receipt), "root_hash": digest(root),
              "resource_policy_hash": digest(COST_CONTROL)}
    is_root = all(latest.get(key) == value for key, value in root["from_checkpoint"].items())
    if is_root:
        if (binding["policy_hash"] != root["from_policy_hash"]
                or digest(binding) != root["binding_hash"]
                or digest(state) != root["state_hash"]):
            raise ValueError("resource_handoff_checkpoint_root_bytes_changed")
    else:
        if binding.get(MARKER) != marker or binding["policy_hash"] != policy:
            raise ValueError("resource_handoff_checkpoint_descendant_not_bound")
        original = json.loads(store._verify_artifact(
            root["from_checkpoint"]["artifact_ref"], root["from_checkpoint"]["artifact_hash"]))
        _monotonic(original["state"], state)
    return {"kind": MARKER, "marker": marker, "from_checkpoint": root["from_checkpoint"],
            "from_policy_hash": root["from_policy_hash"], "to_policy_hash": policy,
            "policy": root["research_format_policy"], "root": root, "is_root": is_root}


def _monotonic(previous: dict[str, Any], state: dict[str, Any]) -> None:
    for key in ("turns",):
        if key in previous and (type(state.get(key)) is not int or state[key] < previous[key]):
            raise ValueError("resource_handoff_cannot_reset_author_counters")
    if "turn_limit" in previous and state.get("turn_limit") != previous["turn_limit"]:
        raise ValueError("resource_handoff_cannot_rewrite_historical_author_limit")
    for container, counters in (("runtime", ("stage_calls", "write_attempts",
            "transport_retries", "protocol_retries")), ("budget", ("rounds", "snapshot_reads"))):
        old, new = previous.get(container, {}), state.get(container, {})
        for field in counters:
            if any(new.get(field, {}).get(name, -1) < value
                   for name, value in old.get(field, {}).items()):
                raise ValueError("resource_handoff_cannot_reset_attempt_history")
    if any(state.get("pages", {}).get(url) != page
           for url, page in previous.get("pages", {}).items()):
        raise ValueError("resource_handoff_cannot_change_historical_source_pages")


def _release_legacy_resource_stops(state: dict[str, Any]) -> None:
    """Release proven cumulative-resource stops in the exact adopted root only.

    Historical counters, limits, candidates, elapsed/unknown time and failures
    remain intact. Mixed round/quality stops and failed/no-progress stops retain
    their original meaning and cannot be released by a resource-only handoff.
    """
    runtime = state["runtime"]
    reasons = {
        "本节写入额度已用完",
        "本节写入额度已用完,不启动作者调用",
        "本节时间额度耗尽,保留候选和缺口",
    }
    stops = runtime.get("section_stops", {})
    released = [sid for sid, reason in stops.items() if reason in reasons]
    for sid in released:
        del stops[sid]
    global_reasons = {
        "备课墙钟额度耗尽,保留候选和完整缺口后停止",
        "备课墙钟额度耗尽,规划审查未完成,保留候选和缺口",
        "父级模型额度耗尽,规划审查未完成",
        "追加规划时间额度耗尽,保留正文资源、候选和缺口",
        "备课墙钟额度耗尽,保留候选和完整缺口",
        "父级模型资源额度耗尽,保留草稿和缺口",
        "备课墙钟额度耗尽,保留草稿和缺口",
        "备课墙钟额度耗尽,规划审查未完成",
    }
    halt = runtime.get("halt_reason")
    if runtime.get("stop_code") == "budget_exhausted" and (
        halt in global_reasons or (halt == "" and released and not stops)
    ):
        runtime.update(halt_reason="", stop_code="", resume_policy="continue_checkpoint")


def projected(latest: dict[str, Any], revision: dict[str, Any],
              work: dict[str, Any], policy: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    receipt = compatibility(work, revision, latest, policy)
    if receipt is None:
        return latest, None
    result = copy.deepcopy(latest)
    envelope = result["envelope"]
    envelope["binding"]["policy_hash"] = policy
    envelope["binding"][MARKER] = receipt["marker"]
    state = envelope["state"]
    if receipt["is_root"] and "runtime" in state:
        _release_legacy_resource_stops(state)
    if "runtime" not in state:
        # Explicit handoff is the only path allowed to attach the new marker to
        # an old Research/Outline state. All old counters and cache policies stay.
        state["cost_policy_hash"] = digest(COST_CONTROL)
    return result, receipt


def project_state(latest: dict[str, Any], revision: dict[str, Any],
                  work: dict[str, Any], policy: str) -> dict[str, Any] | None:
    result, receipt = projected(latest, revision, work, policy)
    return result["envelope"]["state"] if receipt is not None else None


def bind(binding: dict[str, Any], compatibility: dict[str, Any] | None) -> None:
    if compatibility and compatibility.get("kind") == MARKER:
        binding[MARKER] = copy.deepcopy(compatibility["marker"])


def guard(revision: dict[str, Any], work: dict[str, Any], binding: dict[str, Any]) -> None:
    if binding.get(MARKER):
        latest = store.read_latest_checkpoint(work["work_item_id"])
        record = compatibility(work, revision, latest, binding["policy_hash"])
        if record is None or record["marker"] != binding[MARKER]:
            raise ValueError("resource_handoff_checkpoint_receipt_changed")
