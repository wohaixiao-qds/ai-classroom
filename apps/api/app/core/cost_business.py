"""Business continuation proofs; these never grant account resources.

Only verified, complete independent reviews may create a repair root.  That root
survives new candidates, requests and worker attempts until acceptance.  Adapters
keep this state in their existing owner-bound checkpoints.
"""

from __future__ import annotations

import copy
from typing import Any

from app.core.harness_resources import cost_control_enabled, review_progress
from app.core.trace import digest


def record_review(
    state: dict[str, Any],
    *,
    key: str,
    candidate_hash: str,
    input_hash: str,
    policy: dict[str, Any],
    scope: dict[str, Any],
    receipt: dict[str, Any],
    review_identity: dict[str, Any],
    issues: dict[str, int],
    source: dict[str, Any],
) -> dict[str, Any]:
    """Called after the adapter verifies exact claims, policy and receipt completeness."""
    if not all((candidate_hash, input_hash, policy, scope, receipt, review_identity, source)):
        raise ValueError("complete bound independent review proof required")
    if any(
        not isinstance(cid, str) or type(rank) is not int or rank not in (1, 2, 3)
        for cid, rank in issues.items()
    ):
        raise ValueError("stable finding severity required")
    scope_hash, policy_hash = digest(scope), digest(policy)
    stages = state.setdefault("cost_continuation", {})
    item = stages.setdefault(key, {"version": 1, "scope_hash": scope_hash, "reviews": []})
    if item.get("version") != 1 or item.get("scope_hash") != scope_hash:
        raise ValueError("continuation scope changed; explicit policy/input handoff required")
    legacy_key = digest([scope_hash, candidate_hash, input_hash, policy_hash])
    identity_hash = digest(review_identity)
    row = {
        "review_key": digest([legacy_key, identity_hash]),
        "review_identity_hash": identity_hash,
        "candidate_hash": candidate_hash,
        "review_input_hash": input_hash,
        "policy_hash": policy_hash,
        "scope_hash": scope_hash,
        "receipt_hash": digest(receipt),
        "source": copy.deepcopy(source),
        "issues": dict(issues),
        "complete": True,
    }
    history = item["reviews"]
    same = next((old for old in history if old["review_key"] == row["review_key"] or (
        old["review_key"] == legacy_key and (
            old["receipt_hash"] == row["receipt_hash"]
            or (
                review_identity.get("kind") == "provider_response"
                and old["source"].get("kind") == "independent_coverage"
                and all(old["source"].get(field) == review_identity.get(field)
                        for field in ("request_hash", "response_hash"))
            )
        )
    )), None)
    if same is not None:
        # A repeated compatible result is a replay, not another improvement/failure.
        if same["issues"] != row["issues"]:
            raise ValueError("conflicting complete review of identical review identity")
        return dict(same)
    history.append(row)
    root = item.get("repair_root")
    if issues and (root is None or root.get("closed")):
        item["repair_root"] = {
            "origin_review_key": row["review_key"],
            "origin_receipt_hash": row["receipt_hash"],
            "origin_candidate_hash": candidate_hash,
            "scope_hash": scope_hash,
            "closed": False,
        }
    elif not issues and root is not None:
        root["closed"] = True
        root["accepted_review_key"] = row["review_key"]
    return dict(row)


