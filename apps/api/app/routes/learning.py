"""学习生命周期路由(P3·N2):进度上报/完成判定 + 笔记草稿/确认落盘 + 复习队列。

写回闸门:ready(学完)才允许 draft/apply——「学完才写回」是机制不是自觉。
复习:批改结果在 /grade 里累积进 checkpoint_mastery,这里只读到期的。
"""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.core.cost_runtime import CostControlStop, controlled
from app.core.cost_stream import CostStreamingResponse, SSEWorker
from app.core.harness_store import HarnessConflict
from app.core.progress import completion, mark_done
from app.routes.cost import cost_http_error
from app.schemas.cost import CostErrorResponse, CostStopEvent
from app.schemas.learning import (
    ApplyResult,
    CompletionState,
    NoteApplyRequest,
    NoteDraft,
    ReviewDue,
    TodoEdit,
)
from app.services.mastery import due_reviews
from app.services.note_writer import (
    apply_draft,
    build_draft,
    draft_events,
    known_draft,
    prepare_draft,
    read_saved_draft,
)

router = APIRouter(prefix="/api/v1", tags=["learning"])

# 草稿缓存:确认的必须是预览过的那份(LLM 非确定性,重生成会得到不同文本)
_DRAFT_CACHE: dict[str, dict[str, Any]] = {}


@router.post("/progress/{course_id}/done", response_model=CompletionState)
def report_done(course_id: str) -> CompletionState:
    """播放引擎到达课程自然终点时上报(幂等),顺手返回完成态(前端弹邀请用)。"""
    mark_done(course_id)
    return completion(course_id)


@router.get("/progress/{course_id}", response_model=CompletionState)
def get_completion(course_id: str) -> CompletionState:
    return completion(course_id)


def _require_ready(course_id: str) -> None:
    st = completion(course_id)
    if not st.ready:
        missing = []
        if not st.done:
            missing.append("还没播放到最后一页")
        if st.checkpoints_passed < st.checkpoints_total:
            missing.append(f"检查点通过 {st.checkpoints_passed}/{st.checkpoints_total}")
        raise HTTPException(409, "还没学完,暂不写回:" + ";".join(missing))


def _public_draft(draft: dict[str, Any]) -> NoteDraft:
    todo = draft.get("todo_edit")
    return NoteDraft(
        mode=draft["mode"], title=draft["title"], note_path=draft["note_path"],
        content=draft["content"],
        todo_edit=TodoEdit(file=Path(todo[0]).name, old_line=todo[1], new_line=todo[2])
        if todo else None,
        draft_id=draft.get("draft_id"), draft_hash=draft.get("draft_hash"),
        cost_scope_key=draft.get("cost_scope_key"),
    )


@router.post("/notes/draft/{course_id}", response_model=NoteDraft)
def note_draft(course_id: str, request_id: str | None = None) -> NoteDraft:
    """生成写回草稿(预览用,不落盘)。学完才放行。"""
    try:
        previous = known_draft(course_id, request_id)
        if previous is not None:
            draft = previous.cached()
            _DRAFT_CACHE[course_id] = draft
            return _public_draft(draft)
    except CostControlStop as error:
        raise cost_http_error(error) from error
    _require_ready(course_id)
    try:
        d = build_draft(course_id, request_id=request_id)
    except CostControlStop as error:
        raise cost_http_error(error) from error
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from None
    except Exception as e:  # noqa: BLE001 LLM 认证/网络/超时等,给可读信息(同 /grade)
        raise HTTPException(502, f"笔记草稿生成失败,请稍后重试: {e}") from None
    _DRAFT_CACHE[course_id] = d
    return _public_draft(d)


