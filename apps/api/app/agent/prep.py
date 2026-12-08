"""备课 Agent(P6·M3)—— 备课材料(调研原料/笔记)→ v2 书页课件(节→块),离线 CLI。

设计(docs/P6执行计划.md M3,2026-11-02 对齐):
- 一课=一个子题:开场承接前置子题(位置感),不是「一个主题一课」
- 规划外显:submit_plan 先行,基础3次内容调用,有进展且资源充足时至多追加2次
- 程序按规划/建骨架/单节写作独立派发,每阶段只装配必要工具
- 每节3次基础写入,整课4次追加额度,复杂度经审查后冻结;恢复不重置
- 阶段与单节分别终止,耗尽保存缺口;最终验收及发布门禁独立执行
- 作者响应完整收集后才执行工具,每阶段最多一次传输补试独立计数并受原截止时间约束
- 已审考核显式引用复用,各节先首稿再修订;作者与审查共用绝对期限
- 来源确定性带入:init_course 后 harness 自动把材料来源写进 meta.sources(不靠模型自觉)
- 收尾由程序汇总,不再请求模型无工具收尾
- trace 落 prep.jsonl(validate_failures=打回次数,循环健康度关键观测)

用法:
    uv run python -m app.agent.prep --material data/research/xx.material.json \
        [--prev "前置子题"]
    uv run python -m app.agent.prep \
        --note Agent/01-harness/03-Runtime/终止条件.md   # 复习路径
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from pydantic import ValidationError

from app.agent.tools import emit_call, read_notes
from app.core import cost_business
from app.core.artifacts import artifact_lock, atomic_bytes, atomic_json, course_path
from app.core.call_budget import (
    BudgetExceeded,
    CallBudget,
    budgeted,
    call_stage,
    current_budget,
    current_harness_context,
    protect_budget,
)
from app.core.config import settings
from app.core.deadline import DeadlineExceeded, remaining_seconds
from app.core.harness_resources import (
    continuation_decision,
    cost_control_enabled,
    downstream_reserve,
    resource_policy,
    review_progress,
    shared_capacity,
)
from app.core.job_progress import emit_progress
from app.core.job_store import material_hash
from app.core.llm import describe_call_error, effective_model, get_llm_client
from app.core.prep_state import POLICIES, migrate_stop, save_state, stop, unverified_material_gap
from app.core.prompts import (
    DEV_LANDING_RULE,
    OFF_THE_SHELF_RULE,
    PITFALL_RULE,
    QUIZ_FAIRNESS_RULE,
    STAY_WITHIN_EVIDENCE_RULE,
    TRACEABLE_CLAIM_RULE,
)
from app.core.trace import digest, observed, run_context, trace_prep, update_run
from app.schemas.csl import Section
from app.services.csl_validator import validate_course
from app.services.evidence import (
    course_evidence_report,
    find_material_evidence,
    material_evidence,
    resolve_plan_evidence,
)

MAX_SECTION_WRITES = 3
MAX_PLAN_TURNS = 3
MAX_PLAN_OUTPUT_TOKENS = 24576
MAX_EXTRA_PLAN_TURNS = 2
PLAN_EXTENSION_SECONDS = 240
MAX_PLAN_REPAIR_TURNS = 3
MAX_INIT_TURNS = 2
EXTRA_SECTION_WRITES = 4
MAX_PREP_SECONDS = 1800  # Legacy callers; task execution reads its scoped policy below.


def _prep_seconds() -> int:
    resources = resource_policy()
    return int(resources.get("prep_seconds", MAX_PREP_SECONDS)) if resources else MAX_PREP_SECONDS
MAX_CALL_FAILURES = 2
MAX_TRANSPORT_RETRIES = 1
MAX_PLAN_LOOKUPS = 2
MAX_PROTOCOL_RETRIES = 1
FINALIZE_RESERVE_SECONDS = 120
_CHECKS_SCHEMA: dict[str, Any] = {
    "type": "array", "minItems": 1, "maxItems": 8, "items": {
        "type": "object", "additionalProperties": False,
        "properties": {key: {"type": "string", "minLength": 1}
                       for key in ("operation", "question", "pass_rule")},
        "required": ["operation", "question", "pass_rule"],
    },
}
_RUNTIME_KEYS = (
    "plan_revision",
    "plan_review",
    "plan_errors",
    "plan_history",
    "write_attempts",
    "feedback",
    "last_failures",
    "halt_reason",
    "historical_attempts_unknown",
    "section_budgets",
    "section_stops",
    "stage_calls",
    "stage_usage",
    "elapsed_s",
    "candidate_plan",
    "plan_candidates",
    "plan_review_path",
    "call_failures",
    "rejected_candidates",
    "planning_draft",
    "plan_lookups",
    "transport_retries",
    "schema_version",
    "phase",
    "stop_code",
    "resume_policy",
    "protocol_retries",
    "allocation_seconds",
    "planning_lookup_ids",
    "reserved_time_s",
    "charged_unknown_time_s",
    "planning_policy",
    "prep_seconds",
    "section_write_grants",
    "autonomy",
    "cost_continuation",
    "cost_action_progress",
    "cost_decision",
)


def _transport_failure(failure: dict[str, Any]) -> bool:
    kind = failure.get("kind", "")
    diagnostic = failure.get("diagnostic")
    status = diagnostic.get("status_code") if isinstance(diagnostic, dict) else None
    if not isinstance(kind, str):
        return False
    return bool(failure.get("retryable") and (
        kind in {"stream_error", "stream_transport_error", "incomplete_stream",
                 "APIConnectionError", "APITimeoutError"}
        or kind.endswith(("Timeout", "ConnectError", "ReadError", "WriteError", "ProtocolError"))
        or (type(status) is int and (status in {408, 409, 429} or 500 <= status < 600))
    ))


def _content_calls(state: dict[str, Any], stage: str) -> int:
    return max(0, int(state["stage_calls"].get(stage, 0)
                      - state["transport_retries"].get(stage, 0)
                      - state.get("protocol_retries", {}).get(stage, 0)
                      - (state.get("plan_lookups", 0) if stage == "plan" else 0)))


def _section_argument_error(arguments: dict[str, Any]) -> dict[str, Any] | None:
    """Reject parameter shape errors without decoding or repairing model strings."""
    checks: list[tuple[str, Any, type[Any], str]] = [
        (f"$.{key}", arguments.get(key), kind, label)
        for key, kind, label in (("id", str, "string"),
                                 ("heading", str, "string"), ("blocks", list, "array"))]
    errors = [{"path": path, "expected": label, "actual": type(value).__name__}
              for path, value, kind, label in checks if not isinstance(value, kind)]
    errors.extend({"path": f"$.{key}", "expected": "no extra field",
                   "actual": type(value).__name__}
                  for key, value in arguments.items()
                  if key not in {"id", "heading", "blocks", "goal_check_ref"})
    if "goal_check_ref" in arguments:
        reference = arguments["goal_check_ref"]
        if not isinstance(reference, dict):
            errors.append({"path": "$.goal_check_ref", "expected": "object",
                           "actual": type(reference).__name__})
        else:
            for name in ("revision", "check_hash"):
                path = f"$.goal_check_ref.{name}"
                if name not in reference:
                    errors.append({"path": path, "expected": "required", "actual": "missing"})
                elif name == "revision" and (type(reference[name]) is not int
                                               or reference[name] < 1):
                    errors.append({"path": path, "expected": "integer >= 1",
                                   "actual": type(reference[name]).__name__})
                elif name == "check_hash" and (not isinstance(reference[name], str)
                        or re.fullmatch(r"[0-9a-f]{64}", reference[name]) is None):
                    errors.append({"path": path,
                                   "expected": "64 lowercase hexadecimal characters",
                                   "actual": type(reference[name]).__name__})
            errors.extend({"path": f"$.goal_check_ref.{name}", "expected": "no extra field",
                           "actual": type(value).__name__}
                          for name, value in reference.items()
                          if name not in {"revision", "check_hash"})
    if not errors:
        return None
    return {"ok": False, "failure_type": "tool_argument_protocol", "errors": errors,
            "saved": False, "example": {
                "id": "原规划节id", "heading": "本节标题", "blocks": []},
            "instruction": "直接提交id/heading/blocks及本节要求的考核引用;"
                           "不要包在section字段或序列化为字符串,不修补坏JSON"}


def _section_validation_protocol_error(error: ValidationError) -> list[dict[str, str]]:
    expected_types = {
        "string_type": "string", "int_type": "integer", "bool_type": "boolean",
        "list_type": "array", "dict_type": "object", "missing": "required field",
        "union_tag_invalid": "supported block type",
    }
    result: list[dict[str, str]] = []
    for item in error.errors():
        path = "$"
        for part in item.get("loc", ()):
            path += f"[{part}]" if isinstance(part, int) else f".{part}"
        issue_type = str(item.get("type", "invalid"))
        value = item.get("input")
        result.append({"path": path, "expected": expected_types.get(issue_type, issue_type),
                       "actual": "missing" if issue_type == "missing"
                       else type(value).__name__})
    return result


def _author_section_schema(*, allow_quiz_placeholder: bool = False) -> dict[str, Any]:
    """Build the author-facing section schema from the canonical CSL models.

    ``goal_check_ref`` deliberately permits the quiz placeholder used when an
    already-reviewed question is injected by the runtime.  The final
    ``Section`` validation below still requires ``question`` for all other
    submissions, so this does not relax the courseware contract.
    """
    generated = Section.model_json_schema()
    definitions = generated.get("$defs", {})

    def inline(value: Any) -> Any:
        if isinstance(value, dict):
            ref = value.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                return inline(definitions[ref.rsplit("/", 1)[-1]])
            return {key: inline(item) for key, item in value.items()
                    if key != "$defs"}
        if isinstance(value, list):
            return [inline(item) for item in value]
        return value

    schema = cast(dict[str, Any], inline(generated))
    section = schema["properties"]
    # ``audio`` is a compiler/runtime field, not part of an author's section
    # submission. Keeping this schema limited to the write format also makes
    # the tool declaration agree with the prompt's id/heading/blocks contract.
    schema["properties"] = {key: section[key] for key in ("id", "heading", "blocks")}
    schema["required"] = ["id", "heading", "blocks"]
    schema["additionalProperties"] = False
    block_items = schema["properties"]["blocks"]["items"]
    # The referenced definitions were inlined above; keep the discriminator
    # propertyName (useful to model callers) without dangling $defs mappings.
    block_items.pop("discriminator", None)
    blocks = block_items["oneOf"]
    for block in blocks:
        block["additionalProperties"] = False
        block_type = block.get("properties", {}).get("type", {}).get("const")
        if block_type == "quiz" and allow_quiz_placeholder:
            required = block.get("required", [])
            block["required"] = [name for name in required if name in {"id"}]
            block["properties"]["question"]["description"] = (
                "通常必填;顶层提供有效goal_check_ref时可省略,由已审考核补回")
    return schema


def _write_section_tool_schema(
    reference: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # The runtime may receive a quiz placeholder when goal_check_ref is used;
    # final Section validation below requires question/pass_rule after injection.
    section_schema = _author_section_schema(allow_quiz_placeholder=reference is not None)
    if reference is None:
        return section_schema
    goal_check_ref = {
        "type": "object",
        "description": "与section同级;显式复用已审考核时使用",
        "additionalProperties": False,
        "properties": {
            "revision": {"type": "integer", "const": reference["revision"]},
            "check_hash": {
                "type": "string", "pattern": "^[0-9a-f]{64}$",
                "minLength": 64, "maxLength": 64, "const": reference["check_hash"],
            },
        },
        "required": ["revision", "check_hash"],
    }
    section_schema["properties"]["goal_check_ref"] = goal_check_ref
    section_schema["required"].append("goal_check_ref")
    return section_schema


def _plan_patch_fields(draft: dict[str, Any]) -> dict[str, list[str]]:
    allowed = {}
    for section in draft.get("sections", []):
        issues = [issue for issue in draft.get("issues", [])
                  if section["id"] in issue.get("section_ids", [])]
        if not issues:
            continue
        fields = {"evidence_ids"}
        targets = {issue.get("target_field") for issue in issues}
        for field in ("goal", "complexity"):
            if any(issue.get("target_field") == field and issue.get("failure_type") in {
                    "goal_mismatch", "complexity_mismatch", "evidence_unsupported"}
                   for issue in issues):
                fields.add(field)
        if targets & {"complexity", "complexity_reason"}:
            fields.add("complexity_reason")
        if "coverage" in targets or any(issue.get("failure_type") == "goal_mismatch"
                                         for issue in issues):
            fields.update({"goal_check.question", "goal_check.pass_rule"})
        fields.update(targets & {"goal_check.question", "goal_check.pass_rule"})
        if (not section.get("goal_check") or section["goal_check"].get("checks")) and fields & {
                "goal_check.question", "goal_check.pass_rule"}:
            fields.difference_update({"goal_check.question", "goal_check.pass_rule"})
            fields.add("goal_check.checks")
        allowed[section["id"]] = sorted(fields)
    return allowed


def _plan_tool(state: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    tool = copy.deepcopy(template)
    schema = tool["input_schema"]
    properties = schema["properties"]
    schema["additionalProperties"] = False
    if state.get("planning_draft") and state.get("plan") is None:
        schema["properties"] = {
            "expected_candidate_hash": {"type": "string", "const":
                                         state["planning_draft"]["candidate_hash"]},
            "patches": {"type": "array", "minItems": 1, "maxItems": 9, "items": {
                "type": "object", "additionalProperties": False,
                "properties": {"id": {"type": "string", "enum": [section["id"] for section
                                  in state["planning_draft"]["sections"]]},
                    "goal_check": {"type": "object", "additionalProperties": False,
                        "minProperties": 1, "properties": {
                            key: {"type": "string", "minLength": 1}
                            for key in ("question", "pass_rule")}},
                    "goal": {"type": "string", "minLength": 1},
                    "complexity": {"type": "string", "enum": [
                        "basic", "intermediate", "complex"]},
                    "complexity_reason": {"type": "string", "minLength": 1},
                    "evidence_ids": {"type": "array", "uniqueItems": True,
                                      "items": {"type": "string"}}}, "required": ["id"]}},
        }
        schema["required"] = ["patches", "expected_candidate_hash"]
        patch_template = schema["properties"]["patches"]["items"]["properties"]
        variants = []
        for sid, fields in _plan_patch_fields(state["planning_draft"]).items():
            patch_properties = {"id": {"type": "string", "const": sid}}
            patch_properties.update({key: copy.deepcopy(value)
                                     for key, value in patch_template.items() if key in fields})
            checks = [key.split(".")[1] for key in fields if key.startswith("goal_check.")]
            if checks:
                check = copy.deepcopy(patch_template["goal_check"])
                check["properties"] = {key: value for key, value in check["properties"].items()
                                       if key in checks}
                section = next(item for item in state["planning_draft"]["sections"]
                               if item["id"] == sid)
                if not section.get("goal_check") or section["goal_check"].get("checks"):
                    check["properties"] = {"checks": copy.deepcopy(_CHECKS_SCHEMA)}
                    check["required"] = ["checks"]
                patch_properties["goal_check"] = check
            variants.append({"type": "object", "additionalProperties": False,
                             "minProperties": 2, "properties": patch_properties,
                             "required": ["id"]})
        schema["properties"]["patches"]["items"] = ({"oneOf": variants} if variants else {
            "type": "object", "properties": {"id": {"type": "string", "enum": []}},
            "required": ["id"], "additionalProperties": False})
    else:
        allowed = {"sections", "revision_reason", "expected_revision"} if state.get("plan") else {
            "sections"}
        schema["properties"] = {key: value for key, value in properties.items() if key in allowed}
        if state.get("plan"):
            schema["properties"].update(revision_reason={"type": "string", "minLength": 1},
                expected_revision={"type": "integer", "const": state["plan_revision"]})
        sections = schema["properties"]["sections"]
        sections.update(minItems=3, maxItems=9)
        sections["items"]["additionalProperties"] = False
        sections["items"]["properties"]["goal_check"]["additionalProperties"] = False
        if not state.get("plan"):
            sections["items"]["properties"]["goal_check"] = {
                "type": "object", "additionalProperties": False,
                "properties": {"checks": copy.deepcopy(_CHECKS_SCHEMA)}, "required": ["checks"],
                "description": "逐项目标操作、应用任务和必答条件;题目与总通过规则由程序组装",
            }
        elif any(item.get("goal_check", {}).get("checks") for item in state["plan"]):
            sections["items"]["properties"]["goal_check"]["required"] = ["checks"]
        if state.get("require_complexity"):
            sections["items"]["required"] = sorted(set(sections["items"]["required"]) | {
                "complexity", "complexity_reason"})
        schema["required"] = sorted(allowed) if state.get("plan") else ["sections"]
    ids = state.get("frozen_evidence_ids", [])
    if ids:
        for key in ("sections", "patches"):
            if key in schema["properties"]:
                items = schema["properties"][key]["items"]
                for variant in items.get("oneOf", [items]):
                    evidence = variant["properties"].get("evidence_ids")
                    if evidence is not None:
                        evidence["items"] = {"type": "string", "enum": ids}
    return tool


def _allocate_sections(plan: list[dict[str, Any]], available_seconds: float | None = None,
                       write_grants: dict[str, Any] | None = None
                       ) -> dict[str, Any]:
    budgets = {}
    weights = {section["id"]: {"basic": 1, "intermediate": 2, "complex": 3}[
        section.get("complexity", "basic")] for section in plan}
    for section in plan:
        level = section.get("complexity", "basic")
        budgets[section["id"]] = {
            "complexity": level, "writes": MAX_SECTION_WRITES, "turns": MAX_SECTION_WRITES + 2,
            "max_tokens": {"basic": 16384, "intermediate": 20480, "complex": 24576}[level],
            "seconds": math.floor((_prep_seconds() * 0.75 if available_seconds is None
                                  else max(0, available_seconds)) * weights[section["id"]]
                                  / sum(weights.values())),
        }
    remaining = EXTRA_SECTION_WRITES
    for level in ("complex", "complex", "intermediate"):
        for section in plan:
            if section.get("complexity", "basic") == level:
                granted = min(1, remaining)
                budgets[section["id"]]["writes"] += granted
                budgets[section["id"]]["turns"] += granted
                remaining -= granted
    for sid, grant in (write_grants or {}).items():
        if (sid not in budgets or not isinstance(grant, dict)
                or set(grant) != {"writes", "turns", "authorization_hash"}
                or type(grant["writes"]) is not int or grant["writes"] <= 0
                or type(grant["turns"]) is not int or grant["turns"] < grant["writes"]
                or not isinstance(grant["authorization_hash"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", grant["authorization_hash"])):
            raise ValueError("小节追加额度缺少明确授权或数值无效")
        for key in ("writes", "turns"):
            budgets[sid][key] += grant[key]
    return budgets


def _section_budget(state: dict[str, Any], sid: str) -> dict[str, Any]:
    value = dict(state["section_budgets"].get(sid, {
        "complexity": "basic", "writes": MAX_SECTION_WRITES,
        "turns": MAX_SECTION_WRITES + 2, "max_tokens": 16384,
        "seconds": _prep_seconds() * 0.75,
    }))
    for grant in state.get("autonomy", {}).get("section_grants", {}).get(sid, []):
        value["writes"] += 1
        value["turns"] += 1
        value["seconds"] += grant["seconds"]
    return value


def _planning_policy(version: int = 1) -> dict[str, Any]:
    return {"version": version, "base_calls": MAX_PLAN_TURNS,
            "max_extra_calls": (None if version == 2 else MAX_EXTRA_PLAN_TURNS if version else 0),
            "grants": [], "reviews": [], "decision": ""}


def _plan_progress(previous: dict[str, int], current: dict[str, int]) -> dict[str, Any]:
    """Classify a review change without treating a smaller issue count as proof.

    A repair is progress when it resolves an old issue or lowers its severity.
    New issues are retained as a separate signal: they do not erase the repair,
    but a new-only review cannot consume another author turn.
    """
    old_keys, new_keys = set(previous), set(current)
    resolved = sorted(old_keys - new_keys)
    introduced = sorted(new_keys - old_keys)
    improved = sorted(key for key in old_keys & new_keys
                      if current[key] < previous[key])
    persisted = sorted(key for key in old_keys & new_keys
                       if current[key] == previous[key])
    regressed = sorted(key for key in old_keys & new_keys
                       if current[key] > previous[key])
    return {
        "progress": bool(resolved or improved),
        "resolved": resolved,
        "introduced": introduced,
        "improved": improved,
        "persisted": persisted,
        "regressed": regressed,
    }


def _plan_call_limit(state: dict[str, Any]) -> int:
    policy = state["planning_policy"]
    return int(policy["base_calls"] + len(policy["grants"]))


def _record_plan_progress(state: dict[str, Any], sections: list[dict[str, Any]],
                          checked: dict[str, Any]) -> None:
    policy = state["planning_policy"]
    if (policy["version"] not in (1, 2) or checked.get("failure_type") in {
            "review_unavailable", "deadline_exhausted", "budget_exhausted"}):
        return
    problems: dict[str, int] = {}
    ranks = {"partial": 1, "uncertain": 2, "unsupported": 3}
    for issue in checked.get("issues", []):
        for sid in issue.get("section_ids", []):
            key = json.dumps([sid, issue.get("failure_type"), issue.get("target_field")])
            problems[key] = max(problems.get(key, 0), ranks.get(issue.get("verdict"), 3))
    if checked.get("errors") and not problems:
        return
    history = policy["reviews"]
    candidate_hash = digest(sections)
    if history and history[-1]["candidate_hash"] == candidate_hash:
        return
    previous = history[-1]["issues"] if history else {}
    progress_info = (review_progress(previous, problems, history=history)
                     if policy["version"] == 2 else _plan_progress(previous, problems))
    history.append({"candidate_hash": candidate_hash, "issues": problems, **progress_info})
    if (len(history) >= 3 and problems
            and all(not review["progress"] for review in history[-2:])):
        policy["decision"] = (
            "连续两轮复审没有解决旧问题或降低严重性,保留草稿和缺口;"
            + json.dumps(progress_info, ensure_ascii=False, sort_keys=True))
        stop(state, "quality_rejected", policy["decision"])


def _record_cost_plan_review(
    state: dict[str, Any], sections: list[dict[str, Any]], checked: dict[str, Any],
    material: dict[str, Any], learning_goal: str, baseline: list[dict[str, Any]] | None,
) -> None:
    if not cost_control_enabled():
        return
    from app.services.evidence_review import _plan_issues_valid, plan_review_policy_binding
    from app.services.publication import _normalize_model_review, _planning_claims

    raw = checked.get("review") or {}
    claims = _planning_claims(sections, material, learning_goal, baseline)
    normalized, _diagnostics = _normalize_model_review(raw, claims)
    policy = plan_review_policy_binding()
    by_id = {claim["id"]: claim for claim in claims}
    items = raw.get("items")
    if (not claims or not isinstance(items, list)
            or len(items) != len(claims)
            or any(not isinstance(item, dict) or item.get("id") not in by_id for item in items)
            or len({item["id"] for item in items}) != len(claims)
            or raw.get("error")
            or raw.get("input_hash") != digest(claims)
            or any(raw.get(key) != value for key, value in policy.items())
            or any(item["verdict"] == "unreviewed" for item in normalized["items"])
            or any(not _plan_issues_valid(item, by_id[item["id"]]) for item in items)):
        return
    ranks = {"partial": 1, "uncertain": 2, "unsupported": 3}
    issues: dict[str, int] = {}
    for issue in checked.get("issues", []):
        for sid in issue.get("section_ids", []):
            key = json.dumps([sid, issue.get("failure_type"), issue.get("target_field")])
            issues[key] = max(issues.get(key, 0), ranks.get(issue.get("verdict"), 3))
    result_fields = ("reviewer", "prompt_hash", "input_hash", "claim_hashes", "items")
    result = {key: raw.get(key) for key in result_fields}
    gap_review = raw.get("material_gap_review")
    if isinstance(gap_review, dict):
        result["material_gap_review"] = {key: gap_review.get(key) for key in result_fields}
    cost_business.record_review(state, key="plan", candidate_hash=digest(sections),
        input_hash=digest(claims), policy=policy,
        scope={"material_hash": state["material_hash"], "learning_goal": learning_goal},
        receipt=raw, issues=issues,
        review_identity={"kind": "canonical_result", "result": result},
        source={"audit_path": checked["audit_path"], "review_hash": digest(raw)})


def _cost_prep_decision(state: dict[str, Any], stage: str) -> dict[str, Any]:
    if stage.startswith("section:"):
        sid = stage.removeprefix("section:")
        budget = _section_budget(state, sid)
        used: int | dict[str, int] = {"writes": state["write_attempts"].get(sid, 0),
                                     "content_calls": _content_calls(state, stage)}
        base: int | dict[str, int] = {"writes": budget["writes"], "content_calls": budget["turns"]}
    else:
        used = _content_calls(state, "plan") + _content_calls(state, "plan_repair")
        base = MAX_PLAN_TURNS
    return cost_business.prep_decision(state, stage, used=used, base=base)


def _cost_action_hash(state: dict[str, Any], stage: str) -> str:
    if stage in {"plan", "plan_repair"}:
        return digest([state.get("plan"), state.get("planning_draft", {}).get("sections"),
                       state.get("planning_lookup_ids"),
                       state.get("planning_draft", {}).get("lookup_evidence_ids")])
    sid = stage.removeprefix("section:")
    return digest([state.get("candidate_section"), state.get("feedback", {}).get(sid, {}).get(
        "rejected_section"), state.get("written_sections")])


def _planning_body_reserve(sections: list[dict[str, Any]],
                           material: dict[str, Any]) -> tuple[dict[str, int], int]:
    allocations = _allocate_sections(sections)
    evidence = {item["id"]: item for item in material_evidence(material)}
    units = 16384
    seconds = 0
    for section in sections:
        package = [evidence[eid] for eid in section["evidence_ids"] if eid in evidence]
        units += (allocations[section["id"]]["max_tokens"] + 16384
                  + 2 * len(json.dumps(package, ensure_ascii=False).encode()) + 8192)
        seconds += 30 * {"basic": 1, "intermediate": 2, "complex": 3}[
            section.get("complexity", "basic")]
    calls = 1 + 2 * len(sections)
    return {"logical_calls": calls, "attempts": calls, "token_units": units}, seconds


def _grant_plan_turn(
    state: dict[str, Any], material: dict[str, Any], *,
    budget: CallBudget | None = None, available_seconds: float | None = None,
    shared: dict[str, float] | None = None,
    alternative_evidence: str | None = None,
) -> bool:
    policy = state["planning_policy"]
    if cost_control_enabled():
        result = _cost_prep_decision(state, "plan")
        policy["decision"] = result["reason_code"]
        return bool(result["allowed"])
    history, grants = policy["reviews"], policy["grants"]
    draft = state["planning_draft"]

    def deny(reason: str) -> bool:
        policy["decision"] = reason
        return False

    autonomous = policy["version"] == 2 and bool(state.get("autonomy"))
    if not autonomous and (policy["version"] != 1
                           or len(grants) >= policy["max_extra_calls"]):
        return deny("规划内容调用额度已用完,不再追加")
    alternative = autonomous and alternative_evidence is not None
    if (state["halt_reason"] or not draft or not history
            or (not alternative and (not history[-1]["progress"] or not history[-1]["issues"]))
            or _content_calls(state, "plan") != _plan_call_limit(state)
            or history[-1]["candidate_hash"] != draft["candidate_hash"]
            or grants and grants[-1]["review_hash"] == draft["candidate_hash"]):
        return deny("没有新的有效复审进展,不追加规划额度")
    if any(issue.get("failure_type") in {"missing_evidence", "review_unavailable"}
           for issue in draft.get("issues", [])):
        return deny("规划仍缺必要材料或完整审查,不追加规划额度")
    budget = budget if budget is not None else current_budget()
    if budget is None:
        return deny("缺少父预算账本,不追加规划额度")
    reserve, body_seconds = _planning_body_reserve(draft["sections"], material)
    snapshot = budget.snapshot()
    limits = snapshot["limits"]
    available = {
        "logical_calls": limits["logical_calls"] - limits["final_calls"]
        - len(snapshot["logical_calls"]) - reserve["logical_calls"],
        "attempts": limits["attempts"] - limits["final_attempts"]
        - len(snapshot["attempts"]) - reserve["attempts"],
        "token_units": limits["token_units"] - limits["final_token_units"]
        - sum(item["reserved_units"] for item in snapshot["attempts"]) - reserve["token_units"],
    }
    targets = set(_plan_patch_fields(draft))
    claims = [claim for claim in state["plan_review"].get("claims", [])
              if claim.get("section_id") in targets or claim.get("id") == "plan:coverage"]
    review_calls = 2 * len(targets) + 1 + budget.remaining()["review_retries"]
    prompt_bytes = len(str(state["plan_review"].get("prompt", "")).encode())
    required = {
        "logical_calls": 1 + review_calls, "attempts": 2 * (1 + review_calls),
        "token_units": len(json.dumps(_plan_repair_context(state, material),
                                     ensure_ascii=False).encode()) + MAX_PLAN_OUTPUT_TOKENS
        + sum(len(json.dumps(claim, ensure_ascii=False).encode()) for claim in claims)
        + review_calls * (32768 + prompt_bytes),
    }
    if autonomous:
        context = current_harness_context()
        ledger = context.ledger.data if context is not None else None
        shared = shared or (shared_capacity(ledger) if ledger else None)
        if shared is None:
            return deny("autonomy_shared_resources_unavailable")
        protected = downstream_reserve(len(draft["sections"]),
            pending_sections=len(draft["sections"]), block_count=0, ledger=ledger)
        available.update(seconds=min(shared["seconds"], available_seconds
            if available_seconds is not None else remaining_seconds(state["deadline"])),
            model_attempts=shared["model_attempts"])
        # Available above already subtracts the legacy body/final reservation.
        # Compare once against the larger, explicitly estimated whole remainder.
        for key in ("logical_calls", "attempts", "token_units"):
            available[key] += reserve[key]
        required.update(seconds=PLAN_EXTENSION_SECONDS,
                        model_attempts=required["attempts"])
        decision = continuation_decision(history, available=available,
            required=required, reserve=protected,
            alternative_evidence=alternative_evidence)
        state["autonomy"]["decision"] = decision
        if not decision["allowed"]:
            return deny(str(decision["reason_code"]))
        grants.append({"after_calls": _content_calls(state, "plan"),
            "review_hash": draft["candidate_hash"], "elapsed_s": state["elapsed_s"],
            "reserve": reserve, "body_seconds": body_seconds,
            "required": required, "available": available,
            "authorization_hash": digest(state["autonomy"]["policy"]),
            "autonomy_decision": decision})
        policy["decision"] = "自主续行:候选变化且净改善,保留后续工作后追加一次规划调用"
        return True
    if any(available[key] < value for key, value in required.items()):
        return deny("保留正文与终审后资源不足以追加修订和复审")
    seconds = (remaining_seconds(state["deadline"])
               if available_seconds is None else available_seconds)
    if seconds < body_seconds + PLAN_EXTENSION_SECONDS:
        return deny("保留正文与终审后时间不足以追加规划修订")
    grants.append({"after_calls": _content_calls(state, "plan"),
                   "review_hash": draft["candidate_hash"], "elapsed_s": state["elapsed_s"],
                   "reserve": reserve, "body_seconds": body_seconds, "required": required,
                   "available": available})
    policy["decision"] = "复审问题减少且未新增缺口,保留正文和终审后追加一次规划调用"
    return True


@contextmanager
def _planning_resources(state: dict[str, Any], material: dict[str, Any]) -> Iterator[None]:
    grants = state["planning_policy"]["grants"]
    if cost_control_enabled() or not grants:
        yield
        return
    grant = grants[-1]
    reserve, body_seconds = _planning_body_reserve(state["planning_draft"]["sections"], material)
    reserve = {key: max(value, grant["reserve"][key]) for key, value in reserve.items()}
    previous = state["active_deadline"]
    elapsed = state["elapsed_before"] + time.perf_counter() - state["clock_started"]
    remaining = max(0.0, PLAN_EXTENSION_SECONDS - max(0.0, elapsed - grant["elapsed_s"]))
    state["active_deadline"] = min(previous - max(body_seconds, grant["body_seconds"]),
                                   time.perf_counter() + remaining)
    try:
        with protect_budget(reserve):
            yield
    finally:
        state["active_deadline"] = previous


def _restore_runtime(state: dict[str, Any], saved: dict[str, Any]) -> None:
    if saved.get("material_hash") and saved["material_hash"] != state["material_hash"]:
        raise ValueError("冻结材料已变化,证据ID不可跨材料沿用;原额度与草稿保留")
    runtime = saved.get("runtime", {})
    if not isinstance(runtime, dict):
        raise ValueError("恢复规划的修订记录损坏")
    if runtime.get("schema_version", 1) not in (1, 2):
        raise ValueError("恢复协议版本不支持,保留产物后停止")
    for key in _RUNTIME_KEYS:
        if key not in runtime:
            continue
        value = runtime[key]
        if type(value) is not type(state[key]):
            raise ValueError("恢复规划的修订预算损坏")
        state[key] = value
    if "autonomy" not in runtime:
        state["autonomy"] = {}
    autonomy = state["autonomy"]
    if autonomy and (autonomy.get("policy") != resource_policy()
                     or (autonomy["policy"].get("version") != "hy4-autonomy-v1"
                         and not cost_control_enabled())
                     or not isinstance(autonomy.get("section_reviews"), dict)
                     or not isinstance(autonomy.get("section_grants"), dict)):
        raise ValueError("自主政策或进展账本与新任务授权不匹配")
    if "planning_policy" not in runtime:
        state["planning_policy"] = _planning_policy(version=0)
    policy = state["planning_policy"]
    if (policy["version"] == 2) != bool(autonomy):
        raise ValueError("自主规划政策与任务授权不匹配")
    if (set(policy) != set(_planning_policy()) or type(policy["version"]) is not int
            or policy["version"] not in (0, 1, 2) or policy["base_calls"] != MAX_PLAN_TURNS
            or not isinstance(policy["grants"], list) or not isinstance(policy["reviews"], list)
            or not isinstance(policy["decision"], str)
            or policy["max_extra_calls"] != (max(MAX_EXTRA_PLAN_TURNS, len(policy["grants"]))
                if policy["version"] == 1 else None if policy["version"] == 2 else 0)
            or any(not isinstance(grant, dict)
                   or not isinstance(grant.get("authorization_hash"), str)
                   or not re.fullmatch(r"[0-9a-f]{64}", grant["authorization_hash"])
                   for grant in policy["grants"][MAX_EXTRA_PLAN_TURNS:])
            or (policy["version"] != 2
                and len(policy["grants"]) > policy["max_extra_calls"])):
        raise ValueError("恢复规划的追加额度策略损坏")
    for index, grant in enumerate(policy["grants"]):
        if (not isinstance(grant, dict) or grant.get("after_calls") != MAX_PLAN_TURNS + index
                or not isinstance(grant.get("review_hash"), str)
                or type(grant.get("elapsed_s")) not in (int, float)
                or not math.isfinite(grant["elapsed_s"])
                or not 0 <= grant["elapsed_s"] <= state["elapsed_s"]
                or type(grant.get("body_seconds")) is not int or grant["body_seconds"] < 0
                or not isinstance(grant.get("reserve"), dict)
                or set(grant["reserve"]) != {"logical_calls", "attempts", "token_units"}
                or any(type(value) is not int or value < 0
                       for value in grant["reserve"].values())):
            raise ValueError("恢复规划的追加额度记录损坏")
    if any(not isinstance(review, dict) or not isinstance(review.get("candidate_hash"), str)
           or not isinstance(review.get("issues"), dict)
           or type(review.get("progress")) is not bool
           or any(not isinstance(key, str) or type(rank) is not int or rank not in (1, 2, 3)
                  for key, rank in review["issues"].items()) for review in policy["reviews"]):
        raise ValueError("恢复规划的复审进展记录损坏")
    for index, review in enumerate(policy["reviews"]):
        previous = policy["reviews"][index - 1]["issues"] if index else {}
        progress_info = (review_progress(previous, review["issues"],
            history=policy["reviews"][:index]) if policy["version"] == 2
            else _plan_progress(previous, review["issues"]))
        # Older checkpoints only stored the boolean. Preserve those records;
        # new checkpoints carry the full classification and must match it.
        if (review["progress"] != progress_info["progress"]
                and not any(key in review for key in (
                    "resolved", "introduced", "improved", "persisted", "regressed"))):
            raise ValueError("恢复规划的复审进展记录损坏")
        if any(review.get(key) != progress_info[key] for key in (
                "resolved", "introduced", "improved", "persisted", "regressed")
                if key in review):
            raise ValueError("恢复规划的复审分类记录损坏")
    grant_hashes = [grant["review_hash"] for grant in policy["grants"]]
    if (len(grant_hashes) != len(set(grant_hashes))
            or any(not any(review["candidate_hash"] == grant["review_hash"]
                           and (review["progress"] or (
                               isinstance(grant.get("authorization_hash"), str)
                               and re.fullmatch(r"[0-9a-f]{64}", grant["authorization_hash"])))
                           for review in policy["reviews"]) for grant in policy["grants"])
            or any(grant["after_calls"] > _content_calls(state, "plan")
                   for grant in policy["grants"])):
        raise ValueError("恢复规划的追加额度与调用记录不一致")
    if not math.isfinite(state["prep_seconds"]) or state["prep_seconds"] <= 0:
        raise ValueError("恢复规划的总时间配置损坏")
    if state["plan_revision"] < 0 or any(
        not isinstance(sid, str) or type(count) is not int or count < 0
        for field in ("write_attempts", "stage_calls")
        for sid, count in state[field].items()
    ) or not math.isfinite(state["elapsed_s"]) or state["elapsed_s"] < 0:
        raise ValueError("恢复规划的修订预算损坏")
    if any(not math.isfinite(state[key]) or state[key] < 0
           for key in ("reserved_time_s", "charged_unknown_time_s")):
        raise ValueError("恢复规划的时间预占损坏")
    state["charged_unknown_time_s"] += state["reserved_time_s"]
    state["reserved_time_s"] = 0.0
    draft = state["planning_draft"]
    if (state["plan_lookups"] < 0
            or (not cost_control_enabled() and state["plan_lookups"] > MAX_PLAN_LOOKUPS)
            or (draft and digest(draft.get("sections")) != draft.get("candidate_hash"))):
        raise ValueError("恢复规划的候选指纹或查证额度损坏")
    if any(not isinstance(stage, str) or not isinstance(failures, list)
           or len(failures) > MAX_CALL_FAILURES
           or len(failures) > state["stage_calls"].get(stage, 0)
           or any(not isinstance(failure, dict)
                  or type(failure.get("call")) is not int
                  or not 1 <= failure["call"] <= state["stage_calls"].get(stage, 0)
                  or not isinstance(failure.get("kind"), str)
                  or type(failure.get("retryable")) is not bool for failure in failures)
           for stage, failures in state["call_failures"].items()):
        raise ValueError("恢复规划的调用失败记录损坏")
    if any(not isinstance(stage, str) or type(count) is not int
           or not 0 <= count <= MAX_TRANSPORT_RETRIES
           or count > sum(_transport_failure(failure)
                          for failure in state["call_failures"].get(stage, []))
           for stage, count in state["transport_retries"].items()):
        raise ValueError("恢复规划的传输重试预算损坏")
    # Upstream feedback returns an accepted Plan to patch mode. Its allocation
    # and all consumed counters still belong to the retained planning draft.
    plan = saved.get("sections") or (draft.get("sections", [])
                                     if state["section_budgets"] else [])
    expected = _allocate_sections(
        plan, state["allocation_seconds"], state["section_write_grants"])
    if autonomy:
        for sid, grants in autonomy["section_grants"].items():
            if (sid not in expected or not isinstance(grants, list)
                    or len({grant["candidate_hash"] for grant in grants}) != len(grants)
                    or any(grant["authorization_hash"] != digest(autonomy["policy"])
                        or not grant["decision"]["allowed"]
                        or not math.isfinite(grant["seconds"]) or grant["seconds"] < 0
                        or grant["after_writes"] > state["write_attempts"].get(sid, 0)
                        or grant["after_calls"] > _content_calls(state, f"section:{sid}")
                        for grant in grants)):
                raise ValueError("自主小节追加记录与授权或历史消耗不匹配")
    if "section_budgets" in runtime:
        actual = state["section_budgets"]
        if (actual.keys() != expected.keys() or any(
                not isinstance(actual[sid], dict)
                or set(actual[sid]) not in (set(budget), set(budget) - {"seconds"})
                or any(budget.get(key) != value for key, value in actual[sid].items())
                for sid, budget in expected.items())):
            raise ValueError("恢复规划的小节额度损坏或复杂度被改变")
    state["section_budgets"] = {
        sid: {**budget, **state["section_budgets"].get(sid, {})}
        for sid, budget in expected.items()}
    state["historical_attempts_unknown"] = bool(
        runtime.get("historical_attempts_unknown", not runtime))
    state["plan_revision"] = max(1, state["plan_revision"]) if plan else 0
    for sid, count in state["write_attempts"].items():
        if (count >= _section_budget(state, sid)["writes"] and sid in state["feedback"]
                and not state["autonomy"] and not cost_control_enabled()):
            state["section_stops"][sid] = "本节写入额度已用完"
            if state["halt_reason"].startswith(f"{sid}:"):
                state["halt_reason"] = ""
    if "stop_code" not in runtime:
        state["stop_code"] = migrate_stop(state["halt_reason"])
        state["resume_policy"] = POLICIES[state["stop_code"]]
    if (state["stop_code"] not in POLICIES
            or state["resume_policy"] != POLICIES[state["stop_code"]]
            or any(stage != "plan" or type(count) is not int
                   or not 0 <= count <= MAX_PROTOCOL_RETRIES
                   for stage, count in state["protocol_retries"].items())):
        raise ValueError("恢复停止状态或协议纠错额度损坏")
    state["schema_version"] = 2
    if runtime.get("schema_version") != 2:
        state["historical_attempts_unknown"] = True
        stop(state, "failed_integrity", "历史恢复记录缺少完整父预算,保留原件,请先盘点迁移")
    if unverified_material_gap(state):
        stop(state, "review_unavailable", "历史局部缺证意见须复核冻结材料,不补发预算")
    cost_business.validate(state)
    if state["stop_code"] == "review_unavailable" and (cost_control_enabled()
            or state["elapsed_s"] < state["prep_seconds"]):
        state["resume_review"] = True
        if state["plan"] is None:
            state["phase"] = "planning"
        stop(state, "", "")

PREP_PROMPT = """你是教材作者,把备课材料写成一份 v2 书页课件(滚动文章:节→块,给「读」不给「念」)。

