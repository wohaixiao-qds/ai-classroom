"""Shared ReAct action/observation contract; each agent retains its own loop."""

from __future__ import annotations

import copy
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.trace import update_run

REACT_RULE = """执行ReAct循环：依据当前目标和实际Observation选择Action，工具执行后先核对结果，
再决定下一步。每次工具输入必须含_action：goal写本次具体目标/待修字段，based_on写依据的
已知状态或上次反馈，expected_output写预期可核对的产物/证据。每项只写简短行动摘要，
不输出内部推理过程。首轮可依据用户目标；回读须指出具体事实/引用缺口，不能只写继续阅读。
工具实际返回的observation及领域状态才是结果；expected_output不是已取得的进展。
失败时按精确反馈改变输入/方法；无变化重复不是进展。相互依赖的行动须等前项反馈后再选，
同一响应中的多个工具只用于彼此独立的行动。已有证据应尽早保存可审产物，再根据审查返修。
仅实际完成当前交付与验收才结束；达到既定停止条件/权限/预算边界时如实报告阻塞和缺口。
本协议不新增工具权限、模型请求、轮次或重试，也不允许口头宣布通过程序Gate。
"""


class ActionSummary(BaseModel):
    """Public execution summary, never a request for private reasoning traces."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    goal: str = Field(min_length=1, max_length=240, description="本次具体目标或具名缺口")
    based_on: str = Field(min_length=1, max_length=400, description="已知状态/上一条实际反馈")
    expected_output: str = Field(min_length=1, max_length=240, description="预期可核验的产物或证据")


class ActionProtocolError(ValueError):
    """Invalid action metadata: no business tool has run."""


def react_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Decorate only the agent's already-selected tools; don't mutate shared schemas."""
    selected = copy.deepcopy(tools)
    for tool in selected:
        schema = tool["input_schema"]
        schema.setdefault("properties", {})["_action"] = ActionSummary.model_json_schema()
        schema["required"] = list(dict.fromkeys([*schema.get("required", []), "_action"]))
    return selected


def action_input(value: Any) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate the action summary before any side effect, then strip protocol metadata."""
    if not isinstance(value, dict):
        raise ActionProtocolError("ReAct工具输入须为对象，含_action及业务字段；本次未执行")
    args = dict(value)
    try:
        action = ActionSummary.model_validate(args.pop("_action", None)).model_dump()
    except ValidationError as exc:
        raise ActionProtocolError("ReAct _action格式错误，本次工具未执行：" + json.dumps(
            exc.errors(include_input=False, include_url=False), ensure_ascii=False)) from exc
    return args, action


def remember_observation(
    state: dict[str, Any], *, stage: str, tool: str, action: dict[str, str],
    result: Any, error: str | None = None,
) -> dict[str, Any]:
    """Persist bounded facts alongside existing state/trace, never infer progress from intent."""
    record = {"stage": stage, "tool": tool, "action": action,
              "error": error, "observation_preview": str(result)[:1200]}
    state["react_observations"] = [*state.get("react_observations", [])[-7:], record]
    update_run(react_step=record)
    return record


def observation_feedback(result: Any, action: dict[str, str], *,
                         error: str | None = None) -> str:
    """Wrap only model feedback. Raw source bytes/cache/citations stay with the caller."""
    payload = dict(result) if isinstance(result, dict) else {"observation": result}
    payload["_react"] = {"action": action, "error": error,
        "next": "核对实际反馈与预期产物的差异，再选择下一行动；预期不是实际进展。"}
    return json.dumps(payload, ensure_ascii=False)


def react_context(state: dict[str, Any], *, stage: str, include_rule: bool = True) -> str:
    observations = [item for item in state.get("react_observations", [])
                    if item["stage"] == stage][-3:]
    return (REACT_RULE if include_rule else "") + "\n最近实际行动与观察：" + json.dumps(
        observations, ensure_ascii=False)
