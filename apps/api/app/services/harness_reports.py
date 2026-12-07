"""Build and verify immutable report bindings used by deterministic Gate admission."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from app.core.trace import digest
from app.schemas.harness_reports import (
    DeterministicGateReport,
    ResearchCoverageReceipt,
    SemanticReviewRecord,
    StageAdmissionReport,
    StageSemanticReviewRecord,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REVIEW_RULES_VERSION = "evidence-review-gate-policy-v1"
_REQUIRED_GATE_CODES = {
    "course.structure",
    "course.evidence_links",
    "research.source_snapshots",
    "learning.plan_delivery",
    "runtime.deadline",
}
_STAGE_GATE_CODES = {
    "curriculum_research": {"curriculum.snapshot_integrity", "curriculum.report_structure",
                            "curriculum.excerpt_links", "curriculum.intent_binding"},
    "research": {"research.snapshot_integrity", "research.material_structure",
                 "research.evidence_links", "research.context_binding",
                 "research.coverage_receipt"},
    "planning": {"planning.material_binding", "planning.evidence_assignment",
                 "planning.goal_check_schema", "planning.plan_structure",
                 "planning.deadline"},
    "section": {"section.structure", "section.source_snapshots", "section.evidence_links",
                "section.evidence_assignment", "section.plan_delivery", "section.deadline"},
}


def required_gate_codes(stage: str) -> set[str]:
    """Return a copy of the complete Gate policy for a report stage."""
    if stage == "publication":
        return set(_REQUIRED_GATE_CODES)
    return set(_STAGE_GATE_CODES.get(stage, set()))


def persist_stage_admission_report(
    root: Any, value: dict[str, Any], *, before_commit: Callable[[], None] | None = None,
) -> str:
    """Persist a content-addressed report once; a report path is never replaced."""
    from pathlib import Path

    from app.core.artifacts import atomic_json

    validated = StageAdmissionReport.model_validate(value).model_dump(mode="json")
    report_hash = validated["report_hash"]
    stage = validated["stage"]
    report_root = Path(root) / "harness-reports"
    path = report_root / f"{stage}-{report_hash}.json"
    if before_commit is not None:
        before_commit()
    if path.exists():
        import json

        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError("existing immutable stage report is unreadable") from error
        if existing != validated:
            raise ValueError("content-addressed stage report conflicts with existing bytes")
        return str(path)
    try:
        atomic_json(path, validated, expected_hash="missing", before_commit=before_commit)
    except ValueError:
        # A concurrent writer may have installed the same immutable report.
        if before_commit is not None:
            before_commit()
        if path.exists():
            import json

            existing = json.loads(path.read_text(encoding="utf-8"))
            if existing == validated:
                return str(path)
        raise
    return str(path)


def build_gate_report(
    *,
    candidate_hash: str,
    contract_hash: str,
    gates: list[dict[str, Any]],
) -> dict[str, Any]:
    safe_gates = [
        {**gate, "blocking_reason": f"{gate['code']}.blocked"
         if gate.get("result") == "blocked" else None}
        for gate in gates
    ]
    payload = {
        "schema_version": 1,
        "candidate_hash": candidate_hash,
        "contract_hash": contract_hash,
        "gates": safe_gates,
    }
    report = DeterministicGateReport.model_validate(
        {**payload, "report_hash": digest(payload)}
    )
    return report.model_dump(mode="json")


def build_semantic_review_record(
    *,
    status: str,
    candidate_hash: str,
    contract_hash: str,
    material_hash: str,
    required_scopes: list[str],
    claim_hashes: dict[str, str],
    reviews: dict[str, dict[str, Any]],
    block_items: list[dict[str, Any]],
    goal_items: list[dict[str, Any]],
    model_policy: str,
) -> dict[str, Any]:
    input_hashes = {
        scope: _optional_hash(reviews.get(scope, {}).get("input_hash"))
        for scope in required_scopes
    }
    prompt_hashes = {
        scope: _optional_hash(reviews.get(scope, {}).get("prompt_hash"))
        for scope in required_scopes
    }
    payload = {
        "schema_version": "evidence-review-v1",
        "status": status,
        "candidate_hash": candidate_hash,
        "contract_hash": contract_hash,
        "material_hash": material_hash,
        "required_scopes": required_scopes,
        "claim_hashes": {scope: claim_hashes[scope] for scope in required_scopes},
        "input_hashes": input_hashes,
        "prompt_hashes": prompt_hashes,
        "rules_hash": digest({"version": _REVIEW_RULES_VERSION}),
        "model_policy": model_policy,
        "decisions_hash": digest({"blocks": block_items, "goals": goal_items}),
    }
    record = SemanticReviewRecord.model_validate({**payload, "record_hash": digest(payload)})
    return record.model_dump(mode="json")


def verify_gate_report(
    value: object,
    *,
    candidate_hash: str,
    contract_hash: str,
    require_all_passed: bool,
) -> bool:
    try:
        report = DeterministicGateReport.model_validate(value)
    except (ValidationError, TypeError, ValueError):
        return False
    payload = report.model_dump(mode="json", exclude={"report_hash"})
    return (
        report.candidate_hash == candidate_hash
        and report.contract_hash == contract_hash
        and report.report_hash == digest(payload)
        and {gate.code for gate in report.gates} == required_gate_codes("publication")
        and (not require_all_passed or all(gate.result == "passed" for gate in report.gates))
    )


def verify_semantic_review_record(
    value: object,
    *,
    candidate_hash: str,
    contract_hash: str,
    material_hash: str,
    required_scopes: list[str],
    claim_hashes: dict[str, str],
    reviews: dict[str, dict[str, Any]],
    block_items: list[dict[str, Any]],
    goal_items: list[dict[str, Any]],
    expected_model_policy: str | None = None,
) -> bool:
    try:
        record = SemanticReviewRecord.model_validate(value)
    except (ValidationError, TypeError, ValueError):
        return False
    payload = record.model_dump(mode="json", exclude={"record_hash"})
    if not (
        record.status == "passed"
        and record.candidate_hash == candidate_hash
        and record.contract_hash == contract_hash
        and record.material_hash == material_hash
        and record.required_scopes == required_scopes
        and record.claim_hashes == {scope: claim_hashes.get(scope) for scope in required_scopes}
        and record.record_hash == digest(payload)
        and record.rules_hash == digest({"version": _REVIEW_RULES_VERSION})
        and (expected_model_policy is None or record.model_policy == expected_model_policy)
        and record.decisions_hash == digest({"blocks": block_items, "goals": goal_items})
    ):
        return False
    for scope in required_scopes:
        if _SHA256.fullmatch(record.claim_hashes.get(scope, "")) is None:
            return False
        input_hash = record.input_hashes.get(scope)
        prompt_hash = record.prompt_hashes.get(scope)
        if not isinstance(input_hash, str) or _SHA256.fullmatch(input_hash) is None:
            return False
        if not isinstance(prompt_hash, str) or _SHA256.fullmatch(prompt_hash) is None:
            return False
        if reviews.get(scope, {}).get("input_hash") != input_hash:
            return False
        if input_hash != record.claim_hashes.get(scope):
            return False
        if reviews.get(scope, {}).get("prompt_hash") != prompt_hash:
            return False
    return True


def build_stage_admission_report(
    *,
    stage: str,
    candidate_hash: str,
    context_hash: str,
    material_hash: str,
    gates: list[dict[str, Any]],
    review_status: str,
    claims: list[dict[str, Any]],
    review: dict[str, Any] | None,
    input_claims: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a stage report from hashed inputs and observed review output."""
    if stage not in _STAGE_GATE_CODES:
        raise ValueError("unknown stage report type")
    identifiers = [str(claim["id"]) for claim in claims]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("stage semantic claim ids must be unique")
    claim_hashes = {str(claim["id"]): digest(claim) for claim in claims}
    review_value = review or {}
    items = review_value.get("items")
    decisions = items if isinstance(items, list) else []
    decision_ids = [item.get("id") for item in decisions if isinstance(item, dict)]
    exemplary_ids = {str(claim["id"]) for claim in claims if claim.get("exemplary") is True}
    actual_input_claims = claims if input_claims is None else input_claims
    hashes_valid = (
        isinstance(review_value.get("input_hash"), str)
        and review_value.get("input_hash") == digest(actual_input_claims)
        and isinstance(review_value.get("prompt_hash"), str)
        and _SHA256.fullmatch(str(review_value.get("prompt_hash"))) is not None
    )
    decisions_complete = (
        bool(identifiers)
        and len(decisions) == len(identifiers)
        and len(decision_ids) == len(identifiers)
        and set(decision_ids) == set(identifiers)
        and all(item.get("verdict") == "supported" or stage == "section"
                and item.get("verdict") == "not_applicable" and item.get("id") in exemplary_ids
                for item in decisions
                if isinstance(item, dict))
    )
    status = (
        "passed" if review_status == "passed" and hashes_valid and decisions_complete
        else "not_run" if review_status == "not_run" and not decisions
        else "blocked"
    )
    semantic_payload = {
        "status": status,
        "candidate_hash": candidate_hash,
        "context_hash": context_hash,
        "material_hash": material_hash,
        "claim_hashes": claim_hashes,
        "input_hash": _optional_hash(review_value.get("input_hash")),
        "prompt_hash": _optional_hash(review_value.get("prompt_hash")),
        "rules_hash": (
            _optional_hash(review_value.get("rules_hash"))
            or digest({"stage": stage, "version": "stage-review-policy-v1"})
        ),
        "model_policy": str(review_value.get("reviewer") or "not-run"),
        "decisions_hash": digest(decisions),
    }
    semantic_review = StageSemanticReviewRecord.model_validate(
        {**semantic_payload, "record_hash": digest(semantic_payload)}
    ).model_dump(mode="json")
    safe_gates = [
        {**gate, "blocking_reason": f"{gate['code']}.blocked"
         if gate.get("result") == "blocked" else None}
        for gate in gates
    ]
    admission_status = (
        "passed" if all(item.get("result") == "passed" for item in safe_gates)
        and status == "passed" else "blocked"
    )
    payload = {
        "schema_version": 1,
        "stage": stage,
        "candidate_hash": candidate_hash,
        "context_hash": context_hash,
        "material_hash": material_hash,
        "gates": safe_gates,
        "semantic_review": semantic_review,
        "admission_status": admission_status,
    }
    report = StageAdmissionReport.model_validate(
        {**payload, "report_hash": digest(payload)}
    )
    if {gate.code for gate in report.gates} != required_gate_codes(stage):
        raise ValueError("stage report must include the complete deterministic Gate set")
    return report.model_dump(mode="json")


