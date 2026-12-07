"""答疑路由:POST /api/v1/chat (SSE)。

SSE 约定(按项目规范):事件信封 {type,data,id};心跳;前置校验(校验失败
返回普通 404,不进入流)。
事件类型: thinking(思考片段) / tool_call(老师正在查) / delta(答案流式片段) / done(收尾) / error。
"""

from __future__ import annotations

import json
import sqlite3
import time
import traceback
from collections.abc import Generator
from contextlib import closing
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from app.agent.tutor import course_text_of, run_tutor
from app.core import cost_store
from app.core.cost_runtime import CostControlStop, suspend_activity
from app.core.cost_stream import CostStreamingResponse, SSEWorker
from app.core.harness_store import HarnessStoreError
from app.core.learning_store import consecutive_non_pass, last_result
from app.core.lessons import propose_lesson
from app.core.memory import (
    append_turn,
    ensure_session,
    list_sessions,
    new_session,
    request_session_id,
    session_history,
    session_snapshot,
)
from app.core.trace import EVAL_VERSION, TraceRun, digest, trace_tutor
from app.schemas.chat import (
    ChatRequest,
    FlashReportRequest,
    GradeRequest,
    SessionCreateResponse,
    SessionDetailResponse,
    SessionListResponse,
)
from app.schemas.cost import CostErrorResponse, CostStopEvent
from app.services.catalog import mastered_concepts, session_state_note, student_course_map
from app.services.citation_guard import course_index_of, verify_citations
from app.services.cost_execution import Operation, begin, known_operation, model_steps
from app.services.course_reader import load_course
from app.services.grader import grade_recitation
from app.services.reteach_guard import detect_reteach
from app.services.self_eval import evaluate_answer, selection_for

router = APIRouter(prefix="/api/v1", tags=["chat"])


