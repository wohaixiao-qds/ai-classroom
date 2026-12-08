"""Exact material-Research continuation proofs for the frozen cost policy.

No amount is granted here. Positional evidence IDs remain public; persistent point
IDs bind repair findings so source edits/reordering cannot create fresh feedback.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from app.core import cost_business as business
from app.core import cost_runtime
from app.core.harness_resources import COST_CONTROL
from app.core.trace import digest
from app.schemas.harness_reports import ResearchCostFinding, ResearchCoverageReceipt
from app.services import research_cost

MARKER = research_cost.MARKER
_SCOPE_VERSION = "research-material-cost-v1"


def marked(material: dict[str, Any]) -> bool:
    marker = material.get("_cost_review")
    if marker is None:
        return False
    expected = {
        f"g{gi}p{pi}"
        for gi, group in enumerate(material.get("groups", []), 1)
        for pi, _ in enumerate(group.get("points", []), 1)
    }
    if (
        not isinstance(marker, dict)
        or marker.get("policy_hash") != MARKER
        or not isinstance(marker.get("point_ids"), dict)
        or set(marker["point_ids"]) != expected
        or len(set(marker["point_ids"].values())) != len(expected)
        or any(
            not isinstance(pid, str) or not re.fullmatch(r"point-[0-9a-f]{20}", pid)
            for pid in marker["point_ids"].values()
        )
    ):
        raise ValueError("material stable point identities or cost policy changed")
    return True


def stable_id(material: dict[str, Any], identifier: str) -> str:
    if not marked(material):
        raise ValueError("material does not carry a frozen cost review binding")
    return str(material["_cost_review"]["point_ids"][identifier])


def decorate(progress: Any, material: dict[str, Any], points: list[dict[str, Any]]) -> None:
    if not progress.cost_control:
        return
    grouped: dict[str, list[dict[str, Any]]] = {}
    for point in points:
        grouped.setdefault(point["heading"], []).append(point)
    material["_cost_review"] = {
        "policy_hash": MARKER,
        "point_ids": {
            f"g{gi}p{pi}": point["id"]
            for gi, entries in enumerate(grouped.values(), 1)
            for pi, point in enumerate(entries, 1)
        },
    }
    marked(material)


def coverage_targets(constraints: dict[str, Any]) -> dict[str, str]:
    targets = {
        "goal": str(constraints.get("goal", "")),
        "scope": (
            constraints["scope"]
            if isinstance(constraints.get("scope"), str)
            else json.dumps(constraints.get("scope", {}), ensure_ascii=False, sort_keys=True)
        ),
    }
    targets.update(
        {
            entry["id"]: json.dumps(entry, ensure_ascii=False, sort_keys=True)
            for entry in constraints.get("required_items", [])
        }
    )
    return targets


def finding_id(finding: dict[str, Any]) -> str:
    # Semantic issue key and real target remain stable across candidates/reasons.
    return (
        "finding-"
        + digest(
            {
                key: finding[key]
                for key in ("target_id", "issue_key", "target_field", "defect", "repair_action")
            }
        )[:32]
    )


def coverage_findings(
    output: dict[str, Any], constraints: dict[str, Any], material: dict[str, Any]
) -> list[dict[str, Any]]:
    targets = coverage_targets(constraints)
    known_points = set(material["_cost_review"]["point_ids"])
    findings = [
        ResearchCostFinding.model_validate(item).model_dump(mode="json")
        for item in output.get("findings", [])
    ]
    for finding in findings:
        original = targets.get(finding["target_id"], "")
        if (
            finding["target_field"] != "requirement"
            or len(finding["original_text"]) < 4
            or finding["original_text"] not in original
            or not set(finding["point_ids"]) <= known_points
        ):
            raise ValueError("coverage finding must quote an actual frozen requirement")
    ids = [finding_id(item) for item in findings]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate stable coverage finding")
    missing = {
        entry["id"] for entry in output.get("requirements", []) if entry["status"] != "covered"
    }
    covered = {
        entry["id"] for entry in output.get("requirements", []) if entry["status"] == "covered"
    }
    targets_found = {item["target_id"] for item in findings}
    if (
        not missing <= targets_found
        or targets_found & covered
        or bool(output.get("gaps")) != bool(findings)
    ):
        raise ValueError("every rejected requirement and coverage gap needs concrete findings")
    return findings


def point_finding_errors(item: dict[str, Any], claim: dict[str, Any]) -> list[dict[str, str]]:
    try:
        findings = item.get("findings")
        if (
            not isinstance(findings, list)
            or (item.get("verdict") == "supported" and findings)
            or (item.get("verdict") != "supported" and not 1 <= len(findings) <= 12)
        ):
            raise ValueError("supported requires [] and every rejection needs 1~12 findings")
        normalized = [
            ResearchCostFinding.model_validate(entry).model_dump(mode="json") for entry in findings
        ]
        for finding in normalized:
            field = finding["target_field"]
            original = (
                claim.get("source", {}).get(field.removeprefix("source."), "")
                if field.startswith("source.")
                else claim.get(field, "")
            )
            if (
                field not in {"text", "quote", "source.url", "source.title"}
                or finding["target_id"] != claim.get("stable_point_id")
                or not isinstance(original, str)
                or len(finding["original_text"]) < 4
                or finding["original_text"] not in original
                or not set(finding["point_ids"]) <= {claim["id"]}
            ):
                raise ValueError("finding must quote the exact field of this stable point")
        identities = [finding_id(entry) for entry in normalized]
        if len(identities) != len(set(identities)):
            raise ValueError("duplicate stable material finding")
    except (KeyError, TypeError, ValueError) as error:
        return [
            {"path": "findings", "code": "invalid_material_finding", "message": str(error)[:600]}
        ]
    return []


def point_receipt_valid(item: dict[str, Any], claim: dict[str, Any], prompt_hash: str) -> bool:
    proof = item.get("cost_review_proof", {})
    return bool(
        not point_finding_errors(item, claim)
        and proof.get("complete") is True
        and proof.get("stop_reason") in {"end_turn", "stop_sequence"}
        and proof.get("claim_hash") == digest(claim)
        and proof.get("prompt_hash") == prompt_hash
        and all(
            isinstance(proof.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", proof[key])
            for key in ("response_hash", "request_hash")
        )
    )


def _scope(progress: Any, role: str) -> dict[str, Any]:
    context = progress.context or {}
    # Work/Revision identity is also enforced by the owner checkpoint binding.
    return {
        "version": _SCOPE_VERSION,
        "role": role,
        "topic": progress.topic,
        "subtopic": progress.subtopic,
        "context_hash": digest(context),
        "policy_hash": MARKER,
    }


def completed_coverage(
    material: dict[str, Any], context: dict[str, Any], binding: dict[str, Any], raw: Any,
) -> tuple[dict[str, Any], list[str]] | None:
    """Reuse only the complete persisted response to this exact frozen request."""
    if not isinstance(raw, dict) or raw.get("status") not in {"passed", "blocked"}:
        return None
    if raw.get("schema_version") != 3 or any(raw.get(k) != v for k, v in binding.items()):
        return None
    receipt = ResearchCoverageReceipt.model_validate(raw).model_dump(mode="json")
    proof = receipt["cost_review"]
    known = set(material["_cost_review"]["point_ids"])
    if any(not set(item["point_ids"]) <= known for item in receipt["requirement_decisions"]):
        raise ValueError("saved coverage decisions refer to unknown material points")
    from app.agent.research import _coverage_constraints

    findings = coverage_findings({
        "findings": proof["findings"], "requirements": receipt["requirement_decisions"],
        "gaps": [entry["reason"] for entry in proof["findings"]],
    }, _coverage_constraints(context), material)
    return receipt, [f"材料覆盖缺口:{item['target_id']}:{item['reason']}" for item in findings]


def record_coverage(progress: Any, candidate: dict[str, Any]) -> None:
    if not progress.cost_control:
        return
    from app.agent.research import _coverage_constraints, _coverage_review_binding

    raw = candidate.get("research_coverage_review")
    if raw is None:
        return  # Structure validation has not yet authorized the independent review.
    receipt = ResearchCoverageReceipt.model_validate(raw).model_dump(mode="json")
    binding = _coverage_review_binding(candidate, progress.context)
    if any(receipt[key] != value for key, value in binding.items()):
        raise ValueError("coverage feedback does not bind the exact candidate request")
    progress.state["coverage_review_receipt"] = copy.deepcopy(receipt)
    if receipt["status"] not in {"passed", "blocked"}:
        progress.persist()
        return
    proof = receipt.get("cost_review") or {}
    if receipt["schema_version"] != 3 or proof.get("complete") is not True:
        raise ValueError("cost coverage requires a complete concrete feedback receipt")
    constraints = _coverage_constraints(progress.context or {})
    findings = coverage_findings(
        {
            "findings": proof["findings"],
            "requirements": receipt["requirement_decisions"],
            "gaps": [entry["reason"] for entry in proof["findings"]],
        },
        constraints,
        candidate,
    )
    business.record_review(
        progress.state,
        key="research_coverage",
        candidate_hash=binding["material_hash"],
        input_hash=binding["input_hash"],
        policy={key: binding[key] for key in ("rules_hash", "prompt_hash", "model_policy")},
        scope=_scope(progress, "coverage"),
        receipt=receipt,
        review_identity={
            "kind": "provider_response",
            "request_hash": binding["request_hash"],
            "response_hash": proof["response_hash"],
        },
        issues={
            finding_id(entry): 3 if entry["defect"] == "missing_evidence" else 2
            for entry in findings
        },
        source={
            "kind": "independent_coverage",
            "request_hash": binding["request_hash"],
            "response_hash": proof["response_hash"],
        },
    )
    progress.persist()


def record_evidence(progress: Any, material: dict[str, Any]) -> None:
    if not progress.cost_control:
        return
    from app.services.evidence_review import material_review_claims, material_review_policy_binding

    claims = material_review_claims(material)
    receipt = material.get("evidence_review", {})
    policy = material_review_policy_binding(cost_control=True)
    items = receipt.get("items", [])
    if receipt.get("input_hash") != digest(claims) or any(
        receipt.get(key) != policy[key] for key in ("reviewer", "prompt_hash")
    ):
        raise ValueError("point feedback request policy or exact claims changed")
    progress.state["material_review_receipt"] = copy.deepcopy(receipt)
    if (
        len(items) != len(claims)
        or [item.get("id") for item in items] != [claim["id"] for claim in claims]
        or any(item.get("verdict") == "unreviewed" for item in items)
    ):
        progress.persist()
        return  # Partial/failed output cannot open a fresh repair root.
    if not all(
        point_receipt_valid(item, claim, policy["prompt_hash"])
        for item, claim in zip(items, claims, strict=True)
    ):
        raise ValueError("point feedback lacks complete independently bound concrete findings")
    issues = {
        finding_id(finding): {"partial": 1, "uncertain": 2, "unsupported": 3}[item["verdict"]]
        for item in items
        for finding in item.get("findings", [])
    }
    business.record_review(
        progress.state,
        key="research_material",
        candidate_hash=digest(
            {key: material[key] for key in ("groups", "sources", "_cost_review")}
        ),
        input_hash=digest(claims),
        policy=policy,
        scope=_scope(progress, "points"),
        receipt=receipt,
        review_identity={
            "kind": "provider_responses",
            "points": [
                [item["id"], item["cost_review_proof"]["request_hash"],
                 item["cost_review_proof"]["response_hash"]]
                for item in items
            ],
        },
        issues=issues,
        source={
            "kind": "independent_point_review",
            "receipt_hash": digest(receipt),
            "claim_ids": [claim["id"] for claim in claims],
        },
    )
    progress.persist()


def author_decision(progress: Any) -> dict[str, Any]:
    state = progress.state
    continuation = state.get("cost_continuation", {})
    active = [
        key
        for key in ("research_coverage", "research_material")
        if continuation.get(key, {}).get("repair_root", {}).get("closed") is False
    ]
    key = active[0] if active else "research_material"
    decision = business.decision(
        state,
        key=key,
        used=sum(progress.budget["rounds"].values()),
        base=int(COST_CONTROL["research_author_turns"]),
        next_action=progress.next_action(),
        progress=research_cost.evidence_refs(state),
    )
    # The same persisted stop applies before recovery as after an action. Old
    # evidence alone cannot reopen a worker that stopped on unchanged actions.
    action_key = ("research_review_repair:" + progress.repair_authority["repair_work_id"]
                  if progress.repair_authority is not None else "research_material")
    actions = state.get("cost_action_progress", {}).get(action_key, {})
    diagnostic = state.get("diagnostic_action", {})
    live_ticket = False
    if diagnostic.get("status") == "consumed":
        from app.core.call_budget import current_harness_context

        context = current_harness_context()
        identity = context.identity if context is not None else None
        live_ticket = bool(identity and diagnostic.get("attempt_id") == identity.attempt_id)
    diagnostic_waiting = diagnostic.get("status") == "available" or live_ticket
    if (decision.get("reason_code") in {
            "progress_required", "continuation_progress_required"}
            and diagnostic_waiting
            and decision.get("used", 0) < decision.get("soft_base", 0)):
        decision.update(allowed=True, reason_code="research_material_diagnostic_once")
    if (actions.get("stagnant", 0) >= 2
            and not diagnostic_waiting):
        decision.update(allowed=False, reason_code="content_no_progress")
    return decision


def require_author(progress: Any) -> None:
    if progress.cost_control:
        cost_runtime.check_activity()
        business.require(author_decision(progress))
        cost_runtime.check_activity()


def record_turn(progress: Any, before: str) -> None:
    key = ("research_review_repair:" + progress.repair_authority["repair_work_id"]
           if progress.repair_authority is not None else "research_material")
    item = progress.state.setdefault("cost_action_progress", {}).setdefault(
        key, {"observations": [], "stagnant": 0})
    after = research_cost.fingerprint(progress.state)
    changed = before != after
    item["observations"].append({"before": before, "after": after, "changed": changed})
    item["stagnant"] = 0 if changed else item["stagnant"] + 1
    if progress.repair_authority is None:
        progress.budget["no_progress_turns"] = item["stagnant"]
        diagnostic = progress.state.get("diagnostic_action")
        if (diagnostic is None and item["stagnant"] >= 2 and not changed):
            from app.services.research_progress import target_diagnostic

            ticket = target_diagnostic(progress)
            if ticket is not None:
                progress.state["diagnostic_action"] = ticket
            else:
                progress.state["diagnostic_action"] = {
                    "status": "failed",
                    "reason_code": "research_material_diagnostic_target_unavailable",
                    "target_gap": str((progress.gaps or progress.state.get(
                        "validation_errors", ["明确内容缺口不可用"]))[0])[:500],
                    "calls": 0,
                }
                progress.persist()
                from app.core.cost_runtime import stop

                raise stop("content_no_progress",
                           "无法把诊断授权绑定到明确缺口和原文片段，停止并保留检查点")
        elif item["stagnant"] >= 2 and diagnostic and diagnostic.get("status") == "consumed":
            diagnostic["status"] = "failed"
            progress.persist()
            from app.core.cost_runtime import stop

            raise stop("content_no_progress",
                       "单次定向诊断未产生进展；保留原预算、材料与检查点")
        elif changed and progress.state.get("diagnostic_action", {}).get(
                "status") == "consumed":
            progress.state["diagnostic_action"]["status"] = "completed"
    elif item["stagnant"] >= 2:
        progress.persist()
        from app.core.cost_runtime import stop

        raise stop("content_no_progress",
                   "受限修订连续两次未产生进展；保留原预算、材料与检查点")
    progress.persist()


def review_attempts(
    previous: dict[str, Any] | None, prompt_hash: str, reviewer: str
) -> list[dict[str, Any]]:
    """Keep every exact started/finished request across worker recovery/candidate edits."""
    if not previous:
        return []
    if (
        previous.get("review_scope") != "material_cost"
        or previous.get("prompt_hash") != prompt_hash
        or previous.get("reviewer") != reviewer
    ):
        raise ValueError("material review history needs an explicit policy handoff")
    attempts = previous.get("attempts", [])
    if not isinstance(attempts, list):
        raise ValueError("material review request history invalid")
    keys: list[str] = []
    for entry in attempts:
        if (
            not isinstance(entry, dict)
            or entry.get("status") not in {"started", "finished"}
            or not isinstance(entry.get("request"), dict)
            or entry.get("request_hash") != digest(entry["request"])
            or not isinstance(entry.get("claim_hashes"), dict)
            or set(entry.get("ids", [])) != set(entry["claim_hashes"])
            or not isinstance(entry.get("attempt_key"), str)
        ):
            raise ValueError("material review request history lacks exact request proof")
        keys.append(entry["attempt_key"])
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate material review request attempt")
    return copy.deepcopy(attempts)


def attempts_exhausted(attempts: list[dict[str, Any]], claims: list[dict[str, Any]]) -> bool:
    # A crash after started still consumed an attempt; it never refunds retry capacity.
    return any(
        sum(entry.get("claim_hashes", {}).get(claim["id"]) == digest(claim) for entry in attempts)
        >= 4
        for claim in claims
    )


def validate_review_history(state: dict[str, Any], previous: dict[str, Any]) -> None:
    old = previous.get("material_review_receipt", {})
    new = state.get("material_review_receipt", {})
    if not old:
        return
    attempts = new.get("attempts", [])
    if len(attempts) < len(old.get("attempts", [])):
        raise ValueError("material review request history cannot be erased")
    for prior, current in zip(old.get("attempts", []), attempts, strict=False):
        immutable = ("attempt_key", "request_hash", "request", "ids", "claim_hashes")
        if (
            any(prior.get(key) != current.get(key) for key in immutable)
            or (prior.get("status") == "finished" and prior != current)
            or current.get("status") not in {"started", "finished"}
        ):
            raise ValueError("material review request history cannot be rewritten")


def review_recovery_reason(progress: Any) -> str | None:
    """A partial review resumes review first; author continuation uses the same pure gate."""
    if progress.state.get("phase") == "review":
        from app.services.evidence_review import (
            _cached_review_items,
            material_review_claims,
            material_review_policy_binding,
        )

        claims = material_review_claims(progress.material())
        policy = material_review_policy_binding(cost_control=True)
        previous = progress.state.get("material_review_receipt", {})
        base = {
            "reviewer": policy["reviewer"],
            "prompt_hash": policy["prompt_hash"],
            "input_hash": digest(claims),
        }
        cached = _cached_review_items(
            claims, previous, base, course_mode=False, review_scope="material_cost"
        )
        pending = [claim for claim in claims if claim["id"] not in cached]
        attempts = review_attempts(previous, policy["prompt_hash"], policy["reviewer"])
        return (
            "research_review_protocol_retries_exhausted"
            if attempts_exhausted(attempts, pending)
            else None
        )
    decision = author_decision(progress)
    return None if decision["allowed"] else str(decision["reason_code"])