@router.post("/notes/apply/{course_id}", response_model=ApplyResult)
def note_apply(course_id: str, request: NoteApplyRequest | None = None) -> ApplyResult:
    """确认落盘——写的是缓存里预览过的那份。缓存失效(API 重启/过期)必须重新预览,
    绝不静默重生成:SSE 重构曾漏缓存回填,此路每次确认都重新蒸馏 2~3 分钟
    (无反馈的「没反应」假死)且落盘的是用户没预览过的新草稿。"""
    _require_ready(course_id)
    d: dict[str, Any] | None
    try:
        if request is not None:
            d = read_saved_draft(course_id, request.draft_id, request.draft_hash)
        elif controlled():
            raise HTTPException(409, "请携带已预览草稿的版本凭据后再确认")
        else:
            d = _DRAFT_CACHE.get(course_id)
    except HarnessConflict as error:
        raise HTTPException(409, str(error)) from error
    if d is None:
        raise HTTPException(
            409, "草稿缓存已失效(服务重启或生成太久),请重新打开预览生成后再确认"
        )
    try:
        apply_draft(d)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    except Exception as e:  # noqa: BLE001 文件系统等,给可读信息(同 /grade)
        raise HTTPException(502, f"笔记写盘失败,请稍后重试: {e}") from None
    _DRAFT_CACHE.pop(course_id, None)
    return ApplyResult(written=True, note_path=d["note_path"])


@router.get("/review/due", response_model=ReviewDue)
def review_due() -> ReviewDue:
    """今日到期复习卡(进课堂重测,批改后自动排下一次)。"""
    return due_reviews()


@router.get(
    "/notes/draft-stream/{course_id}",
    response_class=CostStreamingResponse,
    responses={
        200: {
            "model": CostStopEvent,
            "content": {"text/event-stream": {"schema": {"type": "object"}}},
            "description": "SSE：cost 事件的 data 使用此结构；其他事件保持原协议",
        },
        409: {
            "content": {
                "application/json": {
                    "schema": {"$ref": f"#/components/schemas/{CostErrorResponse.__name__}"}
                }
            },
        },
    },
)
def draft_stream(course_id: str, feedback: str = "",
                 request_id: str | None = None) -> StreamingResponse:
    """沉淀草稿生成(SSE,P7 补):逐阶段推真实进度,done 事件携带草稿全文。
    feedback=重蒸要求(2026-11-19):对上一版草稿的修改意见,非空时注入蒸馏 prompt。"""
    fb = feedback.strip()[:200]
    try:
        previous = known_draft(course_id, request_id, feedback=fb)
    except CostControlStop as error:
        raise cost_http_error(error) from error
    if previous is None:
        st = completion(course_id)
        if not st.ready:
            missing = []
            if not st.done:
                missing.append("还没打卡(读到文末点「学完了,打卡」)")
            if st.checkpoints_passed < st.checkpoints_total:
                missing.append(f"检查点通过 {st.checkpoints_passed}/{st.checkpoints_total}")
            raise HTTPException(409, "还没学完,暂不写回:" + ";".join(missing))
        try:
            operation = prepare_draft(course_id, request_id, feedback=fb)
        except CostControlStop as error:
            raise cost_http_error(error) from error
    else:
        operation = previous

    def gen() -> Generator[str, None, None]:
        eid = 0

        def sse(event_type: str, data: dict[str, Any]) -> str:
            nonlocal eid
            eid += 1
            payload = json.dumps(data, ensure_ascii=False)
            return f"id: {eid}\nevent: {event_type}\ndata: {payload}\n\n"

        yield sse("start", {"course_id": course_id})
        for ev in draft_events(course_id, feedback=fb, operation=operation):
            if ev.get("stage") == "done":
                # 预览过的那份进缓存:确认落盘必须是同一份(SSE 重构曾漏此回填,
                # apply 每次都缓存未命中→静默重蒸馏 2~3 分钟)
                _DRAFT_CACHE[course_id] = ev["draft"]
                ev = {"stage": "done", "draft": _public_draft(ev["draft"]).model_dump(mode="json")}
            eid += 1
            payload = json.dumps(ev, ensure_ascii=False)
            yield f"id: {eid}\nevent: {ev.get('stage', 'progress')}\ndata: {payload}\n\n"

    worker = SSEWorker(
        gen, on_disconnect=operation.cancel,
        on_stop=lambda error: (
            "event: cost\ndata: " + json.dumps(
                {"cost_decision": error.decision.model_dump(mode="json")}, ensure_ascii=False,
            ) + "\n\n"
        ),
    )
    return CostStreamingResponse(worker)
