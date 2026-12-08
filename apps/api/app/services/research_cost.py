"""Research/Outline adapters for explicit frozen cost-policy continuation proofs.

No resource grant lives here. Complete independent receipts are imported only by
callers which verified their real candidate, claims, policy and artifact identity.
User rejection remains a separately attributed external instruction; it is never
relabeled as an independent model review.
"""

from __future__ import annotations

import copy
from typing import Any

from app.core import cost_business as business
from app.core.harness_policy import current_manifest
from app.core.harness_resources import COST_CONTROL, cost_control_enabled
from app.core.trace import digest

VERSION = "research-cost-continuation-v1"
MARKER = digest(COST_CONTROL)


def manifest_for(envelope: dict[str, Any]) -> dict[str, Any]:
    # Read-only recovery cannot infer policy from a process ContextVar.
    from app.core import harness_store as store

    revision = store.get_current_revision(envelope["binding"]["task_id"])
    if revision["revision_id"] != envelope["binding"]["revision_id"]:
        raise ValueError("cost checkpoint revision changed")
    return dict(revision["manifest"])


def enabled(state: dict[str, Any], manifest: dict[str, Any] | None = None) -> bool:
    selected = current_manifest() if manifest is None else manifest
    active = cost_control_enabled(selected)
    marker = state.get("cost_policy_hash")
    if marker is not None and (marker != MARKER or not active):
        raise ValueError("cost continuation requires the exact frozen Revision policy")
    return active


def bind(state: dict[str, Any], manifest: dict[str, Any], *, restored: bool = False) -> None:
    active = cost_control_enabled(manifest)
    marker = state.get("cost_policy_hash")
    if marker is not None and (marker != MARKER or not active):
        raise ValueError("cost continuation policy changed")
    if active:
        if restored and marker != MARKER:
            raise ValueError("old checkpoint needs explicit cost-policy handoff")
        state["cost_policy_hash"] = MARKER
    validate(state)


def validate(state: dict[str, Any], previous: dict[str, Any] | None = None) -> None:
    business.validate(state, previous)
    if previous and state.get("cost_policy_hash") != previous.get("cost_policy_hash"):
        raise ValueError("cost checkpoint policy cannot change during execution")
    roots = state.get("cost_user_feedback", [])
    if not isinstance(roots, list):
        raise ValueError("external feedback history invalid")
    for row in roots:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("decision_id"), str)
            or row.get("source_kind") != "user_rejection"
            or any(
                not isinstance(row.get(k), str) or len(row[k]) != 64
                for k in ("scope_hash", "baseline_hash", "receipt_hash")
            )
        ):
            raise ValueError("external feedback binding invalid")
    prior = (previous or {}).get("cost_user_feedback", [])
    if roots[: len(prior)] != prior:
        raise ValueError("external feedback receipts cannot be removed or rewritten")
    history = state.get("cost_external_outline_history", [])
    old_history = (previous or {}).get("cost_external_outline_history", [])
    if not isinstance(history, list) or history[: len(old_history)] != old_history:
        raise ValueError("cross-node feedback history cannot be removed or rewritten")
    external = state.get("cost_external_outline")
    old_external = (previous or {}).get("cost_external_outline")
    if old_external and external != old_external and (not history or history[-1] != old_external):
        raise ValueError("cross-node feedback cannot be replaced without retaining its origin")
    for row in [*history, *([external] if external else [])]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("source"), dict)
            or not row.get("findings")
            or any(
                not isinstance(row.get(k), str) or len(row[k]) != 64
                for k in ("receipt_hash", "baseline_report_hash")
            )
        ):
            raise ValueError("cross-node feedback binding invalid")


