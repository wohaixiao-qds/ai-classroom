"""发布前强制验收:结构/原文定位/最终正文语义,失败保留草稿与报告。"""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.core.artifacts import atomic_json, course_path, file_hash
from app.core.call_budget import budgeted
from app.core.config import settings
from app.core.deadline import remaining_seconds
from app.core.job_store import material_hash
from app.core.llm import effective_model
from app.core.trace import digest
from app.services.csl_validator import validate_course
from app.services.evidence import course_evidence_report, material_evidence, resolve_plan_evidence
from app.services.evidence_review import (
    _plan_issues_valid,
    _review_prompt,
    plan_review_policy_binding,
    review_claims,
)
from app.services.harness_reports import (
    build_gate_report,
    build_semantic_review_record,
    build_stage_admission_report,
    persist_stage_admission_report,
    required_gate_codes,
    verify_gate_report,
    verify_semantic_review_record,
    verify_stage_admission_report,
)


class PublicationBlocked(RuntimeError):
    pass


def compile_goal_check(check: Any) -> dict[str, Any]:
    if not isinstance(check, dict) or set(check) - {"question", "pass_rule", "checks"}:
        raise ValueError("goal_check须为题目/判分或逐项目标考核")
    if "checks" not in check:
        if not all(isinstance(check.get(key), str) and check[key].strip()
                   for key in ("question", "pass_rule")):
            raise ValueError("goal_check必须含非空question与pass_rule")
        return copy.deepcopy(check)
    checks = check["checks"]
    if (not isinstance(checks, list) or not 1 <= len(checks) <= 8
            or any(not isinstance(item, dict)
                   or set(item) != {"operation", "question", "pass_rule"}
                   or any(not isinstance(value, str) or not value.strip()
                          for value in item.values()) for item in checks)):
        raise ValueError("checks须为1~8项operation/question/pass_rule,每项均为非空字符串")
    if len({item["operation"].strip() for item in checks}) != len(checks):
        raise ValueError("目标操作不得重复")
    question = "逐项完成以下应用任务：\n" + "\n".join(
        f"{index}. {item['question']}" for index, item in enumerate(checks, 1))
    rule = "以下各项必须全部满足,缺任一项均不通过：\n" + "\n".join(
        f"{index}. 【{item['operation']}】{item['pass_rule']}"
        for index, item in enumerate(checks, 1))
    if any(key in check and check[key] != value
           for key, value in (("question", question), ("pass_rule", rule))):
        raise ValueError("题目和判分由checks逐项组装,不得另写较宽松的通过条件")
    return {"checks": copy.deepcopy(checks), "question": question, "pass_rule": rule}


def _verify_material_gaps(
    issues: list[dict[str, Any]], material: dict[str, Any], learning_goal: str,
    previous: dict[str, Any] | None, checkpoint: Any, deadline: float | None,
) -> dict[str, Any] | None:
    missing = [item for item in issues if item["failure_type"] == "missing_evidence"]
    if not missing:
        return None
    evidence = [{key: item[key] for key in
                 ("id", "source_id", "quote", "context", "source_hash")}
                for item in material_evidence(material)]
    claims = [{"id": f"gap:{index}", "learning_goal": learning_goal,
               "issue": item, "evidence": evidence}
              for index, item in enumerate(missing)]
    checked = review_claims(claims, course_mode=True, review_scope="material_gap",
                            previous=(previous or {}).get("material_gap_review"),
                            checkpoint=checkpoint, deadline=deadline)
    checked_items = checked.get("items", [])
    for claim, issue in zip(claims, missing, strict=True):
        matches = [item for item in checked_items if item.get("id") == claim["id"]]
        result = matches[0] if len(matches) == 1 else {}
        from app.services.evidence_review import _material_gap_errors

        valid = not _material_gap_errors(result, claim)
        verdict = str(result.get("verdict")) if valid else "unreviewed"
        issue["gap_verification"] = {
            "status": {"supported": "evidence_available", "unsupported": "missing"}.get(
                verdict, "unverified"),
            "material_hash": material_hash(material), "input_hash": digest(claim),
            "checked_evidence_ids": [item["id"] for item in evidence],
            "candidate_evidence_ids": result.get("evidence_ids", []) if valid else [],
            "required_goal_quote": result.get("required_goal_quote", "") if valid else "",
            "reason": result.get("reason", "缺证复核未完成"),
        }
        issue["failure_type"] = {"supported": "evidence_unsupported",
                                 "unsupported": "missing_evidence"}.get(
                                     verdict, "review_unavailable")
        issue["reason"] += ";冻结材料复核:" + str(issue["gap_verification"]["reason"])
        if verdict == "supported":
            issue["action"] += ";把复核候选ID分配给本节,保持原目标,修订后重新审查"
    return checked


def content_hash(course: dict[str, Any]) -> str:
    payload = copy.deepcopy(course)
    payload.setdefault("meta", {}).pop("publication_review", None)
    return digest(payload)


def report_path(course_id: str) -> Path:
    return course_path(settings.data_dir / "publication", course_id, ".json")


def _contract(course_id: str) -> dict[str, Any]:
    path = course_path(settings.data_dir / "research", course_id, ".plan.json")
    if not path.exists():
        return {}
    saved = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(saved, dict) or saved.get("course_id") != course_id
            or not isinstance(saved.get("sections"), list)
            or any(not isinstance(section, dict) or not isinstance(section.get("id"), str)
                   or ("evidence_ids" in section and (
                       not isinstance(section["evidence_ids"], list)
                       or any(not isinstance(eid, str) for eid in section["evidence_ids"])
                       or len(section["evidence_ids"]) != len(set(section["evidence_ids"]))))
                   for section in saved["sections"])):
        raise ValueError("课程规划损坏,不能沿用审查")
    for section in saved["sections"]:
        if section.get("goal_check") is not None:
            compile_goal_check(section["goal_check"])
    return {"sections": saved["sections"], "learning_goal": saved.get("learning_goal", ""),
            **({"material_hash": saved["material_hash"]} if saved.get("material_hash") else {})}


def _contract_evidence_errors(
    contract: dict[str, Any], material: dict[str, Any], sections: list[dict[str, Any]],
) -> list[str]:
    if contract.get("material_hash") and contract["material_hash"] != material_hash(material):
        return ["冻结材料已变化,不得跨材料沿用规划证据ID与审查结论"]
    planned = [item for item in contract.get("sections", []) if "evidence_ids" in item]
    if not planned:
        return []
    try:
        resolved, issues = resolve_plan_evidence(planned, material)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [f"规划证据重验失败:{type(exc).__name__}"]
    errors = [f"{item['id']} [{item['failure_type']}] {item['reason']}" for item in issues]
    if errors:
        return errors
    for item in resolved:
        actual = next((section for section in sections if section.get("id") == item["id"]), None)
        if actual is not None:
            refs = {eid for block in actual.get("blocks", [])
                    for eid in block.get("evidence_ids", [])}
            unassigned = sorted(refs - set(item.get("evidence_ids", [])))
            if unassigned:
                errors.append(f"{item['id']}:evidence_not_assigned 引用了未分配证据:{unassigned}")
    return errors


def _save_review(path: Path, value: dict[str, Any]) -> None:
    from app.core.job_progress import ensure_job_active

    ensure_job_active()
    atomic_json(path, value, before_commit=ensure_job_active)


def _plan_admission_report(
    *,
    sections: list[dict[str, Any]],
    material: dict[str, Any],
    learning_goal: str,
    baseline: list[dict[str, Any]] | None,
    assignment_issues: list[dict[str, Any]],
    schema_errors: list[str],
    structure_errors: list[str],
    claims: list[dict[str, Any]],
    review: dict[str, Any] | None,
    deadline_supplied: bool = False,
    deadline_expired: bool = False,
    persist: bool = True,
) -> tuple[dict[str, Any], str]:
    candidate_hash = digest({"sections": sections, "learning_goal": learning_goal})
    context_hash = digest({"learning_goal": learning_goal, "baseline": baseline})
    frozen_material_hash = material_hash(material)
    try:
        evidence = material_evidence(material)
        material_errors: list[str] = [] if (
            material.get("evidence_version") == 1 and evidence
        ) else ["material_evidence_unverified"]
    except (OSError, ValueError, TypeError, KeyError):
        evidence = []
        material_errors = ["material_evidence_invalid"]
    material_payload = {
        "material_hash": frozen_material_hash,
        "evidence_version": material.get("evidence_version"),
        "evidence_hashes": [digest(item) for item in evidence],
    }
    records = [
        {
            "id": "material_binding",
            "code": "planning.material_binding",
            "input_hash": digest(material_payload),
            "result": "blocked" if material_errors else "passed",
            "blocking_reason": "planning.material_binding.blocked" if material_errors else None,
        },
        {
            "id": "evidence_assignment",
            "code": "planning.evidence_assignment",
            "input_hash": digest({
                "candidate_hash": candidate_hash,
                "material_hash": frozen_material_hash,
                "issues": [item.get("failure_type") for item in assignment_issues],
            }),
            "result": "blocked" if assignment_issues else "passed",
            "blocking_reason": "planning.evidence_assignment.blocked"
            if assignment_issues else None,
        },
        {
            "id": "goal_check_schema",
            "code": "planning.goal_check_schema",
            "input_hash": digest({"candidate_hash": candidate_hash,
                                  "learning_goal_hash": digest(learning_goal),
                                  "errors": len(schema_errors)}),
            "result": "blocked" if schema_errors else "passed",
            "blocking_reason": "planning.goal_check_schema.blocked" if schema_errors else None,
        },
        {
            "id": "plan_structure",
            "code": "planning.plan_structure",
            "input_hash": digest({"candidate_hash": candidate_hash,
                                  "errors": len(structure_errors)}),
            "result": "blocked" if structure_errors else "passed",
            "blocking_reason": "planning.plan_structure.blocked" if structure_errors else None,
        },
        {
            "id": "deadline",
            "code": "planning.deadline",
            "input_hash": digest({
                "deadline_supplied": deadline_supplied,
                "expired": deadline_expired,
                "policy": "planning-deadline:v1",
            }),
            "result": "blocked" if deadline_expired else "passed",
            "blocking_reason": "planning.deadline.blocked" if deadline_expired else None,
        },
    ]
    review_value = review if isinstance(review, dict) else {}
    normalized = _normalize_model_review(review_value, claims)[0] if claims else {"items": []}
    semantic_status = (
        "passed" if not (assignment_issues or schema_errors or structure_errors
                         or material_errors)
        and claims and len(normalized["items"]) == len(claims)
        and all(item.get("verdict") == "supported" for item in normalized["items"])
        and not review_value.get("error") else
        "not_run" if review_value.get("deadline_exhausted") else
        "blocked" if claims or review_value else "not_run"
    )
    report = build_stage_admission_report(
        stage="planning",
        candidate_hash=candidate_hash,
        context_hash=context_hash,
        material_hash=frozen_material_hash,
        gates=records,
        review_status=semantic_status,
        claims=claims,
        review=review_value,
    )
    if not verify_stage_admission_report(
        report,
        stage="planning",
        candidate_hash=candidate_hash,
        context_hash=context_hash,
        material_hash=frozen_material_hash,
        require_passed=report["admission_status"] == "passed",
    ):
        raise ValueError("planning stage report failed its own integrity check")
    path = (persist_stage_admission_report(settings.data_dir / "research", report)
            if persist else str(settings.data_dir / "research" / "harness-reports"
                                / f"planning-{report['report_hash']}.json"))
    return report, path


