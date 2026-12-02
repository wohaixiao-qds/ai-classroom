"""备课停止代码与版本化恢复能力;消息不参与新协议的状态判断。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.core.artifacts import atomic_json, course_path, file_hash
from app.core.config import settings

POLICIES = {
    "review_unavailable": "retry_review", "cancelled": "continue_checkpoint",
    "budget_exhausted": "new_budget_required", "needs_material": "new_material_required",
    "failed_integrity": "inspect_artifacts", "author_failed": "inspect_artifacts",
    "quality_rejected": "inspect_artifacts", "": "continue_checkpoint",
    "content_no_progress": "inspect_artifacts",
    "continuation_resources_insufficient": "inspect_artifacts",
}


class PrepStopped(RuntimeError):
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        code = result.get("stop_code") or "quality_rejected"
        issues = result.get("issues") or [result.get("error") or "备课未通过校验"]
        location = result.get("draft_path") or result.get("plan_candidate_path") or ""
        super().__init__(f"{code}:" + ";".join(str(issue) for issue in issues[:3])
                         + (f"；产物:{location}" if location else "；尚未生成课程正文"))


def stop(state: dict[str, Any], code: str, message: str) -> None:
    if code not in POLICIES:
        raise ValueError("未知备课停止代码")
    state.update(stop_code=code, resume_policy=POLICIES[code], halt_reason=message)


def migrate_stop(message: str) -> str:
    if (message in {"规划审查未完成,保留候选后停止", "规划审查服务不可用"}
            or message.startswith("规划审查服务不可用:") or "review_unavailable" in message):
        return "review_unavailable"
    if "原始材料缺失" in message:
        return "needs_material"
    if "额度耗尽" in message or "额度已用完" in message:
        return "budget_exhausted"
    return "author_failed" if message else ""


def unverified_material_gap(runtime: dict[str, Any]) -> bool:
    draft = runtime.get("planning_draft")
    return bool(runtime.get("stop_code") == "needs_material" and isinstance(draft, dict)
        and any(isinstance(issue, dict) and issue.get("failure_type") == "missing_evidence"
                and "gap_verification" not in issue for issue in draft.get("issues", [])))


def state_path(binding: dict[str, Any]) -> Path:
    return course_path(settings.data_dir / "job-state", str(binding["id"]), ".json")


def save_state(binding: dict[str, Any] | None, value: dict[str, Any]) -> None:
    if binding:
        checkpoint = value.get("artifact_locations", {}).get("checkpoint")
        atomic_json(state_path(binding), {**value, "schema_version": 2,
                    "binding_id": binding["id"], "material_hash": binding["material_hash"],
                    "checkpoint_hash": file_hash(Path(checkpoint)) if checkpoint else None,
                    "action_id": binding.get("action_id")}, binding=binding)


def capability(binding: dict[str, Any] | None) -> dict[str, Any]:
    base: dict[str, Any] = {
        "phase": None, "stop_code": None, "resume_policy": "continue_checkpoint",
        "issues": [], "artifact_locations": {}, "remaining_budget": {}}
    if not binding:
        return base
    path = state_path(binding)
    if not path.exists():
        legacy = course_path(settings.data_dir / "research", binding["course_id"], ".plan.json")
        if not legacy.exists():
            return base
        try:
            runtime = json.loads(legacy.read_bytes()).get("runtime", {})
            code = runtime.get("stop_code") or migrate_stop(runtime.get("halt_reason", ""))
            if code in POLICIES and code:
                base.update(stop_code=code, resume_policy=POLICIES[code])
            if runtime.get("schema_version") != 2:
                base.update(stop_code="failed_integrity", resume_policy="inspect_artifacts",
                            issues=["历史恢复记录缺少完整父预算，需要先盘点迁移，不能自动补发额度"])
        except (OSError, ValueError, AttributeError, TypeError):
            base.update(stop_code="failed_integrity", resume_policy="inspect_artifacts",
                        issues=["历史规划损坏，保留原件，请先检查"])
        return base
    try:
        value = json.loads(path.read_bytes())
        if (not isinstance(value, dict) or value.get("schema_version") != 2
                or value.get("binding_id") != binding["id"]
                or value.get("material_hash") != binding["material_hash"]):
            raise ValueError("恢复状态与材料绑定不一致")
        for key in base:
            if key in value:
                base[key] = value[key]
        if base["resume_policy"] not in set(POLICIES.values()):
            raise ValueError("未知恢复能力")
        locations = base["artifact_locations"]
        runtime_path = locations.get("checkpoint") if isinstance(locations, dict) else None
        if runtime_path:
            checkpoint = Path(runtime_path)
            if not checkpoint.resolve().is_relative_to(settings.data_dir.resolve()):
                raise ValueError("检查点越界")
            data = checkpoint.read_bytes()
            if (value.get("checkpoint_hash") and file_hash(checkpoint)
                    != value["checkpoint_hash"]):
                from app.core.job_store import committed_plan_bytes

                data = committed_plan_bytes(binding, checkpoint)
            saved = json.loads(data)
            if not isinstance(saved, dict) or not isinstance(saved.get("runtime"), dict):
                raise ValueError("恢复检查点损坏")
            if saved.get("material_hash") != binding["material_hash"]:
                raise ValueError("恢复检查点材料不匹配")
            runtime = saved["runtime"]
            if isinstance(runtime.get("phase"), str):
                base["phase"] = runtime["phase"]
            if "elapsed_s" in runtime:
                from app.agent.prep import MAX_PREP_SECONDS

                elapsed = runtime["elapsed_s"]
                if not isinstance(elapsed, (int, float)) or not 0 <= elapsed <= 1_000_000:
                    raise ValueError("恢复时间记录损坏")
                base["remaining_budget"]["seconds"] = max(0, MAX_PREP_SECONDS - elapsed)
            code = runtime.get("stop_code") or migrate_stop(runtime.get("halt_reason", ""))
            if code and code in POLICIES:
                base.update(stop_code=code, resume_policy=POLICIES[code])
            if unverified_material_gap(runtime):
                base.update(stop_code="review_unavailable", resume_policy="retry_review")
        budget_path = settings.data_dir / "research" / "budgets" / f"prep-{binding['id']}.json"
        ready = base.get("phase") == "ready_to_publish"
        if not budget_path.exists():
            raise ValueError("恢复状态缺少父预算账本")
        if budget_path.exists():
            from app.core.call_budget import CallBudget

            budget = CallBudget(budget_path, binding).snapshot()
            limits = budget["limits"]
            final_phase = base.get("phase") in {
                "ready_for_final_review", "ready_to_publish", "final_review_pending"}
            max_calls = limits["logical_calls"] - (0 if final_phase else limits["final_calls"])
            max_attempts = limits["attempts"] - (0 if final_phase else limits["final_attempts"])
            max_units = limits["token_units"] - (0 if final_phase else limits["final_token_units"])
            base["remaining_budget"].update(
                logical_calls=max(0, max_calls - len(budget["logical_calls"])),
                attempts=max(0, max_attempts - len(budget["attempts"])),
                token_units=max(0, max_units - sum(
                    item["reserved_units"] for item in budget["attempts"])),
                usage_complete=budget["usage_complete"])
            if not ready and (len(budget["logical_calls"]) >= max_calls
                    or len(budget["attempts"]) >= max_attempts
                    or base["remaining_budget"]["token_units"] == 0):
                base.update(stop_code="budget_exhausted", resume_policy="new_budget_required")
        from app.agent.prep import FINALIZE_RESERVE_SECONDS

        reserve = 0 if base.get("phase") in {
            "ready_for_final_review", "final_review_pending", "ready_to_publish"} else (
                FINALIZE_RESERVE_SECONDS)
        usable_seconds = max(0, base["remaining_budget"].get("seconds", 0) - reserve)
        if usable_seconds < 1:
            usable_seconds = 0
        base["remaining_budget"]["usable_seconds"] = usable_seconds
        if not ready and usable_seconds <= 0:
            base.update(stop_code="budget_exhausted", resume_policy="new_budget_required")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        base.update(stop_code="failed_integrity", resume_policy="inspect_artifacts",
                    issues=["恢复记录损坏或输入变化，保留草稿，请先检查产物"])
    return base