{position}

# 备课材料(每条带证据 ID,缺原文的材料明确待审)
{material}

# 学员已有课程(判断先修关系用;学习路线的学习顺序就靠它生长)
{existing}

init_course 时填 depends_on:本课内容**预设**了哪门已有课的概念,就填它,
格式 [{{"id":"已有课id","reason":"为什么先学它(一句话)"}}]。
- id 只能取上面清单里的,不许编造;至多 2 门(先修链宁短勿长)
- 独立入门课/什么都不预设 → 填 []。判断标准:删掉那门课的知识,本课还讲不讲得通?

# 第一步:submit_plan(规划先行,人审通过才能动笔)
sections: [{{"id":"s1-xxx(英文slug)","heading":"节标题",
"has_quiz":true,"evidence_ids":["g1p1"],"covers":"材料组名(展示用)"}}]
- 3~9 节,每节一个论点群;带复述检查点(has_quiz)的节 ≥3(材料组不足 3 组时每组都带)
- evidence_ids 是本节规划、写作和审查共用的唯一证据包,显式分配所需的全部ID;
  各节证据并集须覆盖每个材料组,同一证据可分配多节,covers由程序按ID推导
- 本节问题、判分引用其它组证据时,必须把ID分配给本节,不能指望别节的证据自动共享
- goal 说明本节承担的目标操作;各节合起来完成整课目标,不要求每节覆盖全部目标
- 围绕整课学习目标精简拆节,参考材料丰富不等于每条事实都要新增学习目标。
  has_quiz=false的承接/背景节不承诺独立应用考核;核心操作须在检查点实际考到。
