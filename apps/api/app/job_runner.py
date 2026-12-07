"""后台任务体(M5):uvicorn spawn 的子进程入口。

用法(由 executor.start_job 调,不直接跑):
    python -m app.job_runner request_prep  <vault笔记相对路径>
    python -m app.job_runner request_research <待探主题名>

状态机回写 catalog_actions:queued → running → done(detail=课件id) / failed(detail=原因)。
注意:同一时间同一 target 只应有一个在跑(路由层已挡重复)。
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any


def _harness_bootstrap() -> dict[str, Any] | None:
    """Validate explicit roots and the bounded pipe before importing application modules."""
    if len(sys.argv) < 2 or sys.argv[1] not in {"--harness-step", "--harness-run"}:
        return None
    if (len(sys.argv) != 4 or any(len(value) != 32 or any(c not in "0123456789abcdef"
            for c in value) for value in sys.argv[2:])):
        raise SystemExit("invalid Harness worker identity")
    for name in ("DATA_DIR", "COURSES_DIR", "TRACES_DIR", "KB_DIR", "HARNESS_LEDGER_ROOT"):
        value = os.environ.get(name, "")
        path = Path(value)
        if (not value or not path.is_absolute() or str(path.resolve()) != value
                or any(part.is_symlink() for part in (path, *path.parents))):
            raise SystemExit("missing or unsafe explicit Harness worker root: " + name)
    raw = sys.stdin.buffer.read(1_000_001)
    if not raw or len(raw) > 1_000_000:
        raise SystemExit("missing or oversized Harness handoff")
    payload = json.loads(raw)
    if (not isinstance(payload, dict) or payload.get("attempt_id") != sys.argv[3]
            or not isinstance(payload.get("plan"), dict)
            or payload["plan"].get("task_id") != sys.argv[2]):
        raise SystemExit("Harness pipe identity differs from the registered child")
    return payload


_HARNESS_PAYLOAD = _harness_bootstrap()

if _HARNESS_PAYLOAD is None:
    from app.core.catalog_store import _conn, latest_job, set_status
    from app.core.config import settings
    from app.core.job_progress import emit_progress, reset_job_context, set_job_context
    from app.core.job_store import bind_material, check_plan, ensure_active, get_binding


def _action_id() -> int | None:
    if len(sys.argv) > 3:
        return int(sys.argv[3])
    row = latest_job(sys.argv[1], sys.argv[2])
    return int(row["id"]) if row else None


def _legacy_course(kind: str, target: str, material: dict[str, Any],
                   action_id: int | None) -> str | None:
    """只为有旧执行记录的任务迁移;标题相同且来源/领域一致才候选。"""
    with _conn() as conn:
        prior = conn.execute(
            "SELECT 1 FROM catalog_actions WHERE kind=? AND target=? AND id<? LIMIT 1",
            (kind, target, action_id or 0),
        ).fetchone()
    if not prior:
        return None
    candidates = []
    for path in settings.courses_dir.glob("*.csl.json"):
        try:
            course = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        meta = course.get("meta") or {}
        if meta.get("job_binding_id"):
            continue
        same_source = bool(material.get("_material_path")) and material["_material_path"] in (
            meta.get("source_notes") or []
        )
        same_topic = (bool(material.get("topic")) and meta.get("topic") == material["topic"]
                      and course.get("title") == material.get("subtopic"))
        if same_source or same_topic:
            candidates.append(str(course["id"]))
    if len(candidates) > 1:
        raise ValueError(f"旧任务匹配到多份课件 {candidates},拒绝按同名猜测恢复")
    return candidates[0] if candidates else None


def _bound_prep(kind: str, target: str, material: dict[str, Any],
                *, prev: str | None = None, learning_goal: str = "",
                prerequisite_titles: list[str] | None = None) -> dict[str, Any]:
    from app.agent.prep import _course_path, _plan_path, run_prep

    binding = get_binding(kind, target)
    legacy_id = None if binding else _legacy_course(kind, target, material, _action_id())
    binding = bind_material(kind, target, material, legacy_course_id=legacy_id)
    binding["action_id"] = _action_id()
    ensure_active(binding)
    cid = str(binding["course_id"])
    path = _course_path(cid)
    check_plan(binding, _plan_path(cid))
    if not path.exists() and binding.get("plan_hash"):
        raise ValueError(f"绑定课件 {cid} 已丢失,拒绝重新建课覆盖恢复约定")
    resume = cid if path.exists() else None
    if resume:
        course = json.loads(path.read_text(encoding="utf-8"))
        owner = course.get("meta", {}).get("job_binding_id")
        if course.get("id") != cid or (owner and owner != binding["id"]):
            raise ValueError("绑定课件归属不匹配,拒绝续写")
        print(f"恢复绑定课件 {cid} (binding={binding['id']})")
        from app.core.prep_state import capability, state_path

        if state_path(binding).exists():
            recovery = capability(binding)
            if (recovery["phase"] == "ready_to_publish"
                    and recovery["resume_policy"] == "continue_checkpoint"):
                from app.services.publication import assert_publishable

                assert_publishable(course)
                return {"ok": True, "course": course, "already_reviewed": True}
            if (recovery["phase"] in {"ready_for_final_review", "final_review_pending"}
                    and recovery["resume_policy"] in {"continue_checkpoint", "retry_review"}):
                from app.agent.prep import MAX_PREP_SECONDS, _load

                saved = _load(_plan_path(cid)) or {}
                elapsed = saved.get("runtime", {}).get("elapsed_s", MAX_PREP_SECONDS)
                return {"ok": True, "course": course,
                        "deadline": time.perf_counter() + max(0, MAX_PREP_SECONDS - elapsed)}
    emit_progress("material", "completed", "课程材料已绑定；恢复时沿用固定材料")
    emit_progress("plan", "running", "核对已有规划并准备课程章节" if resume else "规划课程章节")
    result = run_prep(material, prev_subtopic=prev, resume_course_id=resume, job_binding=binding,
                      learning_goal=learning_goal, prerequisite_titles=prerequisite_titles)
    ensure_active(binding)
    if result.get("course") and result["course"].get("id") != cid:
        raise ValueError("备课返回的课件 id 与任务绑定不匹配")
    return result


def _assert_material_context(material: dict[str, Any], context: dict[str, Any]) -> None:
    """Keep old fixed bindings readable; reject only a known changed contract."""
    from app.core.trace import digest

    saved_hash = material.get("research_context_hash")
    if saved_hash is None:
        print("兼容旧任务绑定原料:未记录大纲上下文,沿用固定材料且不静默重调研")
    elif saved_hash != digest(context):
        raise ValueError(
            "绑定材料所依据的大纲目标或范围已变化,拒绝静默续写;"
            "请人工审阅后重建材料"
        )


def _apply_outline_contract(course: dict[str, Any], framework: dict[str, Any],
                            entry: dict[str, Any], topic: str) -> None:
    """显式 refs 优先,再按同领域的大纲 id 查找;不按全库同名猜测。"""
    available: dict[str, dict[str, Any]] = {}
    for path in settings.courses_dir.glob("*.csl.json"):
        try:
            candidate = json.loads(path.read_text(encoding="utf-8"))
            if candidate.get("sections"):
                available[str(candidate["id"])] = candidate
        except (OSError, ValueError, KeyError):
            continue
    entries = {c["id"]: c for c in framework["courses"]}
    deps = []
    for pid in entry.get("prereqs", []):
        prerequisite = entries[pid]
        refs = list(prerequisite.get("course_refs") or [])
        if prerequisite.get("course_ref"):
            refs.append(prerequisite["course_ref"])
        for cid, candidate in available.items():
            meta = candidate.get("meta") or {}
            same_topic = meta.get("job_target") in (topic, topic + "::" + prerequisite["title"])
            if same_topic and meta.get("outline_course_id") == pid:
                refs.append(cid)
        for cid in dict.fromkeys(refs):
            if cid in available and cid != course["id"]:
                deps.append({"id": cid, "reason": f"大纲先修:{prerequisite['title']}"})
    course.setdefault("meta", {}).update(outline_course_id=entry["id"], depends_on=deps)


def _on_cancel(signum: int, _frame: Any) -> None:
    """SIGTERM → 保留任务绑定的恢复产物并置 cancelled。"""
    target = sys.argv[2]
    from app.services.cost_legacy_jobs import cancel as cancel_cost_job

    cancel_cost_job(sys.argv[1], target, _action_id())
    # 保留绑定骨架与规划,取消不再按全库同名课删除产物。
    set_status(target, "cancelled", "手动取消", action_id=_action_id())
    print("CANCELLED: 手动取消")
    sys.exit(1)


def _run() -> str:
    from app.services.cost_legacy_jobs import block_if_required

    token = set_job_context(sys.argv[1], sys.argv[2], _action_id())
    try:
        block_if_required(sys.argv[1], sys.argv[2], _action_id())
        return _run_task()
    finally:
        reset_job_context(token)


def _run_task() -> str:
    kind, target = sys.argv[1], sys.argv[2]
    set_status(target, "running", action_id=_action_id())
    emit_progress("scope", "completed", f"学习主题：{target}；沿用已选学习目标")
    result: dict[str, Any]
    if kind == "request_prep":
        from app.agent.prep import _material_from_note

        emit_progress("research", "skipped", "笔记备课沿用指定笔记，不开展领域调研")
        emit_progress("outline", "skipped", "笔记备课不新建领域大纲")
        emit_progress("material", "running", "读取指定笔记作为课程材料")
        material = _material_from_note(target)
        material["_material_path"] = target  # vault 相对路径,课表关联靠它
        result = _bound_prep(kind, target, material)
    elif kind == "outline_prep":
        # P7·M2:大纲按课点单——原料调研→备课→按大纲钦定先修链→发布
        topic, _, course_title = target.partition("::")
        from app.agent.research import (
            cached_framework,
            cached_material,
            course_research_context,
            framework_review_status,
            require_reviewed_material,
            research_framework,
            research_material,
        )

        emit_progress("research", "running", "读取已有参考体系或开展领域调研")
        fw = cached_framework(topic) or research_framework(topic)
        emit_progress("research", "completed", "大纲参考调研已返回；来源核验状态见可信依据")
        emit_progress("outline", "completed", f"大纲已就绪：{len(fw['courses'])} 门课")
        # 大纲审查闸(P4):**按单课 verdict** 判定——目标课 unsupported 才拒,
        # 大纲里其他课的 unsupported 不连坐(整书 failed 但单课 supported 照常出课,
        # E2E 实证:一刀切把 6/7 门 supported 课全部堵死是闸粒度 bug)。
        # unanchored/unreviewed/stale=存量或未审,警告放行不冒充已审。
        review = fw.get("review")
        review = review if isinstance(review, dict) else {}
        review_status = framework_review_status(fw)
        entry_review = review.get("courses", {}).get(course_title) or {}
        entry_verdict = str(entry_review.get("verdict", "")) if review_status in (
            "passed", "failed",
        ) else ""
        if review_status == "failed" and entry_verdict == "unsupported":
            issues = "；".join(str(i) for i in entry_review.get("issues", [])[:3]) or "审查未通过"
            raise ValueError(
                f"大纲审查未通过,「{course_title}」暂不可点单:{issues};"
                "请先调整该课 goal/scope 后重新审查大纲"
            )
        if review_status not in ("passed", "failed") or not entry_verdict:
            print(f"⚠️ 大纲审查状态:{review_status}——未走新版语义审查,可信依据不完整")
        # 大纲→vault 目录同步(全自动跟随):主题/篇目录 + 大纲.md 快照,绑定写回 framework
        from app.services.vault_sync import sync_outline, theme_area

        sync_outline(fw, topic=topic)
        outline_course = next(
            (c for c in fw["courses"] if c.get("title") == course_title), None
        )
        if outline_course is None:
            raise ValueError(f"大纲里没有这门课: {course_title}")
        binding = get_binding(kind, target)
        research_context = course_research_context(fw, outline_course)
        emit_progress("material", "running", f"准备课程材料：{course_title}")
        if binding:
            material = json.loads(binding["material_json"])
            _assert_material_context(material, research_context)
        else:
            cached = cached_material(topic, course_title, research_context=research_context)
            material = cached if cached is not None else research_material(
                topic, course_title, research_context=research_context
            )
        if binding is None:
            material = dict(material, _outline_course_id=outline_course["id"],
                            _outline_topic=topic)
            # 写回落点=大纲篇目录:topic = 领域/主题/篇(归一后即 vault 真实目录)
            area = theme_area(fw)
            if area:
                part = str(outline_course.get("part") or "").strip()
                material["topic"] = f"{area} / {part}" if part else area
            else:
                # 兜底:vault 不可用时退回待探行归位(老机制)
                from app.services.catalog import find_todo_area

                fallback = find_todo_area(course_title)
                if fallback:
                    material["topic"] = fallback
        require_reviewed_material(material)
        prereq_ids = list(outline_course.get("prereqs", []))
        titles_by_id = {c["id"]: c["title"] for c in fw["courses"]}
        prereq_titles = [titles_by_id[pid] for pid in prereq_ids if pid in titles_by_id]
        prev = prereq_titles[-1] if prereq_titles else None
        result = _bound_prep(kind, target, material, prev=prev,
                             learning_goal=str(outline_course.get("goal") or ""),
                             prerequisite_titles=prereq_titles)
    elif kind == "request_research":
        # 样课先行(P5 补):一句话开课 = 先出领域大纲(零基础完整路线),
        # 再自动备大纲第一门样课;其余课在大纲里逐课点单(生成中心)
        from app.agent.research import (
            cached_framework,
            cached_material,
            course_research_context,
            require_reviewed_material,
            research_framework,
            research_material,
        )
        from app.services.vault_sync import sync_outline, theme_area

        binding = get_binding(kind, target)
        previous = json.loads(binding["material_json"]) if binding else {}
        cached_fw = cached_framework(target)
        emit_progress("research", "running", "读取已有参考体系或开展领域调研")
        if cached_fw is None:
            if binding:
                raise ValueError("绑定任务的大纲已丢失或损坏，拒绝重新调研后续写")
            fw = research_framework(target)
        else:
            fw = cached_fw
        emit_progress("research", "completed", "大纲参考调研已返回；来源核验状态见可信依据")
        emit_progress("outline", "completed", f"大纲已就绪：{len(fw['courses'])} 门课")
        # 大纲→vault 目录同步(全自动跟随)
        sync_outline(fw, topic=target)
        original = previous
        original_id = original.get("_outline_course_id")
        entry = (next((c for c in fw["courses"] if c.get("id") == original_id), None)
                 if original_id else fw["courses"][0])
        if entry is None:
            raise ValueError("原任务绑定的大纲课程已被移除,拒绝改备另一门课")
        entry_title = str(entry.get("title", target))
        print(f"样课先行:大纲 {len(fw['courses'])} 门,先备入口课「{entry_title}」")
        research_context = course_research_context(fw, entry)
        emit_progress("material", "running", f"准备首课材料：{entry_title}")
        if binding:
            material = json.loads(binding["material_json"])
            _assert_material_context(material, research_context)
        else:
            cached = cached_material(target, entry_title, research_context=research_context)
            material = cached if cached is not None else research_material(
                target, entry_title, research_context=research_context
            )
        if binding is None:
            material = dict(material, _outline_course_id=entry["id"], _outline_topic=target)
        require_reviewed_material(material)
        # 写回落点=大纲篇目录;vault 不可用时退回待探行归位(老机制)
        area = theme_area(fw)
        part = str(entry.get("part") or "").strip()
        new_topic = f"{area} / {part}" if (area and part) else area
        if not new_topic:
            from app.services.catalog import find_todo_area

            new_topic = find_todo_area(entry_title) or find_todo_area(target)
        if binding is None and new_topic and new_topic != material.get("topic"):
            material["topic"] = new_topic
            import json as _json
            from pathlib import Path as _Path

            mp = _Path(str(material["_material_path"]))
            mp.write_text(_json.dumps(material, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"topic 归位: {new_topic}")
        topic, outline_course = target, entry
        result = _bound_prep(kind, target, material,
                             learning_goal=str(entry.get("goal") or ""),
                             prerequisite_titles=[c["title"] for c in fw["courses"]
                                                  if c["id"] in entry.get("prereqs", [])])
    else:
        raise ValueError(f"未知任务类型: {kind}")

    if not result.get("ok"):
        # 软着陆只保留中间产物,不等于合格交付;由入口统一记 failed。
        from app.core.prep_state import PrepStopped

        raise PrepStopped(result)
    course = result["course"]
    emit_progress("write", "completed", "规划章节已交付，结构验收通过",
                  current=len(course.get("sections", [])), total=len(course.get("sections", [])))

    # 两个入口共用大纲权威先修,包括显式的空列表。
    if kind in ("outline_prep", "request_research"):
        from app.agent.prep import _course_path

        assert outline_course is not None  # 两个入口均已验证大纲课程存在
        _apply_outline_contract(course, fw, outline_course, topic)
        from app.core.artifacts import atomic_json

        atomic_json(_course_path(str(course["id"])), course)

    from app.services.publication import ensure_publication
    from app.services.tts_compile import publish_courses

    emit_progress("review", "running", "开始最终课件证据与自动语义审查")
    course = course if result.get("already_reviewed") else ensure_publication(
        course, material,
        deadline=result.get("deadline"),
        learning_goal=str(outline_course.get("goal") or "")
        if kind in ("outline_prep", "request_research") and outline_course else "",
        job_binding={**(get_binding(kind, target) or {}), "action_id": _action_id()},
        prerequisite_titles=[c["title"] for c in fw["courses"]
                             if c["id"] in outline_course.get("prereqs", [])]
        if kind in ("outline_prep", "request_research") and outline_course else None,
    )
    binding = get_binding(kind, target)
    if binding:
        ensure_active({**binding, "action_id": _action_id()})
    emit_progress("review", "completed", "发布规则验收通过；自动语义审查不等于人工审核")
    emit_progress("publish", "running", "发布已通过验收的课程")
    publish_courses(str(course["id"]))
    emit_progress("publish", "completed", f"课程已发布：{course['id']}")

    # 出课自动归位(P7):新课与旧课都进最贴合的大纲位置(一次 LLM 调用;
    # 失败不影响交付,下次出课或手动「归位旧课」会再试)
    try:
        from app.services.outline_attribution import attribute_all

        r = attribute_all()
        print(
            f"归位: {len(r['placements'])} 门"
            + (f";出圈 {len(r['unplaceable'])} 门" if r["unplaceable"] else "")
        )
    except Exception as e:  # noqa: BLE001 归位失败不影响交付
        print(f"归位失败(不影响交付): {type(e).__name__}")
    return str(course["id"])


def _main() -> int:
    from app.core.cost_runtime import CostControlStop

    if _HARNESS_PAYLOAD is not None:
        replay_context = None
        replay_path = os.environ.get("H8_SOURCE_REPLAY_PATH")
        if replay_path:
            from frozen_replay import FrozenSources

            replay = FrozenSources(Path(replay_path), os.environ["H8_SOURCE_REPLAY_SHA256"])
            replay_context = replay.installed()

        from app.services.harness_runtime import (
            run_attached_harness_chain,
            run_attached_harness_step,
        )

        try:
            if replay_context is None:
                run = (run_attached_harness_chain if sys.argv[1] == "--harness-run"
                       else run_attached_harness_step)
                settled = run(
                    _HARNESS_PAYLOAD, ledger_root=Path(os.environ["HARNESS_LEDGER_ROOT"]))
            else:
                with replay_context:
                    run = (run_attached_harness_chain if sys.argv[1] == "--harness-run"
                           else run_attached_harness_step)
                    settled = run(
                        _HARNESS_PAYLOAD, ledger_root=Path(os.environ["HARNESS_LEDGER_ROOT"]))
            if sys.argv[1] == "--harness-run":
                from app.core.harness_store import get_task

                task = get_task(_HARNESS_PAYLOAD["plan"]["task_id"])
                print("HARNESS_RUN: " + str(task["status"]))
                paused = ((settled.get("terminal") or {}).get("stop_code")
                          == "first_section_accepted_pause")
                return 0 if task["status"] == "ready_to_preview" or paused else 1
            print("HARNESS_STEP: " + str(settled["status"]))
            return 0 if settled["status"] == "succeeded" else 1
        except CostControlStop as error:
            print("HARNESS_COST_STOP: " + json.dumps(
                error.decision.model_dump(mode="json"), ensure_ascii=False, sort_keys=True))
            return 1
        except Exception as error:  # noqa: BLE001 worker diagnostics must omit pipe capabilities
            print("HARNESS_STEP_FAILED: " + type(error).__name__)
            import traceback

            # Source locations diagnose the failure without logging capabilities,
            # request payloads, exception arguments or local variable values.
            for frame in traceback.extract_tb(error.__traceback__)[-6:]:
                print(f"HARNESS_ERROR_SITE: {frame.filename}:{frame.lineno} {frame.name}")
            return 1
    signal.signal(signal.SIGTERM, _on_cancel)
    action_id = _action_id()
    try:
        try:
            detail = _run()
        except CostControlStop as error:
            from app.core.job_events import events_for, record_event

            detail = json.dumps({"cost_decision": error.decision.model_dump(mode="json")},
                                ensure_ascii=False, sort_keys=True)
            events = events_for(sys.argv[1], sys.argv[2])
            current = next((event for event in reversed(events)
                            if event["action_id"] == action_id), None)
            record_event(sys.argv[1], sys.argv[2], current["stage"] if current else "cost",
                         "blocked", detail, action_id=action_id)
            set_status(sys.argv[2], "blocked", "成本控制暂停；查看费用决定", action_id=action_id)
            print("COST_STOP: " + detail)
            return 1
        except Exception as e:  # noqa: BLE001 后台任务异常必须落状态
            from app.core.job_events import events_for, record_event
            from app.core.llm import describe_call_error

            diagnostic = describe_call_error(e)
            detail = (f"模型服务失败:{diagnostic['kind']}" if diagnostic else str(e))
            events = events_for(sys.argv[1], sys.argv[2])
            current = next((event for event in reversed(events)
                            if event["action_id"] == action_id), None)
            if current and current["status"] != "completed":
                record_event(sys.argv[1], sys.argv[2], current["stage"], "failed", detail,
                             action_id=action_id)
            set_status(sys.argv[2], "failed", detail[:200], action_id=action_id)
            print(f"FAILED: {detail}")
            return 1
        set_status(sys.argv[2], "done", detail, action_id=action_id)
        print(f"DONE: {detail}")
        return 0
    finally:
        from app.services.executor import log_path_for

        pid_path = log_path_for(sys.argv[1], sys.argv[2], action_id).with_suffix(".pid")
        if pid_path.exists() and pid_path.read_text().strip() == str(os.getpid()):
            pid_path.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(_main())