def _section_claims(
    course: dict[str, Any], section: dict[str, Any], original: dict[str, dict[str, Any]],
    *, planned: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if planned is None:
        planned = next((item for item in _contract(str(course["id"])).get(
            "sections", []) if item.get("id") == section["id"]), {})
    refs = set(planned["evidence_ids"]) if "evidence_ids" in planned else {
        eid for block in section.get("blocks", []) for eid in block.get("evidence_ids", [])}
    context = {
        "heading": section.get("heading", ""),
        "goal": planned.get("goal") or (planned.get("goal_check") or {}).get("question")
        or section.get("heading", ""),
        "goal_check": planned.get("goal_check"),
        "evidence": [{key: original[eid][key] for key in
                      ("id", "source_id", "quote", "context", "source_hash")}
                     for eid in sorted(refs) if eid in original],
    }
    blocks = course_evidence_report({"meta": course.get("meta", {}), "sections": [section]},
                                    check_model_support=False)["blocks"]
    return [{"id": block["id"], "text": block["text"],
             "exemplary": bool(block.get("exemplary")), "section": context} for block in blocks]


def _planning_claims(
    sections: list[dict[str, Any]],
    material: dict[str, Any],
    learning_goal: str,
    baseline: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Build the exact claims submitted by review_plan for a resolved plan."""
    original = {item["id"]: item for item in material_evidence(material)}
    source_by_id = {
        source.get("id"): source for source in material.get("sources", [])
        if isinstance(source, dict) and source.get("id") is not None
    }

    def bound_evidence(section: dict[str, Any]) -> list[dict[str, Any]]:
        """Send source identity beside, but separately from, quoted evidence."""
        bound: list[dict[str, Any]] = []
        for eid in section["evidence_ids"]:
            item = original.get(eid)
            if item is None:
                continue
            source = source_by_id.get(item.get("source_id"), {})
            bound.append({
                **{key: item[key] for key in
                   ("id", "source_id", "quote", "context", "source_hash")},
                "source": {
                    "id": source.get("id"),
                    "url": source.get("url"),
                    "title": source.get("title"),
                },
            })
        return bound

    claims: list[dict[str, Any]] = []
    for section in sections:
        if not section.get("goal_check") and not section.get("complexity"):
            continue
        evidence = bound_evidence(section)
        original_check = next(
            (item.get("goal_check") for item in baseline or []
             if item.get("id") == section["id"]),
            None,
        )
        if original_check == section.get("goal_check"):
            original_check = None
        claims.append({
            "id": f"{section['id']}:plan",
            "claim_id": f"{section['id']}:plan",
            "section_id": section["id"],
            "allowed_section_ids": [section["id"]],
            "text": json.dumps({
                "goal": section.get("goal", section["heading"]),
                "has_quiz": section.get("has_quiz", False),
                "goal_check": section.get("goal_check"),
                "complexity": section.get("complexity"),
                "complexity_reason": section.get("complexity_reason"),
            }, ensure_ascii=False),
            "section": {"section_id": section["id"], "evidence": evidence,
                        "evidence_ids": section["evidence_ids"]},
            "exemplary": False,
        })
        if original_check is not None:
            claims.append({
                "id": f"{section['id']}:revision",
                "claim_id": f"{section['id']}:revision",
                "section_id": section["id"],
                "allowed_section_ids": [section["id"]],
                "text": json.dumps({
                    "goal": section.get("goal", section["heading"]),
                    "goal_check": section.get("goal_check"),
                    "baseline_goal_check": original_check,
                }, ensure_ascii=False),
                "section": {"evidence": evidence,
                            "evidence_ids": section["evidence_ids"]},
                "exemplary": False,
            })
    if learning_goal:
        claims.append({
            "id": "plan:coverage",
            "claim_id": "plan:coverage",
            "allowed_section_ids": [section["id"] for section in sections],
            "baseline_sections": baseline,
            "learning_goal": learning_goal,
            "text": json.dumps(sections, ensure_ascii=False),
            "exemplary": False,
        })
    return claims


def review_plan(
    sections: list[dict[str, Any]], material: dict[str, Any], learning_goal: str,
    previous: dict[str, Any] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    *, audit_path: Path | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    audit_path = (audit_path or settings.data_dir / "research" / "plan-reviews"
                  / f"{uuid4().hex}.json")
    sections = copy.deepcopy(sections)
    audit: dict[str, Any] = {
        "version": 1, "status": "submitted", "material_hash": material_hash(material),
        "sections": copy.deepcopy(sections), "learning_goal": learning_goal,
        "baseline": baseline,
    }
    _save_review(audit_path, audit)
    structure_errors: list[str] = []
    schema_errors: list[str] = []
    if not sections:
        structure_errors.append("planning_empty_sections")
    identifiers = [section.get("id") for section in sections if isinstance(section, dict)]
    if (len(identifiers) != len(sections) or any(not isinstance(value, str) or not value.strip()
                                                for value in identifiers)
            or len(identifiers) != len(set(identifiers))):
        structure_errors.append("planning_section_ids_invalid")
    if any(not isinstance(section.get("heading"), str) or not section["heading"].strip()
           for section in sections if isinstance(section, dict)):
        structure_errors.append("planning_section_heading_invalid")
    try:
        sections, assignment_issues = resolve_plan_evidence(sections, material)
    except (OSError, ValueError, TypeError, KeyError):
        sections = copy.deepcopy(sections)
        assignment_issues = [{"failure_type": "material_binding",
                              "reason": "material evidence could not be verified"}]
    for section in sections:
        if section.get("goal_check") is not None:
            try:
                section["goal_check"] = compile_goal_check(section["goal_check"])
            except ValueError:
                schema_errors.append(f"{section.get('id', 'unknown')}:goal_check_invalid")
    if learning_goal and not any(section.get("goal_check") for section in sections):
        schema_errors.append("planning_goal_check_missing")
    deadline_expired = remaining_seconds(deadline) <= 0
    if assignment_issues or schema_errors or structure_errors:
        errors = [f"{item['id']} [{item['failure_type']}] {item['reason']}"
                  for item in assignment_issues if "id" in item]
        if assignment_issues and not errors:
            errors.append("规划证据或材料绑定未通过确定性核验")
        errors.extend(schema_errors)
        errors.extend(structure_errors)
        if deadline_expired:
            errors.append("规划审查期限已到,保留候选并停止准入")
        stage_report, stage_report_path = _plan_admission_report(
            sections=sections, material=material, learning_goal=learning_goal,
            baseline=baseline, assignment_issues=assignment_issues,
            schema_errors=schema_errors, structure_errors=structure_errors,
            claims=[], review=None,
            deadline_supplied=deadline is not None,
            deadline_expired=deadline_expired,
        )
        audit.update(status="rejected", errors=errors, issues=assignment_issues,
                     stage_admission_report=stage_report,
                     stage_admission_report_path=stage_report_path)
        _save_review(audit_path, audit)
        failure_type = ("deadline_exhausted" if deadline_expired else
                        "evidence_assignment" if assignment_issues else
                        "plan_schema" if schema_errors else "plan_structure")
        return {"errors": errors, "review": {}, "failure_type": failure_type,
                "issues": assignment_issues, "audit_path": str(audit_path),
                "stage_report": stage_report, "stage_report_path": stage_report_path}
    claims = _planning_claims(sections, material, learning_goal, baseline)
    audit.update(status="reviewing", resolved_sections=sections, claims=claims,
                 input_hash=digest(claims))
    _save_review(audit_path, audit)

    if remaining_seconds(deadline) <= 0:
        errors = ["规划审查期限已到,保留候选并停止准入"]
        raw = {"items": [], "deadline_exhausted": True}
        stage_report, stage_report_path = _plan_admission_report(
            sections=sections, material=material, learning_goal=learning_goal,
            baseline=baseline, assignment_issues=[], schema_errors=[],
            structure_errors=structure_errors, claims=claims, review=raw,
            deadline_supplied=deadline is not None, deadline_expired=True,
        )
        audit.update(status="rejected", review=raw, errors=errors, issues=[],
                     stage_admission_report=stage_report,
                     stage_admission_report_path=stage_report_path)
        _save_review(audit_path, audit)
        return {"errors": errors, "review": raw, "issues": [],
                "audit_path": str(audit_path), "stage_report": stage_report,
                "stage_report_path": stage_report_path,
                "failure_type": "deadline_exhausted"}

    def checkpoint(value: dict[str, Any]) -> None:
        audit["review"] = value
        _save_review(audit_path, audit)

    try:
        raw = review_claims(claims, course_mode=True, review_scope="plan", previous=previous,
                            checkpoint=checkpoint, deadline=deadline) if claims else {"items": []}
    except Exception as exc:
        raw = {"items": [], "error": type(exc).__name__}
    if not isinstance(raw, dict):
        raw = {"items": [], "error": "invalid_review"}
    claim_by_id = {claim["id"]: claim for claim in claims}
    raw_items_value = raw.get("items")
    raw_items_list = raw_items_value if isinstance(raw_items_value, list) else []
    for item in raw_items_list:
        if (isinstance(item, dict) and item.get("id") in claim_by_id
                and item.get("verdict") != "unreviewed"
                and not _plan_issues_valid(item, claim_by_id[item["id"]])):
            item.update(verdict="unreviewed", reason="规划审查缺少有效的结构化问题定位")
    review, _ = _normalize_model_review(raw, claims)
    errors = [f"{item['id']} [{item['verdict']}] {item['reason']}" for item in review["items"]
              if item["verdict"] != "supported"]
    raw_items = {item.get("id"): item for item in raw_items_list if isinstance(item, dict)}
    issues = []
    for item in review["items"]:
        if item["verdict"] == "supported":
            continue
        problems = raw_items.get(item["id"], {}).get("issues", [])
        if item["verdict"] == "unreviewed" or not problems:
            issues.append({**item, "failure_type": "review_unavailable",
                           "action": "审查未完成,保留候选与缺口,不得当作内容通过"})
        else:
            issues.extend({**item, **problem, "failure_type": problem["issue_type"],
                           "action": problem["action"] + ";不得删减整课目标或重置额度"}
                          for problem in problems)
    def gap_checkpoint(value: dict[str, Any]) -> None:
        audit["material_gap_review"] = value
        _save_review(audit_path, audit)

    gap_review = _verify_material_gaps(issues, material, learning_goal, previous,
                                      gap_checkpoint, deadline)
    if gap_review is not None:
        raw["material_gap_review"] = gap_review
        for key in ("budget_exhausted", "deadline_exhausted"):
            if gap_review.get(key):
                raw[key] = True
    deadline_expired = remaining_seconds(deadline) <= 0
    if deadline_expired:
        errors.append("规划审查期限已到,保留候选并停止准入")
    stage_report, stage_report_path = _plan_admission_report(
        sections=sections, material=material, learning_goal=learning_goal,
        baseline=baseline, assignment_issues=[], schema_errors=[],
        structure_errors=structure_errors, claims=claims, review=raw,
        deadline_supplied=deadline is not None,
        deadline_expired=deadline_expired,
    )
    if stage_report["admission_status"] != "passed" and not errors:
        errors.append("规划语义审查报告未满足当前准入要求")
    audit.update(status="rejected" if errors else "review_passed", review=raw,
                 errors=errors, issues=issues, stage_admission_report=stage_report,
                 stage_admission_report_path=stage_report_path,
                 deadline_supplied=deadline is not None,
                 deadline_expired=deadline_expired)
    _save_review(audit_path, audit)
    return {"errors": errors, "review": raw,
            "issues": issues, "audit_path": str(audit_path),
            "stage_report": stage_report, "stage_report_path": stage_report_path,
            "failure_type": "deadline_exhausted" if (deadline_expired
                            or raw.get("deadline_exhausted")) else
                            "budget_exhausted" if raw.get("budget_exhausted") else
                            "review_unavailable" if any(item["verdict"] == "unreviewed"
                            for item in review["items"]) or any(
                                issue["failure_type"] == "review_unavailable"
                                for issue in issues) else "plan_review"}


def verify_plan_review_audit(
    audit_path: str | Path,
    *,
    sections: list[dict[str, Any]],
    material: dict[str, Any],
    learning_goal: str,
    baseline: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Rebuild H4 planning admission from the local review audit before H5 accepts it."""
    from app.services.harness_reports import verify_stage_admission_report

    data_root = Path(settings.data_dir).absolute()
    root = data_root / "research" / "plan-reviews"
    path = Path(audit_path).absolute()
    parent = root
    while True:
        if parent.is_symlink():
            raise ValueError("planning review audit cannot traverse a symbolic link")
        if parent == data_root:
            break
        parent = parent.parent
    if path.is_symlink():
        raise ValueError("planning review audit cannot traverse a symbolic link")
    try:
        resolved_root = root.resolve(strict=True)
        if path.parent not in (root, resolved_root):
            raise ValueError("planning review audit is outside its isolated review directory")
        resolved_path = path.resolve(strict=True)
        if resolved_path.parent != resolved_root:
            raise ValueError("planning review audit is outside its isolated review directory")
        audit = json.loads(resolved_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("planning review audit is unreadable") from error
    if not isinstance(audit, dict):
        raise ValueError("planning review audit has an invalid shape")
    if (
        audit.get("version") != 1
        or audit.get("status") != "review_passed"
        or audit.get("errors") != []
        or audit.get("issues") != []
        or audit.get("material_hash") != material_hash(material)
        or audit.get("learning_goal") != learning_goal
        or audit.get("baseline") != baseline
        or audit.get("resolved_sections") != sections
        or audit.get("deadline_expired") is not False
        or type(audit.get("deadline_supplied")) is not bool
    ):
        raise ValueError("planning review audit does not describe this accepted candidate")

    submitted = audit.get("sections")
    if not isinstance(submitted, list):
        raise ValueError("planning review audit is missing its submitted sections")
    resolved, assignment_issues = resolve_plan_evidence(submitted, material)
    if assignment_issues or resolved != sections:
        raise ValueError("planning candidate no longer passes its evidence-assignment Gate")

    structure_errors: list[str] = []
    identifiers = [item.get("id") for item in sections if isinstance(item, dict)]
    if not sections:
        structure_errors.append("planning_empty_sections")
    if (len(identifiers) != len(sections)
            or any(not isinstance(value, str) or not value.strip() for value in identifiers)
            or len(identifiers) != len(set(identifiers))):
        structure_errors.append("planning_section_ids_invalid")
    if any(not isinstance(item.get("heading"), str) or not item["heading"].strip()
           for item in sections if isinstance(item, dict)):
        structure_errors.append("planning_section_heading_invalid")
    schema_errors: list[str] = []
    for section in sections:
        if section.get("goal_check") is not None:
            try:
                if compile_goal_check(section["goal_check"]) != section["goal_check"]:
                    schema_errors.append(f"{section.get('id', 'unknown')}:goal_check_invalid")
            except ValueError:
                schema_errors.append(f"{section.get('id', 'unknown')}:goal_check_invalid")
    if learning_goal and not any(section.get("goal_check") for section in sections):
        schema_errors.append("planning_goal_check_missing")
    if structure_errors or schema_errors:
        raise ValueError("planning candidate no longer passes its structure/schema Gate")

    claims = _planning_claims(sections, material, learning_goal, baseline)
    if audit.get("claims") != claims:
        raise ValueError("planning review audit claims do not match the candidate and evidence")
    review = audit.get("review")
    normalized, diagnostics = _normalize_model_review(review, claims)
    policy = plan_review_policy_binding()
    if (
        not isinstance(review, dict)
        or review.get("input_hash") != digest(claims)
        or any(review.get(key) != value for key, value in policy.items())
        or diagnostics
        or review.get("error")
        or any(item.get("verdict") != "supported" for item in normalized["items"])
    ):
        raise ValueError("planning review audit lacks a complete supported semantic review")
    claims_by_id = {claim["id"]: claim for claim in claims}
    if any(not _plan_issues_valid(item, claims_by_id[item["id"]])
           for item in review["items"]):
        raise ValueError("planning review audit contains invalid field-level issues")

    report, report_file = _plan_admission_report(
        sections=sections,
        material=material,
        learning_goal=learning_goal,
        baseline=baseline,
        assignment_issues=[],
        schema_errors=[],
        structure_errors=[],
        claims=claims,
        review=review,
        deadline_supplied=audit["deadline_supplied"],
        deadline_expired=False,
        persist=False,
    )
    if (
        audit.get("stage_admission_report") != report
        or audit.get("stage_admission_report_path") != report_file
        or not verify_stage_admission_report(
            report,
            stage="planning",
            candidate_hash=digest({"sections": sections, "learning_goal": learning_goal}),
            context_hash=digest({"learning_goal": learning_goal, "baseline": baseline}),
            material_hash=material_hash(material),
            require_passed=True,
        )
    ):
        raise ValueError("planning review audit report does not reproduce from its inputs")
    report_path = Path(report_file).absolute()
    parent = report_path
    while True:
        if parent.is_symlink():
            raise ValueError("planning admission report cannot traverse a symbolic link")
        if parent == data_root:
            break
        parent = parent.parent
    try:
        persisted = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("persisted planning admission report is unreadable") from error
    if persisted != report:
        raise ValueError("persisted planning admission report differs from the audit")
    return report


def _isolated_publication_path(path: Path) -> Path:
    root = Path(settings.data_dir).absolute()
    path = path.absolute()
    if path.suffix != ".json" or root not in path.parents:
        raise PublicationBlocked("isolated publication report must remain in the data directory")
    current = path
    while True:
        if current.is_symlink():
            raise PublicationBlocked("isolated publication paths cannot traverse symbolic links")
        if current == root:
            break
        current = current.parent
    if not path.resolve().is_relative_to(root.resolve()):
        raise PublicationBlocked("isolated publication report escapes the data directory")
    return path


def _frozen_publication_contract(value: dict[str, Any]) -> dict[str, Any]:
    contract = copy.deepcopy(value)
    sections = contract.get("sections")
    if (set(contract) - {"sections", "learning_goal", "material_hash"}
            or not isinstance(sections, list) or not 3 <= len(sections) <= 9
            or not isinstance(contract.get("learning_goal"), str)):
        raise PublicationBlocked("invalid frozen publication contract")
    identifiers = [section.get("id") for section in sections if isinstance(section, dict)]
    if (len(identifiers) != len(sections)
            or any(not isinstance(value, str) or not value.strip() for value in identifiers)
            or len(set(identifiers)) != len(identifiers)):
        raise PublicationBlocked("invalid frozen publication section identities")
    for section in sections:
        if (not isinstance(section.get("heading"), str) or not section["heading"].strip()
                or type(section.get("has_quiz")) is not bool
                or not isinstance(section.get("evidence_ids"), list)):
            raise PublicationBlocked("frozen publication plan requires explicit section fields")
        if section.get("goal_check") is not None:
            if compile_goal_check(section["goal_check"]) != section["goal_check"]:
                raise PublicationBlocked("invalid frozen publication goal check")
    return contract


def _publication_summary(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": report["status"], "program_status": report["program_status"],
        "model_review_status": report["model_review_status"],
        "content_hash": report["content_hash"], "report_hash": digest(report),
        "reviewed_at": report["reviewed_at"],
        "reviewer": report.get("model_review", {}).get("reviewer", "未完成"),
    }


def assert_publishable(
    course: dict[str, Any], *, material: dict[str, Any] | None = None,
    frozen_contract: dict[str, Any] | None = None, isolated_report_path: Path | None = None,
    before_commit: Callable[[], None] | None = None,
) -> None:
    """机械核验结构、版本和模型支撑结论;通过不等于独立人工核验。"""
    isolated = frozen_contract is not None or isolated_report_path is not None
    if isolated and (frozen_contract is None or isolated_report_path is None or material is None):
        raise PublicationBlocked("isolated publication requires frozen plan, material and report")
    if before_commit is not None:
        before_commit()
    path = (_isolated_publication_path(isolated_report_path)
            if isolated_report_path is not None else report_path(str(course["id"])))
    try:
        report_raw = path.read_bytes()
        report = json.loads(report_raw)
    except (OSError, ValueError) as exc:
        raise PublicationBlocked("发布被拦截:缺少有效的最终课件审查报告") from exc
    if not isinstance(report, dict):
        raise PublicationBlocked("发布被拦截:最终课件审查报告格式无效")
    try:
        contract = (_frozen_publication_contract(frozen_contract)
                    if frozen_contract is not None else _contract(str(course["id"])))
        contract_hash = digest(contract)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise PublicationBlocked("发布被拦截:课程规划损坏,不能沿用审查") from exc
    summary = course.get("meta", {}).get("publication_review") or {}
    try:
        candidate_hash = content_hash(course)
        structure = validate_course(course, check_model_support=False)
        evidence = course_evidence_report(course, check_model_support=False)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise PublicationBlocked("发布被拦截:课件或证据校验输入已损坏") from exc
    # 老报告没有新字段时不能兼容放行：旧的 model_reviewed 只说明模型曾经
    # 返回过结论，没有留下当前门禁所需的程序检查、快照与绑定指纹。
    program_status = report.get("program_status")
    checks = report.get("program_checks")
    required_codes = required_gate_codes("publication")
    checks_passed = isinstance(checks, list) and bool(checks) and all(
        isinstance(check, dict) and check.get("status") == "passed"
        and check.get("result") == "passed"
        and isinstance(check.get("input_hash"), str)
        and len(check["input_hash"]) == 64 for check in checks
    ) and len({check.get("code") for check in checks if isinstance(check, dict)}) == len(checks) \
        and {check.get("code") for check in checks if isinstance(check, dict)} == required_codes
    items = [i for i in report.get("items", []) if isinstance(i, dict)]
    block_ids = {b["id"] for b in evidence["blocks"]}
    exemplary_ids = {b["id"] for b in evidence["blocks"] if b.get("exemplary")}
    semantic_record = report.get("semantic_review_record")
    reviews = {
        "blocks": report.get("model_review", {}) if isinstance(report.get("model_review"), dict)
        else {},
        "goals": report.get("goal_review", {}) if isinstance(report.get("goal_review"), dict)
        else {},
    }
    # An explicit review goal can also come from a legacy caller without a saved plan.
    # Verify that extra scope as well as the plan's mandatory scope; removing review
    # data must not silently turn a recorded goal review into a block-only review.
    recorded_scopes = (semantic_record.get("required_scopes", [])
                       if isinstance(semantic_record, dict) else [])
    requires_goals = (bool(contract.get("learning_goal")) or bool(reviews["goals"])
                      or isinstance(recorded_scopes, list) and "goals" in recorded_scopes)
    required_scopes = ["blocks"] + (["goals"] if requires_goals else [])
    gate_valid = verify_gate_report(
        report.get("gate_report"), candidate_hash=candidate_hash,
        contract_hash=contract_hash, require_all_passed=True,
    )
    gate_report_value = report.get("gate_report")
    gate_values = gate_report_value.get("gates", []) if isinstance(gate_report_value, dict) else []
    checks_by_code = {check.get("code"): check for check in checks or []
                      if isinstance(check, dict)}
    gates_by_code = {gate.get("code"): gate for gate in gate_values
                     if isinstance(gate, dict)}
    gate_checks_match = (
        set(checks_by_code) == required_codes
        and set(gates_by_code) == required_codes
        and all(all(gates_by_code[code].get(key) == checks_by_code[code].get(key)
                    for key in ("id", "code", "input_hash", "result", "blocking_reason"))
                for code in required_codes)
    )
    semantic_valid = verify_semantic_review_record(
        semantic_record,
        candidate_hash=candidate_hash,
        contract_hash=contract_hash,
        material_hash=report.get("material_hash", ""),
        required_scopes=required_scopes,
        claim_hashes=report.get("semantic_claim_hashes", {}),
        reviews=reviews,
        block_items=items,
        goal_items=(reviews["goals"].get("items", [])
                    if isinstance(reviews["goals"].get("items"), list) else []),
        expected_model_policy=str(effective_model(settings.evidence_review_model)),
    )
    immutable_report = False
    if isinstance(report, dict):
        history = path.with_name(f"{course['id']}-{digest(report)[:12]}.json")
        try:
            if isolated:
                _isolated_publication_path(history)
            historical_report = json.loads(history.read_text(encoding="utf-8"))
            immutable_report = digest(historical_report) == digest(report)
        except (OSError, ValueError, TypeError):
            immutable_report = False
    goal_items = reviews["goals"].get("items", [])
    expected_goal_ids = {"course:goals"} if "goals" in required_scopes else set()
    goal_ids = [item.get("id") for item in goal_items if isinstance(item, dict)] \
        if isinstance(goal_items, list) else []
    goals_complete = (
        len(goal_ids) == len(expected_goal_ids)
        and set(goal_ids) == expected_goal_ids
        and all(item.get("verdict") == "supported" for item in goal_items
                if isinstance(item, dict))
    )
    if (
        report.get("version") != 3
        or program_status != "passed"
        or not checks_passed
        or not gate_valid
        or not gate_checks_match
        or not semantic_valid
        or not immutable_report
        or structure.get("errors")
        or report.get("contract_hash") != contract_hash
        or evidence.get("errors")
        or report.get("content_hash") != candidate_hash
        or summary.get("report_hash") != digest(report)
        or report.get("publication_status", "allowed") != "allowed"
        or report.get("model_review_status") != "completed"
        or report.get("semantic_review_status") != "passed"
        or reviews["blocks"].get("items") != items
        or not items
        or {i.get("id") for i in items} != block_ids
        or len(items) != len(block_ids)
        or any(i.get("verdict") not in ("supported", "not_applicable") for i in items)
        or any(i.get("verdict") == "not_applicable" and i.get("id") not in exemplary_ids
               for i in items)
        or not goals_complete
    ):
        raise PublicationBlocked(
            "发布被拦截:程序核验未通过、报告已失效或存在未获原文支撑的内容,请查看依据报告"
        )
    if isolated:
        assert material is not None
        context = report.get("review_context")
        if (not isinstance(context, dict) or context.get("schema_version") != 1
                or type(context.get("deadline_supplied")) is not bool
                or context.get("deadline_expired") is not False):
            raise PublicationBlocked("isolated publication has no valid review context")
        rebuilt = _review_course_core(
            copy.deepcopy(course), material, learning_goal=contract["learning_goal"],
            frozen_contract=contract, isolated_report_path=path, before_commit=before_commit,
            allow_model=False, persist=False, reviewed_at=report.get("reviewed_at"),
            deadline_supplied=context["deadline_supplied"])
        if rebuilt != report:
            raise PublicationBlocked("publication report does not reproduce from frozen inputs")
        try:
            current_report_raw = path.read_bytes()
        except OSError as exc:
            raise PublicationBlocked(
                "publication report became unreadable during verification") from exc
        if current_report_raw != report_raw:
            raise PublicationBlocked("publication report changed during verification")
    if before_commit is not None:
        before_commit()


def is_review_draft(course: dict[str, Any]) -> bool:
    """新课从建骨架起即为草稿;历史未审课保留兼容展示。"""
    meta = course.get("meta") or {}
    if not meta.get("publication_required") and not meta.get("publication_review"):
        return False
    try:
        assert_publishable(course)
    except (PublicationBlocked, ValueError, TypeError, KeyError):
        if _legacy_review_remains_current(course):
            return False
        return True
    return False


def _legacy_review_remains_current(course: dict[str, Any]) -> bool:
    """Keep valid v2 reviewed courses visible while v3 is required for new publishing."""
    try:
        meta = course.get("meta") or {}
        path = report_path(str(course["id"]))
        report = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            return False
        contract = _contract(str(course["id"]))
        checks = report.get("program_checks")
        items = report.get("items", [])
        evidence = course_evidence_report(course, check_model_support=False)
        structure = validate_course(course, check_model_support=False)
        expected_ids = {block["id"] for block in evidence["blocks"]}
        exemplary_ids = {block["id"] for block in evidence["blocks"] if block.get("exemplary")}
        summary = meta.get("publication_review") or {}
        return bool(
            isinstance(report, dict)
            and report.get("version") == 2
            and report.get("program_status") == "passed"
            and isinstance(checks, list) and bool(checks)
            and all(isinstance(check, dict) and check.get("status") == "passed"
                    for check in checks)
            and not structure.get("errors") and not evidence.get("errors")
            and report.get("contract_hash") == digest(contract)
            and report.get("content_hash") == content_hash(course)
            and summary.get("report_hash") == digest(report)
            and report.get("publication_status") == "allowed"
            and isinstance(items, list) and bool(items)
            and {item.get("id") for item in items if isinstance(item, dict)} == expected_ids
            and len(items) == len(expected_ids)
            and all(isinstance(item, dict)
                    and item.get("verdict") in {"supported", "not_applicable"}
                    and (item.get("verdict") != "not_applicable"
                         or item.get("id") in exemplary_ids)
                    for item in items)
        )
    except (KeyError, OSError, TypeError, ValueError):
        return False


def _normalize_model_review(
    value: object, claims: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    """把模型输出整理成诊断记录；模型格式和结论不参与程序门禁。"""
    diagnostics: list[str] = []
    raw = value if isinstance(value, dict) else {}
    if not isinstance(value, dict):
        diagnostics.append("模型语义审查未返回对象")
    raw_items = raw.get("items")
    if not isinstance(raw_items, list):
        raw_items = []
        if value:
            diagnostics.append("模型语义审查没有返回有效的逐块结果")

    expected = {str(claim["id"]) for claim in claims}
    accepted = {"supported", "partial", "unsupported", "uncertain", "not_applicable"}
    items_by_id: dict[str, dict[str, str]] = {}
    for item in raw_items:
        if not isinstance(item, dict):
            diagnostics.append("模型语义审查包含格式无效的结果项")
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or item_id not in expected:
            diagnostics.append("模型语义审查包含未知或无效的块 ID")
            continue
        if item_id in items_by_id:
            diagnostics.append(f"模型语义审查块 {item_id} 有重复结果")
            items_by_id.pop(item_id, None)
            continue
        verdict = item.get("verdict")
        reason = item.get("reason")
        if verdict not in accepted or not isinstance(reason, str) or not reason.strip():
            diagnostics.append(f"模型语义审查块 {item_id} 的结论或说明无效")
            continue
        items_by_id[item_id] = {
            "id": item_id,
            "verdict": verdict,
            "reason": reason.strip(),
        }
        for key in ("issue_type", "target_field"):
            if isinstance(item.get(key), str):
                items_by_id[item_id][key] = item[key]

    items = []
    for claim in claims:
        claim_id = str(claim["id"])
        items.append(items_by_id.get(claim_id, {
            "id": claim_id,
            "verdict": "unreviewed",
            "reason": "模型未提供有效的逐块意见",
        }))
    if len(items_by_id) != len(expected):
        diagnostics.append("模型语义审查结果不完整；程序门禁仍按可复核证据独立判断")

    normalized: dict[str, Any] = {
        "reviewer": str(raw.get("reviewer") or "未记录模型"),
        "items": items,
    }
    for key in ("input_hash", "prompt_hash", "usage", "attempts", "elapsed_s", "error"):
        if key in raw and isinstance(raw[key], (str, int, float, dict, list)):
            normalized[key] = raw[key]
    if isinstance(raw.get("error"), str) and raw["error"]:
        diagnostics.append(f"模型语义审查调用异常：{raw['error'][:200]}")
    for item in items:
        if item["verdict"] in {"partial", "unsupported", "uncertain", "unreviewed"}:
            diagnostics.append(f"{item['id']} · {item['verdict']}：{item['reason']}")
    return normalized, diagnostics


def review_section(
    course: dict[str, Any], section: dict[str, Any], material: dict[str, Any],
    *, learning_goal: str = "", feedback: dict[str, Any] | None = None,
    deadline: float | None = None,
) -> list[str]:
    """写节即审:单节逐块原文支撑,失败当场打回作者;通过则结论并入缓存供终审复用。

    claims 构造与 review_course 逐字段一致(块 id/text/exemplary + 同节证据上下文),
    终审按 claim 哈希直接复用写节结论,只重审改过的块。
    """
    if material.get("evidence_version") != 1:
        return ["原料未按 v1 证据格式保存(无可重验的原文快照);请重新调研生成材料"]
    evidence_report = course_evidence_report(
        {"meta": course.get("meta", {}), "sections": [section]}, check_model_support=False,
    )
    if evidence_report["errors"]:
        return list(evidence_report["errors"])
    try:
        original = {e["id"]: e for e in material_evidence(material)}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [f"原文证据重验失败:{type(exc).__name__}"]
    assignment_errors = _contract_evidence_errors(_contract(str(course["id"])), material, [section])
    if assignment_errors:
        if feedback is not None:
            feedback.update(failure_type="evidence_assignment", issues=[])
        return assignment_errors
    claims = _section_claims(course, section, original)
    checkpoint_path = report_path(str(course["id"])).with_suffix(".checkpoint.json")
    previous = None
    if checkpoint_path.exists():
        try:
            previous = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
    try:
        raw = review_claims(claims, course_mode=True, previous=previous, deadline=deadline)
    except Exception as exc:  # noqa: BLE001 审查服务不可用=该节不算过,打回重交
        if feedback is not None:
            feedback.update(failure_type="review_unavailable", issues=[])
        return [f"语义审查服务异常,请稍后重交该节:{type(exc).__name__}"]
    review, _diagnostics = _normalize_model_review(raw, claims)
    compatible = previous if previous and all(previous.get(key) == raw.get(key)
                     for key in ("reviewer", "prompt_hash")) else {}
    current_ids = {claim["id"] for claim in claims}
    merged = {
        **raw,
        "items": [item for item in (compatible or {}).get("items", [])
                  if item.get("id") not in current_ids] + review["items"],
        "claim_hashes": {**(compatible or {}).get("claim_hashes", {}),
                         **raw.get("claim_hashes", {})},
    }
    merged.pop("input_hash", None)
    _save_review(checkpoint_path, merged)
    exemplary_ids = {c["id"] for c in claims if c["exemplary"]}
    errors = []
    unresolved = []
    for item in review["items"]:
        if item["verdict"] == "not_applicable" and item["id"] not in exemplary_ids:
            errors.append(f"{item['id']} 未申报示例(exemplary=true)的块不能用不适用代替核对")
            continue
        if item["verdict"] == "unreviewed":
            # 审查服务重试后仍未出意见(疑似持续抖动):这不是内容错误,
            # 不能盲打回让作者改——明示服务原因,作者稍后重交同一节即可。
            unresolved.append(f"{item['id']} 审查服务未能给出意见(已自动重试),请稍后重交本节")
            continue
        if item["verdict"] not in ("supported", "not_applicable"):
            errors.append(f"{item['id']} [{item['verdict']}] {item['reason']}")
    if feedback is not None:
        check = next((part.get("goal_check") for part in _contract(str(course["id"])).get(
            "sections", []) if part["id"] == section["id"]), None)
        eligible = {}
        for index, block in enumerate(section.get("blocks", []), 1):
            if (check and block.get("type") == "quiz"
                    and all(block.get(key) == check.get(key) for key in ("question", "pass_rule"))):
                eligible[f"{section['id']}:{index}"] = digest(check)
        feedback.update(
            failure_type="deadline_exhausted" if raw.get("deadline_exhausted") else
                         "budget_exhausted" if raw.get("budget_exhausted") else
                         "review_unavailable" if unresolved else "content",
            issues=[{**item, **({"contract_hash": eligible[item["id"]]}
                               if item["id"] in eligible else {})}
                    for item in review["items"] if item["verdict"] != "supported"
                    and not (item["verdict"] == "not_applicable"
                             and item["id"] in exemplary_ids)],
        )
    if unresolved:
        return unresolved + errors  # 服务原因优先展示,作者不拿空意见改内容
    return errors


def _publication_receipt_bound(
    value: dict[str, Any], claims: list[dict[str, Any]], *, scope: str,
) -> bool:
    """Bind diagnostics independently of whether every decision is available."""
    return (
        value.get("input_hash") == digest(claims)
        and value.get("prompt_hash") == digest(_review_prompt(course_mode=True, review_scope=scope))
        and value.get("reviewer") == f"model:{effective_model(settings.evidence_review_model)}"
    )


def _publication_receipt_valid(
    value: dict[str, Any], claims: list[dict[str, Any]], *, scope: str,
) -> bool:
    normalized, _diagnostics = _normalize_model_review(value, claims)
    items = value.get("items", [])
    ids = [item.get("id") for item in items if isinstance(item, dict)] \
        if isinstance(items, list) else []
    expected = {claim["id"] for claim in claims}
    return (
        _publication_receipt_bound(value, claims, scope=scope)
        and not value.get("error")
        and all(isinstance(value, str) for value in ids)
        and len(ids) == len(expected) and len(ids) == len(items) and set(ids) == expected
        and len(set(ids)) == len(ids)
        and all(item["verdict"] != "unreviewed" for item in normalized["items"])
    )


def _publication_receipt(
    path: Path, claims: list[dict[str, Any]], *, scope: str,
) -> tuple[dict[str, Any] | None, bool]:
    """Read the actual review output, rejecting stale policy or incomplete decisions."""
    _isolated_publication_path(path)
    try:
        value = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None, False
    except (OSError, ValueError) as error:
        raise PublicationBlocked("isolated publication receipt is unreadable") from error
    if not isinstance(value, dict):
        raise PublicationBlocked("isolated publication receipt is not an object")
    return value, _publication_receipt_valid(value, claims, scope=scope)


def review_course(
    course: dict[str, Any], material: dict[str, Any], *, learning_goal: str = "",
    deadline: float | None = None, frozen_contract: dict[str, Any] | None = None,
    isolated_report_path: Path | None = None, before_commit: Callable[[], None] | None = None,
    allow_model: bool = True,
) -> dict[str, Any]:
    """Legacy review or isolated Harness final review with explicit frozen inputs."""
    isolated = frozen_contract is not None or isolated_report_path is not None
    if isolated and (frozen_contract is None or isolated_report_path is None):
        raise PublicationBlocked("isolated publication requires both frozen plan and report path")
    if isolated and learning_goal and frozen_contract is not None \
            and frozen_contract.get("learning_goal") != learning_goal:
        raise PublicationBlocked("review goal differs from the frozen publication contract")
    if isolated and remaining_seconds(deadline) <= 0:
        raise PublicationBlocked("isolated publication review deadline is exhausted")
    if before_commit is not None:
        before_commit()
    if isolated_report_path is not None:
        path = _isolated_publication_path(isolated_report_path)
        if path.exists():
            try:
                existing = json.loads(path.read_bytes())
                if not isinstance(existing, dict):
                    raise PublicationBlocked("saved publication review is not an object")
                replay = copy.deepcopy(course)
                replay.setdefault("meta", {})["publication_review"] = _publication_summary(existing)
                assert_publishable(
                    replay, material=material, frozen_contract=frozen_contract,
                    isolated_report_path=path, before_commit=before_commit)
            except (OSError, ValueError, TypeError, KeyError, PublicationBlocked):
                if not allow_model:
                    raise PublicationBlocked("saved publication review cannot be reused") from None
            else:
                if remaining_seconds(deadline) <= 0:
                    raise PublicationBlocked("isolated publication review deadline is exhausted")
                course.setdefault("meta", {})["publication_review"] = replay["meta"][
                    "publication_review"]
                return existing
    return _review_course_core(
        course, material, learning_goal=learning_goal, deadline=deadline,
        frozen_contract=frozen_contract, isolated_report_path=isolated_report_path,
        before_commit=before_commit, allow_model=allow_model)


@budgeted(material_index=1, final=True)
def review_harness_course(
    course: dict[str, Any], material: dict[str, Any], *, frozen_contract: dict[str, Any],
    isolated_report_path: Path, before_commit: Callable[[], None] | None = None,
    learning_goal: str = "", deadline: float | None = None, allow_model: bool = True,
) -> dict[str, Any]:
    """Charge the existing Prep final reservation in the Task/Revision local scope."""
    return review_course(
        course, material, learning_goal=learning_goal, deadline=deadline,
        frozen_contract=frozen_contract, isolated_report_path=isolated_report_path,
        before_commit=before_commit, allow_model=allow_model)


def _review_course_core(
    course: dict[str, Any], material: dict[str, Any], *, learning_goal: str = "",
    deadline: float | None = None, frozen_contract: dict[str, Any] | None = None,
    isolated_report_path: Path | None = None, before_commit: Callable[[], None] | None = None,
    allow_model: bool = True, persist: bool = True, reviewed_at: str | None = None,
    deadline_supplied: bool | None = None,
) -> dict[str, Any]:
    """每次审查完整最终内容,不继承作者会话;不等价于人工复核。"""
    from app.core.job_progress import ensure_job_active

    isolated = isolated_report_path is not None
    path = (_isolated_publication_path(isolated_report_path)
            if isolated_report_path is not None else report_path(str(course["id"])))
    source_path = None if isolated else course_path(settings.courses_dir, str(course["id"]))
    source_hash = file_hash(source_path) if source_path is not None else "missing"

    def guard() -> None:
        ensure_job_active()
        if before_commit is not None:
            before_commit()

    def save(destination: Path, value: dict[str, Any], *, immutable: bool = False) -> None:
        guard()
        if isolated:
            _isolated_publication_path(destination)
        atomic_json(destination, value, before_commit=guard,
                    expected_hash="missing" if isolated and immutable else "")

    guard()
    structure = validate_course(course, check_model_support=False)
    deadline_expired = remaining_seconds(deadline) <= 0
    errors = list(structure["errors"])
    if deadline_expired:
        errors.append("整课工作期限已到,保存草稿和审查缺口,不得发布")
    evidence_report = course_evidence_report(course, check_model_support=False)
    errors.extend(evidence_report["errors"])
    plan_errors: list[str] = []
    material_errors: list[str] = []
    try:
        if material.get("evidence_version") != 1:
            material_errors.append(
                "原料未按 v1 证据格式保存(无可重验的原文快照),不能支撑可溯源审查;请重新调研生成材料"
            )
        original = {e["id"]: e for e in material_evidence(material)}
        if isolated:
            urls = {source["url"] for source in material.get("sources", [])}
            if (not urls or set(material.get("source_snapshots", {})) != urls
                    or course.get("meta", {}).get("sources") != material.get("sources")):
                material_errors.append("课程来源与冻结材料快照集合不一致")
        source_urls = {s.get("id", i): s.get("url")
                       for i, s in enumerate(material.get("sources", []), 1)}
        for i, source in enumerate(course.get("meta", {}).get("sources", []), 1):
            if source_urls.get(source.get("id", i)) != source.get("url"):
                material_errors.append(f"来源 {source.get('id', i)} URL 与原料不一致")
        for item in course.get("meta", {}).get("evidence", []):
            source = original.get(item["id"], {})
            if source.get("quote_status") != "matched" or any(
                item.get(k) != source.get(k)
                for k in ("source_id", "quote", "context", "source_hash")
            ):
                material_errors.append(f"证据 {item['id']} 未获原文快照验证或已变化")
        if not original:
            material_errors.append("缺少可验证的原文证据")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        material_errors.append(f"原文证据重验失败:{type(exc).__name__}")
    errors.extend(material_errors)
    review: dict[str, Any] = {"items": []}
    model_diagnostics: list[str] = []
    try:
        contract = (_frozen_publication_contract(frozen_contract)
                    if frozen_contract is not None else _contract(str(course["id"])))
    except (OSError, ValueError):
        contract = {}
        plan_errors.append("课程规划损坏,不能验收目标交付")
    saved_goal = str(contract.get("learning_goal") or "")
    if saved_goal and learning_goal and saved_goal != learning_goal:
        plan_errors.append("验收目标与保存的课程规划不一致")
    learning_goal = learning_goal or saved_goal
    if contract:
        from app.agent.prep import _plan_delivery_errors

        plan_errors.extend(_plan_delivery_errors(course, contract["sections"], learning_goal))
        plan_errors.extend(
            _contract_evidence_errors(contract, material, course.get("sections", []))
        )
        if isolated:
            try:
                _resolved, assignment_issues = resolve_plan_evidence(
                    contract["sections"], material, require_explicit=True)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                plan_errors.append(f"规划证据重验失败:{type(exc).__name__}")
            else:
                plan_errors.extend(str(issue["reason"]) for issue in assignment_issues)
    elif course.get("meta", {}).get("publication_required") and learning_goal:
        plan_errors.append("缺少课程规划,不能验收目标交付")
    errors.extend(plan_errors)
    program_errors = list(errors)
    claims: list[dict[str, Any]] = []
    goal_claims: list[dict[str, Any]] = []
    verdict_errors: list[str] = []
    if not errors:
        claims = [claim for section in course.get("sections", [])
                  for claim in _section_claims(
                      course, section, original, planned=next((item for item in
                          contract.get("sections", []) if item["id"] == section["id"]), {})
                      if isolated else None)]
        print(f"发布审查:最终课件 {len(claims)} 块逐项核对", flush=True)
        checkpoint_path = path.with_suffix(".checkpoint.json")
        previous = None
        receipt_complete = False
        if isolated:
            previous, receipt_complete = _publication_receipt(
                checkpoint_path, claims, scope="block")
        elif checkpoint_path.exists():
            try:
                previous = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = None

        commit_failure: Exception | None = None

        def checkpoint(value: dict[str, Any]) -> None:
            nonlocal commit_failure
            try:
                save(checkpoint_path, value)
            except Exception as error:
                commit_failure = error
                raise

        try:
            if isolated and receipt_complete:
                raw_review = previous or {}
            elif allow_model:
                raw_review = review_claims(
                    claims, course_mode=True, previous=previous, checkpoint=checkpoint,
                    deadline=deadline,
                )
            elif previous is not None and _publication_receipt_bound(
                    previous, claims, scope="block"):
                raw_review = previous
            else:
                raw_review = {"error": "review_unavailable", "items": []}
        except Exception as exc:  # noqa: BLE001 模型故障不再放行:逐块结论缺位=程序错误
            raw_review = {"error": type(exc).__name__, "items": []}
        if commit_failure is not None:
            raise commit_failure
        guard()
        if isolated and persist and allow_model and not receipt_complete:
            save(checkpoint_path, raw_review)
        if isolated and (raw_review is None or not _publication_receipt_bound(
                raw_review, claims, scope="block")):
            raw_review = {"error": (raw_review or {}).get("error") or
                          "review_binding_invalid", "items": []}
        review, model_diagnostics = _normalize_model_review(raw_review, claims)
        # 逐块原文支撑硬闸:supported 才放行;not_applicable 仅限写作时申报的示例块。
        expected = {c["id"] for c in claims}
        actual = [i["id"] for i in review["items"]]
        if set(actual) != expected or len(actual) != len(expected):
            verdict_errors.append("最终课件审查缺项或重复,禁止发布")
        exemplary_ids = {c["id"] for c in claims if c["exemplary"]}
        for item in review["items"]:
            if item["verdict"] == "not_applicable" and item["id"] not in exemplary_ids:
                verdict_errors.append(
                    f"{item['id']} 未申报示例(exemplary=true)的块不能用不适用代替核对"
                )
            if item["verdict"] not in ("supported", "not_applicable"):
                verdict_errors.append(f"{item['id']} [{item['verdict']}] {item['reason']}")
    errors.extend(verdict_errors)
    goal_review: dict[str, Any] = {}
    goal_errors = []
    if learning_goal and not errors:
        goal_claims = [{
            "id": "course:goals", "learning_goal": learning_goal, "plan": contract,
            "text": json.dumps([{"id": section["id"], "heading": section["heading"],
                                  "blocks": [{"id": claim["id"], "text": claim["text"]}
                                             for claim in claims
                                             if claim["id"].rsplit(":", 1)[0] == section["id"]]}
                                 for section in course.get("sections", [])], ensure_ascii=False),
        }]
        goal_path = path.with_suffix(".goals.json")
        previous_goals = None
        goals_complete = False
        if isolated:
            previous_goals, goals_complete = _publication_receipt(goal_path, goal_claims,
                                                                  scope="goals")
        elif goal_path.exists():
            try:
                previous_goals = json.loads(goal_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous_goals = None
        try:
            if isolated and goals_complete:
                raw_goals = previous_goals or {}
            elif allow_model:
                raw_goals = review_claims(goal_claims, course_mode=True, review_scope="goals",
                                          previous=previous_goals, deadline=deadline)
            elif previous_goals is not None and _publication_receipt_bound(
                    previous_goals, goal_claims, scope="goals"):
                raw_goals = previous_goals
            else:
                raw_goals = {"error": "review_unavailable", "items": []}
        except Exception as exc:
            raw_goals = {"error": type(exc).__name__, "items": []}
        guard()
        if persist and (not isolated or allow_model and not goals_complete):
            save(goal_path, raw_goals)
        if isolated and (raw_goals is None or not _publication_receipt_bound(
                raw_goals, goal_claims, scope="goals")):
            raw_goals = {"error": (raw_goals or {}).get("error") or
                         "review_binding_invalid", "items": []}
        goal_review, _ = _normalize_model_review(raw_goals, goal_claims)
        goal_errors = [f"{item['id']} [{item['verdict']}] {item['reason']}"
                       for item in goal_review["items"] if item["verdict"] != "supported"]
        errors.extend(goal_errors)
    if remaining_seconds(deadline) <= 0 and not deadline_expired:
        deadline_expired = True
        deadline_error = "整课工作期限已到,保存草稿和审查缺口,不得发布"
        errors.append(deadline_error)
        program_errors.append(deadline_error)
    model_items = [*review.get("items", []), *goal_review.get("items", [])]
    model_review_status = "not_run"
    if claims:
        reviewed_count = sum(item["verdict"] != "unreviewed" for item in model_items)
        expected_count = len(claims) + len(goal_review.get("items", []))
        if reviewed_count == expected_count:
            model_review_status = "completed"
        elif reviewed_count:
            model_review_status = "partial"
        else:
            model_review_status = "failed"
    program_status = "passed" if not program_errors else "blocked"
    program_checks = [
        {
            "id": "structure", "code": "course.structure",
            "label": "课件结构与规则",
            "input_hash": digest({"candidate_hash": content_hash(course),
                                  "validator": "validate_course:v1"}),
            "result": "passed" if not structure["errors"] else "blocked",
            "blocking_reason": "course.structure.blocked" if structure["errors"] else None,
            "status": "passed" if not structure["errors"] else "failed",
            "detail": "；".join(structure["errors"]) or structure["summary"],
        },
        {
            "id": "evidence_links", "code": "course.evidence_links",
            "label": "块与证据关联",
            "input_hash": digest({"evidence_report": evidence_report,
                                  "policy": "course-evidence-report:v1"}),
            "result": "passed" if not evidence_report["errors"] else "blocked",
            "blocking_reason": "course.evidence_links.blocked"
            if evidence_report["errors"] else None,
            "status": "passed" if not evidence_report["errors"] else "failed",
            "detail": "；".join(evidence_report["errors"])
            or (f"{evidence_report['linked_blocks']} / "
                f"{evidence_report['total_blocks']} 块有证据关联"),
        },
        {
            "id": "source_snapshots", "code": "research.source_snapshots",
            "label": "来源 URL 与原文快照",
            "input_hash": digest({"material_hash": material_hash(material),
                                  "evidence_version": material.get("evidence_version"),
                                  "course_sources": course.get("meta", {}).get("sources", []),
                                  "course_evidence": course.get("meta", {}).get("evidence", []),
                                  "source_errors": material_errors,
                                  "policy": "source-snapshots:v1"}),
            "result": "passed" if not material_errors else "blocked",
            "blocking_reason": "research.source_snapshots.blocked" if material_errors else None,
            "status": "passed" if not material_errors else "failed",
            "detail": "；".join(material_errors) or "来源、摘录、上下文和快照指纹一致",
        },
        {
            "id": "plan_delivery", "code": "learning.plan_delivery",
            "label": "规划交付与证据范围",
            "input_hash": digest({"contract_hash": digest(contract),
                                  "course_sections_hash": digest(course.get("sections", [])),
                                  "plan_errors": plan_errors,
                                  "policy": "plan-delivery:v1"}),
            "result": "passed" if not plan_errors else "blocked",
            "blocking_reason": "learning.plan_delivery.blocked" if plan_errors else None,
            "status": "passed" if not plan_errors else "failed",
            "detail": "；".join(plan_errors) or "课程节、目标考核和证据分配一致",
        },
        {
            "id": "deadline", "code": "runtime.deadline",
            "label": "累计运行期限",
            "input_hash": digest({"deadline_supplied": (deadline is not None
                                  if deadline_supplied is None else deadline_supplied),
                                  "expired": deadline_expired, "policy": "deadline:v1"}),
            "result": "blocked" if deadline_expired else "passed",
            "blocking_reason": "runtime.deadline.blocked" if deadline_expired else None,
            "status": "failed" if deadline_expired else "passed",
            "detail": "整课工作期限已到,拒绝发布" if deadline_expired else "当前审查开始时尚有期限",
        },
    ]
    gate_report = build_gate_report(
        candidate_hash=content_hash(course), contract_hash=digest(contract),
        gates=[{key: check[key] for key in
                ("id", "code", "input_hash", "result", "blocking_reason")}
               for check in program_checks],
    )
    semantic_errors = [*verdict_errors, *goal_errors]
    required_scopes = ["blocks"] + (["goals"] if learning_goal else [])
    semantic_claim_hashes = {"blocks": digest(claims), "goals": digest(goal_claims)}
    review_scopes = {"blocks": review, "goals": goal_review}
    semantic_status = (
        "not_run" if not claims else "passed" if not semantic_errors
        and model_review_status == "completed" else
        "partial" if model_review_status == "partial" else
        "failed" if model_review_status in {"failed", "not_run"} else "blocked"
    )
    semantic_review_record = build_semantic_review_record(
        status=semantic_status,
        candidate_hash=content_hash(course),
        contract_hash=digest(contract),
        material_hash=material_hash(material),
        required_scopes=required_scopes,
        claim_hashes=semantic_claim_hashes,
        reviews=review_scopes,
        block_items=review.get("items", []),
        goal_items=goal_review.get("items", []),
        model_policy=str(effective_model(settings.evidence_review_model)),
    )
    if semantic_status == "passed" and not verify_semantic_review_record(
        semantic_review_record,
        candidate_hash=content_hash(course),
        contract_hash=digest(contract),
        material_hash=material_hash(material),
        required_scopes=required_scopes,
        claim_hashes=semantic_claim_hashes,
        reviews=review_scopes,
        block_items=review.get("items", []),
        goal_items=goal_review.get("items", []),
        expected_model_policy=str(effective_model(settings.evidence_review_model)),
    ):
        semantic_status = "failed"
        errors.append("语义审查缺少与当前候选绑定的输入或规则指纹")
        semantic_review_record = build_semantic_review_record(
            status=semantic_status,
            candidate_hash=content_hash(course),
            contract_hash=digest(contract),
            material_hash=material_hash(material),
            required_scopes=required_scopes,
            claim_hashes=semantic_claim_hashes,
            reviews=review_scopes,
            block_items=review.get("items", []),
            goal_items=goal_review.get("items", []),
            model_policy=str(effective_model(settings.evidence_review_model)),
        )
    publication_status = "allowed" if (
        program_status == "passed" and semantic_status == "passed" and not errors
    ) else "blocked"
    status = "program_passed" if publication_status == "allowed" else "blocked"
    report = {
        "version": 3,
        "contract_hash": digest(contract),
        "course_id": course["id"],
        "content_hash": content_hash(course),
        "material_hash": material_hash(material),
        "semantic_claim_hashes": semantic_claim_hashes,
        "status": status,
        "program_status": program_status,
        "model_review_status": model_review_status,
        "semantic_review_status": semantic_status,
        "publication_status": publication_status,
        "program_checks": program_checks,
        "gate_report": gate_report,
        "semantic_review_record": semantic_review_record,
        "model_diagnostics": model_diagnostics,
        "reviewed_at": reviewed_at or datetime.now(UTC).isoformat(),
        "errors": errors,
        "items": review["items"],
        "model_review": review,
        "goal_review": goal_review,
    }
    if isolated:
        report["review_context"] = {
            "schema_version": 1,
            "deadline_supplied": (deadline is not None if deadline_supplied is None
                                  else deadline_supplied),
            "deadline_expired": deadline_expired,
        }
    guard()
    # 保存历次失败便于定位,最新报告用于发布校验。
    history = path.with_name(f"{course['id']}-{digest(report)[:12]}.json")
    if persist:
        if isolated:
            _isolated_publication_path(history)
        if isolated and history.exists():
            if json.loads(history.read_bytes()) != report:
                raise PublicationBlocked("immutable publication history differs from the report")
        else:
            save(history, report, immutable=True)
        save(path, report)
        course.setdefault("meta", {})["publication_review"] = _publication_summary(report)
        if source_path is not None:
            atomic_json(source_path, course, before_commit=guard, expected_hash=source_hash)
    return report


def _publication_state(course: dict[str, Any], report: dict[str, Any],
                       binding: dict[str, Any] | None, deadline: float | None) -> None:
    if not binding:
        return
    from app.agent.prep import MAX_PREP_SECONDS, _load, _plan_path
    from app.core.prep_state import POLICIES, save_state

    allowed = report.get("publication_status") == "allowed"
    reviews = [report.get("model_review", {}), report.get("goal_review", {})]
    code = ("" if allowed else "budget_exhausted" if remaining_seconds(deadline) <= 0
            or any(review.get("budget_exhausted") for review in reviews) else
            "review_unavailable" if any(item.get("verdict") == "unreviewed"
                for review in reviews for item in review.get("items", [])) else "quality_rejected")
    path = _plan_path(str(course["id"]))
    saved = _load(path)
    elapsed = MAX_PREP_SECONDS
    if saved and isinstance(saved.get("runtime"), dict):
        runtime = saved["runtime"]
        elapsed = runtime.get("elapsed_s", MAX_PREP_SECONDS)
        runtime.update(stop_code=code, resume_policy=POLICIES[code],
                       phase="ready_to_publish" if allowed else "final_review_pending",
                       halt_reason=";".join(report.get("errors", [])) if code else "")
        from app.core.job_store import save_plan

        save_plan(binding, path, saved)
    save_state(binding, {"phase": "ready_to_publish" if allowed else "final_review_pending",
        "stop_code": code, "resume_policy": POLICIES[code], "issues": report.get("errors", []),
        "remaining_budget": {"seconds": max(0, MAX_PREP_SECONDS - elapsed)},
        "artifact_locations": {"checkpoint": str(path),
            "course": str(course_path(settings.courses_dir, str(course["id"]))),
            "review": str(report_path(str(course["id"])))}})


@budgeted(material_index=1, final=True)
def ensure_publication(
    course: dict[str, Any],
    material: dict[str, Any],
    *,
    learning_goal: str = "",
    job_binding: dict[str, Any] | None = None,
    prerequisite_titles: list[str] | None = None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """首次审查加最多两轮定点修订;只重用绑定课件,不重建规划。"""
    from app.agent.prep import run_prep

    if not learning_goal:
        # learning_goal 参与 claim 字节(digest)——漏传会让写节即审 checkpoint 的
        # 逐块哈希全部失配,终审退化为全量重审(E2E 实测 11 分钟白审)。
        # 盘上规划存有权威值,调用方没传就从那里补齐,保证缓存键稳定。
        from app.agent.prep import _load, _plan_path

        saved = _load(_plan_path(str(course["id"])))
        if saved:
            learning_goal = str(saved.get("learning_goal", "") or "")

    for attempt in range(3):
        if job_binding:
            from app.core.job_store import ensure_active

            ensure_active(job_binding)
        from app.agent.prep import MAX_PREP_SECONDS, _load, _plan_path

        path = _plan_path(str(course["id"]))
        saved_before = _load(path)
        elapsed_before = (saved_before.get("runtime", {}).get("elapsed_s", 0.0)
                          if saved_before else 0.0)
        if job_binding and saved_before and isinstance(saved_before.get("runtime"), dict):
            from app.core.job_store import save_plan

            reserved = min(max(0, MAX_PREP_SECONDS - elapsed_before), remaining_seconds(deadline))
            saved_before["runtime"].update(
                elapsed_s=elapsed_before + reserved, reserved_time_s=reserved,
                phase="final_review_pending")
            save_plan(job_binding, path, saved_before)
        review_started = time.perf_counter()
        report: dict[str, Any] = {}
        try:
            report = review_course(course, material, learning_goal=learning_goal, deadline=deadline)
        finally:
            from app.agent.prep import _load, _plan_path

            if job_binding:
                ensure_active(job_binding)
            path = _plan_path(str(course["id"]))
            saved = _load(path)
            if saved and isinstance(saved.get("runtime"), dict):
                saved["runtime"].update(elapsed_s=elapsed_before + time.perf_counter()
                                        - review_started, reserved_time_s=0.0)
                if (remaining_seconds(deadline) <= 0
                        and report.get("publication_status") != "allowed"):
                    saved["runtime"]["halt_reason"] = "整课墙钟额度耗尽,保留草稿和最终审查缺口"
                if job_binding:
                    from app.core.job_store import save_plan

                    save_plan(job_binding, path, saved)
                else:
                    _save_review(path, saved)
        if job_binding:
            ensure_active(job_binding)
        if report.get("publication_status") == "allowed":
            assert_publishable(course)
            _publication_state(course, report, job_binding, deadline)
            if attempt == 0:
                from app.core.job_progress import emit_progress

                emit_progress("revision", "skipped", "本次审查通过，无需定点修订")
            return course
        # 审查服务失败不能让作者猜着改,保留草稿供恢复审查。
        pending = [*report.get("items", []), *report.get("goal_review", {}).get("items", [])]
        goal_failed = any(item.get("verdict") != "supported"
                          for item in report.get("goal_review", {}).get("items", []))
        if remaining_seconds(deadline) <= 0 or attempt == 2 or not report["errors"] or any(
            item.get("verdict") == "unreviewed" for item in pending
        ) or goal_failed:
            break
        print(f"发布审查未通过,定点修订 {attempt + 1}/2", flush=True)
        from app.core.job_progress import emit_progress

        emit_progress("revision", "running", f"定点修订 {attempt + 1}/2："
                      f"{len(report['errors'])} 项待处理意见")
        # 修订单节微任务:按待修块归属的节拆分,每节独立一轮 run_prep——
        # E2E 实证全课上下文+自由收笔权会让作者连写数轮长分析而不动手
        # (4 次 16k 输出零 write_section);微任务只投喂待修节,无处可分析。
        error_text = "\n".join(report["errors"])
        # errors 形如 "s2-model-gaps:1 [partial] …";取块 id 冒号前的节 id。
        section_ids = sorted({
            e.split(":", 1)[0]
            for e in report["errors"] if ":" in e and not e.startswith(("第", "课件"))
        })
        course_sections = {s.get("id"): s for s in course.get("sections", [])}
        targets = [sid for sid in section_ids if sid in course_sections] or list(course_sections)
        course = dict(course)
        for sid in targets:
            section_feedback = "\n".join(
                e for e in report["errors"] if e.startswith(f"{sid}:")
            ) or error_text
            result = run_prep(
                material,
                resume_course_id=str(course["id"]),
                learning_goal=learning_goal,
                job_binding=job_binding,
                prerequisite_titles=prerequisite_titles,
                revision_feedback=section_feedback,
                revision_section_id=sid,
                deadline=deadline,
            )
            if not result.get("ok"):
                from app.core.prep_state import PrepStopped

                raise PrepStopped(result)
            course = result["course"]
        else:
            emit_progress("revision", "completed", "修订章节已保存，等待重新审查")
    _publication_state(course, report, job_binding, deadline)
    raise PublicationBlocked(f"课程未发布:最终课件审查未通过;"
                             f"缺口:{';'.join(report.get('errors', [])[:3])};"
                             f"报告 {report_path(str(course['id']))}")
