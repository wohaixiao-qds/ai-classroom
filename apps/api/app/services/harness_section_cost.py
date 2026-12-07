"""Verified Section continuation receipts, persisted with the actual owner result.

A complete negative establishes a repair root. A partial cache, Gate diagnosis,
or model/service failure cannot do so. Later final handbacks retain the complete
original course/report/accepted-artifact proofs inside their immutable receipt.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from app.core import cost_business, harness_store
from app.core.call_budget import PREP_REVIEW_RETRY_POLICY
from app.core.config import settings
from app.core.harness_resources import cost_control_enabled
from app.core.job_store import material_hash
from app.core.llm import effective_model
from app.core.trace import digest
from app.services.harness_reports import (
    build_semantic_review_record,
    build_stage_admission_report,
    verify_gate_report,
)


def _safe(path: Path) -> Path:
    from app.services.harness_section_review import _receipt_path

    return _receipt_path(path)


def _read(path: Path) -> tuple[dict[str, Any], str]:
    raw = _safe(path).read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise TypeError("Section proof artifact is not an object")
    return value, hashlib.sha256(raw).hexdigest()


def _section_context(inputs: dict[str, Any], sid: str) -> dict[str, Any]:
    return {**inputs["context"], "section_id": sid}


def _scope(inputs: dict[str, Any], work: dict[str, Any], sid: str) -> dict[str, Any]:
    return {
        "task_id": work["task_id"],
        "revision_id": work["revision_id"],
        "work_item_id": work["work_item_id"],
        "context_hash": digest(_section_context(inputs, sid)),
    }


def ordinary_proof(
    inputs: dict[str, Any],
    work: dict[str, Any],
    section: dict[str, Any],
    candidate_hash: str,
    *,
    gate_hash: str | None = None,
    review_hash: str | None = None,
) -> dict[str, Any]:
    """Pure replay of the exact registered candidate and persisted independent report."""
    from app.services.harness_section_review import (
        _gate_inputs,
        _load_receipt,
        _review_result,
        section_receipt_path,
        section_review_policy_binding,
    )

    candidate_ref = work.get("candidate_ref") or work.get("accepted_ref")
    if not isinstance(candidate_ref, str):
        raise TypeError("Section proof requires a registered artifact")
    saved, raw_hash = _read(harness_store._ARTIFACT_ROOT / candidate_ref)
    if raw_hash != candidate_hash or saved != section:
        raise ValueError("Section proof is not bound to registered candidate bytes")
    sid = str(section["id"])
    context_hash = digest(_section_context(inputs, sid))
    gates, gate_errors, claims, planned = _gate_inputs(
        inputs["course"],
        section,
        inputs["material"],
        inputs["plan"],
        inputs["learning_goal"],
        candidate_hash,
        context_hash,
        None,
    )
    if not claims or any(gate_errors.values()):
        raise ValueError("Independent Section proof requires the complete passed Gate set")
    policy = section_review_policy_binding()
    binding = {
        "candidate_hash": candidate_hash,
        "context_hash": context_hash,
        "material_hash": material_hash(inputs["material"]),
        "section_hash": digest(section),
        "course_meta_hash": digest(
            {
                key: inputs["course"].get(key)
                for key in ("id", "title", "version", "scenario", "meta")
            }
        ),
        "plan_hash": digest(inputs["plan"]),
        "learning_goal_hash": digest(inputs["learning_goal"]),
    }
    path = _safe(section_receipt_path(work, candidate_hash, inputs["plan"]))
    raw, raw_sha, error = _load_receipt(path, binding, claims, policy)
    if error or raw is None:
        raise ValueError("Section proof has no valid current receipt")
    normalized, errors, issues, unresolved = _review_result(raw, claims, planned, policy, section)
    if (
        unresolved
        or raw.get("claim_hashes") != {claim["id"]: digest(claim) for claim in claims}
        or raw.get("review_work_item_id") != work["work_item_id"]
        or raw.get("retry_policy") != PREP_REVIEW_RETRY_POLICY
    ):
        raise ValueError("Section proof requires all exact claims and reviewer policy")
    report = build_stage_admission_report(
        stage="section",
        candidate_hash=candidate_hash,
        context_hash=context_hash,
        material_hash=material_hash(inputs["material"]),
        gates=gates,
        claims=claims,
        review_status="blocked" if errors else "passed",
        review=normalized,
    )
    report_path = (
        settings.data_dir
        / "research"
        / "harness-reports"
        / (f"section-{report['report_hash']}.json")
    )
    stored_report, stored_sha = _read(report_path)
    if (
        stored_report != report
        or (gate_hash is not None and gate_hash != report["report_hash"])
        or (review_hash is not None and review_hash != report["semantic_review"]["record_hash"])
    ):
        raise ValueError("Section proof report does not match the registered outcome")
    return {
        "section_id": sid,
        "candidate_hash": candidate_hash,
        "input_hash": digest(claims),
        "policy": {"kind": "ordinary_section", **policy},
        "scope": _scope(inputs, work, sid),
        "receipt": raw,
        "issues": issues,
        "report": report,
        "source": {
            "kind": "ordinary_section",
            "receipt_path": str(path),
            "receipt_sha256": raw_sha,
            "report_path": str(report_path),
            "report_sha256": stored_sha,
            "report_hash": report["report_hash"],
        },
    }


def _record(runtime: dict[str, Any], proof: dict[str, Any]) -> dict[str, Any]:
    ranks = {"partial": 1, "uncertain": 2, "unsupported": 3, "not_applicable": 3}
    issues = {str(item["id"]): ranks[item["verdict"]] for item in proof["issues"]}
    key = f"section:{proof['section_id']}"
    cost_business.record_review(
        runtime,
        key=key,
        candidate_hash=proof["candidate_hash"],
        input_hash=proof["input_hash"],
        policy=proof["policy"],
        scope=proof["scope"],
        receipt=proof["receipt"],
        issues=issues,
        source=proof["source"],
    )
    review_key = digest(
        [
            digest(proof["scope"]),
            proof["candidate_hash"],
            proof["input_hash"],
            digest(proof["policy"]),
        ]
    )
    records = runtime["cost_continuation"][key]["reviews"]
    matches = [row for row in records if row["review_key"] == review_key]
    if len(matches) != 1:
        raise ValueError("Section review did not produce one stable proof")
    return dict(matches[0])


def prepare_review_checkpoint(
    inputs: dict[str, Any],
    work: dict[str, Any],
    section: dict[str, Any],
    candidate_hash: str,
    checked: dict[str, Any],
) -> dict[str, Any]:
    """Build kwargs for accept/reject; the Store CAS appends in that same transaction."""
    if not cost_control_enabled(inputs["snapshot"]["revision"]["manifest"]):
        return {}
    from app.services.harness_plan_checkpoint import (
        _require_monotonic,
        _validate_state,
        plan_policy_hash,
    )

    latest = harness_store.read_latest_checkpoint(work["work_item_id"])
    if latest is None:
        raise ValueError("Section review requires its registered author checkpoint")
    envelope = copy.deepcopy(latest["envelope"])
    previous = latest["envelope"]["state"]
    state = envelope["state"]
    if (
        envelope["kind"] != "section"
        or envelope["context"] != _section_context(inputs, str(section["id"]))
        or envelope["binding"]["policy_hash"] != plan_policy_hash()
        or state.get("candidate_section") != section
    ):
        raise ValueError("Section review checkpoint no longer binds this candidate and policy")
    report = checked["report"]
    proof = ordinary_proof(
        inputs,
        work,
        section,
        candidate_hash,
        gate_hash=report["report_hash"],
        review_hash=report["semantic_review"]["record_hash"],
    )
    _record(state["runtime"], proof)
    if report["admission_status"] == "passed":
        state["runtime"]["feedback"].pop(str(section["id"]), None)
    _validate_state(state, envelope["context"], kind="section")
    _require_monotonic(previous, state, kind="section", restored=False)
    return {
        "section_review_checkpoint": envelope,
        "expected_section_checkpoint_id": latest["checkpoint_id"],
    }


def _final_report_valid(
    inputs: dict[str, Any],
    course: dict[str, Any],
    raw: dict[str, Any],
    report: dict[str, Any],
    final_work: dict[str, Any],
) -> list[dict[str, Any]]:
    from app.services import publication
    from app.services.harness_runtime import _final_claims

    claims = _final_claims(inputs, course)
    if (
        not claims
        or not publication._publication_receipt_valid(raw, claims, scope="block")
        or raw.get("claim_hashes") != {claim["id"]: digest(claim) for claim in claims}
        or raw.get("review_work_item_id") != final_work["work_item_id"]
        or raw.get("retry_policy") != PREP_REVIEW_RETRY_POLICY
    ):
        raise ValueError("Final Section handback requires a complete actual block-scope review")
    normalized, _diagnostics = publication._normalize_model_review(raw, claims)
    contract = publication._frozen_publication_contract(
        {"sections": inputs["plan"], "learning_goal": inputs["learning_goal"]}
    )
    content_hash = publication.content_hash(course)
    frozen_material_hash = material_hash(inputs["material"])
    exemplary = {claim["id"] for claim in claims if claim.get("exemplary") is True}
    negatives = [
        item
        for item in normalized["items"]
        if item["verdict"] != "supported"
        and not (item["verdict"] == "not_applicable" and item["id"] in exemplary)
    ]
    # Blocks are a complete independent scope. A negative deliberately prevents
    # the later goal request; requiring completed goals here would lose feedback.
    if (
        not negatives
        or report.get("version") != 3
        or report.get("course_id") != course["id"]
        or report.get("content_hash") != content_hash
        or report.get("contract_hash") != digest(contract)
        or report.get("material_hash") != frozen_material_hash
        or report.get("program_status") != "passed"
        or report.get("model_review_status") != "completed"
        or report.get("semantic_review_status") != "blocked"
        or report.get("model_review") != normalized
        or report.get("items") != normalized["items"]
        or report.get("goal_review") != {}
        or report.get("review_context")
        != {"schema_version": 1, "deadline_supplied": False, "deadline_expired": False}
        or not verify_gate_report(
            report.get("gate_report"),
            candidate_hash=content_hash,
            contract_hash=digest(contract),
            require_all_passed=True,
        )
    ):
        raise ValueError("Final Section handback has no exact completed negative admission report")
    required = ["blocks"] + (["goals"] if inputs["learning_goal"] else [])
    hashes = {"blocks": digest(claims), "goals": digest([])}
    semantic = build_semantic_review_record(
        status="blocked",
        candidate_hash=content_hash,
        contract_hash=digest(contract),
        material_hash=frozen_material_hash,
        required_scopes=required,
        claim_hashes=hashes,
        reviews={"blocks": normalized, "goals": {}},
        block_items=normalized["items"],
        goal_items=[],
        model_policy=str(effective_model(settings.evidence_review_model)),
    )
    if (
        report.get("semantic_claim_hashes") != hashes
        or report.get("semantic_review_record") != semantic
    ):
        raise ValueError("Final Section handback semantic report binding changed")
    return negatives


def _origin_sections(inputs: dict[str, Any], course: dict[str, Any]) -> list[dict[str, Any]]:
    origins = []
    if [section["id"] for section in course["sections"]] != [p["id"] for p in inputs["plan"]]:
        raise ValueError("Final Section proof does not preserve the frozen Plan order")
    for section in course["sections"]:
        key = f"prep:section:{digest({'section_id': section['id']})[:24]}"
        work = inputs["by_key"][key]
        spec = next(part for part in inputs["specs"] if part["work_key"] == key)
        if (
            work["status"] != "accepted"
            or work["candidate_ref"] != work["accepted_ref"]
            or work["candidate_hash"] != work["accepted_hash"]
            or work["input_fingerprint"] != spec["input_fingerprint"]
            or sorted(work["dependencies"])
            != sorted(inputs["by_key"][name]["work_item_id"] for name in spec["depends_on"])
        ):
            raise ValueError("Final Section proof requires the exact accepted graph")
        ordinary_proof(
            inputs,
            work,
            section,
            work["accepted_hash"],
            gate_hash=work["gate_report_hash"],
            review_hash=work["review_report_hash"],
        )
        origins.append(
            {
                "section_id": section["id"],
                "work_item_id": work["work_item_id"],
                "task_id": work["task_id"],
                "revision_id": work["revision_id"],
                "candidate_ref": work["accepted_ref"],
                "candidate_hash": work["accepted_hash"],
                "input_fingerprint": work["input_fingerprint"],
                "dependencies": work["dependencies"],
                "gate_report_hash": work["gate_report_hash"],
                "review_report_hash": work["review_report_hash"],
            }
        )
    return origins


def build_final_proof(
    inputs: dict[str, Any],
    course: dict[str, Any],
    previous: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Only a current persisted full report can hand back, never a projected cache."""
    from app.services.harness_runtime import _course_report_path

    if not cost_control_enabled(inputs["snapshot"]["revision"]["manifest"]):
        return None
    if previous is None:
        return None
    path = _course_report_path(inputs, course)
    checkpoint = path.with_suffix(".checkpoint.json")
    try:
        raw, raw_sha = _read(checkpoint)
        report, report_sha = _read(path)
    except FileNotFoundError:
        return None
    if raw != previous:
        return None
    final = inputs["by_key"]["review:final"]
    # A partial checkpoint, superseded report or cache projection is not feedback.
    # The actual reviewer may still finish this exact scope in the normal path.
    try:
        _final_report_valid(inputs, course, raw, report, final)
    except ValueError:
        return None
    return {
        "version": 1,
        "course": copy.deepcopy(course),
        "accepted_sections": _origin_sections(inputs, course),
        "final_work_item_id": final["work_item_id"],
        "final_input_fingerprint": final["input_fingerprint"],
        "review": raw,
        "report": report,
        "source": {
            "checkpoint_path": str(checkpoint),
            "checkpoint_sha256": raw_sha,
            "report_path": str(path),
            "report_sha256": report_sha,
        },
    }