def validate(state: dict[str, Any], previous: dict[str, Any] | None = None) -> None:
    """Check persisted shape and prefix; recovery cannot erase repair history."""
    stages = state.get("cost_continuation", {})
    if not isinstance(stages, dict):
        raise ValueError("continuation checkpoint is invalid")
    for key, item in stages.items():
        if (
            not isinstance(key, str)
            or not isinstance(item, dict)
            or item.get("version") != 1
            or not isinstance(item.get("scope_hash"), str)
            or not isinstance(item.get("reviews"), list)
        ):
            raise ValueError("continuation checkpoint is invalid")
        keys = []
        for row in item["reviews"]:
            if (
                not isinstance(row, dict)
                or row.get("complete") is not True
                or row.get("scope_hash") != item["scope_hash"]
                or not isinstance(row.get("source"), dict)
                or not row["source"]
                or not isinstance(row.get("issues"), dict)
                or ("review_identity_hash" in row and (
                    not isinstance(row["review_identity_hash"], str)
                    or len(row["review_identity_hash"]) != 64
                ))
                or any(
                    not isinstance(row.get(field), str) or len(row[field]) != 64
                    for field in (
                        "review_key",
                        "candidate_hash",
                        "review_input_hash",
                        "policy_hash",
                        "receipt_hash",
                    )
                )
            ):
                raise ValueError("continuation review proof is invalid")
            keys.append(row["review_key"])
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate continuation review proof")
        root = item.get("repair_root")
        if root and (
            root.get("origin_review_key") not in keys
            or root.get("scope_hash") != item["scope_hash"]
        ):
            raise ValueError("continuation root has no verified source")
    for key, old in (previous or {}).get("cost_continuation", {}).items():
        new = stages.get(key, {})
        if (
            new.get("scope_hash") != old["scope_hash"]
            or new.get("reviews", [])[: len(old["reviews"])] != old["reviews"]
        ):
            raise ValueError("continuation review history cannot be removed or rewritten")
        old_root = old.get("repair_root")
        if old_root and not old_root.get("closed"):
            if any(
                new.get("repair_root", {}).get(field) != old_root[field]
                for field in (
                    "origin_review_key",
                    "origin_receipt_hash",
                    "origin_candidate_hash",
                    "scope_hash",
                )
            ):
                raise ValueError("active repair origin cannot be replaced")

    actions = state.get("cost_action_progress", {})
    if not isinstance(actions, dict):
        raise ValueError("continuation action history is invalid")
    for key, item in actions.items():
        if (
            not isinstance(key, str)
            or not isinstance(item, dict)
            or not isinstance(item.get("observations"), list)
        ):
            raise ValueError("continuation action history is invalid")
        stagnant = 0
        for row in item["observations"]:
            if (
                not isinstance(row, dict)
                or type(row.get("changed")) is not bool
                or any(
                    not isinstance(row.get(field), str) or len(row[field]) != 64
                    for field in ("before", "after")
                )
                or row["changed"] != (row["before"] != row["after"])
            ):
                raise ValueError("continuation action proof is invalid")
            stagnant = 0 if row["changed"] else stagnant + 1
        if type(item.get("stagnant")) is not int or item["stagnant"] != stagnant:
            raise ValueError("continuation no-progress history changed")
    for key, old in (previous or {}).get("cost_action_progress", {}).items():
        if (
            actions.get(key, {}).get("observations", [])[: len(old["observations"])]
            != old["observations"]
        ):
            raise ValueError("continuation action history cannot be removed or rewritten")


def decision(
    state: dict[str, Any],
    *,
    key: str,
    used: int | dict[str, int],
    base: int | dict[str, int],
    next_action: str,
    progress: list[str],
    review_state: str = "none",
    pending_review: bool = False,
) -> dict[str, Any]:
    """Pure decision; first original work and first verified repair may start."""
    item = state.get("cost_continuation", {}).get(key, {})
    root, history = item.get("repair_root"), item.get("reviews", [])
    crossed = (
        used >= base
        if isinstance(used, int) and isinstance(base, int)
        else any(used.get(name, 0) >= count for name, count in base.items())
        if isinstance(used, dict) and isinstance(base, dict)
        else True
    )
    allowed, mode, reason = False, "original", "next_action_required"
    measured: dict[str, Any] = {}
    if pending_review:
        reason = "complete_independent_review_first"
    elif review_state == "unverified":
        reason = "continuation_review_proof_required"
    elif root and not root.get("closed"):
        indexes = [
            i for i, row in enumerate(history) if row["review_key"] == root["origin_review_key"]
        ]
        if len(indexes) != 1:
            reason = "repair_origin_missing_or_ambiguous"
        else:
            # Re-reviewing one unchanged candidate is not another content revision.
            # Keep sequential segments: A→B→A must still expose a real recurrence.
            segments: list[dict[str, Any]] = []
            for row in history[indexes[0] :]:
                if not segments or segments[-1]["candidate_hash"] != row["candidate_hash"]:
                    segments.append({"candidate_hash": row["candidate_hash"], "issues": {}})
                merged = segments[-1]["issues"]
                for finding, rank in row["issues"].items():
                    merged[finding] = max(merged.get(finding, 0), rank)
            mode = "repair_first" if len(segments) == 1 else "repair_continue"
            if len(segments) == 1:
                allowed = bool(next_action)
                reason = "new_independent_feedback" if allowed else reason
            else:
                before, after = segments[-2:]
                measured = review_progress(
                    before["issues"], after["issues"], history=segments[:-1]
                )
                allowed = bool(
                    next_action
                    and before["candidate_hash"] != after["candidate_hash"]
                    and measured["progress"]
                )
                reason = "repair_progress" if allowed else "continuation_progress_required"
    elif review_state == "complete":
        reason = "continuation_review_root_required"
    elif not crossed:
        allowed = bool(next_action)
        reason = "original_within_soft_base" if allowed else reason
    else:
        mode = "original_continue"
        allowed = bool(next_action and progress)
        reason = "verified_progress" if allowed else "progress_required"
    return {
        "allowed": allowed,
        "mode": mode,
        "reason_code": reason,
        "next_action": next_action,
        "progress_refs": sorted(set(progress)),
        "repair_root": root,
        "used": used,
        "soft_base": base,
        "review_progress": measured,
    }