def scope(binding: dict[str, Any], context: dict[str, Any], role: str) -> dict[str, Any]:
    # Each receipt binds its full current input_hash. The work target remains the
    # same across an already verified source/provenance handoff in this Revision.
    intent_hash = context.get("inputs", {}).get("intent_hash") or digest(
        context.get("outline_intent", context)
    )
    return {
        "task_id": binding["task_id"],
        "revision_id": binding["revision_id"],
        "role": role,
        "intent_hash": intent_hash,
        "version": VERSION,
    }


def evidence_refs(state: dict[str, Any]) -> list[str]:
    # Counts, keyword changes and arbitrary candidate hashes are not evidence.
    refs: list[str] = []
    for url, page in state.get("pages", {}).items():
        if isinstance(page, dict) and isinstance(page.get("body"), str):
            from app.services.evidence import text_hash

            if page.get("sha256") != text_hash(page["body"]):
                raise ValueError("cost progress source bytes changed")
            refs.append("page:" + digest({"url": url, "sha256": page["sha256"]}))
    for eid, excerpt in state.get("excerpts", {}).items():
        page = state.get("pages", {}).get(excerpt.get("url"), {})
        if (
            not isinstance(page.get("body"), str)
            or excerpt.get("sha256") != page.get("sha256")
            or type(excerpt.get("start")) is not int
            or type(excerpt.get("end")) is not int
            or not 0 <= excerpt["start"] < excerpt["end"] <= len(page["body"])
        ):
            raise ValueError("cost progress excerpt binding changed")
        refs.append("excerpt:" + digest({"id": eid, **excerpt}))
    for url in state.get("source_leads", state.get("source_candidates", {})):
        if isinstance(url, str) and url.startswith(("https://", "http://")):
            refs.append("lead:" + digest(url))
    for point in state.get("points", []):
        refs.append("point:" + digest({k: point[k] for k in ("id", "text", "url", "quote")}))
    if state.get("report") and state.get("report_hash") == digest(state["report"]):
        refs.append("report:" + state["report_hash"])
    if state.get("outline") and state.get("outline_hash") == digest(state["outline"]):
        refs.append("outline:" + state["outline_hash"])
    return sorted(set(refs))


def fingerprint(state: dict[str, Any]) -> str:
    return digest(evidence_refs(state))


def author_decision(state: dict[str, Any], key: str, next_action: str) -> dict[str, Any]:
    item = state.get("cost_continuation", {}).get(key, {})
    reviews = item.get("reviews", [])
    result = business.decision(
        state,
        key=key,
        used=state["turns"],
        base=state["turn_limit"],
        next_action=next_action,
        progress=evidence_refs(state),
        review_state="complete" if reviews else "none",
    )
    return result


def curriculum_decision(
    state: dict[str, Any], *, one_time_correction: bool = False
) -> dict[str, Any]:
    action = (
        "submit_curriculum_research:按具名反馈修订后提交完整报告"
        if state.get("report")
        else "collect_evidence_or_submit_curriculum_research:形成可审首稿"
    )
    external = state.get("cost_continuation", {}).get("curriculum_external", {})
    root = external.get("repair_root", {})
    key = "curriculum_external" if root and not root.get("closed") else "curriculum"
    result = author_decision(state, key, action)
    if not result["allowed"]:
        return result
    from app.services.curriculum_review import no_progress_count

    if no_progress_count(state) >= 2:
        result.update(allowed=False, reason_code="curriculum_review_no_net_improvement")
    elif state.get("unchanged", 0) >= 2 and not one_time_correction:
        result.update(allowed=False, reason_code="curriculum_duplicate_report")
    elif (not one_time_correction and (
            state.get("cost_action_progress", {}).get(key, {}).get("stagnant", 0) >= 2
            or state.get("stagnant_turns", 0) >= 2)):
        result.update(allowed=False, reason_code="content_no_progress")
    return result