def _final_section_proof(
    inputs: dict[str, Any],
    work: dict[str, Any],
    section: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify the DB-bound immutable handback, including its original accepted graph."""
    from app.services.harness_section_review import section_review_policy_binding

    path = (
        harness_store._ARTIFACT_ROOT
        / work["task_id"]
        / work["revision_id"]
        / work["work_item_id"]
        / "reviews"
        / f"final-{work['review_report_hash']}.json"
    )
    receipt, receipt_sha = _read(path)
    if (
        digest(receipt) != work["review_report_hash"]
        or receipt.get("candidate_hash") != work["candidate_hash"]
        or receipt.get("section_hash") != digest(section)
        or receipt.get("context_hash") != digest(_section_context(inputs, str(section["id"])))
        or receipt.get("policy") != section_review_policy_binding()
    ):
        raise ValueError("Final Section feedback is not bound to this saved candidate")
    proof = receipt.get("cost_final_proof")
    if not isinstance(proof, dict) or proof.get("version") != 1:
        raise ValueError("Final Section feedback requires an immutable complete review proof")
    course, raw, report = (proof[key] for key in ("course", "review", "report"))
    final = inputs["by_key"]["review:final"]
    if (
        proof.get("final_work_item_id") != final["work_item_id"]
        or proof.get("final_input_fingerprint") != final["input_fingerprint"]
        or receipt.get("final_review_hash") != digest(raw)
    ):
        raise ValueError("Final Section feedback changed its final WorkItem or review")
    negatives = _final_report_valid(inputs, course, raw, report, final)
    origins = proof.get("accepted_sections", [])
    if (
        not isinstance(origins, list)
        or [origin.get("section_id") for origin in origins] != [p["id"] for p in inputs["plan"]]
        or [part["id"] for part in course["sections"]] != [p["id"] for p in inputs["plan"]]
    ):
        raise ValueError("Final Section feedback lost its exact original section graph")
    if {key: value for key, value in course.items() if key != "sections"} != {
        key: value for key, value in inputs["course"].items() if key != "sections"
    }:
        raise ValueError("Final Section feedback changed frozen course metadata")
    target_origin: dict[str, Any] | None = None
    for origin, saved_section in zip(origins, course["sections"], strict=True):
        key = f"prep:section:{digest({'section_id': saved_section['id']})[:24]}"
        actual = inputs["by_key"][key]
        spec = next(part for part in inputs["specs"] if part["work_key"] == key)
        if (
            origin["work_item_id"] != actual["work_item_id"]
            or origin["task_id"] != work["task_id"]
            or origin["revision_id"] != work["revision_id"]
            or origin["input_fingerprint"] != spec["input_fingerprint"]
            or sorted(origin["dependencies"])
            != sorted(inputs["by_key"][name]["work_item_id"] for name in spec["depends_on"])
        ):
            raise ValueError("Final Section origin no longer matches the frozen WorkItem graph")
        # Ordinary proof replays immutable original refs, not current accepted()
        # status, since the selected section is now legitimately needs_revision.
        ordinary_proof(
            inputs,
            origin,
            saved_section,
            origin["candidate_hash"],
            gate_hash=origin["gate_report_hash"],
            review_hash=origin["review_report_hash"],
        )
        if saved_section["id"] == section["id"]:
            if saved_section != section or origin["candidate_hash"] != work["candidate_hash"]:
                raise ValueError("Final Section feedback is not for the current exact draft")
            target_origin = origin
    if target_origin is None:
        raise ValueError("Final Section feedback has no original accepted target")
    issues = [item for item in negatives if item["id"].rsplit(":", 1)[0] == section["id"]]
    if not issues or receipt.get("issues") != issues:
        raise ValueError("Final Section feedback differs from complete independent decisions")
    result = {
        "section_id": str(section["id"]),
        "candidate_hash": work["candidate_hash"],
        "input_hash": raw["input_hash"],
        "policy": {
            "kind": "final_section",
            "section_policy": receipt["policy"],
            "prompt_hash": raw["prompt_hash"],
            "reviewer": raw["reviewer"],
            "retry_policy": raw["retry_policy"],
            "rules_hash": report["semantic_review_record"]["rules_hash"],
        },
        "scope": _scope(inputs, work, str(section["id"])),
        "receipt": receipt,
        "issues": issues,
        "source": {
            "kind": "final_section",
            "receipt_path": str(path),
            "receipt_sha256": receipt_sha,
            "receipt_hash": digest(receipt),
            "origin": copy.deepcopy(proof["source"]),
        },
    }
    return result, target_origin


def project_revision_checkpoint(
    checkpoint: dict[str, Any],
    inputs: dict[str, Any],
    work: dict[str, Any],
) -> dict[str, Any]:
    from app.agent.prep import _cost_prep_decision
    from app.services.harness_section_review import _gate_inputs, author_gate_feedback

    state = copy.deepcopy(checkpoint)
    sid = str(inputs["planned"]["id"])
    runtime = state["runtime"]
    section = state.get("candidate_section") or runtime["feedback"].get(sid, {}).get(
        "rejected_section"
    )
    if not isinstance(section, dict):
        raise TypeError("Rejected Section has no exact retained candidate")
    candidate, raw_hash = _read(harness_store._ARTIFACT_ROOT / work["candidate_ref"])
    if candidate != section or raw_hash != work["candidate_hash"]:
        raise ValueError("Rejected Section checkpoint changed its registered bytes")
    if work.get("gate_passed") is False:
        _gates, errors, _claims, _planned = _gate_inputs(
            inputs["course"],
            section,
            inputs["material"],
            inputs["plan"],
            inputs["learning_goal"],
            work["candidate_hash"],
            digest(_section_context(inputs, sid)),
            None,
        )
        feedback = author_gate_feedback(errors)
        if feedback is None:
            raise ValueError("Rejected Gate requires dependency repair")
    else:
        if work.get("block_reason") == "final_section_content_rejected":
            proof, origin = _final_section_proof(inputs, work, section)
            # The ordinary acceptance closes an older repair before a new final
            # counterexample opens its own root. Semantic replay never rewinds it.
            _record(
                runtime,
                ordinary_proof(
                    inputs,
                    origin,
                    section,
                    origin["candidate_hash"],
                    gate_hash=origin["gate_report_hash"],
                    review_hash=origin["review_report_hash"],
                ),
            )
            next_action = "只修正这些终审缺口，保持其他已获支持的内容及证据不变"
        else:
            proof = ordinary_proof(
                inputs,
                work,
                section,
                work["candidate_hash"],
                gate_hash=work["gate_report_hash"],
                review_hash=work["review_report_hash"],
            )
            next_action = "逐项修订当前独立节审指出的具体缺口，并重新接受完整独立审查"
        marker = _record(runtime, proof)
        if not marker["issues"]:
            raise ValueError("Rejected Section has no verified negative feedback")
        feedback = {
            "failure_type": "content",
            "issues": proof["issues"],
            "next_action": next_action,
            "cost_review_key": marker["review_key"],
            "cost_candidate_hash": marker["candidate_hash"],
            "cost_review_input_hash": marker["review_input_hash"],
        }
    state["candidate_section"] = None
    runtime["feedback"][sid] = {**feedback, "rejected_section": section}
    runtime["cost_decision"] = _cost_prep_decision(runtime, f"section:{sid}")
    cost_business.validate(runtime, checkpoint["runtime"])
    return state