def build_research_admission_report(
    material: dict[str, Any], *, structure_errors: list[str],
    coverage_binding: dict[str, Any],
    evidence_review_binding: dict[str, str],
) -> dict[str, Any]:
    """Build Research admission from frozen snapshots, coverage and point-review receipts."""
    import copy

    from app.services.evidence import material_evidence, text_hash
    from app.services.evidence_review import material_review_claims

    context = material.get("research_context")
    context_hash = digest(context) if isinstance(context, dict) else digest(None)
    stored_context_hash = material.get("research_context_hash")
    raw_groups = material.get("groups")
    groups = raw_groups if isinstance(raw_groups, list) else []
    raw_sources = material.get("sources")
    sources = raw_sources if isinstance(raw_sources, list) else []
    source_urls = {
        str(source.get("url")) for source in sources
        if isinstance(source, dict) and isinstance(source.get("url"), str)
    }
    snapshots = material.get("source_snapshots")
    snapshots = snapshots if isinstance(snapshots, dict) else {}
    snapshot_errors = []
    if material.get("evidence_version") != 1 or not source_urls or set(snapshots) != source_urls:
        snapshot_errors.append("research.snapshot_integrity.invalid")
    for _url, snapshot in snapshots.items():
        if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("text"), str)
                or text_hash(snapshot["text"]) != snapshot.get("sha256")):
            snapshot_errors.append("research.snapshot_integrity.invalid")
            break
    evidence: list[dict[str, Any]] = []
    evidence_errors: list[str] = []
    try:
        evidence = material_evidence(material)
        expected_ids: list[str] = []
        for group_index, group in enumerate(groups, 1):
            if not isinstance(group, dict):
                continue
            points = group.get("points")
            if not isinstance(points, list):
                continue
            expected_ids.extend(
                f"g{group_index}p{point_index}"
                for point_index, point in enumerate(points, 1)
                if isinstance(point, dict)
            )
        actual_ids = [str(item.get("id")) for item in evidence]
        if (len(actual_ids) != len(expected_ids) or actual_ids != expected_ids
                or any(item.get("quote_status") != "matched"
                       or not item.get("source_hash") for item in evidence)):
            evidence_errors.append("research.evidence_links.invalid")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        evidence_errors.append("research.evidence_links.invalid")

    context_errors = (
        not isinstance(context, dict)
        or not isinstance(stored_context_hash, str)
        or stored_context_hash != context_hash
    )
    raw_receipt = material.get("research_coverage_review")
    receipt: ResearchCoverageReceipt | None = None
    try:
        receipt = ResearchCoverageReceipt.model_validate(raw_receipt)
        coverage_material_hash = digest({
            "groups": groups, "sources": sources, "context_hash": context_hash,
        })
        if (receipt.material_hash != coverage_material_hash
                or receipt.context_hash != context_hash
                or any(getattr(receipt, key) != value
                       for key, value in coverage_binding.items())
                or (receipt.required and receipt.status != "passed")
                or (not receipt.required and receipt.status != "not_required")):
            receipt = None
        if receipt is not None and any(
            not set(decision.point_ids) <= {item["id"] for item in evidence}
            for decision in receipt.requirement_decisions
        ):
            receipt = None
    except (ValidationError, TypeError, ValueError):
        receipt = None

    material_payload = {
        "groups": groups,
        "sources": sources,
        "evidence_version": material.get("evidence_version"),
        "evidence": evidence,
        "source_snapshots": {
            str(url): snapshot.get("sha256") if isinstance(snapshot, dict) else None
            for url, snapshot in sorted(snapshots.items())
        },
        "research_context_hash": stored_context_hash,
        "research_coverage_review": raw_receipt,
        "evidence_review": material.get("evidence_review"),
    }
    material_hash = digest(material_payload)
    candidate_hash = digest({
        key: copy.deepcopy(material_payload[key])
        for key in ("groups", "sources", "evidence_version", "evidence",
                    "source_snapshots", "research_context_hash")
    })
    records = [
        {
            "id": "snapshot_integrity", "code": "research.snapshot_integrity",
            "input_hash": digest({"source_urls": sorted(source_urls),
                                  "snapshot_hashes": material_payload["source_snapshots"],
                                  "errors": snapshot_errors}),
            "result": "blocked" if snapshot_errors else "passed",
        },
        {
            "id": "material_structure", "code": "research.material_structure",
            "input_hash": digest({"candidate_hash": candidate_hash,
                                  "error_count": len(structure_errors),
                                  "policy": "research-material-structure:v1"}),
            "result": "blocked" if structure_errors else "passed",
        },
        {
            "id": "evidence_links", "code": "research.evidence_links",
            "input_hash": digest({"evidence": [
                {key: item.get(key) for key in
                 ("id", "source_id", "quote_status", "source_hash")}
                for item in evidence], "errors": evidence_errors}),
            "result": "blocked" if evidence_errors else "passed",
        },
        {
            "id": "context_binding", "code": "research.context_binding",
            "input_hash": digest({"stored": stored_context_hash,
                                  "actual": context_hash,
                                  "errors": int(context_errors)}),
            "result": "blocked" if context_errors else "passed",
        },
        {
            "id": "coverage_receipt", "code": "research.coverage_receipt",
            "input_hash": digest(raw_receipt if receipt is not None else {
                "receipt_present": raw_receipt is not None,
                "candidate_hash": candidate_hash,
            }),
            "result": "blocked" if receipt is None else "passed",
        },
    ]
    try:
        evidence_claims = material_review_claims(material)
    except (ValueError, TypeError, KeyError, AttributeError):
        evidence_claims = []
    claims = list(evidence_claims)
    review_items: list[dict[str, Any]] = []
    evidence_review = material.get("evidence_review")
    evidence_review = evidence_review if isinstance(evidence_review, dict) else {}
    raw_items = evidence_review.get("items")
    raw_items = raw_items if isinstance(raw_items, list) else []
    review_items.extend(item for item in raw_items if isinstance(item, dict))
    coverage_required = receipt.required if receipt is not None else True
    if coverage_required:
        claims.append({"id": "research:coverage", "receipt_hash": (
            digest(raw_receipt) if raw_receipt is not None else digest(None)),
            "context_hash": context_hash})
        review_items.append({"id": "research:coverage",
                             "verdict": "supported" if receipt is not None
                             and receipt.status == "passed" else "unreviewed",
                             "reason": "coverage receipt bound" if receipt is not None
                             else "coverage receipt missing or invalid"})
    evidence_review_valid = (
        bool(evidence_claims)
        and evidence_review.get("input_hash") == digest(evidence_claims)
        and evidence_review.get("prompt_hash") == evidence_review_binding["prompt_hash"]
        and evidence_review.get("reviewer") == evidence_review_binding["reviewer"]
    )
    actual_ids = [item["id"] for item in raw_items
                  if isinstance(item, dict) and isinstance(item.get("id"), str)]
    evidence_ids = [claim["id"] for claim in evidence_claims]
    evidence_review_valid = evidence_review_valid and (
        len(actual_ids) == len(evidence_ids) and set(actual_ids) == set(evidence_ids)
        and all(item.get("verdict") == "supported"
                and isinstance(item.get("reason"), str) and bool(item["reason"].strip())
                for item in raw_items
                if isinstance(item, dict))
        and all(item.get("support") == "supported"
                and item.get("reviewer") == evidence_review_binding["reviewer"]
                and isinstance(item.get("reason"), str) and bool(item["reason"].strip())
                for item in evidence)
    )
    from app.services.research_material_cost import marked, point_receipt_valid

    if marked(material):
        evidence_review_valid = evidence_review_valid and all(
            point_receipt_valid(item, claim, evidence_review_binding["prompt_hash"])
            for item, claim in zip(raw_items, evidence_claims, strict=False))
        if receipt is not None and receipt.required and receipt.schema_version != 3:
            receipt = None
    coverage_passed = receipt is not None and receipt.status in {"passed", "not_required"}
    semantic_passed = coverage_passed and evidence_review_valid and not evidence_errors
    coverage_prompt_hash = receipt.prompt_hash if receipt is not None else digest(None)
    evidence_prompt_hash = evidence_review.get("prompt_hash")
    combined_prompt_hash = digest({"coverage": coverage_prompt_hash,
                                   "evidence_review": evidence_prompt_hash})
    review = {
        "input_hash": digest(evidence_claims),
        "prompt_hash": combined_prompt_hash,
        "rules_hash": digest({
            "coverage": coverage_binding["rules_hash"],
            "evidence_review": evidence_review_binding["rules_hash"],
        }),
        "reviewer": ";".join(filter(None, [
            receipt.model_policy if receipt is not None else "",
            str(evidence_review.get("reviewer") or ""),
        ])) or "not-run",
        "items": review_items,
        "decisions_hash": digest({"coverage": (
            receipt.decisions_hash if receipt is not None else digest(None)),
            "evidence": raw_items,
        }),
    }
    report = build_stage_admission_report(
        stage="research", candidate_hash=candidate_hash, context_hash=context_hash,
        material_hash=material_hash, gates=records,
        review_status="passed" if semantic_passed else "blocked",
        claims=claims, review=review, input_claims=evidence_claims,
    )
    return report


def verify_stage_admission_report(
    value: object,
    *,
    stage: str,
    candidate_hash: str,
    context_hash: str,
    material_hash: str,
    require_passed: bool = False,
) -> bool:
    try:
        report = StageAdmissionReport.model_validate(value)
    except (ValidationError, TypeError, ValueError):
        return False
    payload = report.model_dump(mode="json", exclude={"report_hash"})
    semantic = report.semantic_review
    semantic_payload = semantic.model_dump(mode="json", exclude={"record_hash"})
    return (
        report.stage == stage
        and report.candidate_hash == candidate_hash
        and report.context_hash == context_hash
        and report.material_hash == material_hash
        and report.report_hash == digest(payload)
        and semantic.record_hash == digest(semantic_payload)
        and {gate.code for gate in report.gates} == required_gate_codes(stage)
        and (not require_passed or report.admission_status == "passed")
    )


def _optional_hash(value: object) -> str | None:
    if isinstance(value, str) and _SHA256.fullmatch(value):
        return value
    return None

