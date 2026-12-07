"""Explicit finite resource policies; legacy Tasks keep their original authorization."""
import math
from collections.abc import Mapping
from typing import Any

from app.core.config import settings
from app.core.harness_policy import current_manifest, effective_resources

HY4_CALIBRATION: dict[str, str | int] = {
    "version": "hy4-calibration-v1",
    "active_seconds": 9000,
    "prep_seconds": 7200,
    "research_author_turns": 20,
    "prep_logical_calls": 240,
    "prep_attempts": 270,
    "prep_token_units": 12_000_000,
    "model_attempts": 360,
}

HY4_AUTONOMY = {
    **HY4_CALIBRATION,
    "version": "hy4-autonomy-v1",
    "continuation_rule": "changed-net-improvement-no-severe-regression-v1",
    "plan_base_calls": 3,
    "section_base_writes": 3,
    "continuation_calls": 1,
    "no_progress_reviews": 2,
    "reserve_basis": "observed-per-claim-or-conservative-estimate-v1",
}

# Opt-in only through a new immutable manifest / explicit handoff. No resource amounts
# here are authorizations. Scope/account grants, not Run fields, supply hard limits.
COST_CONTROL: dict[str, str | int] = {
    "version": "cost-control-v1",
    "authority": "sqlite",
    "timezone": "Asia/Shanghai",
    "active_slice_seconds": 15,
    "active_heartbeat_seconds": 1,
    "single_request_units": 1_000_000,
    "single_output_tokens": 65_536,
    "single_action_seconds": 120,
    "plan_base_calls": 3,
    "section_base_writes": 3,
    "research_author_turns": 20,
    "no_progress_reviews": 2,
    "reserve_basis": "necessary-work-steps-v1",
}


def selectable_policies() -> list[dict[str, Any]]:
    from app.core.trace import digest

    return [{"version": policy["version"], "policy": dict(policy),
             "policy_hash": digest(policy), "grants_on_creation": policy != COST_CONTROL}
            for policy in (COST_CONTROL, HY4_AUTONOMY)]


def select_policy(version: str, expected_hash: str | None = None) -> dict[str, Any] | None:
    """Accept only server-owned policies; a cost choice confirms its exact preview."""
    from app.core.harness_store import HarnessConflict, HarnessValidationError
    from app.core.trace import digest

    if version == "legacy-default":
        selected = resource_policy()
    elif version == "hy4-autonomy-v1":
        selected = dict(HY4_AUTONOMY)
    elif version == "cost-control-v1":
        selected = dict(COST_CONTROL)
    else:
        raise HarnessValidationError("unknown resource policy")
    if (selected == COST_CONTROL and expected_hash is None) or (
        expected_hash is not None and expected_hash != digest(selected)
    ):
        raise HarnessConflict("resource policy changed; confirm its exact preview hash")
    return selected


def cost_control_enabled(manifest: dict[str, Any] | None = None) -> bool:
    return bool(effective_resources(manifest) == COST_CONTROL)


OUTLINE_MODEL_POLICY: dict[str, str] = {
    "version": "magpie-hy4-single-v1",
    "model": "workbuddy/hy4flash-free",
    "application_backup": "disabled",
    "cross_channel_fallback": "disabled",
    "request_parameters": "provider_defaults",
}


def resource_policy() -> dict[str, str | int] | None:
    manifest = current_manifest()
    if effective_resources() == COST_CONTROL:
        return dict(COST_CONTROL)
    if (manifest and manifest.get("outline_course_handoff")
            and manifest.get("model_policy") == OUTLINE_MODEL_POLICY
            and manifest.get("resource_policy") == HY4_AUTONOMY):
        return dict(HY4_AUTONOMY)
    if settings.harness_resource_policy == "legacy-v1":
        return None
    if settings.harness_resource_policy == "hy4-autonomy-v1":
        return dict(HY4_AUTONOMY)
    return dict(HY4_CALIBRATION)


