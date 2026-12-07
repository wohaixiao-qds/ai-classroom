"""One exact section candidate: deterministic admission, model receipt and offline replay."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.core.artifacts import atomic_json
from app.core.call_budget import budgeted
from app.core.config import settings
from app.core.deadline import remaining_seconds
from app.core.job_store import material_hash
from app.core.llm import effective_model
from app.core.trace import digest
from app.services import evidence_review
from app.services.csl_validator import validate_course
from app.services.evidence import course_evidence_report, material_evidence, resolve_plan_evidence
from app.services.harness_reports import (
    build_stage_admission_report,
    persist_stage_admission_report,
    verify_stage_admission_report,
)
from app.services.publication import _normalize_model_review, _section_claims, compile_goal_check

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EVIDENCE_KEYS = (
    "id", "point", "source_id", "quote", "context", "source_hash", "quote_start", "quote_end",
    "quote_status",
)


def section_receipt_path(work: dict[str, Any], candidate_hash: str,
                         plan: list[dict[str, Any]]) -> Path:
    """Keep the original receipt when a new accepted Plan changes its binding."""
    from app.core import harness_store

    root: Path = (harness_store._ARTIFACT_ROOT / work["task_id"] / work["revision_id"]
            / work["work_item_id"] / "reviews")
    legacy = root / f"{candidate_hash}.json"
    if legacy.exists() and json.loads(legacy.read_bytes()).get("binding", {}).get(
            "plan_hash") == digest(plan):
        return legacy
    return root / f"{digest(plan)}-{candidate_hash}.json"


def section_review_policy_binding() -> dict[str, str]:
    """Reuse the current course block prompt, model and explicit section admission rules."""
    prompt_hash = digest(evidence_review._review_prompt(course_mode=True, review_scope="block"))
    return {
        "reviewer": f"model:{effective_model(settings.evidence_review_model)}",
        "prompt_hash": prompt_hash,
        "rules_hash": digest({"version": "harness-section-review-v1", "prompt_hash": prompt_hash,
                              "response_contract": "exact-block-ids-supported-or-exemplary-v1"}),
    }


def _gate_inputs(
    course: dict[str, Any], section: dict[str, Any], material: dict[str, Any],
    plan: list[dict[str, Any]], learning_goal: str, candidate_hash: str,
    context_hash: str, deadline: float | None,
) -> tuple[list[dict[str, Any]], dict[str, list[str]], list[dict[str, Any]], dict[str, Any]]:
    from app.agent.prep import _plan_delivery_errors

    view = {**copy.deepcopy(course), "sections": [copy.deepcopy(section)]}
    errors: dict[str, list[str]] = {
        "structure": list(validate_course(view, check_model_support=False)["errors"]),
        "source_snapshots": [], "evidence_links": [], "evidence_assignment": [],
        "plan_delivery": [], "deadline": [],
    }
    original: dict[str, dict[str, Any]] = {}
    try:
        original = {item["id"]: item for item in material_evidence(material)}
        if (material.get("evidence_version") != 1 or not original
                or any(item.get("quote_status") != "matched" for item in original.values())):
            raise ValueError("material evidence is not verified")
        sources = material.get("sources", [])
        snapshots = material.get("source_snapshots", {})
        urls = {source["url"] for source in sources}
        if not urls or set(snapshots) != urls:
            raise ValueError("source snapshots do not match source URLs")
        if view.get("meta", {}).get("sources") != sources:
            raise ValueError("course sources differ from frozen material")
        for item in view.get("meta", {}).get("evidence", []):
            saved = original.get(item["id"], {})
            if any(item.get(key) != saved.get(key) for key in _EVIDENCE_KEYS):
                raise ValueError("course evidence differs from frozen material")
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        errors["source_snapshots"].append("section.source_snapshots.invalid")
    if not errors["structure"]:
        errors["evidence_links"].extend(course_evidence_report(
            view, check_model_support=False)["errors"])
    planned: dict[str, Any] = {}
    try:
        ids = [item["id"] for item in plan]
        if (not 3 <= len(plan) <= 9 or len(ids) != len(set(ids))
                or any(not isinstance(value, str) or not value.strip() for value in ids)):
            raise ValueError("invalid accepted plan boundary")
        matches = [item for item in plan if item["id"] == section.get("id")]
        if len(matches) != 1 or type(matches[0].get("has_quiz")) is not bool:
            raise ValueError("candidate is not one planned section")
        planned = matches[0]
        resolved, assignment_issues = resolve_plan_evidence(plan, material, require_explicit=True)
        errors["evidence_assignment"].extend(str(item["reason"]) for item in assignment_issues)
        checks = [compile_goal_check(item["goal_check"]) for item in resolved
                  if item.get("goal_check") is not None]
        if learning_goal and not checks:
            raise ValueError("accepted goal has no assessment")
        if not errors["structure"]:
            errors["plan_delivery"].extend(_plan_delivery_errors(
                {"sections": [section]}, [planned]))
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        errors["plan_delivery"].append("section.plan_delivery.invalid")
    if remaining_seconds(deadline) <= 0:
        errors["deadline"].append("section.deadline.exhausted")
    claims = []
    if not any(errors.values()):
        claims = _section_claims(view, section, original, planned=planned)
    records = [{
        "id": key, "code": f"section.{key}",
        "input_hash": digest({"candidate_hash": candidate_hash, "context_hash": context_hash,
                              "course": view, "material_hash": material_hash(material),
                              "plan": plan, "learning_goal": learning_goal,
                              "gate": key, "errors": value,
                              **({"deadline_supplied": deadline is not None} if key == "deadline"
                                 else {})}),
        "result": "blocked" if value else "passed",
    } for key, value in errors.items()]
    return records, errors, claims, planned


def author_gate_feedback(errors: dict[str, list[str]]) -> dict[str, Any] | None:
    """Only candidate content is author-repairable; dependencies/deadlines stay blocked."""
    if any(errors.get(key) for key in ("source_snapshots", "evidence_assignment", "deadline")):
        return None
    details = [error for key in ("structure", "evidence_links", "plan_delivery")
               for error in errors.get(key, [])]
    if not details or "section.plan_delivery.invalid" in details:
        return None
    return {"failure_type": "structure", "errors": details,
            "next_action": "逐项修订本节候选;事实断言须用本节已分配且实际支撑的证据;"
                           "仅真实教学示例可标exemplary,不可用其豁免事实溯源"}


def section_revision_checkpoint(
    checkpoint: dict[str, Any], inputs: dict[str, Any], work: dict[str, Any],
) -> dict[str, Any]:
    """Give projection and execution the same exact rejected draft and diagnostics."""
    from app.core import harness_store

    gate_failed = work.get("gate_passed") is False
    content_failed = work.get("semantic_verdict") in {"partial", "unsupported", "uncertain"}
    if not gate_failed and not content_failed:
        return checkpoint
    from app.core.harness_resources import cost_control_enabled

    if cost_control_enabled(inputs["snapshot"]["revision"]["manifest"]):
        from app.services.harness_section_cost import project_revision_checkpoint

        return project_revision_checkpoint(checkpoint, inputs, work)
    state = copy.deepcopy(checkpoint)
    rejected = state.get("candidate_section")
    if rejected is None:
        # An interrupted/rejected author attempt already moved the exact draft
        # into feedback. Replaying recovery must not discard that diagnosis.
        retained = state["runtime"]["feedback"].get(inputs["planned"]["id"], {})
        rejected = retained.get("rejected_section")
        raw = harness_store._ARTIFACT_ROOT.joinpath(work["candidate_ref"]).read_bytes()
        if (rejected is None or hashlib.sha256(raw).hexdigest() != work["candidate_hash"]
                or json.loads(raw) != rejected):
            raise ValueError("Rejected section has no exact registered draft or feedback")
        return _section_autonomy(state, inputs, work)
    if gate_failed:
        _gates, errors, _claims, _planned = _gate_inputs(
            inputs["course"], rejected, inputs["material"], inputs["plan"],
            inputs["learning_goal"], work["candidate_hash"], digest(inputs["context"]), None)
        feedback = author_gate_feedback(errors)
        if feedback is None:
            raise ValueError("Rejected Gate requires dependency repair, not author revision")
    elif work.get("block_reason") == "final_section_content_rejected":
        path = (harness_store._ARTIFACT_ROOT / work["task_id"] / work["revision_id"]
                / work["work_item_id"] / "reviews"
                / f"final-{work['review_report_hash']}.json")
        receipt = json.loads(path.read_bytes())
        if (digest(receipt) != work["review_report_hash"]
                or receipt["candidate_hash"] != work["candidate_hash"]
                or receipt["section_hash"] != digest(rejected)
                or receipt["context_hash"] != digest(inputs["context"])
                or receipt["policy"] != section_review_policy_binding()):
            raise ValueError("Final section diagnosis no longer binds this exact draft")
        feedback = {"failure_type": "content", "issues": receipt["issues"],
                    "next_action": "只修正这些终审缺口，保持其他已获支持的内容及证据不变"}
    else:
        path = section_receipt_path(work, work["candidate_hash"], inputs["plan"])
        receipt = json.loads(path.read_bytes())
        feedback = {"failure_type": "content",
                    "issues": receipt.get("review", {}).get("items", [])}
    state["candidate_section"] = None
    state["runtime"]["feedback"][rejected["id"]] = {**feedback, "rejected_section": rejected}
    return _section_autonomy(state, inputs, work)


def _section_autonomy(state: dict[str, Any], inputs: dict[str, Any],
                      work: dict[str, Any]) -> dict[str, Any]:
    """Project one authorized extension; the normal owner checkpoint commits it later."""
    from app.agent.prep import _content_calls, _section_budget
    from app.core.call_budget import CallBudget, current_harness_context, prep_local_budget_path
    from app.core.harness_resources import (
        continuation_decision,
        cost_control_enabled,
        downstream_reserve,
        shared_capacity,
    )
    from app.core.prep_state import stop
    from app.services.harness_runtime import _load_ledger_snapshot

    if cost_control_enabled(inputs["snapshot"]["revision"]["manifest"]):
        from app.agent.prep import _cost_prep_decision

        sid = inputs["planned"]["id"]
        state["runtime"]["cost_decision"] = _cost_prep_decision(
            state["runtime"], f"section:{sid}")
        return state
    runtime = state["runtime"]
    autonomy = runtime.get("autonomy")
    if not autonomy:
        return state
    sid = inputs["planned"]["id"]
    feedback = runtime["feedback"].get(sid, {})
    rejected = feedback.get("rejected_section")
    if rejected is None:
        return state
    issues = feedback.get("issues", [])
    # A failed/incomplete reviewer is not evidence of content improvement.
    if feedback.get("failure_type") != "content" or any(
            item.get("verdict") not in {"supported", "partial", "unsupported", "uncertain"}
            for item in issues):
        return state
    ranks = {"partial": 1, "uncertain": 2, "unsupported": 3}
    problems = {str(item["id"]): ranks[item["verdict"]] for item in issues
                if item.get("verdict") in ranks}
    history = autonomy["section_reviews"].setdefault(sid, [])
    candidate_hash = digest(rejected)
    if not history or history[-1]["candidate_hash"] != candidate_hash:
        history.append({"candidate_hash": candidate_hash, "issues": problems})
    allocation = _section_budget(runtime, sid)
    spent = sum(float(item.get("active_time_seconds") or 0)
                for item in inputs["snapshot"]["attempts"]
                if item["work_item_id"] == work["work_item_id"])
    at_limit = (runtime["write_attempts"].get(sid, 0) >= allocation["writes"]
                or _content_calls(runtime, f"section:{sid}") >= allocation["turns"]
                or spent >= allocation["seconds"])
    if not at_limit:
        return state
    task = inputs["snapshot"]["task"]
    budget_run = task["active_budget_run"]
    context = current_harness_context()
    ledger: dict[str, Any] | None
    if context is not None:
        ledger = context.ledger.data
    else:
        ledger, error = _load_ledger_snapshot(settings.data_dir / "harness-ledgers",
            task["task_id"], budget_run["budget_run_id"],
            active_time_limit_seconds=budget_run["active_time_limit_seconds"])
        if error or ledger is None:
            raise ValueError("Autonomous continuation requires the original shared ledger")
    scope = (task["task_id"], inputs["snapshot"]["revision"]["revision_id"])
    budget = CallBudget(prep_local_budget_path(scope), harness_scope=scope,
        review_policy=inputs["snapshot"]["revision"]["manifest"].get("prep_review_retry_policy"))
    # The complete final-review estimate replaces the fixed local reserve; it
    # does not get charged on top of a balance that already deducted it.
    available = {**budget.remaining(final=True), **shared_capacity(ledger)}
    available["seconds"] = min(available["seconds"],
        runtime["prep_seconds"] - runtime["elapsed_s"])
    plan = inputs["plan"]
    from app.services.section_final_continuation import (
        final_feedback_alternative,
        pending_final_sections,
    )

    pending_ids = {item["work_item_id"] for item in inputs["snapshot"]["work_items"]
                   if item["kind"] == "section" and item["status"] != "accepted"}
    pending_ids.update(pending_final_sections(inputs, work))
    pending_ids.discard(work["work_item_id"])
    pending = len(pending_ids)
    blocks = len(rejected["blocks"])
    downstream = downstream_reserve(len(plan), pending_sections=pending,
        block_count=blocks * len(plan), ledger=ledger)
    final = downstream_reserve(len(plan), pending_sections=0,
        block_count=blocks * len(plan), ledger=ledger)
    limits = budget.snapshot()["limits"]
    fixed = {"logical_calls": limits["final_calls"], "attempts": limits["final_attempts"],
             "token_units": limits["final_token_units"]}
    reserve = {key: value - final[key] + max(final[key], fixed.get(key, 0))
               for key, value in downstream.items()}
    calls = 1 + blocks
    required = {"logical_calls": calls, "attempts": calls + 1,
                "model_attempts": calls + 1, "token_units": calls * 49152,
                "seconds": max(240, 90 + 30 * blocks)}
    decision = continuation_decision(history, available=available,
        required=required, reserve=reserve,
        alternative_evidence=final_feedback_alternative(state, inputs, work))
    autonomy["decision"] = decision
    grants = autonomy["section_grants"].setdefault(sid, [])
    if grants and grants[-1]["candidate_hash"] == candidate_hash:
        decision = {**decision, "allowed": False, "reason_code": "candidate_unchanged"}
    if not decision["allowed"]:
        code = ("continuation_resources_insufficient"
                if str(decision["reason_code"]).startswith("insufficient_")
                else "content_no_progress")
        stop(runtime, code, str(decision["reason_code"]))
        return state
    grants.append({"candidate_hash": candidate_hash,
        "after_writes": runtime["write_attempts"].get(sid, 0),
        "after_calls": _content_calls(runtime, f"section:{sid}"),
        "seconds": max(0.0, spent - allocation["seconds"]) + required["seconds"],
        "authorization_hash": digest(autonomy["policy"]), "decision": decision})
    return state


def _receipt_path(path: Path) -> Path:
    root = Path(settings.data_dir)
    if not path.is_absolute():
        path = root / path
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("section receipt must remain within the data directory")
    current = path
    while current != root:
        if current.is_symlink():
            raise ValueError("section receipt cannot traverse a symbolic link")
        if root not in current.parents:
            raise ValueError("section receipt must remain within the data directory")
        current = current.parent
    return path


def _load_receipt(
    path: Path, binding: dict[str, Any], claims: list[dict[str, Any]],
    policy: dict[str, str],
) -> tuple[dict[str, Any] | None, str, str | None]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, "missing", None
    expected_hash = hashlib.sha256(raw).hexdigest()
    try:
        value = json.loads(raw)
        if (not isinstance(value, dict) or value.get("schema_version") != 1
                or value.get("kind") != "section_review"
                or value.get("receipt_hash") != digest({
                    key: item for key, item in value.items() if key != "receipt_hash"})
                or value.get("binding") != binding or value.get("claims") != claims):
            return None, expected_hash, "section.review_receipt.integrity_failed"
        if value.get("policy") != policy:
            return None, expected_hash, "section.review_receipt.policy_changed"
        review = value.get("review")
        if review is not None and not isinstance(review, dict):
            return None, expected_hash, "section.review_receipt.integrity_failed"
        return review, expected_hash, None
    except (UnicodeError, TypeError, ValueError):
        return None, expected_hash, "section.review_receipt.integrity_failed"


def _review_result(
    raw: dict[str, Any] | None, claims: list[dict[str, Any]], planned: dict[str, Any],
    policy: dict[str, str], section: dict[str, Any],
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]], bool]:
    review, diagnostics = _normalize_model_review(raw, claims)
    value = raw or {}
    valid_request = (value.get("input_hash") == digest(claims)
                     and all(value.get(key) == policy[key] for key in ("reviewer", "prompt_hash")))
    raw_items = value.get("items", [])
    expected_ids = [claim["id"] for claim in claims]
    ids = [item.get("id") for item in raw_items if isinstance(item, dict)] \
        if isinstance(raw_items, list) else []
    complete = (len(ids) == len(expected_ids) and len(set(ids)) == len(ids)
                and set(ids) == set(expected_ids) and len(ids) == len(raw_items))
    exemplary_ids = {claim["id"] for claim in claims if claim.get("exemplary") is True}
    errors, issues = [], []
    for item in review["items"]:
        if item["verdict"] == "supported" or (item["verdict"] == "not_applicable"
                                               and item["id"] in exemplary_ids):
            continue
        errors.append(f"{item['id']} [{item['verdict']}] {item['reason']}")
        issues.append(copy.deepcopy(item))
    unresolved = (not valid_request or not complete or bool(value.get("error"))
                  or any(item["verdict"] == "unreviewed" for item in review["items"]))
    if unresolved:
        errors.append("section.review_receipt.incomplete")
    check = planned.get("goal_check")
    eligible = {f"{section['id']}:{index}"
                for index, block in enumerate(section.get("blocks", []), 1)
                if check and block.get("type") == "quiz" and all(
                    block.get(key) == check.get(key) for key in ("question", "pass_rule"))}
    for issue in issues:
        if (issue["id"] in eligible
                and issue.get("target_field") in {"goal_check.question", "goal_check.pass_rule"}):
            issue["contract_hash"] = digest(check)
    if not valid_request or not complete or value.get("error"):
        review["items"] = [{**item, "verdict": "unreviewed"} for item in review["items"]]
    review["rules_hash"] = policy["rules_hash"]
    return review, errors, issues, unresolved


def section_review_previous(
    *, receipt_path: Path, binding: dict[str, Any], claims: list[dict[str, Any]],
    policy: dict[str, str], previous: dict[str, Any] | None,
    course: dict[str, Any], section: dict[str, Any], material: dict[str, Any],
    plan: list[dict[str, Any]], learning_goal: str,
) -> dict[str, Any] | None:
    """Project exact unchanged claims from verified receipts of this same WorkItem.

    Reconstruct each old candidate's claims and binding from its saved bytes; a receipt's
    self-declared identity is insufficient. Execution writes a fresh current receipt.
    """
    base = dict(previous or {})
    sources: list[dict[str, Any]] = []
    for path in sorted(receipt_path.parent.parent.glob("*.json"),
                       key=lambda item: item.stat().st_mtime_ns):
        raw = _receipt_path(path).read_bytes()
        candidate_hash = hashlib.sha256(raw).hexdigest()
        if candidate_hash == binding["candidate_hash"]:
            continue
        try:
            old_section = json.loads(raw)
            if old_section.get("id") != section["id"]:
                continue
            _gates, errors, old_claims, _planned = _gate_inputs(
                course, old_section, material, plan, learning_goal, candidate_hash,
                binding["context_hash"], None)
            if any(errors.values()):
                continue
            old_binding = {**binding, "candidate_hash": candidate_hash,
                           "section_hash": digest(old_section)}
            old, _hash, error = _load_receipt(
                _receipt_path(receipt_path.with_name(
                    receipt_path.name.removesuffix(f"{binding['candidate_hash']}.json")
                    + f"{candidate_hash}.json")),
                old_binding, old_claims, policy)
            if error or not old or old.get("input_hash") != digest(old_claims):
                continue
            if old.get("review_work_item_id") != receipt_path.parent.parent.name:
                continue
            sources.append(old)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    if not sources:
        return previous
    if not base:
        base = {key: sources[-1].get(key) for key in (
            "reviewer", "prompt_hash", "retry_policy", "review_work_item_id")}
    target = {**base, "input_hash": digest(claims)}
    items: dict[str, dict[str, Any]] = {}
    provenance: dict[str, str] = {}
    for source in [*sources, previous or {}]:
        for cid, item in evidence_review._cached_review_items(
                claims, source, target, course_mode=True, review_scope="block").items():
            items[cid] = item
            provenance[cid] = source["input_hash"]
    return {**base, "input_hash": digest(claims),
            "claim_hashes": {claim["id"]: digest(claim) for claim in claims},
            "items": list(items.values()), "reused_claim_inputs": provenance}


@budgeted()
def review_section_candidate(
    *, course: dict[str, Any], section: dict[str, Any], material: dict[str, Any],
    plan: list[dict[str, Any]], learning_goal: str, candidate_hash: str,
    context_hash: str, receipt_path: Path, deadline: float | None = None,
    before_commit: Callable[[], None] | None = None, allow_model: bool = True,
) -> dict[str, Any]:
    """Review or replay one immutable candidate; this function never calls an author.

    Runtime owns exact candidate bytes and supplies the owner/candidate commit guard.
    A corrupt receipt is an integrity failure. A policy change may request a new review;
    offline-only callers instead receive an explicit unavailable result.
    """
    if not _SHA256.fullmatch(candidate_hash) or not _SHA256.fullmatch(context_hash):
        raise ValueError("section candidate and context hashes must be SHA-256 digests")
    if before_commit is not None:
        before_commit()
    receipt_path = _receipt_path(receipt_path)
    gates, gate_errors, claims, planned = _gate_inputs(
        course, section, material, plan, learning_goal, candidate_hash, context_hash, deadline)
    frozen_material_hash = material_hash(material)
    errors = [message for values in gate_errors.values() for message in values]
    policy = section_review_policy_binding()
    binding = {"candidate_hash": candidate_hash, "context_hash": context_hash,
               "material_hash": frozen_material_hash, "section_hash": digest(section),
               "course_meta_hash": digest({key: course.get(key) for key in
                                          ("id", "title", "version", "scenario", "meta")}),
               "plan_hash": digest(plan), "learning_goal_hash": digest(learning_goal)}
    raw: dict[str, Any] | None = None
    failure_type = ""
    receipt_reused = False
    issues: list[dict[str, Any]] = []
    if errors:
        failure_type = ("deadline_exhausted" if gate_errors["deadline"] else
                        "section_gate_failed")
    else:
        raw, expected_hash, receipt_error = _load_receipt(receipt_path, binding, claims, policy)
        if receipt_error == "section.review_receipt.integrity_failed":
            errors.append(receipt_error)
            failure_type = "failed_integrity"
        else:
            _review, _previous_errors, _issues, unresolved = _review_result(
                raw, claims, planned, policy, section)
            needs_review = raw is None or unresolved or receipt_error is not None
            if needs_review and allow_model:
                previous = section_review_previous(
                    receipt_path=receipt_path, binding=binding, claims=claims, policy=policy,
                    previous=raw, course=course, section=section, material=material,
                    plan=plan, learning_goal=learning_goal)

                def save(value: dict[str, Any] | None, expected: str) -> str:
                    payload = {"schema_version": 1, "kind": "section_review", "binding": binding,
                               "policy": policy, "claims": claims, "review": value}
                    atomic_json(receipt_path, {**payload, "receipt_hash": digest(payload)},
                                expected_hash=expected, before_commit=before_commit)
                    return hashlib.sha256(receipt_path.read_bytes()).hexdigest()

                expected_hash = save(None, expected_hash)
                try:
                    raw = evidence_review.review_claims(
                        claims, course_mode=True, review_scope="block", previous=previous,
                        deadline=deadline)
                    if previous and previous.get("reused_claim_inputs"):
                        raw["reused_claim_inputs"] = previous["reused_claim_inputs"]
                except Exception as exc:
                    raw = {"items": [], "error": type(exc).__name__}
                if before_commit is not None:
                    before_commit()
                save(raw, expected_hash)
            elif needs_review:
                errors.append(receipt_error or "section.review_receipt.missing_or_incomplete")
                failure_type = "review_unavailable"
            else:
                receipt_reused = True
        if not failure_type:
            review, errors, issues, unresolved = _review_result(
                raw, claims, planned, policy, section)
            failure_type = ("deadline_exhausted" if (raw or {}).get("deadline_exhausted") else
                            "budget_exhausted" if (raw or {}).get("budget_exhausted") else
                            "review_unavailable" if unresolved else "content" if errors else "")
    if remaining_seconds(deadline) <= 0 and not gate_errors["deadline"]:
        deadline_gate = next(gate for gate in gates if gate["code"] == "section.deadline")
        deadline_gate.update(result="blocked", input_hash=digest({
            "candidate_hash": candidate_hash, "context_hash": context_hash, "expired": True}))
        errors.append("section.deadline.exhausted")
        failure_type = "deadline_exhausted"
    normalized, _review_errors, _review_issues, _unresolved = _review_result(
        raw, claims, planned, policy, section)
    report = build_stage_admission_report(
        stage="section", candidate_hash=candidate_hash, context_hash=context_hash,
        material_hash=frozen_material_hash, gates=gates, claims=claims,
        review_status="not_run" if raw is None else "blocked" if errors else "passed",
        review=None if raw is None else normalized,
    )
    if not verify_stage_admission_report(
        report, stage="section", candidate_hash=candidate_hash, context_hash=context_hash,
        material_hash=frozen_material_hash,
    ):
        raise ValueError("section report failed its own integrity check")
    path = persist_stage_admission_report(
        settings.data_dir / "research", report, before_commit=before_commit)
    return {"report": report, "errors": errors, "issues": issues, "failure_type": failure_type,
            "report_path": path, "receipt_path": str(receipt_path),
            "receipt_reused": receipt_reused}


def verify_section_candidate_receipt(**kwargs: Any) -> dict[str, Any]:
    """Offline-only review receipt replay; a missing receipt cannot cause a model call."""
    return review_section_candidate(**{**kwargs, "allow_model": False})