- 有考核的节提交 goal_check={{"checks":[{{"operation":"一项可观察的目标操作",
  "question":"考查这项操作的具体应用任务","pass_rule":"这项操作必须答出的条件"}}]}}。
  逐项覆盖本节goal承诺的操作,每项都必须答对,题目和总通过条件由程序组装;
  不要另写question/pass_rule总文本,不可在单项内写“答出其它几项即可通过”。
  一项check对应一个可观察操作,字段和边界写入该项判分,不要把每条背景事实拆成一道题。
  多SDK分别标明协议与题目场景,不能把不同SDK字段拼成一段实际消息流。
- 每节填 complexity=basic/intermediate/complex 和 complexity_reason(具体任务与难点)。
  单概念解释=basic;关系/条件分支/应用=intermediate;跨协议/代码推演/多条件诊断=complex。
  篇幅长、来源多或证据缺失不代表复杂;材料缺口必须报告,不能用加额度替代补证。
- 规划会给人审;被给修改意见就按意见重排再交
- 初次完整提交后,失败项改用patches和expected_candidate_hash定点修正,不要重交整课。
  补充具体协议字段前须同步补足本节evidence_ids,通用流程优先用原文支持的中性表述。
- 应用题与判分先经过依据审查。后续如审查发现约定本身有错,用 submit_plan 重交相同节序,
  仅修正被拒节的 goal_check,并给 revision_reason 和反馈中的 expected_revision
- 每节初写后有两次基础修订,复杂节可按冻结额度追加;重复原稿不会完成修订

{shared_style}

# 流程
1. 当前仅用 submit_plan 提交规划;材料不足以承担目标时明确报告缺口
2. 规划通过后由程序另外派发建骨架与逐节任务,不要提前调用其它工具
3. 逐节写作、终验和停止报告均由程序推进,不需要模型主动收尾"""


# 共享段:块型纪律与文风红线(全量/续写两套 prompt 共用,防止漂移)。值为 format 后形态(单花括号)。
_SHARED_STYLE = """# 块型菜单(blocks 数组,type 必须精确匹配)
- p 段落(主力):{"type":"p","text":"书面 prose 一段,3~6 句,支持**加粗**与 `行内代码`"}
- diagram 示意图(每课 1~3 张,只画流程/结构/关系):
  {"type":"diagram","lang":"mermaid","code":"graph TD\\n  A[输入] --> B[输出]","caption":"图题"}
  ⚠ 只写保守的 graph TD / graph LR;节点文本别带括号引号等特殊字符——语法错前端会降级成代码块
- code:{"type":"code","language":"python","code":"真实可读的示例","caption":"说明"}
- table:{"type":"table","header":["…"],"rows":[["…"]],"caption":"表题"}
- callout:{"type":"callout","kind":"tip|warn|note","text":"关键结论或容易踩的坑"}
- quiz 复述检查点(has_quiz 的节末必放):
  {"type":"quiz","id":"<节id>-cp","question":"复述问题","hint":null,"pass_rule":"具体可判的通过标准"}
- flashcards(选配,每节 0~2 张):{"type":"flashcards","cards":[{"front":"问","back":"答"}]}

# 文风(书面 prose)
一段只讲一个论点;术语首现给一句白话解释;类比保留但别滥用。
先例后抽象:抽象概念/术语首次出现在正文时,同节必须已先给出具体例子或场景;
例子照常走 exemplary 申报,不借例子引入新的无据事实。
禁课堂腔(「接下来我们」「好了,以上就是」「让我们」);不写「本课将介绍」,
第一节直接进主题。每节 2~4 个 p 块,宁短勿凑。

# 检查点纪律(教学闸)
quiz 的 question 问「关系/区别/步骤/为什么」这类要动脑复述的,别问填空「是什么」;
pass_rule 写具体判定标准(例:「答出四层名称和顺序」),批改 agent 靠它判;
id 固定用「<节id>-cp」。

# 原文证据
材料每条标有证据[g1p1]等 ID。承载该要点的块填 "evidence_ids":["g1p1"];
只用材料中实际存在的 ID,关键数字/版本/规范断言必须关联对应证据。
原文摘录保持原语言,正文可解释改写;不扩大原文的适用条件。
成绩数字不等于受控对照,不得无依据归因为全部提升来自某组件;组合系统不等于贡献各占一半。
个别团队案例不得概括所有团队;评分方式按目标选择,不得排成固定可靠性顺序。
标为 unsupported 的要点不要作为事实使用;partial/uncertain/unreviewed 如实保留限制。
练习、自造示例、类比可留空 evidence_ids,但必须显式写 "exemplary": true 申报这是示例——
未申报的无出处内容会被门禁按事实打回;示例必须贴合本课已溯源的知识点、帮助理解,
不能借例子引入新的无据事实断言。
引用只建立追溯关系,不能声称正文已被事实核验。

