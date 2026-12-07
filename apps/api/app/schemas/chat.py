"""Schemas:答疑接口的请求/响应模型(前端类型将从 OpenAPI 生成,替代手写)。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str


class ChatRequest(BaseModel):
    request_id: str | None = Field(default=None, min_length=1, max_length=200)
    course_id: str  # 课件 id,如 "harness-01"
    current_page: str | None = None  # 学员当前页 id,回答可贴着进度
    question: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None  # 会话 id;缺省则后端新建(记忆归后端,前端不递历史)
    source: Literal["user", "test"] = "user"
    checkpoint: CheckpointContext | None = None  # 复述卡没过→答疑带上下文


class GradeRequest(BaseModel):
    request_id: str | None = Field(default=None, min_length=1, max_length=200)
    course_id: str
    page_id: str
    answer: str = Field(min_length=1, max_length=2000)
    tutored: bool = False  # 问过 AI 老师后再复述:保底 70(P7)
    source: Literal["user", "test"] = "user"  # test 不进入学习状态或复习排期


class CheckpointContext(BaseModel):
    """批改→答疑联动(P7 补):复述卡没过时,答疑带上检查点全上下文。"""

    question: str
    pass_rule: str | None = None
    answer: str = ""
    verdict: str | None = None
    gaps: list[str] = []  # 该检查点最近一次批改的缺失点(T2);空=无错因记录


class FlashReportRequest(BaseModel):
    """闪卡自评(M4):记得=pass / 忘了=fail,复用检查点掌握度排期。"""

    course_id: str
    block_id: str
    remembered: bool


class SessionInfo(BaseModel):
    """会话列表项(A5 历史对话)。"""

    id: str
    title: str | None = None
    created_at: str
    updated_at: str
    asks: int


class SessionTurn(BaseModel):
    """会话详情里的一轮(仅文本轮,给前端渲染)。"""

    role: str
    content: str
    ts: str


class SessionListResponse(BaseModel):
    sessions: list[SessionInfo]


class SessionDetailResponse(BaseModel):
    turns: list[SessionTurn]
    cost_scope_key: str | None = None


class SessionCreateResponse(BaseModel):
    session_id: str