def curriculum_record(
    state: dict[str, Any],
    binding: dict[str, Any],
    context: dict[str, Any],
    claims: list[dict[str, Any]],
) -> None:
    from app.services import curriculum_review as policy

    if not state.get("report_hash") or len(claims) != len({c["id"] for c in claims}):
        raise ValueError("complete curriculum review binding required")
    items = []
    for claim in claims:
        cached = state["review_cache"].get(claim["id"], {})
        if not policy.compatible(cached, claim):
            raise ValueError("curriculum continuation needs current complete independent review")
        items.append(cached["result"])
    issues = {
        f["issue_id"]: f["severity"]
        for item in items
        if not item["id"].startswith("outline-feedback:")
        for f in policy.findings_for(item)
    }
    receipt = state["review"]
    business.record_review(
        state,
        key="curriculum",
        candidate_hash=state["report_hash"],
        input_hash=digest(claims),
        policy={
            "version": policy.VERSION,
            "prompt_hash": receipt["prompt_hash"],
            "rules_hash": receipt["rules_hash"],
        },
        scope=scope(binding, context, "curriculum_research"),
        receipt=receipt,
        review_identity={"kind": "canonical_result", "result": receipt},
        issues=issues,
        source={"kind": "curriculum-independent-review", "binding": copy.deepcopy(binding)},
    )
    external = state.get("cost_external_outline")
    if external:
        expected = {"outline-feedback:" + f["issue_id"]: f for f in external["findings"]}
        checked = {i["id"]: i for i in items if i["id"] in expected}
        if (
            set(checked) != set(expected)
            or state["report_hash"] == external["baseline_report_hash"]
        ):
            raise ValueError(
                "external research feedback needs a revised report and complete checks"
            )
        remaining = {
            expected[cid]["issue_id"]: (3 if row["verdict"] == "unsupported" else 1)
            for cid, row in checked.items()
            if row["verdict"] != "supported"
        }
        business.record_review(
            state,
            key="curriculum_external",
            candidate_hash=state["report_hash"],
            input_hash=digest(claims),
            policy={
                "version": policy.VERSION,
                "prompt_hash": receipt["prompt_hash"],
                "rules_hash": receipt["rules_hash"],
            },
            scope=scope(binding, context, "curriculum_external"),
            receipt=receipt,
            review_identity={"kind": "canonical_result", "result": receipt,
                             "origin_receipt_hash": external["receipt_hash"]},
            issues=remaining,
            source={
                "kind": "curriculum-independent-external-feedback-check",
                "origin_receipt_hash": external["receipt_hash"],
            },
        )


def curriculum_external(
    state: dict[str, Any], binding: dict[str, Any], context: dict[str, Any]
) -> None:
    marker = binding.get("outline_review_handoff")
    if not marker:
        return
    import json

    from app.core import harness_store as store
    from app.services import system_outline as products

    report = json.loads(store._verify_artifact(marker["report_ref"], marker["report_hash"]))
    artifact = json.loads(
        store._verify_artifact(marker["outline_candidate_ref"], marker["outline_candidate_hash"])
    )
    findings = [
        f
        for f in products.verify_review_report(report, artifact, marker["outline_candidate_hash"])
        if f["responsible_work_key"] == "curriculum_research"
    ]
    if not findings or report["research_candidate_hash"] != marker["research_candidate_hash"]:
        raise ValueError("cross-node review proof changed")
    baseline = state.get("cost_external_outline")
    receipt_hash = digest(report)
    if baseline and baseline["receipt_hash"] == receipt_hash:
        return
    if baseline:
        state.setdefault("cost_external_outline_history", []).append(copy.deepcopy(baseline))
    state["cost_external_outline"] = {
        "receipt_hash": receipt_hash,
        "baseline_report_hash": state["report_hash"],
        "findings": findings,
        "source": copy.deepcopy(marker),
    }
    business.record_review(
        state,
        key="curriculum_external",
        candidate_hash=state["report_hash"],
        input_hash=report["input_hash"],
        policy={"version": products.VERSION, "rules_hash": digest(products.VERSION)},
        scope=scope(binding, context, "curriculum_external"),
        receipt=report,
        review_identity={"kind": "immutable_report", "report_hash": marker["report_hash"]},
        issues={f["issue_id"]: f["severity"] for f in findings},
        source={"kind": "outline-independent-cross-node-feedback", **copy.deepcopy(marker)},
    )