""" + (
    PITFALL_RULE + "\n\n" + DEV_LANDING_RULE + "\n\n" + OFF_THE_SHELF_RULE
    + "\n\n" + TRACEABLE_CLAIM_RULE + "\n\n" + STAY_WITHIN_EVIDENCE_RULE
    + "\n\n" + QUIZ_FAIRNESS_RULE + "\n"
)


# ---------- 工具实现(闭包持有课件路径与材料来源) ----------


def _course_path(course_id: str) -> Path:
    return course_path(settings.courses_dir, course_id)


def _op_log(course_id: str, op: str, message: str) -> None:
    """课件操作日志(P5·T4,#27):append-only 一行一操作,人审可见「课件经历了什么」。"""
    if not course_id:
        return
    p = course_path(settings.data_dir / "research", course_id, ".log.md")
    ts = time.strftime("%H:%M:%S")
    with artifact_lock(p):
        previous = p.read_bytes() if p.exists() else f"# {course_id} 课件操作日志\n".encode()
        atomic_bytes(p, previous + f"- `{ts}` **{op}** — {message[:160]}\n".encode())


def _load(path: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        label = "规划" if path.name.endswith(".plan.json") else "产物"
        raise ValueError(f"{label}损坏或不可读取,保留原文件并停止:{path.name}") from error
    if not isinstance(d, dict):
        raise ValueError(f"产物结构损坏,保留原文件并停止:{path.name}")
    return d


def _course_ids() -> set[str]:
    """现有课程 id 集(先修引用的合法域)。"""
    return {p.name[: -len(".csl.json")] for p in settings.courses_dir.glob("*.csl.json")}


def _course_brief() -> str:
    """现有课程速览(注入备课 prompt,判断先修关系用)。一行一门:id | 标题 | 大纲。

    v2 读节 heading、v1 读页标题(迁移期双版本);每门截 9 条、每条 20 字。
    """
    lines: list[str] = []
    for p in sorted(settings.courses_dir.glob("*.csl.json")):
        d = _load(p)
        if d is None:
            continue
        units = d.get("sections") or d.get("pages") or []
        outline = "/".join(
            str(
                u.get("heading")
                or u.get("title")
                or u.get("eyebrow")
                or u.get("id", "")
            )[:20]
            for u in units[:9]
        )
        lines.append(f"- {d.get('id')} | {d.get('title', '')} | 大纲:{outline}")
        if len(lines) >= 40:
            lines.append("- (其余课程略——先修 id 只可能取自上面列出的)")
            break
    if not lines:
        return "(学员还没有任何课程,本课是第一门,depends_on 填空数组 [])"
    return "\n".join(lines)


def _plan_path(course_id: str) -> Path:
    return course_path(settings.data_dir / "research", course_id, ".plan.json")


def _save_plan(course_id: str, plan: list[dict[str, Any]], groups: list[str],
               binding: dict[str, Any] | None = None, learning_goal: str = "",
               runtime: dict[str, Any] | None = None, fingerprint: str = "") -> None:
    """规划独立于发布课件,原子替换避免中断留下半份 JSON。"""
    path = _plan_path(course_id)
    if binding:
        from app.core.job_store import ensure_active

        ensure_active(binding)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "course_id": course_id, "sections": plan, "groups": groups,
               "learning_goal": learning_goal}
    if fingerprint:
        payload["material_hash"] = fingerprint
    if runtime is not None:
        payload["runtime"] = {key: runtime[key] for key in _RUNTIME_KEYS}
    if binding:
        payload.update(job_binding_id=binding["id"], material_hash=binding["material_hash"])
    if binding:
        from app.core.job_store import save_plan

        save_plan(binding, path, payload)
    else:
        atomic_json(path, payload)


def _valid_goal_check(check: Any) -> bool:
    from app.services.publication import compile_goal_check

    try:
        return bool(compile_goal_check(check) == check)
    except ValueError:
        return False


def _goal_check_ref(state: dict[str, Any], item: dict[str, Any]) -> dict[str, Any] | None:
    check = item.get("goal_check")
    return ({"revision": state["plan_revision"], "check_hash": digest(check)}
            if _valid_goal_check(check) else None)


def _revision_issues(state: dict[str, Any], sid: str) -> list[dict[str, Any]]:
    item: dict[str, Any] = next((part for part in state["plan"] or [] if part["id"] == sid), {})
    check = item.get("goal_check")
    return [issue for issue in state["feedback"].get(sid, {}).get("issues", [])
            if isinstance(issue, dict)
            and issue.get("contract_hash") == digest(check)
            and issue.get("issue_type") in {"evidence_unsupported", "goal_mismatch",
                                           "missing_evidence"}
            and issue.get("target_field") in {"goal_check.question", "goal_check.pass_rule"}
            and issue.get("verdict") in {"partial", "unsupported", "uncertain"}]


def _plan_delivery_errors(course: dict[str, Any], plan: list[dict[str, Any]] | None,
                          learning_goal: str = "") -> list[str]:
    """只验可确定的规划兑现;covers 是写作约定,不冒充语义覆盖证明。"""
    if not plan:
        return ["还没有通过的课程规划——先 submit_plan"]
    sections = course.get("sections", [])
    ids = [s.get("id") for s in sections]
    planned_ids = [s["id"] for s in plan]
    errors = []
    if len(ids) != len(set(ids)):
        errors.append("实际课件存在重复节 id,按规划保留唯一一节")
    for item in plan:
        sid = item["id"]
        section = next((s for s in sections if s.get("id") == sid), None)
        if section is None:
            errors.append(f"规划节 {sid}「{item['heading']}」尚未交付,用 write_section 补齐")
        elif item["has_quiz"] and not any(
            b.get("type") == "quiz" and str(b.get("pass_rule") or "").strip()
            for b in section.get("blocks", [])
        ):
            errors.append(f"规划节 {sid} 缺少带明确 pass_rule 的测验,重交同 id 修正")
        check = item.get("goal_check")
        if isinstance(check, dict) and _valid_goal_check(check) and section is not None and not any(
            b.get("type") == "quiz" and b.get("question") == check["question"]
            and b.get("pass_rule") == check["pass_rule"] for b in section.get("blocks", [])
        ):
            errors.append(f"规划节 {sid} 未交付约定的目标应用题与判分标准")
        if section is not None and "evidence_ids" in item:
            refs = {eid for block in section.get("blocks", [])
                    for eid in block.get("evidence_ids", [])}
            unassigned = sorted(refs - set(item["evidence_ids"]))
            if unassigned:
                errors.append(f"{sid}:evidence_not_assigned 本节引用了未分配证据:{unassigned}")
    if learning_goal and not any(_valid_goal_check(item.get("goal_check")) for item in plan):
        errors.append("规划缺大纲目标应用题,不能只交概念复述;需补交目标验收规划")
    extra = [sid for sid in ids if sid not in planned_ids]
    if extra:
        errors.append(f"课件含规划外节 {extra},需按原规划修正")
    if not extra and len(ids) == len(planned_ids) and ids != planned_ids:
        errors.append("实际节顺序与规划不符,按原规划逐节重交修正")
    return errors


def _template_plan(groups: list[str], subtopic: str) -> list[dict[str, Any]]:
    """静态默认规划(两次规划未过时兜底,DeepTutor #25「永不空转」):
    首节 intro + 每材料组一节;末 3 组带检查点(不足 3 组则全带)。"""
    quiz_groups = set(groups[-3:]) if len(groups) >= 3 else set(groups)
    secs: list[dict[str, Any]] = [
        {"id": "s0-intro", "heading": f"{subtopic}:这门课讲什么", "has_quiz": False, "covers": ""}
    ]
    for i, g in enumerate(groups, 1):
        secs.append(
            {"id": f"s{i}", "heading": g[:30], "has_quiz": g in quiz_groups, "covers": g}
        )
    return secs


def _merge_plan_patches(
    draft: dict[str, Any], patches: Any, expected_hash: str | None,
) -> list[dict[str, Any]]:
    if (not draft or expected_hash != draft.get("candidate_hash")
            or digest(draft.get("sections")) != expected_hash):
        raise ValueError("候选版本已变化,须使用当前expected_candidate_hash,不能重放旧补丁")
    if not isinstance(patches, list) or not patches or len(patches) > 9:
        raise ValueError("patches须为1~9个具名节补丁")
    sections: list[dict[str, Any]] = copy.deepcopy(draft["sections"])
    by_id = {item["id"]: item for item in sections}
    permissions = _plan_patch_fields(draft)
    seen = set()
    for patch in patches:
        if not isinstance(patch, dict) or not isinstance(patch.get("id"), str):
            raise ValueError("每个补丁必须带实际节id")
        sid = patch["id"]
        if sid in seen or sid not in by_id:
            raise ValueError("补丁节id重复或不存在")
        seen.add(sid)
        if sid not in permissions:
            raise ValueError(f"{sid}:没有拒绝意见,不得改动已通过节")
        fields = set(permissions[sid])
        if set(patch) - {"id", "goal_check", "evidence_ids", "complexity_reason",
                         "goal", "complexity"}:
            raise ValueError("局部补丁只能修正题面/判分/被拒理由和追加证据,"
                             "目标与复杂度须有明确字段授权;节序不得变更")
        item = by_id[sid]
        for field in ("goal", "complexity"):
            if field not in patch:
                continue
            if field not in fields:
                raise ValueError(f"{field}未被审查明确拒绝,不得变更")
            value = patch[field]
            if (not isinstance(value, str) or not value.strip()
                    or (field == "complexity" and value not in {
                        "basic", "intermediate", "complex"})):
                raise ValueError(f"{field}修订值无效")
            item[field] = value
        if "complexity_reason" in patch:
            reason = patch["complexity_reason"]
            if ("complexity_reason" not in fields
                    or not isinstance(reason, str) or not reason.strip()):
                raise ValueError("仅可修正被拒的非空complexity_reason,不得变更复杂度等级")
            item["complexity_reason"] = reason
        if "evidence_ids" in patch:
            ids = patch["evidence_ids"]
            if (not isinstance(ids, list) or any(not isinstance(eid, str) for eid in ids)
                    or len(ids) != len(set(ids)) or not set(item["evidence_ids"]) <= set(ids)):
                raise ValueError("补证只能追加当前材料的证据ID,不得删除已有证据或重复分配")
            item["evidence_ids"] = ids
        if "goal_check" in patch:
            check = patch["goal_check"]
            if isinstance(check, dict) and "checks" in check:
                from app.services.publication import compile_goal_check

                if ("goal_check.checks" not in fields
                        or set(check) != {"checks"}):
                    raise ValueError("逐项考核只能修正被拒考核,提交checks即可")
                item["goal_check"] = compile_goal_check(check)
                item["has_quiz"] = True
                continue
            if item.get("goal_check", {}).get("checks"):
                raise ValueError("逐项考核必须修正checks,不得绕过必答项单改总题面或通过规则")
            if (not isinstance(check, dict) or not check
                    or set(check) - {"question", "pass_rule"}
                    or any(not isinstance(value, str) or not value.strip()
                           for value in check.values())):
                raise ValueError("goal_check补丁须为非空question/pass_rule字段")
            if any(f"goal_check.{key}" not in fields for key in check):
                raise ValueError("只能修改拒绝意见定位的考核字段")
            item.setdefault("goal_check", {}).update(check)
    if sections == draft["sections"]:
        raise ValueError("补丁没有实际变化,不能用重交原稿完成修订")
    return sections


def _plan_repair_context(state: dict[str, Any], material: dict[str, Any]) -> dict[str, Any]:
    draft = state["planning_draft"]
    targets = {sid for issue in draft.get("issues", []) for sid in issue.get("section_ids", [])}
    sections = [item for item in draft["sections"] if item["id"] in targets]
    refs = {eid for item in sections for eid in item["evidence_ids"]}
    candidates: dict[str, Any] = {}
    for issue in draft.get("issues", [])[:8]:
        query = (issue.get("original_text", "") + " " + issue.get("reason", ""))[:1000]
        for item in find_material_evidence(material, query, 2):
            candidates[item["id"]] = item
    global_ids = {eid for issue in draft.get("issues", [])
                  for eid in issue.get("gap_verification", {}).get("candidate_evidence_ids", [])}
    candidates.update({item["id"]: item for item in material_evidence(material)
                       if item["id"] in global_ids})
    refs.update(candidates)
    refs.update(draft.get("lookup_evidence_ids", []))
    return {
        "expected_candidate_hash": draft["candidate_hash"],
        "last_patch_error": draft.get("patch_error", ""),
        "issues": draft.get("issues", []), "repair_sections": sections,
        "allowed_patch_fields": _plan_patch_fields(draft),
        "unchanged_goals": [{"id": item["id"], "goal": item.get("goal", item["heading"])}
                            for item in draft["sections"]],
        "evidence": [item for item in material_evidence(material) if item["id"] in refs],
        "candidate_evidence_ids": list(candidates),
        "notice": "候选只是冻结原文检索命中,不代表断言获支持;补证须追加ID并重新通过审查",
        **({"continuation": _cost_prep_decision(state, "plan_repair")} if cost_control_enabled()
           else {"remaining_author_calls": max(
               0, _plan_call_limit(state) - _content_calls(state, "plan")),
                 "planning_budget": {key: state["planning_policy"][key] for key in (
                     "version", "base_calls", "max_extra_calls", "decision")}}),
    }


def _make_tools(
    material_sources: list[dict[str, Any]],
    material_path: str | None = None,
    material_topic: str | None = None,
    material_groups: list[str] | None = None,
    job_binding: dict[str, Any] | None = None,
    evidence_items: list[dict[str, Any]] | None = None,
    learning_goal: str = "",
    material: dict[str, Any] | None = None,
    on_checkpoint: Callable[[dict[str, Any]], None] | None = None,
    section_course: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    groups = material_groups or []
    resources = resource_policy()
    prep_seconds = _prep_seconds()
    state: dict[str, Any] = {
        "course_id": None,
        "plan": None,
        "plan_reviews": 0,
        "plan_revision": 0,
        "plan_review": {},
        "plan_errors": [],
        "plan_history": [],
        "write_attempts": {},
        "feedback": {},
        "last_failures": {},
        "halt_reason": "",
        "written_sections": [],
        "historical_attempts_unknown": False,
        "section_budgets": {},
        "section_write_grants": {},
        "section_stops": {},
        "cost_continuation": {},
        "cost_action_progress": {},
        "cost_decision": {},
        "stage_calls": {},
        "stage_usage": {},
        "elapsed_s": 0.0,
        "reserved_time_s": 0.0,
        "charged_unknown_time_s": 0.0,
        "material_hash": material_hash(material or {}),
        "candidate_plan": {},
        "plan_candidates": [],
        "plan_review_path": "",
        "call_failures": {},
        "rejected_candidates": {},
        "planning_draft": {},
        "plan_lookups": 0,
        "transport_retries": {},
        "schema_version": 2,
        "phase": "planning",
        "stop_code": "",
        "resume_policy": "continue_checkpoint",
        "protocol_retries": {},
        "allocation_seconds": float(prep_seconds * 0.75),
        "prep_seconds": float(prep_seconds),
        "planning_lookup_ids": [],
        "planning_policy": _planning_policy(
            version=2
            if resources
            and (resources["version"] == "hy4-autonomy-v1" or cost_control_enabled())
            and on_checkpoint is not None
            else 1
        ),
        "autonomy": (
            {"policy": dict(resources), "section_reviews": {}, "section_grants": {}, "decision": {}}
            if resources
            and (resources["version"] == "hy4-autonomy-v1" or cost_control_enabled())
            and on_checkpoint is not None
            else {}
        ),
        "frozen_evidence_ids": [item["id"] for item in evidence_items or []],
    }

    def persist() -> None:
        if state.get("clock_started") is not None:
            state["elapsed_s"] = (state["elapsed_before"] + time.perf_counter()
                                  - state["clock_started"] + state["reserved_time_s"])
        if on_checkpoint is not None:
            from app.services.research_progress import CheckpointCommitError

            try:
                snapshot = {
                    "course_id": state["course_id"], "sections": state["plan"],
                    "learning_goal": learning_goal, "material_hash": state["material_hash"],
                    "runtime": {key: state[key] for key in _RUNTIME_KEYS},
                }
                if section_course is not None:
                    snapshot["candidate_section"] = state.get("candidate_section")
                on_checkpoint(copy.deepcopy(snapshot))
                budget = current_budget()
                if state["autonomy"] and budget is not None:
                    records = [{"stage": "plan", "grant": grant}
                               for grant in state["planning_policy"]["grants"]]
                    records.extend({"stage": f"section:{sid}", "grant": grant}
                        for sid, grants in state["autonomy"]["section_grants"].items()
                        for grant in grants)
                    budget.record_continuations(state["autonomy"]["policy"], records)
            except CheckpointCommitError:
                raise
            except Exception as error:
                raise CheckpointCommitError("Prep checkpoint registration failed") from error
            return
        if state["course_id"] and state["plan"] is not None:
            _save_plan(state["course_id"], state["plan"], groups, job_binding, learning_goal, state,
                       state["material_hash"])
        if state.get("runtime_path"):
            path = Path(state["runtime_path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            from app.services.publication import _save_review

            _save_review(path, {"course_id": state["course_id"], "sections": state["plan"],
                               "material_hash": state["material_hash"],
                               "runtime": {key: state[key] for key in _RUNTIME_KEYS}})
        save_state(job_binding, {
            "phase": state["phase"], "stop_code": state["stop_code"],
            "resume_policy": state["resume_policy"], "issues": list(state["plan_errors"])
            + [str(item) for item in state["feedback"].values()],
            "remaining_budget": {"seconds": max(0, state["prep_seconds"] - state["elapsed_s"]),
                "planning_content_calls": max(0, _plan_call_limit(state)
                                               - _content_calls(state, "plan")),
                "planning_extra_calls": len(state["planning_policy"]["grants"])},
            "artifact_locations": {"checkpoint": str(_plan_path(state["course_id"]))
                if state["course_id"] and state["plan"] is not None else
                str(state.get("runtime_path", "")),
                "candidate": state["candidate_plan"].get("audit_path", ""),
                "review": state["plan_review_path"],
                "course": str(_course_path(state["course_id"])) if state["course_id"] else ""},
        })

    state["persist"] = persist

    def failure(sid: str, kind: str, errors: list[str], section: dict[str, Any],
                issues: list[dict[str, Any]] | None = None,
                protocol_errors: list[dict[str, str]] | None = None) -> str:
        signature = digest([section, state.get("submitted_goal_check_ref"), kind,
                            [(i["id"], i["verdict"]) for i in issues or []]])
        last = state["last_failures"].get(sid, {})
        repeats = last.get("repeats", 0) + 1 if last.get("signature") == signature else 1
        state["last_failures"][sid] = {"signature": signature, "repeats": repeats}
        attempts = state["write_attempts"].get(sid, 0)
        limit = _section_budget(state, sid)["writes"]
        if kind == "deadline_exhausted":
            stop(state, "budget_exhausted", "备课墙钟额度耗尽,保留候选和完整缺口后停止")
        elif kind == "budget_exhausted":
            stop(state, kind, "父级资源额度耗尽,保留候选和完整缺口")
        elif kind == "section_deadline":
            state["section_stops"][sid] = "本节时间额度耗尽,保留候选和缺口"
        elif kind == "review_unavailable":
            stop(state, kind, f"{sid}: {kind};保留候选和完整缺口后停止")
        elif (not cost_control_enabled() and attempts >= limit) or repeats >= 2:
            state["section_stops"][sid] = f"{kind};保留本节缺口,继续其它节"
        feedback = {
            "ok": False, "section_id": sid, "failure_type": kind,
            "errors": protocol_errors if protocol_errors is not None else errors,
            "message": "该节未写入,被拒候选已独立保存",
            "issues": [{**item, "action": "按原文修正本块;仅明确的考核约定问题可申请修订规划"}
                       for item in issues or []],
            "attempts_used": attempts, "attempts_limit": limit,
            "plan_revision": state["plan_revision"], "expected_revision": state["plan_revision"],
            "action": "仅修正失败项;考核使用本节冻结引用,不得自行改写规划",
            "halt_reason": state["halt_reason"],
        }
        planned: dict[str, Any] = next((item for item in state["plan"] or []
                                        if item["id"] == sid), {})
        if kind == "plan_mismatch":
            submitted_blocks = section.get("blocks")
            if not isinstance(submitted_blocks, list):
                submitted_blocks = []
            feedback.update(expected_goal_check=planned.get("goal_check"),
                            goal_check_ref=_goal_check_ref(state, planned),
                            submitted_goal_checks=[{key: block.get(key) for key in
                                                    ("id", "question", "pass_rule")}
                                                   for block in submitted_blocks
                                                   if isinstance(block, dict)
                                                   and block.get("type") == "quiz"])
        from app.services.publication import _save_review

        if section_course is None:
            path = (settings.data_dir / "research" / "section-candidates"
                    / f"{digest([state['course_id'], sid])}-{uuid4().hex}.json")
            _save_review(path, {"section": section, "feedback": feedback,
                               "plan_revision": state["plan_revision"],
                               "goal_check_ref": state.get("submitted_goal_check_ref")})
            feedback["candidate_path"] = str(path)
            state["rejected_candidates"].setdefault(sid, []).append(str(path))
        state["feedback"][sid] = feedback
        persist()
        return json.dumps(feedback, ensure_ascii=False)

    def _submit_plan(sections: list[dict[str, Any]], revision_reason: str = "",
                     expected_revision: int | None = None) -> str:
        """规划外显(P5·T2 并入):harness 确定性校验 → 人审 → 兜底。"""
        if not isinstance(sections, list) or not all(isinstance(s, dict) for s in sections):
            return json.dumps({"ok": False, "failure_type": "invalid_plan",
                               "error": "规划sections必须是对象数组"}, ensure_ascii=False)
        from app.services.publication import compile_goal_check

        sections = copy.deepcopy(sections)
        try:
            for section in sections:
                if section.get("goal_check") is not None:
                    section["goal_check"] = compile_goal_check(section["goal_check"])
        except ValueError as exc:
            return json.dumps({"ok": False, "failure_type": "invalid_plan", "error": str(exc)},
                              ensure_ascii=False)
        if any(type(section.get("has_quiz")) is not bool
               or not isinstance(section.get("id"), str)
               or not isinstance(section.get("heading"), str)
               or ("goal" in section and (not isinstance(section["goal"], str)
                                         or not section["goal"].strip()))
               or (isinstance(section.get("goal_check"), dict)
                   and set(section["goal_check"]) - {"question", "pass_rule", "checks"})
               for section in sections):
            return json.dumps({"ok": False, "failure_type": "invalid_plan", "error":
                               "节字段类型或额外字段不合法,按当前工具schema提交"},
                              ensure_ascii=False)
        sections, assignment_issues = resolve_plan_evidence(
            sections, material or {}, require_explicit=state.get("require_complexity", False))
        if assignment_issues:
            return json.dumps({"ok": False, "failure_type": "evidence_assignment",
                               "issues": assignment_issues}, ensure_ascii=False)
        locked = state["plan"] is not None
        changed = []
        if locked:
            if not revision_reason.strip() or expected_revision != state["plan_revision"]:
                return ("(规划已锁定;仅审查拒绝的节可修正goal_check,须给revision_reason和"
                        f"expected_revision={state['plan_revision']})")
            def immutable(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
                return [{key: value for key, value in item.items() if key != "goal_check"}
                        for item in items]
            if immutable(sections) != immutable(state["plan"]):
                return "(修订只能改变goal_check;节id/顺序/标题/目标/覆盖与测验约定必须保留)"
            changed = [new["id"] for old, new in zip(state["plan"], sections, strict=True)
                       if old.get("goal_check") != new.get("goal_check")]
            if any(not _valid_goal_check(item.get("goal_check")) for item in sections
                   if item["id"] in changed):
                return "(修订不能删除目标应用题或清空判分标准)"
            if not changed or any(sid not in state["feedback"] for sid in changed):
                return "(只能修正当前审查拒绝节的目标应用题与判分标准)"
            if any(state["feedback"][sid].get("failure_type") != "plan_review"
                   and not _revision_issues(state, sid) for sid in changed):
                return "(作者偏离规划不能修改考核;须有独立审查指出当前考核约定的具体错误)"
            if state.get("revision_section_id") and changed != [state["revision_section_id"]]:
                return "(修订微任务只能修正指定节的goal_check)"
            if not cost_control_enabled() and any(
                    state["write_attempts"].get(sid, 0) >= _section_budget(state, sid)["writes"]
                    for sid in changed):
                return "(该节修订预算已用完,保留缺口后停止;规划修订不恢复额度)"
        if cost_control_enabled():
            cost_business.require(_cost_prep_decision(state, "plan_repair" if locked else "plan"))
        state["plan_reviews"] += 1
        problems: list[str] = []
        for proposed in sections:
            if "complexity" in proposed or state.get("require_complexity"):
                if (proposed.get("complexity") not in ("basic", "intermediate", "complex")
                        or not isinstance(proposed.get("complexity_reason"), str)
                        or not proposed["complexity_reason"].strip()):
                    problems.append("每节须填合法 complexity 与具体 complexity_reason")
        n = len(sections)
        if not 3 <= n <= 9:
            problems.append(f"规划了 {n} 节,合法范围 3~9")
        ids = [s.get("id") for s in sections if isinstance(s, dict)]
        if len(ids) != n or any(not isinstance(sid, str) or not sid.strip() for sid in ids):
            problems.append("每个规划节必须有非空字符串 id")
        elif len(ids) != len(set(ids)):
            problems.append("规划节 id 重复,每节必须唯一")
        if any(not isinstance(s, dict) or not str(s.get("heading") or "").strip()
               for s in sections):
            problems.append("规划节标题不能为空")
        if state["course_id"]:
            existing_course = _load(_course_path(state["course_id"])) or {}
            missing_ids = [s["id"] for s in existing_course.get("sections", [])
                           if s["id"] not in ids]
            if missing_ids:
                problems.append(f"恢复规划必须保留已有节 id:{missing_ids}")
        n_quiz = sum(1 for s in sections if isinstance(s, dict) and s.get("has_quiz"))
        need = min(3, len(groups)) if groups else 0
        if n_quiz < need:
            problems.append(
                f"带检查点的节只有 {n_quiz},至少 {need}(材料共 {len(groups)} 组)"
            )
        if groups:
            assigned = {eid for item in sections for eid in item["evidence_ids"]}
            if material and any(group.get("points") for group in material.get("groups", [])):
                missing = [str(group.get("heading", ""))
                           for index, group in enumerate(material["groups"], 1)
                           if group.get("points") and not any(
                               eid.startswith(f"g{index}p") for eid in assigned)]
            else:
                covered = {"".join(name.split()) for item in sections
                           for name in item.get("covers", "").replace("，", ",").split(",")}
                missing = [group for group in groups if "".join(group.split()) not in covered]
            if missing:
                problems.append(f"材料组未被任何节覆盖:{missing[:5]}")
        checks = [s.get("goal_check") for s in sections
                  if isinstance(s, dict) and s.get("goal_check")]
        if any(not _valid_goal_check(c) for c in checks):
            problems.append("goal_check 必须含非空 question 与 pass_rule")
        if any(s.get("goal_check") and not s.get("has_quiz")
               for s in sections if isinstance(s, dict)):
            problems.append("目标应用题所在节必须 has_quiz=true")
        required_plan = state.get("required_plan")
        if required_plan:
            preserved = [{k: sec.get(k) for k in ("id", "heading", "has_quiz", "covers")}
                         for sec in sections if isinstance(sec, dict)]
            original = [{k: sec.get(k) for k in ("id", "heading", "has_quiz", "covers")}
                        for sec in required_plan]
            if preserved != original:
                problems.append("恢复时只补 goal_check,原节 id/顺序/标题/覆盖与测验约定不得变更")
        if learning_goal and not checks:
            problems.append("大纲目标须有至少一道应用题 goal_check,逐项覆盖目标所要求的操作")
        if (problems and not learning_goal and state["plan_reviews"] > 2
                and not state["course_id"] and not state.get("require_complexity")
                and not material_evidence(material or {})):
            # 两次人审路径都走不通 → 静态模板兜底,循环绝不卡在规划上
            plan = _template_plan(groups, str(state.get("subtopic") or "本课"))
            state["plan"] = plan
            return (
                "(两次规划未过校验,已改用默认规划,照它写,别再 submit_plan):\n"
                + json.dumps(plan, ensure_ascii=False)
            )
        if problems:
            return json.dumps({"ok": False, "failure_type": "invalid_plan",
                               "errors": problems}, ensure_ascii=False)

        plan = [
            {
                "id": str(s.get("id", f"s{i}")),
                "heading": str(s.get("heading", ""))[:40],
                "has_quiz": bool(s.get("has_quiz")),
                "covers": str(s.get("covers", "")),
                "evidence_ids": s["evidence_ids"],
                **({"goal": s["goal"]} if s.get("goal") else {}),
                **({"goal_check": s["goal_check"]} if s.get("goal_check") else {}),
                **({"complexity": s["complexity"], "complexity_reason": s["complexity_reason"]}
                   if "complexity" in s else {}),
            }
            for i, s in enumerate(sections)
            if isinstance(s, dict)
        ]
        from app.services.publication import review_plan

        try:
            from app.services.publication import _save_review

            candidate_path = Path(state["candidate_plan"]["audit_path"])
            review_path = (settings.data_dir / "research" / "plan-reviews"
                           / candidate_path.name)
            state["candidate_plan"]["review_path"] = str(review_path)
            state["plan_review_path"] = str(review_path)
            _save_review(candidate_path, state["candidate_plan"])
            persist()
            baseline = (state["plan"] if locked else
                        state["planning_draft"].get("baseline"))
            checked = review_plan(plan, material or {}, learning_goal,
                                  state["plan_review"], baseline, audit_path=review_path,
                                  deadline=state.get("active_deadline"))
        except Exception as exc:
            stop(state, "review_unavailable", f"规划审查服务不可用:{type(exc).__name__}")
            persist()
            return json.dumps({"ok": False, "failure_type": "review_unavailable",
                               "error": state["halt_reason"]}, ensure_ascii=False)
        state["plan_review"] = checked["review"]
        _record_cost_plan_review(state, plan, checked, material or {}, learning_goal, baseline)
        state["candidate_plan"]["review_path"] = checked.get("audit_path")
        if not locked:
            previous_draft = state["planning_draft"]
            state["planning_draft"] = {
                "sections": copy.deepcopy(plan), "candidate_hash": digest(plan),
                "baseline": previous_draft.get("baseline", copy.deepcopy(plan)),
                "issues": checked.get("issues", []),
                "lookup_evidence_ids": previous_draft.get("lookup_evidence_ids", []),
            }
        if not locked or cost_control_enabled():
            _record_plan_progress(state, plan, checked)
        if checked["errors"]:
            state["plan_errors"] = checked["errors"]
            for rejected in plan:
                if any(error.startswith((f"{rejected['id']}:", "plan:coverage"))
                       for error in checked["errors"]):
                    state["feedback"][rejected["id"]] = {
                        "failure_type": "plan_review", "errors": checked["errors"],
                        "issues": checked.get("issues", []),
                    }
            material_gaps = [item for item in checked.get("issues", [])
                       if item.get("failure_type") == "missing_evidence"]
            if material_gaps:
                verified = all(item.get("gap_verification", {}).get("status") == "missing"
                    and item["gap_verification"].get("material_hash") == state["material_hash"]
                    for item in material_gaps)
                stop(state, "needs_material" if verified else "review_unavailable",
                     "规划必需材料经全库复核缺失,保存缺口" if verified else "缺证意见未经全库复核")
            if checked.get("failure_type") == "review_unavailable":
                stop(state, "review_unavailable", "规划审查未完成,保留候选后停止")
            if checked.get("failure_type") == "deadline_exhausted":
                stop(state, "budget_exhausted", "备课墙钟额度耗尽,规划审查未完成,保留候选和缺口")
            if checked.get("failure_type") == "budget_exhausted":
                stop(state, "budget_exhausted", "父级模型额度耗尽,规划审查未完成")
            persist()
            return json.dumps({"ok": False, "failure_type": checked["failure_type"],
                               "errors": checked["errors"], "issues": checked.get("issues", []),
                               **({"repair": _plan_repair_context(state, material or {})}
                                  if not locked else {})}, ensure_ascii=False)
        # 人审(仅交互 tty;生成中心 auto 直接照单)。意见只喂回重排一次。
        if sys.stdin.isatty():
            print("\n课程规划(书页节序):")
            for i, s in enumerate(plan, 1):
                mark = " ◆" if s["has_quiz"] else ""
                print(f"  {i}. {s['heading']}{mark}")
            raw = input("回车照单 / 输入修改意见: ").strip()
            if raw and state["plan_reviews"] <= 2:
                state["plan_reviews"] += 1
                return f"(学员对规划有意见,按它重排后再 submit_plan):{raw}"
        if locked:
            state["plan_history"].append({"revision": state["plan_revision"],
                                          "sections": copy.deepcopy(state["plan"]),
                                          "reason": revision_reason, "changed": changed})
        state["plan"] = plan
        if not state["section_budgets"]:
            state["allocation_seconds"] = (remaining_seconds(state["deadline"])
                if state.get("deadline") else float(state["prep_seconds"] * 0.75))
            state["section_budgets"] = _allocate_sections(plan, state["allocation_seconds"])
        state["plan_errors"] = []
        for sid in list(state["feedback"]):
            if state["feedback"][sid].get("failure_type") == "plan_review":
                state["feedback"].pop(sid)
        state["plan_revision"] += 1
        persist()
        emit_progress("plan", "completed", f"规划通过：{len(plan)} 节、{n_quiz} 个检查点",
                      current=len(plan), total=len(plan))
        return (
            f"规划通过({len(plan)} 节 / {n_quiz} 检查点),版本 {state['plan_revision']}。"
            + ("继续:write_section 按规划补齐。" if state["course_id"]
               else "继续:init_course → write_section 逐节写。")
        )

    def submit_plan(sections: list[dict[str, Any]] | None = None, revision_reason: str = "",
                    expected_revision: int | None = None, patches: Any = None,
                    expected_candidate_hash: str | None = None) -> str:
        from app.services.publication import _save_review

        path = settings.data_dir / "research" / "plan-candidates" / f"{uuid4().hex}.json"
        candidate: dict[str, Any] = {
                     "version": 1, "status": "submitted", "sections": copy.deepcopy(sections),
                     "patches": copy.deepcopy(patches),
                     "expected_candidate_hash": expected_candidate_hash,
                     "material_hash": state["material_hash"], "learning_goal": learning_goal,
                     "revision_reason": revision_reason, "expected_revision": expected_revision,
                     "audit_path": str(path)}
        state["candidate_plan"] = candidate
        state["plan_review_path"] = ""
        state["plan_candidates"].append(str(path))
        _save_review(path, candidate)
        persist()
        before = state["plan_revision"]
        try:
            try:
                if isinstance(sections, list) and any(isinstance(item, dict) and set(item) - {
                        "id", "heading", "has_quiz", "goal", "goal_check", "complexity",
                        "complexity_reason", "evidence_ids", "covers"} for item in sections):
                    raise ValueError("sections含当前协议不允许的字段,请按工具schema提交")
                if patches is not None:
                    if sections is not None or state["plan"] is not None:
                        raise ValueError("候选补丁只用于首次接受前,不能混交sections或改写已审规划")
                    if material_hash(material or {}) != state["material_hash"]:
                        raise ValueError("冻结材料指纹变化,不能沿用候选补丁")
                    sections = _merge_plan_patches(state["planning_draft"], patches,
                                                  expected_candidate_hash)
                elif state["plan"] is None and state["planning_draft"]:
                    raise ValueError("候选已固定,请只交patches及当前expected_candidate_hash")
                candidate["sections"] = copy.deepcopy(sections)
                result = _submit_plan(sections or [], revision_reason, expected_revision)
            except ValueError as exc:
                if state["planning_draft"]:
                    state["planning_draft"]["patch_error"] = str(exc)
                result = json.dumps({"ok": False, "failure_type": "invalid_plan_patch",
                                     "error": str(exc),
                                     **({"repair": _plan_repair_context(state, material or {})}
                                        if state["planning_draft"] else {})}, ensure_ascii=False)
        except Exception as exc:
            candidate.update(status="interrupted", error=type(exc).__name__)
            _save_review(path, candidate)
            persist()
            raise
        candidate.update(status="accepted" if state["plan_revision"] > before else "rejected",
                         feedback=result)
        _save_review(path, candidate)
        persist()
        return result

    def lookup_evidence(query: str, limit: int = 4) -> str:
        if state["plan"] is not None:
            return "仅首次规划接受前可查证冻结材料,未执行"
        if not cost_control_enabled() and state["plan_lookups"] >= MAX_PLAN_LOOKUPS:
            return "冻结材料查证额度已用完,请用现有原文修订或保留缺口停止"
        if material_hash(material or {}) != state["material_hash"]:
            return "冻结材料指纹变化,不得跨材料补证"
        state["plan_lookups"] += 1
        matches = find_material_evidence(material or {}, query, limit)
        ids = (state["planning_draft"].setdefault("lookup_evidence_ids", [])
               if state["planning_draft"] else state["planning_lookup_ids"])
        ids.extend(item["id"] for item in matches if item["id"] not in ids)
        persist()
        return json.dumps(
            {
                "material_hash": state["material_hash"],
                "evidence": matches,
                "lookup_observation": {
                    "used": state["plan_lookups"],
                    "soft_base": MAX_PLAN_LOOKUPS,
                },
                **(
                    {}
                    if cost_control_enabled()
                    else {"remaining_lookups": MAX_PLAN_LOOKUPS - state["plan_lookups"]}
                ),
                "notice": "检索命中不代表事实获支持,补丁须显式追加证据并重新审查",
            },
            ensure_ascii=False,
        )

    def init_course(  # noqa: A002
        id: str,
        title: str,
        scenario: str,
        source_notes: list[str],
        depends_on: list[dict[str, Any]] | None = None,
    ) -> str:
        if state["plan"] is None:
            return "(还没 submit_plan,先规划再建课件)"
        if job_binding:
            id = str(job_binding["course_id"])  # 后台任务预留,不靠模型命名辨认归属
        try:
            p = _course_path(id)
        except ValueError as error:
            return f"(课件id无效,未创建任何文件:{error})"
        if p.exists():
            return f"(课件 {id} 已存在,换个 id 或先删旧文件)"
        # depends_on 即时校验(与 write_page 单页校验同一自纠风格:错了当场反馈):
        # 自依赖/悬空 id/缺 reason 直接打回重交;合法才落盘。上限 2 门,先修链宁短勿长。
        deps: list[dict[str, str]] = []
        problems: list[str] = []
        existing_ids = _course_ids()
        for d in depends_on or []:
            did = str(d.get("id", "")).strip() if isinstance(d, dict) else ""
            reason = str(d.get("reason", "")).strip() if isinstance(d, dict) else ""
            if not did:
                problems.append("有条目缺 id")
            elif did == id:
                problems.append(f"「{did}」是本课自己,自依赖没有意义")
            elif did not in existing_ids:
                problems.append(f"先修 id「{did}」不存在——只许用速览清单里的 id")
            elif not reason:
                problems.append(f"先修「{did}」缺 reason,一句话写为什么先学它")
            elif any(x["id"] == did for x in deps):
                continue  # 重复条目静默去重
            else:
                deps.append({"id": did, "reason": reason})
        if len(deps) > 2:
            problems.append(f"先修给了 {len(deps)} 门,至多 2 门——留最不可或缺的")
        if problems:
            return (
                "(depends_on 有问题,课件未创建;改好重新 init_course):\n- "
                + "\n- ".join(problems)
            )
        # source_notes 语义=材料路径(vault 相对路径或原料文件),溯源/课表关联靠它。
        # 确定性覆盖:模型爱填小节标题之类的噪音,一律不认(实测踩过)
        if material_path:
            source_notes = [material_path]
        course: dict[str, Any] = {
            "id": id,
            "title": title,
            "scenario": scenario,
            "version": 2,  # 书页课件(顶层版本标记,v2 唯一真相)
            "meta": {
                "source_notes": source_notes,
                "publication_required": True,
                "topic": material_topic,  # 课程库分组钥匙,harness 确定性写入
                # 来源确定性带入:材料里的调研来源 harness 直接写进 meta.sources(有据链路终点)
                "sources": [
                    {"id": s.get("id", i), "title": str(s.get("title", ""))[:80],
                     "url": str(s.get("url", ""))}
                    for i, s in enumerate(material_sources, 1)
                ],
                "evidence": evidence_items or [],
                # 先修建议是教学判断,归模型;合法性归上面的即时校验 + 收笔终验
                "depends_on": deps,
                "duration_min": None,
            },
            "sections": [],
        }
        p.parent.mkdir(parents=True, exist_ok=True)
        if job_binding:
            course["meta"].update(job_binding_id=job_binding["id"],
                                  job_kind=job_binding["kind"], job_target=job_binding["target"])
        _save_plan(id, state["plan"], groups, job_binding, learning_goal, state,
                   state["material_hash"])
        atomic_json(p, course, binding=job_binding, expected_hash="missing")
        state["course_id"] = id
        dep_msg = (
            "、".join(f"{d['id']}({d['reason'][:20]})" for d in deps) if deps else "无先修"
        )
        _op_log(id, "init", f"建骨架,先修:{dep_msg},计划 {len(state['plan'])} 节")
        return f"课件骨架已建:{p.name}。先修:{dep_msg}。现在按计划 write_section 逐节写。"

    def write_section(section: dict[str, Any], goal_check_ref: Any = None) -> str:
        section = copy.deepcopy(section)
        state["submitted_goal_check_ref"] = goal_check_ref
        if job_binding:
            from app.core.job_store import ensure_active

            ensure_active(job_binding)
        cid = state["course_id"]
        if state["plan"] is None:
            return "(还没 submit_plan,先规划)"
        if not cid and section_course is None:
            return "(还没 init_course,先建课件骨架)"
        if not isinstance(section, dict):
            return ('(这节结构不对:section必须为JSON对象,不能是JSON字符串。'
                    '使用{"section":{"id":"原节id","heading":"标题","blocks":[]}},'
                    '不要使用{"section":"{...}"};按原规划补全blocks后重新提交)')
        sid = section.get("id")
        if not isinstance(sid, str):
            return "(节id必须是规划中的字符串)"
        planned = next((item for item in state["plan"] if item["id"] == sid), None)
        if planned is None:
            return f"(节 id {sid} 不在规划中,请使用原规划 id)"
        if state.get("revision_section_id") and sid != state["revision_section_id"]:
            return "(修订微任务只能写指定节)"
        if sid in state["section_stops"]:
            return json.dumps({"ok": False, "failure_type": "stopped",
                               "error": state["section_stops"][sid]}, ensure_ascii=False)
        if state["halt_reason"]:
            return json.dumps({"ok": False, "failure_type": "stopped",
                               "error": state["halt_reason"]}, ensure_ascii=False)
        if state["plan_errors"]:
            return json.dumps({"ok": False, "failure_type": "plan_review",
                               "errors": state["plan_errors"],
                               "expected_revision": state["plan_revision"],
                               "action": "先submit_plan受控修正错误判分,再写节"},
                              ensure_ascii=False)
        attempts = state["write_attempts"].get(sid, 0)
        if cost_control_enabled():
            cost_business.require(_cost_prep_decision(state, f"section:{sid}"))
        elif attempts >= _section_budget(state, sid)["writes"]:
            return failure(sid, "budget_exhausted", ["本节写入额度已用完,保留缺口"], section)
        if section_course is None:
            course_path_value = _course_path(cid)
            with course_path_value.open("rb") as stream:
                snapshot = stream.read()
            expected_course_hash = hashlib.sha256(snapshot).hexdigest()
            course = json.loads(snapshot)
        else:
            course = copy.deepcopy(section_course)
            expected_course_hash = "missing"
        if not isinstance(course, dict) or not isinstance(course.get("sections"), list):
            raise ValueError("课件产物损坏,保留现场并停止写入")
        existing = next((item for item in course["sections"] if item["id"] == sid), None)
        state["write_attempts"][sid] = attempts + 1
        persist()
        check = planned.get("goal_check")
        if goal_check_ref is not None:
            expected_ref = _goal_check_ref(state, planned)
            if (not isinstance(goal_check_ref, dict) or expected_ref is None
                    or type(goal_check_ref.get("revision")) is not int
                    or goal_check_ref != expected_ref):
                return failure(sid, "plan_mismatch", ["考核引用过期或无效,使用当前版本与哈希"],
                               section)
            if (not isinstance(section.get("blocks"), list)
                    or any(not isinstance(block, dict) for block in section["blocks"])):
                return failure(sid, "structure", ["blocks必须是块对象数组"], section)
            placeholder = next((block for block in section["blocks"]
                                 if block.get("id") == f"{sid}-cp"), None)
            if placeholder is not None and (placeholder.get("type") != "quiz"
                    or "question" in placeholder or "pass_rule" in placeholder):
                return failure(sid, "plan_mismatch", ["使用考核引用时不再提交同id的题目正文"],
                               section)
            if placeholder is None:
                placeholder = {"type": "quiz", "id": f"{sid}-cp",
                               "evidence_ids": list(planned.get("evidence_ids", []))}
                section["blocks"].append(placeholder)
            placeholder.update({key: check[key] for key in ("question", "pass_rule")})
        if remaining_seconds(state.get("active_deadline")) <= 0:
            kind = ("deadline_exhausted" if remaining_seconds(state.get("deadline")) <= 0
                    else "section_deadline")
            return failure(sid, kind, ["工作期限已到,不再开始本节审查"], section)
        try:
            Section.model_validate(section)
        except ValidationError as exc:
            errors = _section_validation_protocol_error(exc)
            return failure(sid, "tool_argument_protocol", [], section,
                           protocol_errors=errors)
        aligned = not _valid_goal_check(check) or any(
            block.get("type") == "quiz" and block.get("question") == check["question"]
            and block.get("pass_rule") == check["pass_rule"] for block in section.get("blocks", [])
        )
        if not aligned:
            return failure(sid, "plan_mismatch", ["目标应用题或判分与规划不同;按反馈原样复用"
                           "考核或显式使用goal_check_ref;不得为正文漂移修改规划"], section)
        # 旧半成品首次续写时补材料索引;已有索引保留,不改写既有证据结论。
        metadata_changed = bool(evidence_items
                                and not course.setdefault("meta", {}).get("evidence"))
        if metadata_changed:
            course["meta"]["evidence"] = evidence_items
            # 早期课件丢过 source_id,按同一材料的 URL 补回身份,不能拿数组序号重编号。
            source_ids = {str(s.get("url", "")): s.get("id", i)
                          for i, s in enumerate(material_sources, 1)}
            for source in course["meta"].get("sources", []):
                if source.get("id") is None and source.get("url") in source_ids:
                    source["id"] = source_ids[source["url"]]
        proof = course_evidence_report({
            "meta": course.get("meta", {}), "sections": [section],
        })
        if proof["errors"]:
            return failure(sid, "evidence_links", list(proof["errors"]), section)
        refs = {eid for block in section.get("blocks", []) for eid in block.get("evidence_ids", [])}
        unassigned = (sorted(refs - set(planned["evidence_ids"]))
                      if "evidence_ids" in planned else [])
        if unassigned:
            return failure(sid, "evidence_not_assigned", [
                f"材料中存在但未分配给本节的证据:{unassigned};不能借用其它节证据绕过规划审查"
            ], section)
        # G1 溯源即时反馈:事实块不挂证据且未申报 exemplary,当场打回不等终验。
        untraced = [
            f"第{i}块({b.get('type')})" for i, b in enumerate(section.get("blocks", []), 1)
            if b.get("type") in ("p", "diagram", "code", "table", "callout")
            and not b.get("evidence_ids") and not b.get("exemplary")
        ]
        if untraced:
            return failure(sid, "evidence_links", [
                           "事实块必须关联本节已分配且实际支撑该断言的evidence_ids;"
                           "只有真实教学示例/类比/练习才可申报exemplary:true:" +
                           "、".join(untraced)], section)
        if section_course is not None:
            delivery_errors = _plan_delivery_errors(
                {"sections": [section]}, [planned])
            if delivery_errors:
                return failure(sid, "plan_mismatch", delivery_errors, section)
            # The registered checkpoint preserves this draft. Harness then saves
            # the exact candidate and reviews it before it can become accepted.
            state["candidate_section"] = section
            persist()
            return "本节候选已保存至登记检查点,等待Harness候选登记与独立审查"
        p = _course_path(cid)
        # upsert-by-id:同 id = 替换该节(改错的原语),否则追加。
        plan_ids = [s["id"] for s in state["plan"]]
        # 写节即审:单节逐块原文支撑(写一节审一节,失败最小范围暴露);
        # 通过后结论进缓存,终审复用只审改动块——避免结尾整课大审查+整课打回。
        from app.services.publication import review_section

        feedback: dict[str, Any] = {}
        section_errors = review_section(course, section, material or {}, feedback=feedback,
                                        deadline=state.get("active_deadline"))
        if remaining_seconds(state.get("active_deadline")) <= 0:
            kind = ("deadline_exhausted" if remaining_seconds(state.get("deadline")) <= 0
                    else "section_deadline")
            return failure(sid, kind, ["审查超过工作期限,不写入候选"], section)
        if section_errors:
            return failure(sid, feedback.get("failure_type", "content"), section_errors,
                           section, feedback.get("issues"))
        if existing == section and not metadata_changed:
            return failure(sid, "no_change", ["内容未变化,没有提交新的修订"], section)
        idx = next((i for i, sc in enumerate(course["sections"]) if sc.get("id") == sid), None)
        if idx is None:
            course["sections"].append(section)
            n_quiz = sum(
                1
                for sc in course["sections"]
                for b in sc.get("blocks", [])
                if b.get("type") == "quiz"
            )
            msg = (
                f"已写入第{len(course['sections'])}节({sid}),"
                f"计划 {len(state['plan'])} 节,已有 {n_quiz} 个检查点。"
            )
        else:
            course["sections"][idx] = section
            msg = f"已替换第{idx + 1}节({sid})。"
        course["sections"].sort(key=lambda s: plan_ids.index(s["id"]))
        atomic_json(p, course, binding=job_binding, expected_hash=expected_course_hash)
        _op_log(cid, "write" if idx is None else "replace",
                f"{sid} {str(section.get('heading', ''))[:24]}({msg[:40]})")
        if existing != section:
            state["written_sections"].append(sid)
        state["feedback"].pop(sid, None)
        state["last_failures"].pop(sid, None)
        persist()
        emit_progress("write", "completed" if len(course["sections"]) == len(state["plan"])
                      else "running", msg, current=len(course["sections"]),
                      total=len(state["plan"]))
        return msg

    def validate_csl() -> str:
        cid = state["course_id"]
        if not cid:
            return "(还没 init_course)"
        course = _load(_course_path(cid))
        if course is None:
            return "(课件文件读不回)"
        r = validate_course(course)
        errors = r["errors"] + _plan_delivery_errors(course, state["plan"], learning_goal)
        head = ("❌ " if errors else "✅ ") + str(r["summary"])
        body = "".join(f"\n  ✗ {e}" for e in errors)
        warns = r["warnings"]
        # warning(quiz 配额提示/先修缺 reason 等)只放前 5 条,免得淹没 error
        if len(warns) > 5:
            n_more = len(warns) - 5
            warns = warns[:5] + [f"(其余 {n_more} 条 warning 略)"]
        body += "".join(f"\n  ⚠ {w}" for w in warns)
        verdict = r["summary"][:120] + (f"(err {len(errors)})" if errors else "")
        _op_log(cid, "validate", verdict)
        return str(head + body)

    state["retry_plan_review"] = lambda: _submit_plan(state["planning_draft"]["sections"])
    tools: list[dict[str, Any]] = [
        {
            "name": "submit_plan",
            "description": "第一步:提交课程规划(节序),人审通过才能动笔。"
            "evidence_ids精确分配本节证据,covers仅展示。通过后仅可受控修订被拒节的goal_check。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "sections": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "heading": {"type": "string"},
                                "has_quiz": {"type": "boolean"},
                                "goal": {"type": "string", "description": "本节承担的目标操作"},
                                "complexity": {"type": "string",
                                               "enum": ["basic", "intermediate", "complex"]},
                                "complexity_reason": {"type": "string"},
                                "evidence_ids": {
                                    "type": "array", "items": {"type": "string"},
                                    "description": "本节规划、写作和审查共用的证据ID,可跨节共享",
                                },
                                "goal_check": {
                                    "type": "object",
                                    "properties": {"question": {"type": "string"},
                                                   "pass_rule": {"type": "string"},
                                                   "checks": _CHECKS_SCHEMA},
                                    "required": ["question", "pass_rule"],
                                    "description": "目标应用题,先审依据,写节时交付通过的题与标准",
                                },
                                "covers": {
                                    "type": "string",
                                    "description": "该节覆盖的材料组名,逗号分隔",
                                },
                            },
                            "required": ["id", "heading", "has_quiz", "evidence_ids"],
                        },
                    },
                    "revision_reason": {"type": "string"},
                    "expected_revision": {"type": "integer"},
                    "expected_candidate_hash": {"type": "string"},
                    "patches": {"type": "array", "minItems": 1, "maxItems": 9, "items": {
                        "type": "object", "additionalProperties": False, "properties": {
                            "id": {"type": "string"},
                            "goal_check": {"type": "object", "additionalProperties": False,
                                           "properties": {"question": {"type": "string"},
                                                          "pass_rule": {"type": "string"}}},
                            "evidence_ids": {"type": "array", "items": {"type": "string"}},
                            "complexity_reason": {"type": "string", "description":
                                "仅修正审查明确拒绝的复杂度理由,不得更改难度等级或目标"},
                        }, "required": ["id"]}},
                },
                "required": ["sections"],
            },
        },
        {
            "name": "find_material_evidence",
            "description": "仅规划局部修订时在同一冻结材料内查原文,不联网。命中不是支持结论;"
            "补证后必须通过审查。查证占统一资源并记录进展。" if cost_control_enabled() else
            "补证后必须通过审查。查证也占原有模型轮次,最多两次。",
            "input_schema": {"type": "object", "properties": {
                "query": {"type": "string", "maxLength": 1000},
                "limit": {"type": "integer", "minimum": 1, "maximum": 4},
            }, "required": ["query"]},
        },
        {
            "name": "init_course",
            "description": "建课件骨架(先于 write_section)。id 用子题英文短横线 slug。"
            "depends_on 按速览判断先修,必填(独立课给 [])。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "scenario": {"type": "string", "enum": ["自学", "复习", "对外"]},
                    "source_notes": {"type": "array", "items": {"type": "string"}},
                    "depends_on": {
                        "type": "array",
                        "description": "先修课列表,至多 2 门;每项含 id(速览里已有的)和 reason",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "reason": {"type": "string"},
                            },
                            "required": ["id", "reason"],
                        },
                    },
                },
                "required": ["id", "title", "scenario", "source_notes"],
            },
        },
        {
            "name": "write_section",
            "description": "提交指定节。参数直接为id/heading/blocks，"
            "不要另包section字段或转成字符串。块型为p/callout/code/diagram/table/quiz/flashcards。"
            "本节有冻结考核时须同时提交schema指定的goal_check_ref，程序补回已审题干和判分；"
            "没有考核引用时quiz必须含完整question/pass_rule。重交同id替换该节。",
            "input_schema": _write_section_tool_schema(),
        },
        {
            "name": "validate_csl",
            "description": "校验当前课件,返回逐条可改的反馈。每写 2~3 节自查一次。",
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "name": "read_notes",
            "description": "查学员已有笔记补充衔接(只读)。",
            "input_schema": {
                "type": "object",
                "properties": {"keyword": {"type": "string"}},
                "required": ["keyword"],
            },
        },
    ]
    def dispatch_plan(arguments: dict[str, Any]) -> str:
        if set(arguments) - {"sections", "revision_reason", "expected_revision", "patches",
                             "expected_candidate_hash"}:
            return json.dumps({"ok": False, "failure_type": "invalid_plan", "error":
                               "包含当前工具schema不允许的字段,未执行"}, ensure_ascii=False)
        return submit_plan(arguments.get("sections"), arguments.get("revision_reason", ""),
                           arguments.get("expected_revision"), arguments.get("patches"),
                           arguments.get("expected_candidate_hash"))

    dispatch = {
        "submit_plan": dispatch_plan,
        "find_material_evidence": lambda a: lookup_evidence(a.get("query", ""), a.get("limit", 4)),
        "init_course": lambda a: init_course(**a),
        "write_section": lambda a: (json.dumps(error, ensure_ascii=False)
                                   if (error := _section_argument_error(a)) is not None
                                   else write_section({key: a[key] for key in
                                                       ("id", "heading", "blocks")},
                                                      a.get("goal_check_ref"))),
        "validate_csl": lambda _a: validate_csl(),
        "read_notes": lambda a: read_notes(a["keyword"]),
    }
    tools = [_plan_tool(state, tool) if tool["name"] == "submit_plan" else tool for tool in tools]
    return tools, dispatch, state