def review_progress(previous: dict[str, int], current: dict[str, int], *,
                    history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Compare stable issue identities; a new severe problem cancels an improvement."""
    old, new = set(previous), set(current)
    resolved, introduced = sorted(old - new), sorted(new - old)
    improved = sorted(key for key in old & new if current[key] < previous[key])
    regressed = sorted(key for key in old & new if current[key] > previous[key])
    persisted = sorted(key for key in old & new if current[key] == previous[key])
    seen = {key for review in history or [] for key in review["issues"]}
    recurring = sorted(set(introduced) & seen)
    gain = sum(previous[key] for key in resolved) + sum(
        previous[key] - current[key] for key in improved)
    loss = sum(current[key] for key in introduced) + sum(
        current[key] - previous[key] for key in regressed)
    severe = any(current[key] == 3 for key in introduced + regressed)
    return {"progress": bool(previous and gain > loss and not severe and not recurring),
            "resolved": resolved, "introduced": introduced, "improved": improved,
            "persisted": persisted, "regressed": regressed, "recurring": recurring,
            "net_improvement": gain - loss}


def continuation_decision(history: list[dict[str, Any]], *,
                          available: Mapping[str, float], required: Mapping[str, float],
                          reserve: Mapping[str, float],
                          alternative_evidence: str | None = None) -> dict[str, Any]:
    """One decision used before dispatch, in execution, and during recovery. No writes."""
    reason = "content_no_progress"
    progress: dict[str, Any] = {}
    if len(history) >= 2:
        latest, previous = history[-1], history[-2]
        progress = review_progress(previous["issues"], latest["issues"], history=history[:-1])
        if latest["candidate_hash"] == previous["candidate_hash"]:
            reason = "candidate_unchanged"
        elif progress["recurring"]:
            reason = "content_issue_recurred"
        elif progress["progress"]:
            reason = next(("insufficient_" + key for key, value in required.items()
                           if available.get(key, 0) < value + reserve.get(key, 0)), "continue")
    if alternative_evidence is not None:
        reason = next(("insufficient_" + key for key, value in required.items()
                       if available.get(key, 0) < value + reserve.get(key, 0)), "continue")
    return {"allowed": reason == "continue", "reason_code": reason, "progress": progress,
            "required": required, "reserve": reserve, "available": available,
            "reserve_estimated": True, "alternative_evidence": alternative_evidence}


def shared_capacity(ledger: dict[str, Any]) -> dict[str, float]:
    from app.core import cost_runtime, cost_store

    if cost_control_enabled():
        view = cost_store.scope_view(cost_runtime.require_context().scope_key)
        available = {
            dimension: [float(balance.available) for account in view.accounts
                        for balance in account.balances
                        if balance.dimension == dimension and balance.available is not None]
            for dimension in ("active_microseconds", "model_requests")
        }
        return {"seconds": min(available["active_microseconds"], default=0) / 1_000_000,
                "model_attempts": min(available["model_requests"], default=0)}
    pending = sum(float(row.get("reserved_active_seconds") or 0)
                  for key in ("attempts", "tool_actions") for row in ledger[key]
                  if row.get("status") == "started")
    policy = ledger["resource_policy"]
    return {"seconds": max(0.0, ledger["active_time_limit_seconds"]
                           - ledger["active_time_seconds"] - pending),
            "model_attempts": max(0, int(policy["model_attempts"]) - sum(
                row.get("kind") == "model" for row in ledger["attempts"]))}


def downstream_reserve(section_count: int, *, pending_sections: int,
                       block_count: int, ledger: dict[str, Any] | None = None,
                       ) -> dict[str, float]:
    """Reserve future authors, block reviews and final review. Unknown sizes are estimates."""
    stages = {row["id"]: row["stage"] for row in (ledger or {}).get("logical_calls", [])}
    samples = [float(row["active_time_seconds"]) for row in (ledger or {}).get("attempts", [])
               if row.get("status") == "finished" and row.get("active_time_seconds") is not None
               and "review" in stages.get(row.get("logical_call_id"), "")]
    review_seconds = max(30.0, max(samples, default=0.0))
    blocks_per_section = max(8, math.ceil(block_count / max(1, section_count)))
    review_calls = blocks_per_section * (pending_sections + section_count) + 1
    calls = pending_sections + review_calls
    return {"seconds": 120 + pending_sections * 90 + review_calls * review_seconds,
            "logical_calls": calls, "attempts": calls, "model_attempts": calls,
            "token_units": calls * 49152}