def curriculum_external_claims(state: dict[str, Any]) -> list[dict[str, Any]]:
    external = state.get("cost_external_outline")
    if not external:
        return []
    from app.services.curriculum_review import entry_claims

    return [
        {
            "id": "outline-feedback:" + f["issue_id"],
            "original_independent_finding": f,
            "report": state["report"],
            "entry_evidence": entry_claims(state),
            "instruction": "核查原同源具体缺口是否在当前报告真实解决；supported须证据支持，"
            "未解决沿用原缺陷身份，不因报告hash变化改判。",
        }
        for f in external["findings"]
    ]


def outline_user_feedback(
    state: dict[str, Any], binding: dict[str, Any], context: dict[str, Any]
) -> None:
    feedback = state.get("user_feedback")
    if not feedback or feedback.get("status") != "rejected" or not state.get("outline_hash"):
        return
    if feedback.get("revision_id") != binding["revision_id"]:
        raise ValueError("external user feedback Revision changed")
    rows = state.setdefault("cost_user_feedback", [])
    known = [r for r in rows if r["decision_id"] == feedback["decision_id"]]
    receipt_hash = digest(feedback)
    if known and known[-1]["receipt_hash"] == receipt_hash:
        return
    rows.append(
        {
            "decision_id": feedback["decision_id"],
            "source_kind": "user_rejection",
            "scope_hash": digest(scope(binding, context, "outline_compose")),
            "baseline_hash": known[0]["baseline_hash"] if known else state["outline_hash"],
            "receipt_hash": receipt_hash,
        }
    )


def outline_decision(state: dict[str, Any]) -> dict[str, Any]:
    action = (
        "patch_outline:按当前具名反馈修订原候选"
        if state.get("outline")
        else "submit_outline:依据已接受研究形成首稿"
    )
    result = author_decision(state, "outline", action)
    roots = state.get("cost_user_feedback", [])
    if roots:
        root = roots[-1]
        history = state.get("cost_continuation", {}).get("outline", {}).get("reviews", [])
        checked = bool(
            history
            and history[-1]["candidate_hash"] == state.get("outline_hash")
            and state.get("outline_hash") != root["baseline_hash"]
        )
        if not checked:
            # A real user instruction permits its first repair. Changed output still
            # has to go to the separate independent reviewer before another repair.
            allowed = state.get("outline_hash") == root["baseline_hash"]
            result.update(
                allowed=allowed,
                mode="external_user_first_repair",
                reason_code="user_rejection" if allowed else "complete_independent_review_first",
            )
    from app.services.outline_provenance import no_progress

    if result["allowed"] and no_progress(state) >= 2:
        result.update(allowed=False, reason_code="content_no_progress")
    return result


def outline_record(
    state: dict[str, Any],
    binding: dict[str, Any],
    context: dict[str, Any],
    report: dict[str, Any],
    artifact: dict[str, Any],
    candidate_hash: str,
    source: dict[str, Any],
) -> None:
    from app.services import system_outline as products

    findings = products.verify_review_report(report, artifact, candidate_hash)
    business.record_review(
        state,
        key="outline",
        candidate_hash=digest(artifact["outline"]),
        input_hash=report["input_hash"],
        policy={"version": products.VERSION, "source_policy_hash": products.policy_hash()},
        scope=scope(binding, context, "outline_compose"),
        receipt=report,
        review_identity={"kind": "canonical_result", "result": {
            key: report[key] for key in (
                "rules_version", "candidate_hash", "input_hash", "checks", "items"
            )
        }},
        issues={f["issue_id"]: f["severity"] for f in findings},
        source=source,
    )