# ---------- 人审:先修建议确认(交互模式;生成中心 auto 直接落盘) ----------


def confirm_depends_on(course: dict[str, Any]) -> None:
    """课件出炉后、发布前给人看一眼先修建议:回车照单 / clear 清空 / 覆盖 id。

    覆盖格式:逗号分隔课 id(理由保留能对上的,新 id 记「人工标注」)。
    只改盘上文件的 meta.depends_on,学习路线的拓扑排序会自动跟随。
    """
    import sys

    deps = course.get("meta", {}).get("depends_on") or []
    if not deps or not sys.stdin.isatty():
        return
    print("\n先修建议(学习路线会按它排顺序):")
    for d in deps:
        print(f"   ← {d['id']}: {d.get('reason', '')}")
    raw = input("回车照单 / clear 清空 / 输入课 id 覆盖(逗号分隔): ").strip()
    if not raw:
        return
    if raw.lower() == "clear":
        course["meta"]["depends_on"] = []
    else:
        by_id = {d["id"]: d.get("reason", "") for d in deps}
        course["meta"]["depends_on"] = [
            {"id": x.strip(), "reason": by_id.get(x.strip(), "人工标注")}
            for x in raw.split(",")
            if x.strip()
        ]
    p = _course_path(str(course["id"]))
    atomic_json(p, course)
    print(f"已更新:{p.name} meta.depends_on")