def require(result: dict[str, Any]) -> None:
    if not result["allowed"]:
        from app.core.cost_runtime import stop

        raise stop(result["reason_code"], "保留检查点；补齐进展、独立审查或有效下一动作后续行")


def observe_action(state: dict[str, Any], key: str, before: str, after: str) -> None:
    """Persist actual artifact/evidence changes, not the number of attempted calls."""
    item = state.setdefault("cost_action_progress", {}).setdefault(
        key, {"observations": [], "stagnant": 0}
    )
    changed = before != after
    item["observations"].append({"before": before, "after": after, "changed": changed})
    item["stagnant"] = 0 if changed else item["stagnant"] + 1
    if item["stagnant"] >= 2:
        from app.core.cost_runtime import stop

        raise stop("content_no_progress", "连续两次动作未推进有效产物或证据；保留原工作和检查点")


def prep_decision(
    state: dict[str, Any],
    stage: str,
    *,
    used: int | dict[str, int],
    base: int | dict[str, int],
) -> dict[str, Any]:
    key = "plan" if stage in {"plan", "plan_repair"} else stage
    if key == "plan":
        feedback = bool(
            (state.get("planning_draft") or {}).get("issues") or state.get("plan_errors")
        )
        legacy_reviews = state.get("planning_policy", {}).get("reviews", [])
        independent = bool(legacy_reviews)
        action = "patch named planning findings" if feedback else "submit initial plan"
    else:
        sid = stage.removeprefix("section:")
        detail = state.get("feedback", {}).get(sid, {})
        feedback = bool(detail)
        independent = detail.get("failure_type") == "content"
        legacy_reviews = state.get("autonomy", {}).get("section_reviews", {}).get(sid, [])
        action = "repair exact section findings" if feedback else "write frozen section"
    item = state.get("cost_continuation", {}).get(key, {})
    if key == "plan":
        review_state = (
            "complete"
            if feedback and item.get("reviews")
            else "unverified"
            if feedback and (independent or legacy_reviews)
            else "none"
        )
    else:
        reviews = item.get("reviews", [])
        latest = reviews[-1] if reviews else {}
        exact = bool(
            independent
            and detail.get("cost_review_key") == latest.get("review_key")
            and detail.get("cost_candidate_hash") == latest.get("candidate_hash")
            and detail.get("cost_review_input_hash") == latest.get("review_input_hash")
            and latest.get("complete") is True
        )
        review_state = "complete" if exact else "unverified" if independent else "none"
    observations = state.get("cost_action_progress", {}).get(key, {}).get("observations", [])
    progress = [row["after"] for row in observations[-1:] if row["changed"]]
    result = decision(
        state,
        key=key,
        used=used,
        base=base,
        next_action=action,
        progress=progress,
        review_state=review_state,
        pending_review=bool(state.get("candidate_section")),
    )
    if (result["allowed"]
            and state.get("cost_action_progress", {}).get(key, {}).get("stagnant", 0) >= 2):
        result.update(
            allowed=False,
            mode="content_stop",
            reason_code="content_no_progress",
            next_action="provide_new_evidence_or_authorized_revision",
        )
    return result


def prep_decision_for_state(state: dict[str, Any], stage: str) -> dict[str, Any]:
    """Compute the canonical Prep continuation decision from its durable state."""
    if stage.startswith("section:"):
        sid = stage.removeprefix("section:")
        budget = dict(state.get("section_budgets", {}).get(
            sid, {"writes": 3, "turns": 5}))
        for _grant in state.get("autonomy", {}).get("section_grants", {}).get(sid, []):
            budget["writes"] += 1
            budget["turns"] += 1
        used: int | dict[str, int] = {
            "writes": state["write_attempts"].get(sid, 0),
            "content_calls": content_calls(state, stage),
        }
        base: int | dict[str, int] = {
            "writes": budget["writes"], "content_calls": budget["turns"],
        }
    else:
        used = content_calls(state, "plan") + content_calls(state, "plan_repair")
        base = state.get("planning_policy", {}).get("base_calls", 3)
    return prep_decision(state, stage, used=used, base=base)


def content_calls(state: dict[str, Any], stage: str) -> int:
    """Count authored calls once for Prep admission and recovery projection."""
    return max(0, int(state["stage_calls"].get(stage, 0)
                      - state["transport_retries"].get(stage, 0)
                      - state.get("protocol_retries", {}).get(stage, 0)
                      - (state.get("plan_lookups", 0) if stage == "plan" else 0)))


def prep_guard(
    state: dict[str, Any],
    stage: str,
    *,
    used: int | dict[str, int],
    base: int | dict[str, int],
) -> dict[str, Any]:
    result = prep_decision(state, stage, used=used, base=base)
    if cost_control_enabled():
        require(result)
    return result