def _sse(event_type: str, data: dict[str, Any], eid: int) -> str:
    return f"id: {eid}\nevent: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post(
    "/chat",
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
def chat(req: ChatRequest) -> StreamingResponse:
    client_inputs = req.model_dump()
    try:
        # A lost first session event still has its deterministic request identity.
        # Lookup creates no session and does not read or require today's course.
        identities = list(dict.fromkeys(
            identity for identity in (
                req.session_id,
                request_session_id(req.course_id, req.request_id) if req.request_id else None,
            ) if identity
        ))
        for identity in identities:
            previous = known_operation(
                kind="conversation", identity="tutor:" + identity, name="tutor",
                request_id=req.request_id, client_inputs=client_inputs,
            )
            if previous is not None:
                cached = previous.cached()
                return StreamingResponse(iter((
                    _sse("session", {"session_id": identity,
                                    "cost_scope_key": f"conversation:tutor:{identity}"}, 0),
                    _sse("delta", {"text": cached["answer"]}, 1),
                    _sse("done", {"tool_calls": cached["tool_calls"]}, 2),
                )), media_type="text/event-stream")
    except CostControlStop as error:
        raise HTTPException(
            409, {"code": "cost_control", "cost_decision": error.decision.model_dump(mode="json")}
        ) from error
    # 前置校验:课件必须存在,否则 404(流开始前)。
    # 底料走节级窗口(当前节±相邻节+全课目录):全文 4~8k 每问全价,问题天然贴阅读位置
    try:
        course = load_course(req.course_id)
        course_text = course_text_of(req.course_id, section=req.current_page, course=course)
        # 引用合法性以完整章节结构为准,不能拿裁剪后的模型底料当作全课。
        course_index = course_index_of(req.course_id, course=course)
    except FileNotFoundError:
        raise HTTPException(404, f"课件不存在: {req.course_id}") from None
    except HarnessStoreError as exc:
        raise HTTPException(409, f"课程确认版本不可读取: {exc}") from exc
    # 课程地图与 course_text 同分工:路由层算好传入,agent 层不自己读盘
    course_map = student_course_map()
    # A 方案:已学概念词表(确定性抽取,贴在问题旁——「查地图」推理不再外包给模型)
    mastered = mastered_concepts(exclude_course_id=req.course_id)

    try:
        session_id = ensure_session(req.session_id, req.course_id, request_id=req.request_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    history_cursor, history = session_snapshot(session_id)
    try:
        operation = begin(
            kind="conversation",
            identity="tutor:" + session_id,
            name="tutor",
            request_id=req.request_id,
            inputs={**req.model_dump(), "session_id": session_id, "course_hash": digest(course)},
            input_ref={"session_id": session_id, "course_id": req.course_id},
            client_inputs=client_inputs,
        )
    except CostControlStop as error:
        raise HTTPException(
            409, {"code": "cost_control", "cost_decision": error.decision.model_dump(mode="json")}
        ) from error
    # 侧信道:会话中途进度增量(拉模式,每问现算 diff,变化才产出)
    state_note = session_state_note(session_id, req.course_id)
    # 提示阶梯(T4,四参数已拍板):自上次 pass 以来的连续非 pass 次数→1/2/3 档,
    # 由路由算好传入(约束在模型够不着的地方);定位复用 grader 同款 course_id+当前节。
    # 从未批改过(提交前「问 AI 老师」)计 0,run_tutor 内钳到 L1。
    hint_level = 0
    if req.checkpoint:
        hint_level = min(max(consecutive_non_pass(req.course_id, req.current_page or ""), 1), 3)

    # 执行轨迹先落,裁判随后补写;失败/断连也有同一个 run_id。
    run = TraceRun(
        "tutor",
        course_id=req.course_id,
        page_id=req.current_page,
        session_id=session_id,
        question=req.question,
        source=req.source,
    )
    trace_job: dict[str, Any] = {
        "answer": "",
        "tool_calls": [],
        "usage": {},
        "turns": 0,
        "guard_violations": [],
        "status": "running",
        "context": "",
    }
    # 即使上下文装配失败,仍有路由输入可复盘;正常运行会被实际 system/messages 覆盖。
    run.context(
        materials=course_text,
        course_map=course_map,
        mastered=mastered,
        state_note=state_note,
        checkpoint=req.checkpoint.model_dump() if req.checkpoint else None,
    )

    def record(status: str, error: str | None = None) -> None:
        trace_job["status"] = status
        trace_tutor(
            course_id=req.course_id,
            page_id=req.current_page,
            question=req.question,
            answer=trace_job["answer"],
            tool_calls=trace_job["tool_calls"],
            elapsed_s=time.perf_counter() - run.started,
            usage=trace_job["usage"],
            turns=trace_job["turns"],
            source=req.source,
            status=status,
            error=error,
            guard_violations=trace_job["guard_violations"],
            reteach=detect_reteach(trace_job["answer"], mastered),
            soft_landed=trace_job.get("soft_landed", False),
            truncated=trace_job.get("truncated", False),
            run=run,
            self_eval={
                "version": EVAL_VERSION,
                "verdict": "skipped",
                "skip_reason": ("pending" if status == "succeeded" else "incomplete_execution"),
            },
        )

    child: dict[str, Any] | None = None
    pending_turns: list[dict[str, Any]] = []
    session_event = {
        "session_id": session_id,
        "cost_scope_key": operation.binding["scope_key"] if operation.binding else None,
    }

    def commit_answer(db: sqlite3.Connection) -> None:
        nonlocal child
        if digest(load_course(req.course_id)) != digest(course):
            raise ValueError("课程版本已变更，请在当前版本重新提问")
        current = db.execute(
            "SELECT COALESCE(MAX(id),0) FROM turns WHERE session_id=?",
            (session_id,),
        ).fetchone()[0]
        if current != history_cursor:
            raise ValueError("会话已有新回答，请刷新后重新提问")
        for turn in pending_turns:
            append_turn(**turn, connection=db)
        if operation.binding is not None and selection_for(
            req.question,
            trace_job["answer"],
            trace_job["tool_calls"],
            course_text,
            guard_violations=trace_job["guard_violations"],
            context=trace_job["context"],
        ):
            inputs = {
                "run_id": run.id,
                "question": req.question,
                "answer": trace_job["answer"],
                "tools": trace_job["tool_calls"],
                "materials": course_text,
                "context": trace_job["context"],
                "guard_violations": trace_job["guard_violations"],
            }
            fingerprint = digest(inputs)
            child = cost_store.queue_operation(
                kind="conversation",
                scope_id="tutor:" + session_id,
                operation="self_eval",
                invocation_key="self-eval:" + run.id,
                input_hash=fingerprint,
                completion_steps=model_steps(fingerprint),
                input_ref={"run_id": run.id},
                parent_binding=operation.binding,
                connection=db,
            )

    def _after_stream() -> None:
        if run.fields.get("status") != "succeeded" or operation.replay:
            return
        evaluation: Operation | None = None
        try:
            if operation.binding is not None:
                if child is None:
                    run.assess(
                        {
                            "version": EVAL_VERSION,
                            "verdict": "skipped",
                            "skip_reason": "not_sampled",
                        }
                    )
                    return
                binding = cost_store.claim_operation(
                    child["scope_key"],
                    operation_id=child["operation_id"],
                    expected_version=child["operation_version"],
                    input_hash=child["input_hash"],
                    claim_key="background:" + run.id,
                )
                evaluation = Operation(binding, "conversation", "tutor:" + session_id, "self_eval")
                if evaluation.replay:
                    return
            else:
                evaluation = Operation(None, "conversation", "tutor:" + session_id, "self_eval")
            with evaluation.execution():
                verdict = evaluate_answer(
                    req.question,
                    trace_job["answer"],
                    trace_job["tool_calls"],
                    course_text,
                    guard_violations=trace_job["guard_violations"],
                    context=trace_job["context"],
                )

            def save_assessment(db: sqlite3.Connection) -> None:
                if (verdict or {}).get("verdict") in ("unsupported", "partial"):
                    propose_lesson(
                        run.id,
                        f"问题「{req.question[:80]}」的回答可能缺少证据。"
                        "同类问题先核对课件与工具返回,无法支撑的断言明确标为不确定。",
                        {
                            "question": req.question,
                            "answer": trace_job["answer"],
                            "assessment": verdict,
                        },
                        source=req.source,
                        connection=db,
                    )

            evaluation.finish(verdict, commit_content=save_assessment)
        except CostControlStop as error:
            if evaluation is not None:
                evaluation.failed(error)
            run.assess(
                {
                    "version": EVAL_VERSION,
                    "verdict": "skipped",
                    "skip_reason": "cost_blocked",
                    "cost_decision": error.decision.model_dump(mode="json"),
                }
            )
        except Exception as error:  # noqa: BLE001 后台评价失败不覆盖已交付的答案
            if evaluation is not None:
                evaluation.failed(error)
            run.assess(
                {"version": EVAL_VERSION, "verdict": "skipped", "skip_reason": "assessment_error"}
            )
            print(f"[chat] 评价后台任务失败:\n{traceback.format_exc()}", flush=True)
        else:
            # Trace is observational; only the shared transaction owns completion.
            try:
                run.assess(verdict or {
                    "version": EVAL_VERSION,
                    "verdict": "skipped",
                    "skip_reason": "no_assessment",
                })
            except OSError:
                print(f"[chat] 评价轨迹写入失败:\n{traceback.format_exc()}", flush=True)

    def gen() -> Generator[str, None, None]:
        eid = 0
        last_saved = time.perf_counter()
        try:
            if operation.replay:
                cached = operation.cached()
                yield _sse("session", session_event, 0)
                yield _sse("delta", {"text": cached["answer"]}, 1)
                yield _sse("done", {"tool_calls": cached["tool_calls"]}, 2)
                return
            with operation.execution():
                with suspend_activity():
                    yield ": heartbeat-setup\n\n"
                    yield _sse("session", session_event, 0)
                final = False
                tutor = run_tutor(
                    req.question,
                    course_text,
                    req.current_page,
                    session_id=session_id,
                    course_id=req.course_id,
                    checkpoint=req.checkpoint.model_dump() if req.checkpoint else None,
                    course_map=course_map,
                    mastered_terms=mastered,
                    state_note=state_note,
                    hint_level=hint_level,
                    history=history,
                    turn_sink=pending_turns.append if operation.binding is not None else None,
                )
                with closing(tutor):
                    for ev in tutor:
                        if run.finished:
                            return
                        eid += 1
                        frame: str | None = None
                        if ev["type"] == "context":
                            run.context(**{k: v for k, v in ev.items() if k != "type"})
                            trace_job["context"] = json.dumps(ev["messages"], ensure_ascii=False)
                        elif ev["type"] == "iteration":
                            trace_job["turns"] = ev["turns"]
                            run.update(turns=ev["turns"])
                        elif ev["type"] == "usage":
                            trace_job["usage"] = ev["usage"]
                            run.update(usage=ev["usage"])
                        elif ev["type"] == "tool_call":
                            trace_job["tool_calls"].append(
                                {k: v for k, v in ev.items() if k != "type"}
                            )
                            run.update(tool_calls=trace_job["tool_calls"])
                            frame = _sse("tool_call", {"name": ev["name"], "args": ev["args"]}, eid)
                        elif ev["type"] == "thinking":
                            frame = _sse("thinking", {"text": ev["text"]}, eid)
                        elif ev["type"] == "delta":
                            trace_job["answer"] += ev["text"]
                            if time.perf_counter() - last_saved >= 1:
                                run.update(answer=trace_job["answer"])
                                last_saved = time.perf_counter()
                            frame = _sse("delta", {"text": ev["text"]}, eid)
                        elif ev["type"] == "final":
                            trace_job.update({k: v for k, v in ev.items() if k != "type"})
                            trace_job["guard_violations"] = verify_citations(
                                ev["answer"], course_index
                            )
                            final = True
                            break
                        if frame is not None:
                            with suspend_activity():
                                yield frame
                if not final:
                    raise RuntimeError("答疑循环结束但没有 final")
            # Generator cleanup and final activity settlement precede content and done.
            operation.finish(
                {"answer": trace_job["answer"], "tool_calls": len(trace_job["tool_calls"])},
                commit_content=commit_answer if operation.binding else None,
            )
            record("succeeded")
            violations = trace_job["guard_violations"]
            if violations:
                eid += 1
                yield _sse(
                    "delta",
                    {
                        "text": "\n\n⚠ **更正**:上文的引用经校验有误——"
                        + ";".join(violations)
                        + "。相关说法请以课件原文为准。"
                    },
                    eid,
                )
            yield _sse("done", {"tool_calls": len(trace_job["tool_calls"])}, eid + 1)
        except CostControlStop as error:
            operation.failed(error)
            if not run.finished:
                record("blocked", str(error))
            raise
        except GeneratorExit:
            operation.cancel()
            raise
        except Exception as error:  # noqa: BLE001 流开始后用 SSE error
            operation.failed(error)
            if not run.finished:
                record("failed", f"{type(error).__name__}: {error}")
            yield _sse("error", {"message": str(error)}, eid + 1)
        finally:
            if not run.finished:
                operation.cancel()
                record("cancelled", "答疑流关闭")

    def revoke() -> None:
        operation.cancel()
        if not run.finished:
            record("cancelled", "客户端断开连接")

    worker = SSEWorker(
        gen,
        on_disconnect=revoke,
        on_stop=lambda error: _sse(
            "cost", {"cost_decision": error.decision.model_dump(mode="json")}, 0
        ),
    )

    return CostStreamingResponse(worker, background=BackgroundTask(_after_stream))


@router.get("/sessions", response_model=SessionListResponse)
def sessions(course_id: str) -> dict[str, Any]:
    """某课程的会话列表(A5 会话管理:切回历史对话)。"""
    return {"sessions": list_sessions(course_id)}


@router.get("/sessions/{session_id}", response_model=SessionDetailResponse)
def session_detail(session_id: str) -> dict[str, Any]:
    """会话历史(仅文本轮,给前端渲染)。"""
    from app.core import cost_store

    key = f"conversation:tutor:{session_id}"
    return {
        "turns": session_history(session_id),
        "cost_scope_key": key if cost_store.scope_exists(key) else None,
    }


@router.post("/sessions", response_model=SessionCreateResponse)
def create_session(course_id: str) -> dict[str, Any]:
    """开一轮干净对话。"""
    return {"session_id": new_session(course_id)}


@router.post("/grade")
def grade(req: GradeRequest) -> dict[str, Any]:
    from app.core import learning_store
    from app.services import mastery

    operation: Operation | None = None
    try:
        operation = known_operation(
            kind="job", identity=f"grade:{req.course_id}:{req.page_id}", name="grade",
            request_id=req.request_id, client_inputs=req.model_dump(),
        )
        if operation is not None:
            return operation.cached()
        course_hash = digest(load_course(req.course_id))
        # Existing lazy schemas/migrations finish before the shared content transaction.
        with learning_store._conn(), mastery._conn():
            pass
        operation = begin(
            kind="job",
            identity=f"grade:{req.course_id}:{req.page_id}",
            name="grade",
            request_id=req.request_id,
            inputs={**req.model_dump(), "course_hash": course_hash},
            input_ref={"course_id": req.course_id, "page_id": req.page_id},
            client_inputs=req.model_dump(),
        )
        if operation.replay:
            return operation.cached()
        with operation.execution():
            result = grade_recitation(
                req.course_id,
                req.page_id,
                req.answer,
                tutored=req.tutored,
                source=req.source,
                persist_result=operation.binding is None,
            )

        def commit(db: sqlite3.Connection) -> None:
            if digest(load_course(req.course_id)) != course_hash:
                raise ValueError("课程版本已变更，请在当前版本重新批改")
            learning_store.record_result(
                req.course_id,
                req.page_id,
                req.answer,
                result,
                source=req.source,
                run_id=operation.binding["operation_id"]
                if operation and operation.binding
                else None,
                connection=db,
            )
            if req.source == "user":
                mastery.record_grade(req.course_id, req.page_id, result["verdict"], connection=db)

        if operation.binding is None and req.source == "user":
            mastery.record_grade(req.course_id, req.page_id, result["verdict"])
        return operation.finish(result, commit_content=commit if operation.binding else None)
    except CostControlStop as error:
        if operation is not None:
            operation.failed(error)
        raise HTTPException(
            409, {"code": "cost_control", "cost_decision": error.decision.model_dump(mode="json")}
        ) from error
    except (KeyError, FileNotFoundError) as error:
        if operation is not None:
            operation.failed(error)
        raise HTTPException(404, str(error)) from error
    except Exception as error:  # noqa: BLE001 LLM 认证/网络等,给可读信息
        if operation is not None:
            operation.failed(error)
        raise HTTPException(502, f"批改服务暂不可用: {error}") from error


@router.post("/flash/report")
def flash_report(req: FlashReportRequest) -> dict[str, Any]:
    """闪卡自评(M4):记得/忘了 → 同一套掌握度累积与间隔排期。无 LLM,纯回写。"""
    from app.services import mastery

    verdict = "pass" if req.remembered else "fail"
    mastery.record_grade(req.course_id, req.block_id, verdict)
    with mastery._conn() as c:
        row = c.execute(
            "SELECT mastery, next_review_at FROM checkpoint_mastery"
            " WHERE course_id=? AND page_id=?",
            (req.course_id, req.block_id),
        ).fetchone()
    return {
        "ok": True,
        "mastery": row["mastery"] if row else 0,
        "next_review_at": row["next_review_at"] if row else None,
    }


@router.get("/grade/last")
def grade_last(course_id: str, page_id: str) -> dict[str, Any]:
    """回查某检查点最近一次批改(通过态跨刷新展示用);没有则 {found: false}。"""
    g = last_result(course_id, page_id)
    return {"found": True, **g} if g else {"found": False}