# ---------- 材料 ----------


def _load_material(material_path: str) -> dict[str, Any]:
    d = json.loads(Path(material_path).read_text(encoding="utf-8"))
    if not isinstance(d, dict) or "groups" not in d:
        msg = f"材料格式不对(应是找资料 agent 产出的原料 JSON): {material_path}"
        raise ValueError(msg)
    return d


def _material_from_note(note_rel: str) -> dict[str, Any]:
    """复习路径:vault 笔记 → 材料形态(无来源,source_notes 由模型填笔记路径)。"""
    p = settings.kb_dir / note_rel
    text = p.read_text(encoding="utf-8")
    groups: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for ln in text.splitlines():
        if ln.startswith("## "):
            cur = {"heading": ln[3:].strip(), "points": []}
            groups.append(cur)
        elif ln.strip().startswith(("-", "*")) and cur is not None:
            cur["points"].append({"text": ln.strip().lstrip("-* ").strip()})
    if not groups:
        groups = [{"heading": p.stem, "points": [{"text": text[:2000]}]}]
    return {
        "topic": p.stem,
        "subtopic": p.stem,
        "sources": [],
        "groups": groups,
        "_from_note": note_rel,
    }


def _render_material(m: dict[str, Any], covers: str | None = None,
                     *, evidence_ids: list[str] | None = None, index_only: bool = False) -> str:
    srcs = m.get("sources") or []
    head = f"主题:{m.get('topic')} / 本次子题:{m.get('subtopic')}\n来源清单:"
    for s in srcs:
        head += f"\n  [{s.get('id')}] {s.get('title','')[:50]} | {s.get('url','')}"
    if not srcs:
        head += "\n  (来自学员笔记,无网页来源)"
    evidence = {e["id"]: e for e in material_evidence(m)}
    body = ""
    contexts: dict[str, str] = {}
    if index_only:
        head += "\n以下为冻结证据索引与逐字摘录;邻近上下文未在索引重复展开。" \
                "涉及条件或因果时用find_material_evidence回读完整原文,不能把索引当完整依据。"
    selected = ({"".join(name.split()) for name in covers.replace("，", ",").split(",")}
                if covers is not None else None)
    for gi, g in enumerate(m.get("groups", []), 1):
        if selected is not None and "".join(str(g.get("heading", "")).split()) not in selected:
            continue
        if evidence_ids is not None and not any(
            f"g{gi}p{pi}" in evidence_ids for pi, _ in enumerate(g.get("points", []), 1)
        ):
            continue
        body += f"\n## {g.get('heading')}"
        for pi, pt in enumerate(g.get("points", []), 1):
            eid = f"g{gi}p{pi}"
            if evidence_ids is not None and eid not in evidence_ids:
                continue
            item = evidence[eid]
            sid = f"(源[{pt.get('source_id')}])" if pt.get("source_id") else ""
            body += f"\n- 证据[{eid}] {pt.get('text')}{sid}"
            if item["quote"]:
                body += f"\n  原文摘录:{item['quote']}"
            if item.get("context") and not index_only:
                context = item["context"]
                if context in contexts:
                    body += f"\n  邻近上下文:完整内容同证据[{contexts[context]}]"
                else:
                    body += f"\n  邻近上下文:{context}"
                    contexts[context] = eid
            body += f"\n  原文指纹:{item['source_hash']}"
            body += f"\n  摘录定位:{item['quote_status']} / 原料语义:{item['support']}"
            if item.get("reason"):
                body += f" / {item['reason']}"
    return head + body



# 续写 prompt(中断/取消后的课件,载盘上已有节继续写;不重新规划)
RESUME_PROMPT = """你在**续写**一份未完成的书页课件(它属于某条零基础学习路线,写到一半中断了)。

{position}

# 课件已有内容(保留已有节 id,需要修错时重交同 id)
{existing_sections}

# 恢复规划
{resume_plan}

# 续写材料(与已写部分同一来源,每条要点带来源 id)
{material}

# 学员已有课程
{existing}

# 任务:按恢复规划 write_section(不要 init_course)
- 已有节不要重写凑数;补齐规划中尚未交付的节,严格沿用规划 id 和顺序
- 规划要求测验的节必须有 quiz 和非空 pass_rule;已有节缺测验可重交同 id 修正
- validate_csl 会对照规划检查漏节、测验与顺序,全部通过才算交付

{shared_style}

# 检查点纪律(教学闸)
规划要求测验的节,节末放 quiz(id「<节id>-cp」),question 问关系/区别/步骤,
pass_rule 写具体可判标准。

# 流程
1. 已恢复规划则直接 write_section;历史课没有规划则先 submit_plan
2. 每写 2~3 节 validate_csl 自查
3. 终验通过后收笔说交付总结(不再调工具)"""


# ---------- 主循环 ----------


def _prep_prompts(
    material: dict[str, Any], learning_goal: str, prev_subtopic: str | None = None,
    prerequisite_titles: list[str] | None = None,
) -> tuple[str, str]:
    position = f"本课学习目标:{learning_goal or material.get('subtopic', '本课')}"
    if prev_subtopic:
        position += f"。前一课:{prev_subtopic}。开场简要承接。"
    if prerequisite_titles is not None:
        position += ("\n大纲指定的唯一先修课程:" + ("、".join(prerequisite_titles) or "无")
                     + "。不能预设其它课程知识。")
    planning_material = _render_material(material, index_only=True)
    if learning_goal:
        planning_material += "\n目标相关原文包(原文与上下文完整,仅供选证,不代表支持):\n"
        planning_material += json.dumps(
            find_material_evidence(material, learning_goal, 4), ensure_ascii=False)
    planning_prompt = PREP_PROMPT.format(position=position, material=planning_material,
                                        existing=_course_brief(), shared_style=_SHARED_STYLE)
    if cost_control_enabled():
        planning_prompt = planning_prompt.replace(
            "每节初写后有两次基础修订,复杂节可按冻结额度追加",
            "规划与写数为软份额观察;独立反馈首修可启动,后续依真实复审进展继续")
    return position, planning_prompt


def _plan_author_prompt(
    planning_prompt: str, state: dict[str, Any], course: dict[str, Any] | None,
) -> str:
    prompt = planning_prompt + "\n当前阶段只提交规划,不要创建课件或写节。"
    if state.get("required_plan"):
        prompt += "只补goal_check,原字段不得变更:" + json.dumps(state["required_plan"],
                                                              ensure_ascii=False)
    if course:
        prompt += "保留已有节 id:" + json.dumps([item["id"] for item in course["sections"]])
    return prompt


def _section_author_prompt(
    material: dict[str, Any], state: dict[str, Any], item: dict[str, Any],
    budget: dict[str, Any], position: str, existing: dict[str, Any] | None,
    revision_feedback: str,
) -> str:
    sid = item["id"]
    goal_check_ref = _goal_check_ref(state, item)
    example: dict[str, Any] = {
        "id": sid, "heading": item["heading"],
        "blocks": [{"type": "p", "text": "示例正文"}],
    }
    if goal_check_ref is not None:
        example["goal_check_ref"] = goal_check_ref
    prompt = ("你是单节教材作者/修订工。仅用write_section提交指定节,不写其它节。\n"
              "直接提交id/heading/blocks,不要包成section字段,也不要将参数序列化成字符串。\n"
              "合法工具参数示例(仅示意结构;引用为本节真实冻结值):"
              + json.dumps(example, ensure_ascii=False)
              + "。id/heading/blocks与goal_check_ref均为顶层字段。\n"
              + position + "\n本节约定:" + json.dumps(item, ensure_ascii=False)
              + "\n本节资源:" + json.dumps(
                  {"max_tokens": budget["max_tokens"],
                   "continuation": _cost_prep_decision(state, f"section:{item['id']}")}
                  if cost_control_enabled() else budget, ensure_ascii=False)
              + "\n本节唯一材料(保留原始证据ID):\n"
              + _render_material(material, evidence_ids=item["evidence_ids"])
              + "\n当前本节:" + json.dumps(existing, ensure_ascii=False)
              + "\n冻结考核引用:" + json.dumps(goal_check_ref,
                                              ensure_ascii=False)
              + ("\n本节必须传上述goal_check_ref,正文省略该题;"
                 "程序按显式引用追加已审题干与判分,不要重新改写它。"
                 "需要指定evidence_ids/exemplary/hint时可放同id的quiz占位块,"
                 "但不填question/pass_rule。" if goal_check_ref is not None else
                 "\n本节没有冻结考核引用,不要提交goal_check_ref。"
                 "如写quiz块,必须完整填写question/pass_rule,不得使用空题占位。")
              + "\n完整拒绝反馈:" + json.dumps(state["feedback"].get(sid, {}),
                                              ensure_ascii=False)
              + "\n发布修订意见:" + revision_feedback
              + "\n相邻节摘要:" + json.dumps([
                  {key: part.get(key) for key in ("id", "heading", "goal")}
                  for part in state["plan"] if abs(state["plan"].index(part)
                                                   - state["plan"].index(item)) == 1
              ], ensure_ascii=False) + "\n" + _SHARED_STYLE
              + "\n判分约定确有错误时用request_plan_revision说明理由,"
              "不要自行降低目标。")
    candidates = state["rejected_candidates"].get(sid, [])
    if candidates:
        rejected = _load(Path(candidates[-1])) or {}
        prompt += "\n上次被拒候选(尚未入稿):" + json.dumps(
            rejected.get("section"), ensure_ascii=False)
    return prompt


