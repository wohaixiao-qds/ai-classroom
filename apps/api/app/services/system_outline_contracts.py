"""Pure projection of an accepted system outline into draft course contracts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.core import harness_store as store
from app.core.trace import digest
from app.schemas.harness import LearningContract, contract_digest
from app.services import harness_outline_research, system_outline

MAPPING_RULES_VERSION = "system-outline-learning-contract-v1"


def mapping_rules_hash() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def map_course_contract(outline: dict[str, Any], node: dict[str, Any]) -> LearningContract:
    """Map only explicit node data; outline-level limitations remain visible."""
    conditions = list(dict.fromkeys([
        *node["applicability"]["conditions"], *outline["version_conditions"],
    ]))
    limitations = list(dict.fromkeys([
        *node["applicability"]["limitations"], *node["known_gaps"],
        *outline["known_gaps"],
    ]))
    return LearningContract.model_validate({
        "contract_id": "system-outline-" + node["id"],
        "version": 1,
        "goal": node["goal"],
        "scope": node["scope"],
        "operations": node["operations"],
        "pass_criteria": node["pass_criteria"],
        "depth": node["depth"],
        "prerequisites": node["prerequisites"],
        "evidence_requirements": node["evidence_requirements"],
        "applicability": {"conditions": conditions, "limitations": limitations},
        "approval": None,
    }, strict=True)


def _attempt(snapshot: dict[str, Any], attempt_id: str, work_item_id: str) -> None:
    attempt = next((row for row in snapshot["attempts"]
                    if row["attempt_id"] == attempt_id), None)
    if (attempt is None or attempt["work_item_id"] != work_item_id
            or attempt["revision_id"] != snapshot["revision"]["revision_id"]
            or attempt["status"] != "succeeded"):
        raise ValueError("已接受产物的生产Attempt身份或结算状态不匹配")


def _accepted_work(work_items: dict[str, dict[str, Any]], key: str) -> dict[str, Any]:
    work = work_items.get(key)
    if work is None:
        raise ValueError(f"缺少{key}工作项")
    if (work["status"] != "accepted" or work["candidate_hash"] is None
            or work["candidate_hash"] != work["accepted_hash"]
            or work["candidate_ref"] != work["accepted_ref"]
            or work["artifact_integrity"] != "passed" or work["gate_passed"] is not True
            or work["semantic_verdict"] != "supported"):
        raise ValueError(f"{key}未通过精确接受、Gate与artifact校验")
    return work


def project(task_id: str) -> dict[str, Any] | None:
    """Return read-only contract drafts and provenance for an accepted outline."""
    snapshot = store.get_runtime_snapshot(task_id)
    revision = snapshot["revision"]
    manifest = revision["manifest"]
    if manifest.get("artifact_type") != "system_outline":
        return None
    intent = manifest["outline_intent"]
    intent_hash = digest(intent)
    rules_hash = mapping_rules_hash()
    identity: dict[str, Any] = {
        "status": "not_ready",
        "status_text": "等待已接受的调研、编排与独立审查产物",
        "task_id": task_id,
        "revision_id": revision["revision_id"],
        "intent_hash": intent_hash,
        "research_candidate_hash": None,
        "research_report_hash": None,
        "outline_hash": None,
        "compose_candidate_hash": None,
        "review_candidate_hash": None,
        "mapping_rules_version": MAPPING_RULES_VERSION,
        "mapping_rules_hash": rules_hash,
        "issues": [],
        "contracts": [],
    }
    work_items = {row["work_key"]: row for row in snapshot["work_items"]}
    try:
        research = _accepted_work(work_items, "curriculum_research")
        research_inputs = system_outline.accepted_inputs(task_id)
        identity["effective_provenance_hash"] = research_inputs.get(
            "effective_provenance", {}).get("effective_hash")
        identity["research_candidate_hash"] = research["accepted_hash"]
        identity["research_report_hash"] = research_inputs["research_report_hash"]

        compose = _accepted_work(work_items, "outline_compose")
        review = _accepted_work(work_items, "outline_review")
        compose_raw = store._verify_artifact(compose["accepted_ref"], compose["accepted_hash"])
        compose_artifact = json.loads(compose_raw)
        outline = compose_artifact["outline"]
        system_outline.validate_outline(outline, research_inputs)
        outline_hash = digest(outline)
        if compose_artifact.get("outline_hash") != outline_hash:
            raise ValueError("已接受目录内容hash与候选产物不匹配")
        if (compose_artifact.get("inputs") != research_inputs
                or compose_artifact.get("inputs", {}).get("intent_hash") != intent_hash
                or compose_artifact.get("inputs", {}).get("research_candidate_hash")
                != research["accepted_hash"]
                or compose_artifact.get("inputs", {}).get("research_report_hash")
                != research_inputs["research_report_hash"]):
            raise ValueError("已接受目录未绑定当前定位及调研报告")
        identity.update(outline_hash=outline_hash,
                        compose_candidate_hash=compose["accepted_hash"],
                        review_candidate_hash=review["accepted_hash"])

        producer_checkpoint = store.read_latest_checkpoint(compose["work_item_id"])
        reviewer_checkpoint = store.read_latest_checkpoint(review["work_item_id"])
        if (producer_checkpoint is None or reviewer_checkpoint is None
                or producer_checkpoint["envelope"]["state"].get("outline") != outline
                or producer_checkpoint["envelope"]["state"].get("outline_hash") != outline_hash
                or reviewer_checkpoint["envelope"]["state"].get("outline") != outline
                or reviewer_checkpoint["envelope"]["state"].get("outline_hash") != outline_hash):
            raise ValueError("作者/审查检查点未绑定当前已接受目录")
        _attempt(snapshot, producer_checkpoint["attempt_id"], compose["work_item_id"])
        _attempt(snapshot, reviewer_checkpoint["attempt_id"], review["work_item_id"])

        review_raw = store._verify_artifact(review["accepted_ref"], review["accepted_hash"])
        review_artifact = json.loads(review_raw)
        if review_artifact.get("candidate_hash") != compose["accepted_hash"]:
            raise ValueError("独立审查报告未绑定当前精确大纲候选")
        review_findings = system_outline.verify_review_report(
            review_artifact, compose_artifact, compose["accepted_hash"])
        if review_findings:
            raise ValueError("已接受独立审查报告仍包含未解决问题")

        requirements = harness_outline_research.requirements(intent)
        nodes = {node["id"]: node for node in outline["nodes"]}
        courses = [nodes[node_id] for node_id in outline["reading_order"]]
        covered = {requirement for node in courses for requirement in node["requirement_ids"]}
        missing = set(requirements) - covered
        if missing:
            raise ValueError("可出课节点未承接必需目标：" + "、".join(sorted(missing)))
        entries = {entry["id"] for entry in research_inputs["report"]["entries"]}
        rule_meta = {"mapping_rules_version": MAPPING_RULES_VERSION,
                     "mapping_rules_hash": rules_hash}
        for node in courses:
            contract = None
            contract_hash = None
            field_errors: list[str] = []
            try:
                contract = map_course_contract(outline, node)
                contract_hash = contract_digest(contract)
            except ValidationError as error:
                field_errors = [
                    f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                    for item in error.errors()
                ]
            if not set(node["source_ids"]) <= entries:
                field_errors.append("source_ids: 存在未被已接受报告支持的来源ID")
            if contract is not None:
                for field, node_field in (
                    ("goal", "goal"), ("scope", "scope"), ("operations", "operations"),
                    ("pass_criteria", "pass_criteria"), ("depth", "depth"),
                    ("prerequisites", "prerequisites"),
                    ("evidence_requirements", "evidence_requirements"),
                ):
                    if contract.model_dump(mode="json")[field] != node[node_field]:
                        field_errors.append(f"{field}: 映射后与大纲节点不一致")
                if contract.approval is not None:
                    field_errors.append("approval: 单课草案不得复制父级确认")
            mapped_hash = contract_hash if not field_errors else None
            identity["contracts"].append({
                "node_id": node["id"],
                "title": node["title"],
                "contract": contract.model_dump(mode="json") if contract else None,
                "contract_hash": mapped_hash,
                "provenance": {
                    "task_id": task_id,
                    "revision_id": revision["revision_id"],
                    "node_id": node["id"],
                    "parent_id": node["parent_id"],
                    "requirement_ids": node["requirement_ids"],
                    "prerequisite_course_ids": node["prerequisite_ids"],
                    "source_ids": node["source_ids"],
                    "operation_ids": [row["id"] for row in node["operations"]],
                    "pass_criterion_ids": [row["id"] for row in node["pass_criteria"]],
                    "evidence_requirement_ids": [row["id"]
                                                 for row in node["evidence_requirements"]],
                    "effective_provenance_hash": identity.get("effective_provenance_hash"),
                    "intent_hash": intent_hash,
                    "research_candidate_hash": research["accepted_hash"],
                    "research_report_hash": research_inputs["research_report_hash"],
                    "outline_hash": outline_hash,
                    "compose_candidate_hash": compose["accepted_hash"],
                    "review_candidate_hash": review["accepted_hash"],
                    **rule_meta,
                    "contract_hash": mapped_hash,
                },
                "field_errors": field_errors,
            })
        count = len(identity["contracts"])
        complete = (count == len(outline["reading_order"]) and count > 0
                    and all(row["contract"] is not None and not row["field_errors"]
                            and row["contract_hash"] is not None
                            for row in identity["contracts"]))
        identity["status"] = "complete" if complete else "blocked"
        expected_count = len(outline["reading_order"])
        identity["status_text"] = (
            f"{count}/{expected_count} 个可出课节点已生成有效单课契约草案"
            if complete else "单课契约映射未全部通过；请按字段缺口回交"
        )
        if not complete:
            identity["issues"] = [
                f"{row['node_id']}：{'；'.join(row['field_errors'])}"
                for row in identity["contracts"] if row["field_errors"]
            ] or ["契约数量与阅读顺序中的可出课节点不一致"]
        return identity
    except (KeyError, TypeError, ValueError, store.HarnessStoreError) as error:
        identity["status"] = "blocked"
        identity["status_text"] = "映射输入或接受收据未通过核验"
        identity["issues"] = [str(error)[:1000]]
        return identity