def _prep_author_request(
    state: dict[str, Any], tools: list[dict[str, Any]], *, stage: str,
    selected: list[dict[str, Any]], messages: list[dict[str, Any]],
    position: str, material: dict[str, Any], learning_goal: str, max_tokens: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if stage == "plan":
        draft = state["planning_draft"]
        active = {"submit_plan"}
        if ((cost_control_enabled() or state["plan_lookups"] < MAX_PLAN_LOOKUPS)
                and (draft or learning_goal and any(
                    item.get("quote") for item in material_evidence(material)))
                and (cost_control_enabled()
                     or _plan_call_limit(state) - _content_calls(state, stage) > 1)):
            active.add("find_material_evidence")
        selected = copy.deepcopy([tool for tool in tools if tool["name"] in active])
        selected = [_plan_tool(state, tool) if tool["name"] == "submit_plan" else tool
                    for tool in selected]
        schema = next(tool["input_schema"] for tool in selected
                      if tool["name"] == "submit_plan")
        if draft:
            schema["properties"] = {key: value for key, value in
                                    schema["properties"].items() if key in {
                                        "patches", "expected_candidate_hash"}}
            schema["required"] = ["patches", "expected_candidate_hash"]
            messages = [{"role": "user", "content": position
                         + "\n你是初始规划局部修订工,只改具名拒绝字段并追加必要证据。"
                         "仅当goal/complexity字段被明确拒绝时才可定点修正,"
                         "整课必需操作不变且必须重审覆盖。"
                         "用submit_plan的patches提交,程序保留其它节;不能改变目标操作。"
                         "已有原文候选可直接核对使用;必要时find_material_evidence只查"
                         "冻结材料。查证单独限次,所有调用仍消耗父预算。\n"
                         + json.dumps(_plan_repair_context(state, material),
                                      ensure_ascii=False)}]
    elif stage.startswith("section:"):
        sid = stage.removeprefix("section:")
        planned = next(item for item in state["plan"] if item["id"] == sid)
        selected = copy.deepcopy(selected)
        for tool in selected:
            if tool["name"] == "write_section":
                tool["input_schema"] = _write_section_tool_schema(_goal_check_ref(state, planned))
    if cost_control_enabled():
        messages = [{**message, "content": message["content"].replace(
            "查证单独限次,所有调用仍消耗父预算", "查证保留真实记录,每次消费均经统一账户准入")}
                    if isinstance(message.get("content"), str) else message for message in messages]
        messages = messages + [{"role": "user", "content": "阶段软份额与当前业务决定:"
            + json.dumps(_cost_prep_decision(state, stage), ensure_ascii=False)}]
    failures = state["call_failures"].get(stage, [])
    retry_hint = ([{"role": "user", "content": "上次响应没有完整交付,未执行任何工具。"
                   "减少重复推演和额外说明,直接提交完整且精简的工具JSON;"
                   "保留证据和必要考核,不得降低质量标准。"}]
                  if failures and failures[-1]["call"] == state["stage_calls"].get(stage, 0)
                  else [])
    return ({"model": effective_model(), "max_tokens": max_tokens,
             "messages": copy.deepcopy(messages + retry_hint), "tools": selected,
             "tool_choice": {"type": "any"}}, messages)


def project_harness_author_request(
    material: dict[str, Any], learning_goal: str, *,
    checkpoint: dict[str, Any] | None = None,
    section_context: dict[str, Any] | None = None,
    budget: CallBudget | None = None,
    shared_remaining_seconds: float | None = None,
    shared_resources: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Read-only projection of the next Harness author request, not a loop dry run."""
    tools, _dispatch, state = _make_tools(
        material_sources=material.get("sources", []), material_path=material.get("_material_path"),
        material_topic=str(material.get("topic") or ""),
        material_groups=[str(group.get("heading", "")) for group in material.get("groups", [])],
        evidence_items=material_evidence(material), learning_goal=learning_goal, material=material,
        section_course=section_context["course"] if section_context is not None else None,
        on_checkpoint=lambda _state: None)
    if checkpoint is not None:
        _restore_runtime(state, copy.deepcopy(checkpoint))
    position, planning_prompt = _prep_prompts(material, learning_goal)
    if section_context is None:
        state["require_complexity"] = True
        if state.get("plan") is not None or state.get("resume_review") or state["halt_reason"]:
            raise ValueError("next Prep action is not a determinable Plan author request")
        stage, names = "plan", {"submit_plan", "find_material_evidence"}
        tokens = MAX_PLAN_OUTPUT_TOKENS
        if cost_control_enabled():
            cost_business.require(_cost_prep_decision(state, stage))
        elif _content_calls(state, stage) >= _plan_call_limit(state):
            # The real loop may grant an existing progress-based extension before
            # its next request. Project that same decision on this private state.
            seconds = max(0.0, state["prep_seconds"] - state["elapsed_s"]
                          - FINALIZE_RESERVE_SECONDS)
            if shared_remaining_seconds is not None:
                seconds = min(seconds, shared_remaining_seconds)
            if not _grant_plan_turn(state, material, budget=budget, available_seconds=seconds,
                                    shared=shared_resources):
                raise ValueError("Plan author allowance exhausted: "
                                 + state["planning_policy"]["decision"])
        if len(state["call_failures"].get(stage, [])) >= MAX_CALL_FAILURES:
            raise ValueError("Plan author allowance exhausted")
        prompt = _plan_author_prompt(planning_prompt, state, None)
    else:
        state["plan"] = copy.deepcopy(section_context["plan"])
        sid = section_context["section_id"]
        item = next(part for part in state["plan"] if part["id"] == sid)
        section_budget = _section_budget(state, sid)
        stage, names = f"section:{sid}", {"write_section"}
        tokens = int(section_budget["max_tokens"])
        if state["halt_reason"]:
            raise ValueError(state["stop_code"] + ":" + state["halt_reason"])
        if (state.get("candidate_section") or sid in state["section_stops"] or state["halt_reason"]
                or (not cost_control_enabled() and (
                    state["write_attempts"].get(sid, 0) >= section_budget["writes"]
                    or _content_calls(state, stage) >= section_budget["turns"]))):
            raise ValueError("next Prep action is not an available section author request")
        if cost_control_enabled():
            cost_business.require(_cost_prep_decision(state, stage))
        prompt = _section_author_prompt(material, state, item, section_budget, position, None, "")
    selected = copy.deepcopy([tool for tool in tools if tool["name"] in names])
    selected = [_plan_tool(state, tool) if tool["name"] == "submit_plan" else tool
                for tool in selected]
    request, _messages = _prep_author_request(state, tools, stage=stage, selected=selected,
        messages=[{"role": "user", "content": prompt}], position=position, material=material,
        learning_goal=learning_goal, max_tokens=tokens)
    reserve: dict[str, int] = {}
    if section_context is None and state["planning_policy"]["grants"]:
        grant = state["planning_policy"]["grants"][-1]
        reserve, _seconds = _planning_body_reserve(state["planning_draft"]["sections"], material)
        reserve = {key: max(value, grant["reserve"][key]) for key, value in reserve.items()}
    return {"request": request, "reserve": reserve}


@observed("prep")
@budgeted()
def run_prep(
    material: dict[str, Any],
    prev_subtopic: str | None = None,
    resume_course_id: str | None = None,
    *, source: str = "user",
    job_binding: dict[str, Any] | None = None,
    learning_goal: str = "",
    prerequisite_titles: list[str] | None = None,
    revision_feedback: str = "",
    revision_section_id: str = "",
    deadline: float | None = None,
    planning_only: bool = False,
    planning_checkpoint: dict[str, Any] | None = None,
    on_checkpoint: Callable[[dict[str, Any]], None] | None = None,
    section_context: dict[str, Any] | None = None,
    section_checkpoint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if (planning_checkpoint is not None or on_checkpoint is not None) and not (
        planning_only or section_context is not None
    ):
        raise ValueError("Harness planning checkpoints require the Plan-only boundary")
    if section_context is not None and (
        planning_only or planning_checkpoint is not None or on_checkpoint is None
        or resume_course_id or job_binding or revision_feedback or revision_section_id
        or section_checkpoint is None
    ):
        raise ValueError("Harness section execution requires its frozen Plan and checkpoint")
    if section_checkpoint is not None and section_context is None:
        raise ValueError("Section checkpoint requires the section-only boundary")
    if planning_only and (resume_course_id or job_binding or revision_feedback
                          or revision_section_id):
        raise ValueError("Plan-only execution cannot own a legacy course or section revision")
    if revision_section_id and not resume_course_id:
        raise ValueError("修订微任务必须指定已有课程")
    started = time.perf_counter()
    saved = _load(_plan_path(resume_course_id)) if resume_course_id else None
    if saved and not learning_goal:
        learning_goal = str(saved.get("learning_goal", "") or "")
    tools, dispatch, state = _make_tools(
        material_sources=material.get("sources", []), material_path=material.get("_material_path"),
        material_topic=str(material.get("topic") or ""),
        material_groups=[str(group.get("heading", "")) for group in material.get("groups", [])],
        job_binding=job_binding, evidence_items=material_evidence(material),
        learning_goal=learning_goal, material=material,
        on_checkpoint=on_checkpoint,
        section_course=section_context["course"] if section_context is not None else None,
    )
    state["subtopic"] = str(material.get("subtopic") or "本课")
    course = _load(_course_path(resume_course_id)) if resume_course_id else None
    if section_context is not None:
        assert section_checkpoint is not None
        _restore_runtime(state, copy.deepcopy(section_checkpoint))
        state["plan"] = copy.deepcopy(section_context["plan"])
        if section_checkpoint.get("sections") != state["plan"]:
            raise ValueError("Section checkpoint changed the accepted Plan")
        target = section_context["section_id"]
        if not any(part["id"] == target for part in state["plan"]):
            raise ValueError("Section target is outside the accepted Plan")
        state["candidate_section"] = copy.deepcopy(section_checkpoint.get("candidate_section"))
        state["revision_section_id"] = target
    elif resume_course_id:
        if course is None:
            raise ValueError(f"续写目标课件不存在: {resume_course_id}")
        state["course_id"] = resume_course_id
        if _plan_path(resume_course_id).exists():
            if (not saved or saved.get("course_id") != resume_course_id
                    or saved.get("version") != 1 or not isinstance(saved.get("sections"), list)
                    or not saved["sections"]):
                raise ValueError("恢复规划损坏或课件 id 不匹配")
            plan = saved["sections"]
            if any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
                   or not item["id"].strip() or not isinstance(item.get("heading"), str)
                   or not isinstance(item.get("has_quiz"), bool)
                   or not isinstance(item.get("covers"), str)
                   or item.get("complexity", "basic") not in ("basic", "intermediate", "complex")
                   or (item.get("goal_check") is not None
                       and not _valid_goal_check(item["goal_check"])) for item in plan
                   ) or len({item["id"] for item in plan}) != len(plan):
                raise ValueError("恢复规划格式无效")
            if saved.get("learning_goal") and saved["learning_goal"] != learning_goal:
                raise ValueError("大纲学习目标已变化,拒绝沿用原规划;请先审阅目标差异")
            _restore_runtime(state, saved)
            plan, assignment_issues = resolve_plan_evidence(plan, material)
            if assignment_issues:
                raise ValueError("恢复规划证据分配无效:" + json.dumps(
                    assignment_issues, ensure_ascii=False))
            if learning_goal and not any(item.get("goal_check") for item in plan):
                state["required_plan"] = plan
            else:
                state["plan"] = plan
        else:
            stop(state, "failed_integrity", "历史课件缺少规划与预算记录,保留原件,请先人工迁移")
    else:
        runtime_key = digest([material, learning_goal,
                              job_binding.get("id") if job_binding else ""])
        if on_checkpoint is None:
            state["runtime_path"] = (settings.data_dir / "research"
                                     / f"prep-{runtime_key}.runtime.json")
        pending = copy.deepcopy(planning_checkpoint)
        if state.get("runtime_path") and Path(state["runtime_path"]).exists():
            pending = _load(Path(state["runtime_path"]))
            if pending is None:
                raise ValueError("恢复规划阶段记录损坏")
        if pending is not None:
            if pending.get("course_id"):
                raise ValueError(f"课程已创建,请使用resume_course_id={pending['course_id']}恢复")
            _restore_runtime(state, pending)
            state["plan"] = pending.get("sections")
            if state["plan"] is not None:
                state["plan"], assignment_issues = resolve_plan_evidence(state["plan"], material)
                if assignment_issues:
                    raise ValueError("恢复规划证据分配无效:" + json.dumps(
                        assignment_issues, ensure_ascii=False))
        state["require_complexity"] = True
    state["elapsed_before"] = state["elapsed_s"]
    state["clock_started"] = started
    if cost_control_enabled():
        state["final_deadline"] = state["deadline"] = state["active_deadline"] = deadline
    else:
        state["final_deadline"] = started + max(
            0.0, state["prep_seconds"] - state["elapsed_before"]
        )
        if deadline is not None:
            state["final_deadline"] = min(state["final_deadline"], deadline)
        state["deadline"] = (state["final_deadline"] if section_context is not None else
                             max(started, state["final_deadline"] - FINALIZE_RESERVE_SECONDS))
        state["active_deadline"] = state["deadline"]
    persist = state["persist"]
    usage = {"input_tokens": 0, "output_tokens": 0}
    tool_calls: list[dict[str, Any]] = []
    turns = 0
    position, planning_prompt = _prep_prompts(
        material, learning_goal, prev_subtopic, prerequisite_titles)
    run_context(prompt=planning_prompt, tools=tools, parameters={
        "plan_turns": MAX_PLAN_TURNS, "plan_repair_turns": MAX_PLAN_REPAIR_TURNS,
        "extra_plan_turns": state["planning_policy"]["max_extra_calls"],
        "planning_policy_version": state["planning_policy"]["version"],
        "base_section_writes": MAX_SECTION_WRITES, "extra_section_writes": EXTRA_SECTION_WRITES,
        "wall_seconds": state["prep_seconds"], "max_call_failures": MAX_CALL_FAILURES,
        "max_transport_retries": MAX_TRANSPORT_RETRIES,
    })
    update_run(subtopic=state["subtopic"])

    def drive(stage: str, names: set[str], prompt: str, limit: int,
              done: Callable[[], bool], max_tokens: int = 16384,
              yield_after: int | None = None) -> None:
        nonlocal turns
        state["phase"] = stage
        selected = copy.deepcopy([tool for tool in tools if tool["name"] in names])
        selected = [_plan_tool(state, tool) if tool["name"] == "submit_plan" else tool
                    for tool in selected]
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        invalid_tool_ids: set[str] = set()
        protocol_signatures: set[str] = set()
        failures = state["call_failures"].setdefault(stage, [])
        initial_writes = sum(state["write_attempts"].values())
        text_responses = 0
        total_limit = (limit + MAX_TRANSPORT_RETRIES + MAX_PROTOCOL_RETRIES
                       + MAX_PLAN_LOOKUPS if stage == "plan" else limit + MAX_TRANSPORT_RETRIES)

        def stop_at_deadline() -> None:
            if stage == "plan" and state["planning_policy"]["grants"]:
                stop(state, "budget_exhausted", "追加规划时间额度耗尽,保留正文资源、候选和缺口")
            elif (stage.startswith("section:")
                    and remaining_seconds(state["deadline"]) > 0):
                state["section_stops"][stage.removeprefix("section:")] = (
                    "本节时间额度耗尽,保留候选和缺口")
            else:
                stop(state, "budget_exhausted", "备课墙钟额度耗尽,保留候选和完整缺口")
            persist()

        def record_failure(failure: dict[str, Any]) -> bool:
            failures.append({"call": state["stage_calls"].get(stage, 0), **failure})
            if remaining_seconds(state["active_deadline"]) <= 0:
                stop_at_deadline()
                return False
            if (_transport_failure(failure)
                    and state["transport_retries"].get(stage, 0) < MAX_TRANSPORT_RETRIES):
                state["transport_retries"][stage] = state["transport_retries"].get(stage, 0) + 1
            if (stage == "plan" and failure["kind"] in {
                    "invalid_tool_json", "invalid_stream_json", "missing_tool_call",
                    "JSONDecodeError"} and state["protocol_retries"].get(stage, 0)
                    < MAX_PROTOCOL_RETRIES):
                state["protocol_retries"][stage] = state["protocol_retries"].get(stage, 0) + 1
            can_retry = (failure["retryable"] and len(failures) < MAX_CALL_FAILURES
                         and (cost_control_enabled() or (_content_calls(state, stage) < limit
                         and state["stage_calls"].get(stage, 0) < total_limit))
                         and remaining_seconds(state["active_deadline"]) > 0)
            if not can_retry:
                reason = f"{stage}:模型调用失败({failure['kind']}),保留草稿和缺口"
                if stage.startswith("section:") and failure["kind"] == "output_truncated":
                    state["section_stops"][stage.removeprefix("section:")] = reason
                else:
                    stop(state, "author_failed", reason)
            persist()
            update_run(call_failures=state["call_failures"], stage_usage=state["stage_usage"])
            emit_progress("write" if stage.startswith("section:") else "plan",
                          "running" if can_retry else "failed",
                          f"{stage}:{failure['kind']};" +
                          ("在有限恢复额度内重试一次" if can_retry else "保留草稿和缺口"))
            return can_retry

        if len(failures) >= MAX_CALL_FAILURES:
            stop(state, "author_failed" if state["autonomy"] else "budget_exhausted",
                 f"{stage}:模型调用失败额度已用完,保留草稿和缺口")
            persist()
            return
        while not done() and not state["halt_reason"]:
            cost_stage = cost_control_enabled() and (
                stage in {"plan", "plan_repair"} or stage.startswith("section:"))
            if cost_stage:
                result = _cost_prep_decision(state, stage)
                state["cost_decision"] = result
                persist()
                cost_business.require(result)
            elif (_content_calls(state, stage) >= limit
                    or state["stage_calls"].get(stage, 0) >= total_limit):
                break
            if (yield_after is not None
                    and (sum(state["write_attempts"].values()) - initial_writes >= yield_after
                         or text_responses >= yield_after)):
                break
            persist()
            remaining = remaining_seconds(state["active_deadline"])
            if remaining <= 0:
                stop_at_deadline()
                break
            if job_binding:
                from app.core.job_store import ensure_active

                ensure_active(job_binding)
            action_before = _cost_action_hash(state, stage) if cost_stage else ""
            request, messages = _prep_author_request(
                state, tools, stage=stage, selected=selected, messages=messages,
                position=position, material=material, learning_goal=learning_goal,
                max_tokens=max_tokens)
            selected = request["tools"]
            state["stage_calls"][stage] = state["stage_calls"].get(stage, 0) + 1
            turns += 1
            persist()
            update_run(turns=turns, prep_phase=stage, stage_calls=dict(state["stage_calls"]),
                       section_budgets=state["section_budgets"])
            call_started = time.perf_counter()
            measured = state["stage_usage"].setdefault(stage, {
                "input_tokens": 0, "output_tokens": 0, "author_seconds": 0.0,
                "tool_seconds": 0.0,
            })
            client = get_llm_client().with_options(timeout=min(240.0, remaining), max_retries=0)
            reserved = min(240.0, remaining)
            state["reserved_time_s"] = reserved
            measured["author_seconds"] += reserved
            persist()
            try:
                with call_stage(stage):
                    response = client.messages.create(
                        **request, collect_stream=True, deadline=state["active_deadline"])
            except BudgetExceeded:
                stop(state, "budget_exhausted", "父级模型资源额度耗尽,保留草稿和缺口")
                break
            except DeadlineExceeded:
                measured["usage_incomplete_calls"] = measured.get("usage_incomplete_calls", 0) + 1
                stop_at_deadline()
                break
            except Exception as exc:
                failure = describe_call_error(exc)
                if failure is None:
                    raise
                for key in usage:
                    consumed = failure["known_usage"].get(key, 0)
                    usage[key] += consumed
                    measured[key] += consumed
                measured["usage_incomplete_calls"] = (
                    measured.get("usage_incomplete_calls", 0) + int(not failure["usage_complete"]))
                measured["failed_calls"] = measured.get("failed_calls", 0) + 1
                if not record_failure(failure):
                    break
                continue
            finally:
                measured["author_seconds"] += time.perf_counter() - call_started - reserved
                state["reserved_time_s"] = 0.0
                persist()
            for key in usage:
                consumed = getattr(response.usage, key, 0) or 0
                usage[key] += consumed
                measured[key] += consumed
            if remaining_seconds(state["active_deadline"]) <= 0:
                stop_at_deadline()
                break
            update_run(usage=usage, stage_usage=state["stage_usage"])
            if response.stop_reason == "max_tokens":
                measured["failed_calls"] = measured.get("failed_calls", 0) + 1
                if not record_failure({"kind": "output_truncated", "retryable": True,
                                       "diagnostic": {"max_tokens": max_tokens},
                                       "known_usage": {
                                           key: getattr(response.usage, key, 0) or 0
                                           for key in usage},
                                       "usage_complete": True}):
                    break
                continue
            if response.stop_reason != "tool_use":
                if cost_stage:
                    try:
                        cost_business.observe_action(
                            state, "plan" if stage == "plan_repair" else stage,
                            action_before, _cost_action_hash(state, stage))
                    finally:
                        persist()
                text_responses += 1
                messages.extend([{"role": "assistant", "content": "未提交结构化工具调用"},
                                 {"role": "user", "content": "纯文本或伪工具文本未执行。"
                                  "用当前工具提交;"
                                  "修订模式必须实际写入,不能用口头总结代替。"}])
                persist()
                continue
            messages.append({"role": "assistant", "content": [
                block.model_dump() for block in response.content]})
            results = []
            protocol_diagnostics: list[dict[str, Any]] = []
            handled = False
            for block in response.content:
                if block.type != "tool_use":
                    continue
                call_started = time.perf_counter()
                error = None
                reserved = 0.0
                try:
                    if block.name not in {tool["name"] for tool in selected}:
                        output = "当前阶段不允许该工具,没有执行"
                    elif done() or handled:
                        output = "本阶段已完成,没有执行后续调用"
                    elif remaining_seconds(state["active_deadline"]) <= 0:
                        stop_at_deadline()
                        output = "工作期限已到,未执行工具"
                    else:
                        emit_call(block.name, dict(block.input))
                        handled = True
                        if block.name in {"submit_plan", "write_section"}:
                            reserved = min(120.0, remaining_seconds(state["active_deadline"]))
                            state["reserved_time_s"] = reserved
                            measured["tool_seconds"] += reserved
                            persist()
                        output = dispatch[block.name](dict(block.input))
                        if block.name == "write_section":
                            try:
                                diagnostic = json.loads(output)
                            except (ValueError, TypeError):
                                diagnostic = None
                            if (isinstance(diagnostic, dict) and diagnostic.get("failure_type")
                                    == "tool_argument_protocol"):
                                invalid_tool_ids.add(block.id)
                                protocol_diagnostics.append(diagnostic)
                        if stage == "plan" and block.name == "submit_plan":
                            try:
                                rejected = json.loads(output)
                            except (ValueError, TypeError):
                                rejected = {}
                            if (isinstance(rejected, dict)
                                    and rejected.get("failure_type") in {
                                        "invalid_plan", "invalid_plan_patch", "evidence_assignment"}
                                    and state["protocol_retries"].get(stage, 0)
                                    < MAX_PROTOCOL_RETRIES):
                                state["protocol_retries"][stage] = (
                                    state["protocol_retries"].get(stage, 0) + 1)
                except Exception as exc:
                    from app.services.research_progress import CheckpointCommitError

                    if isinstance(exc, CheckpointCommitError):
                        raise
                    output, error = f"工具执行失败:{type(exc).__name__}", type(exc).__name__
                finally:
                    measured["tool_seconds"] += time.perf_counter() - call_started - reserved
                    state["reserved_time_s"] = 0.0
                    persist()
                tool_calls.append({"name": block.name, "ms": round(
                    (time.perf_counter() - call_started) * 1000), "error": error,
                    "feedback": str(output), "phase": stage})
                update_run(tool_calls=tool_calls, course_id=state["course_id"] or "")
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
            messages.append({"role": "user", "content": results})
            if protocol_diagnostics:
                before_hash = digest(messages)
                rebuilt: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
                marker = "工具参数协议纠错(候选未保存):"
                # Keep every valid observation/pair, while removing all failed
                # protocol examples and their results together. No orphan results.
                for message in messages[1:]:
                    content = message.get("content")
                    if isinstance(content, str):
                        if not content.startswith(marker):
                            rebuilt.append(message)
                        continue
                    if not isinstance(content, list):
                        continue
                    bad_assistant = message["role"] == "assistant" and any(
                        b.get("type") == "tool_use" and b.get("id") in invalid_tool_ids
                        for b in content)
                    kept = [b for b in content
                            if not (b.get("type") == "tool_use"
                                    and b.get("id") in invalid_tool_ids)
                            and not (b.get("type") == "tool_result"
                                     and b.get("tool_use_id") in invalid_tool_ids)
                            and (not bad_assistant or b.get("type") == "tool_use")]
                    if kept:
                        rebuilt.append({**message, "content": kept})
                rebuilt.append({"role": "user", "content": marker + json.dumps(
                    protocol_diagnostics, ensure_ascii=False)})
                signature = digest([d["errors"] for d in protocol_diagnostics])
                repeated = signature in protocol_signatures
                protocol_signatures.add(signature)
                update_run(section_protocol_recovery={
                    "version": "section-protocol-context-v1", "stage": stage,
                    "call": state["stage_calls"][stage], "diagnostics": protocol_diagnostics,
                    "removed_tool_ids": sorted(invalid_tool_ids),
                    "before_context_hash": before_hash, "after_context_hash": digest(rebuilt),
                    "base_prompt_hash": digest(prompt), "repeated_same_error": repeated,
                    "counters_preserved": True})
                messages = rebuilt
                if repeated:
                    stop(state, "author_failed", "同类工具参数协议错误在精简纠错后仍重复,"
                         "停止本阶段,不追加作者轮次")
                persist()
            if cost_stage:
                try:
                    cost_business.observe_action(state, "plan" if stage == "plan_repair" else stage,
                                                 action_before, _cost_action_hash(state, stage))
                finally:
                    persist()

    def plan_ready() -> bool:
        return state["plan"] is not None and not state["plan_errors"]

    def repair_plan(target: str = "") -> None:
        if target:
            state["revision_section_id"] = target
        else:
            state.pop("revision_section_id", None)
        item: dict[str, Any] = next((part for part in state["plan"] or []
                                     if part["id"] == target), {})
        repair_started = time.perf_counter()
        drive("plan_repair", {"submit_plan"},
              "你只修正被拒节的goal_check,不写正文。须带revision_reason和expected_revision。\n"
              + position + "\n" + _render_material(material, evidence_ids=item.get("evidence_ids"))
              + "\n" + json.dumps({
                  "sections": state["plan"], "expected_revision": state["plan_revision"],
                  "errors": state["plan_errors"], "feedback": state["feedback"],
              }, ensure_ascii=False), MAX_PLAN_REPAIR_TURNS, plan_ready)
        if target:
            measured = state["stage_usage"].setdefault(f"section:{target}", {})
            measured["repair_seconds"] = (measured.get("repair_seconds", 0.0)
                                           + time.perf_counter() - repair_started)
        if not plan_ready():
            state["halt_reason"] = state["halt_reason"] or "规划修订额度耗尽,保留缺口"

    persist()
    if state.pop("resume_review", False) and state["plan"] is None and state["planning_draft"]:
        with _planning_resources(state, material):
            state["retry_plan_review"]()
    if remaining_seconds(state["deadline"]) <= 0:
        stop(state, "budget_exhausted", "备课墙钟额度耗尽,保留草稿和缺口")
    if section_context is not None:
        if state["plan_errors"]:
            raise ValueError("Accepted Plan checkpoint contains unresolved planning errors")
    elif state["plan"] is not None and not state["halt_reason"]:
        from app.services.publication import review_plan

        baseline = state["plan_history"][-1]["sections"] if state["plan_history"] else None
        review_path = settings.data_dir / "research" / "plan-reviews" / f"{uuid4().hex}.json"
        state["plan_review_path"] = str(review_path)
        persist()
        checked = review_plan(state["plan"], material, learning_goal,
                              state["plan_review"], baseline, audit_path=review_path,
                              deadline=state["deadline"])
        state["plan_review"], state["plan_errors"] = checked["review"], checked["errors"]
        _record_cost_plan_review(state, state["plan"], checked, material, learning_goal, baseline)
        if state["plan_errors"]:
            emit_progress("plan", "failed", "恢复规划审查未通过,需受控修正")
            for item in state["plan"]:
                if any(error.startswith((f"{item['id']}:", "plan:coverage"))
                       for error in state["plan_errors"]):
                    state["feedback"][item["id"]] = {
                        "failure_type": "plan_review", "errors": state["plan_errors"],
                        "issues": checked.get("issues", []),
                    }
            missing = [item for item in checked.get("issues", [])
                       if item.get("failure_type") == "missing_evidence"]
            if missing:
                verified = all(item.get("gap_verification", {}).get("status") == "missing"
                    and item["gap_verification"].get("material_hash") == state["material_hash"]
                    for item in missing)
                stop(state, "needs_material" if verified else "review_unavailable",
                     "规划必需材料经全库复核缺失,保存缺口" if verified else "缺证意见未经全库复核")
            elif checked.get("failure_type") == "review_unavailable":
                stop(state, "review_unavailable", "规划审查服务不可用")
            elif checked.get("failure_type") in {"deadline_exhausted", "budget_exhausted"}:
                stop(state, "budget_exhausted", "备课墙钟额度耗尽,规划审查未完成")
            else:
                repair_plan()
    elif state["plan"] is None and not state["halt_reason"]:
        prompt = _plan_author_prompt(planning_prompt, state, course)
        while not plan_ready() and not state["halt_reason"]:
            with _planning_resources(state, material):
                drive("plan", {"submit_plan", "find_material_evidence"}, prompt,
                      _plan_call_limit(state), plan_ready, max_tokens=MAX_PLAN_OUTPUT_TOKENS)
            if plan_ready() or state["halt_reason"]:
                break
            if not _grant_plan_turn(state, material):
                persist()
                break
            persist()
            emit_progress("plan", "running", state["planning_policy"]["decision"],
                          current=_content_calls(state, "plan"), total=_plan_call_limit(state))
        if not plan_ready():
            if not state["halt_reason"]:
                stop(state, "quality_rejected" if state["autonomy"] else "budget_exhausted",
                     "规划停止,保留规划缺口;"
                     + state["planning_policy"]["decision"])
    if planning_only:
        ok = plan_ready() and not state["halt_reason"]
        state["phase"] = "plan_reviewed" if ok else "stopped"
        persist()
        return {
            "ok": ok, "sections": copy.deepcopy(state["plan"]),
            "learning_goal": learning_goal, "plan_review_path": state["plan_review_path"],
            "stop_code": state["stop_code"], "resume_policy": state["resume_policy"],
            "report": "规划已通过审查,等待Harness接受" if ok else state["halt_reason"],
            "stage_calls": copy.deepcopy(state["stage_calls"]),
            "stage_usage": copy.deepcopy(state["stage_usage"]), "usage": usage,
            "issues": copy.deepcopy(state["plan_errors"]),
        }
    if (section_context is None and plan_ready() and not state["course_id"]
            and not state["halt_reason"]):
        drive("init", {"init_course"}, position + "\n只建立课件骨架,不要写节。\n课程信息:"
              + json.dumps({"title": state["subtopic"], "topic": material.get("topic"),
                            "source_notes": [material.get("_material_path")
                                             or material.get("_from_note") or "调研材料"]},
                           ensure_ascii=False) + "\n已有课程:\n"
              + _course_brief() + "\n通过的规划:" + json.dumps(state["plan"], ensure_ascii=False),
              MAX_INIT_TURNS, lambda: bool(state["course_id"]))
        if not state["course_id"]:
            stop(state, "budget_exhausted", "课件骨架创建额度耗尽")
    if (state["course_id"] or section_context is not None) and plan_ready() \
            and not state["halt_reason"]:
        emit_progress("plan", "completed", f"有效规划:{len(state['plan'])}节,按节独立派发")
        pending_sections = [(item, True) for item in state["plan"]]
        while pending_sections:
            item, first_pass = pending_sections.pop(0)
            sid = item["id"]
            if section_context is not None and sid != section_context["section_id"]:
                continue
            if revision_section_id and sid != revision_section_id:
                continue
            course = (copy.deepcopy(section_context["course"]) if section_context is not None
                      else _load(_course_path(state["course_id"])) or {})
            existing = next((part for part in course.get("sections", [])
                             if part["id"] == sid), None)
            needs_revision = bool(revision_section_id or (revision_feedback and (
                f"{sid}:" in revision_feedback or not any(
                    f"{part['id']}:" in revision_feedback for part in state["plan"]))))
            if existing and not needs_revision and sid not in state["feedback"] and not (
                _plan_delivery_errors({"sections": [existing]}, [item])
            ):
                continue
            if (not cost_control_enabled() and state["write_attempts"].get(sid, 0)
                    >= _section_budget(state, sid)["writes"]):
                state["section_stops"][sid] = "本节写入额度已用完,不启动作者调用"
            if sid in state["section_stops"]:
                continue
            budget = _section_budget(state, sid)
            measured = state["stage_usage"].get(f"section:{sid}", {})
            spent = sum(measured.get(key, 0.0) for key in
                        ("author_seconds", "tool_seconds", "repair_seconds"))
            state["active_deadline"] = (state["deadline"] if cost_control_enabled() else
                min(state["deadline"], time.perf_counter() + max(0.0, budget["seconds"] - spent)))
            while (sid not in state["written_sections"] and not state["halt_reason"]
                   and not state.get("candidate_section")):
                state["revision_section_id"] = sid
                state["plan_revision_requested"] = False

                def request_revision(args: dict[str, Any], target: str = sid) -> str:
                    if (not _revision_issues(state, target)
                            or not str(args.get("reason", "")).strip()):
                        return "须有独立审查绑定当前考核的具体错误;正文偏离规划只修正文"
                    state["plan_revision_requested"] = True
                    state["plan_errors"] = [f"{target}:plan {args['reason']}"]
                    return "暂停写节,转交独立规划修订预算;不重置写节额度"

                dispatch["request_plan_revision"] = request_revision
                if section_context is None and not any(
                    tool["name"] == "request_plan_revision" for tool in tools
                ):
                    tools.append({"name": "request_plan_revision", "description":
                                  "仅当拒绝反馈说明本节判分约定本身有错时请求受控修正",
                                  "input_schema": {"type": "object", "properties": {
                                      "reason": {"type": "string"}}, "required": ["reason"]}})
                prompt = _section_author_prompt(
                    material, state, item, budget, position, existing, revision_feedback)
                def section_done(target: str = sid) -> bool:
                    return (target in state["written_sections"] or target in state["section_stops"]
                            or bool(state["plan_revision_requested"])
                            or bool(state.get("candidate_section")))

                names = {"write_section"}
                if section_context is None and _revision_issues(state, sid):
                    names.add("request_plan_revision")
                drive(f"section:{sid}", names, prompt,
                      budget["turns"], section_done,
                      budget["max_tokens"], yield_after=1 if first_pass else None)
                if state["plan_revision_requested"]:
                    repair_plan(sid)
                    item = next(part for part in state["plan"] if part["id"] == sid)
                    continue
                if (not state.get("candidate_section")
                        and sid not in state["written_sections"] and not state["halt_reason"]
                        and sid not in state["section_stops"] and first_pass):
                    pending_sections.append((item, False))
                elif (not state.get("candidate_section")
                      and sid not in state["written_sections"] and not state["halt_reason"]):
                    state["section_stops"].setdefault(sid, "本节生成轮次耗尽或修订未通过")
                break
            persist()
            if state["halt_reason"]:
                break
    if section_context is not None:
        candidate = state.get("candidate_section")
        if not candidate and state["autonomy"] and not state["stop_code"]:
            reason = state["section_stops"].get(section_context["section_id"], "作者未保存有效候选")
            stop(state, "author_failed", reason)
        state["phase"] = "section_candidate" if candidate else "stopped"
        persist()
        return {"ok": bool(candidate), "candidate_section": copy.deepcopy(candidate),
                "stop_code": state["stop_code"], "report": state["halt_reason"],
                "section_stops": copy.deepcopy(state["section_stops"]),
                "stage_calls": copy.deepcopy(state["stage_calls"]),
                "stage_usage": copy.deepcopy(state["stage_usage"]),
                "deadline": state["active_deadline"], "usage": usage}
    state["active_deadline"] = state["deadline"]
    course = _load(_course_path(state["course_id"])) if state["course_id"] else None
    errors = list(state["plan_errors"])
    if state["plan"] is None and not errors and state["candidate_plan"].get("feedback"):
        errors.append("最后候选规划未通过:" + state["candidate_plan"]["feedback"])
    if state["halt_reason"]:
        errors.append(state["halt_reason"])
    if revision_section_id:
        if revision_section_id not in state["written_sections"]:
            errors.append(f"微任务未完成:{revision_section_id}")
            if revision_section_id in state["section_stops"]:
                errors.append(state["section_stops"][revision_section_id])
    elif course:
        errors.extend(validate_course(course)["errors"])
        errors.extend(_plan_delivery_errors(course, state["plan"], learning_goal))
        errors.extend(f"{sid}: {reason}" for sid, reason in state["section_stops"].items())
    else:
        errors.append("未建立有效课件")
    ok = not errors
    if not ok and not state["stop_code"]:
        code = (migrate_stop(state["halt_reason"]) if state["halt_reason"] else
                "budget_exhausted" if state["section_stops"] else "quality_rejected")
        stop(state, code, state["halt_reason"])
    state["phase"] = "ready_for_final_review" if ok else "stopped"
    report = ("课件已通过备课阶段验收,等待独立发布审查。" if ok else
              "草稿未通过,未发布。缺口:\n- " + "\n- ".join(errors))
    persist()
    emit_progress("write", "completed" if ok else "failed", report,
                  current=len(course.get("sections", [])) if course else 0,
                  total=len(state["plan"] or []))
    trace_prep(course_id=state["course_id"] or "", subtopic=state["subtopic"],
               sections=len(course.get("sections", [])) if course else 0,
               ok=ok, elapsed_s=time.perf_counter() - started, tool_calls=tool_calls,
               usage=usage, error=";".join(errors) if errors else None,
               validation_errors=errors, stage_calls=state["stage_calls"],
               section_budgets=state["section_budgets"], stage_usage=state["stage_usage"],
               plan_candidate_path=state["candidate_plan"].get("audit_path", ""),
               plan_review_path=state["plan_review_path"], call_failures=state["call_failures"],
               transport_retries=state["transport_retries"])
    parent_budget = current_budget()
    return {"ok": ok, "course": course, "report": report, "usage": usage,
            "stop_code": state["stop_code"], "resume_policy": state["resume_policy"],
            "budget": parent_budget.snapshot() if parent_budget else {},
            "issues": errors,
            "deadline": state["final_deadline"],
            "error": ";".join(errors), "feedback": state["feedback"],
            "stage_calls": state["stage_calls"], "section_budgets": state["section_budgets"],
            "stage_usage": state["stage_usage"],
            "call_failures": state["call_failures"],
            "transport_retries": state["transport_retries"],
            "plan_candidate_path": state["candidate_plan"].get("audit_path", ""),
            "plan_review_path": state["plan_review_path"],
            "draft_path": str(_course_path(state["course_id"])) if course else
            str(state.get("runtime_path", ""))}


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="备课 Agent:材料/笔记 → CSL 课件")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--material", help="找资料产出的原料 JSON 路径(新课)")
    g.add_argument("--note", help="vault 笔记相对路径(复习)")
    g.add_argument("--resume", help="续写未完成课件(按课件 id)")
    ap.add_argument("--prev", help="前置子题名(位置感,开场承接)")
    a = ap.parse_args()

    if a.resume:
        # 续写:材料路径从课件 meta.source_notes 恢复(当初用哪份材料就接着用)
        rc = _load(_course_path(a.resume))
        if rc is None:
            raise SystemExit(f"课件不存在: {a.resume}")
        src = (rc.get("meta", {}).get("source_notes") or [None])[0]
        if not src:
            raise SystemExit("课件 meta.source_notes 为空,无法恢复材料")
        m = _load_material(src) if src.endswith(".json") else _material_from_note(src)
        m["_material_path"] = src
        r = run_prep(m, resume_course_id=a.resume)
    else:
        m = _load_material(a.material) if a.material else _material_from_note(a.note)
        m["_material_path"] = a.material or a.note  # vault 相对路径,课表关联靠它
        r = run_prep(m, prev_subtopic=a.prev)
    if r["ok"]:
        from app.services.publication import ensure_publication
        from app.services.tts_compile import publish_courses

        c = ensure_publication(r["course"], m, deadline=r.get("deadline"))
        secs = c.get("sections", [])
        n_quiz = sum(1 for s in secs for b in s.get("blocks", []) if b.get("type") == "quiz")
        print(f"\n✅ 课件已交付:courses/{c['id']}.csl.json")
        n_blocks = sum(len(s.get("blocks", [])) for s in secs)
        print(f"   {len(secs)} 节 · {n_blocks} 块 · {n_quiz} 检查点")
        srcs = c.get("meta", {}).get("sources", [])
        if srcs:
            print(f"   来源 {len(srcs)} 个(有据可查)")
        confirm_depends_on(c)
        publish_courses()
        print("前端已就绪,打开阅读器即可学习")
    else:
        print("\n⚠️ 备课未通过,草稿与缺口已保存,未发布")
