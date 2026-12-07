"""生成任务查询与人工控制；删除保留墓碑，旧执行不能复活。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from app.core.catalog_store import _conn, latest_job, record_action
from app.core.config import settings
from app.core.job_events import events_for
from app.core.job_store import (
    get_binding,
    material_hash,
    new_run,
    new_run_with_material,
    run_history,
)
from app.core.prep_state import capability
from app.services.executor import cancel_job, process_alive, reconcile_job, start_job

KINDS = ("request_prep", "request_research", "outline_prep")


def summary(row: dict[str, Any]) -> dict[str, Any]:
    binding = get_binding(row["kind"], row["target"])
    stopping = row["status"] == "cancelled" and process_alive(
        row["kind"], row["target"], int(row["id"])
    )
    recovery = capability(binding)
    from app.services.cost_legacy_jobs import DETAIL, required

    handoff = row["status"] not in {"done", "deleted"} and required()
    if handoff:
        recovery = {**recovery, "stop_code": "cost_handoff_required",
                    "resume_policy": "cost_handoff_required",
                    "issues": [*recovery.get("issues", []), DETAIL]}
    return {key: row.get(key) for key in
            ("id", "kind", "target", "label", "status", "detail", "created_at")} | {
        "status": "stopping" if stopping else row["status"],
        "course_id": binding["course_id"] if binding else
        (row.get("detail") if row["status"] == "done" else None),
        **recovery,
        "can_resume": (not handoff and not stopping
                       and row["status"] in ("cancelled", "failed", "blocked")
                       and recovery["resume_policy"] in ("continue_checkpoint", "retry_review")),
    }


def list_jobs(limit: int = 100) -> list[dict[str, Any]]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM catalog_actions WHERE id IN"
                         " (SELECT MAX(id) FROM catalog_actions WHERE kind IN (?,?,?)"
                         " GROUP BY kind,target) AND status!='deleted' ORDER BY id DESC LIMIT ?",
                         (*KINDS, limit)).fetchall()
    result = []
    for raw in rows:
        row = dict(raw)
        if row["status"] in ("queued", "running"):
            reconcile_job(row["kind"], row["target"])
            row = latest_job(row["kind"], row["target"]) or row
        if row["status"] != "deleted":
            result.append(summary(row))
    return result


def detail_job(kind: str, target: str) -> dict[str, Any]:
    reconcile_job(kind, target)
    row = latest_job(kind, target)
    if not row or row["status"] == "deleted":
        raise LookupError("任务不存在或已删除")
    with _conn() as c:
        deleted = c.execute("SELECT MAX(id) FROM catalog_actions WHERE kind=? AND target=?"
                            " AND status='deleted'", (kind, target)).fetchone()[0] or 0
        attempts = c.execute("SELECT COUNT(*) FROM catalog_actions WHERE kind=? AND target=?"
                             " AND id>?", (kind, target, deleted)).fetchone()[0]
    events = events_for(kind, target, after_action=int(deleted))
    return {"job": summary(row), "events": events, "attempts": attempts,
            "history_recorded": bool(events), "previous_runs": run_history(kind, target)}


def require_queueable(kind: str, target: str) -> None:
    previous = latest_job(kind, target)
    if not previous or previous["status"] in ("queued", "running", "deleted"):
        return
    from app.services.cost_legacy_jobs import block_if_required

    block_if_required(kind, target, int(previous["id"]))
    binding = get_binding(kind, target)
    if not binding:
        return
    recovery = summary(previous)
    if previous["status"] == "done":
        raise ValueError("这门课已交付，请先审阅现有课程")
    if recovery["status"] == "stopping":
        raise ValueError("任务正在停止，请稍后继续")
    if not recovery["can_resume"]:
        raise ValueError(f"任务不能直接继续:{recovery['stop_code']}；"
                         f"下一步:{recovery['resume_policy']}；"
                         "预算耗尽需显式重新运行，旧预算不会自动补充")


def restart_job(kind: str, target: str, expected_action_id: int) -> dict[str, Any]:
    from app.agent.research import require_reviewed_material, validate_material
    from app.core.artifacts import course_path

    for archived in run_history(kind, target):
        if archived["last_action_id"] == expected_action_id:
            with _conn() as connection:
                row = connection.execute("SELECT status FROM catalog_actions WHERE id=?",
                                         (archived["next_action_id"],)).fetchone()
            return {"ok": True, "status": row["status"],
                    "note": "此重新运行请求已处理，未再次派发",
                    "action_id": archived["next_action_id"]}
    reconcile_job(kind, target)
    previous = latest_job(kind, target)
    if not previous or previous["status"] == "deleted":
        raise LookupError("任务不存在或已删除")
    if previous["id"] != expected_action_id:
        raise ValueError("任务已变化，请刷新后重新确认运行")
    if (previous["status"] not in ("failed", "cancelled", "blocked")
            or process_alive(kind, target, expected_action_id)):
        raise ValueError("任务尚未结束，不能重新运行")
    binding = get_binding(kind, target)
    if not binding:
        raise ValueError("缺少冻结材料绑定，请先检查原任务")
    recovery = capability(binding)
    stream_retry = _retryable_empty_author_failure(binding)
    if recovery["stop_code"] != "budget_exhausted" and not stream_retry:
        raise ValueError(f"仅预算耗尽或可安全重试的流式失败可重新运行；"
                         f"下一步:{recovery['resume_policy']}")
    if course_path(settings.web_public_courses, binding["course_id"]).exists():
        raise ValueError("这门课已有发布副本，拒绝重新生成覆盖")
    material = json.loads(binding["material_json"])
    if material_hash(material) != binding["material_hash"]:
        raise ValueError("冻结材料指纹不符，请先检查原任务")
    errors = validate_material(material)
    if errors:
        raise ValueError("冻结材料未通过门禁:" + ";".join(errors[:3]))
    require_reviewed_material(material)
    if kind == "outline_prep":
        from app.agent.research import course_research_context
        from app.core.trace import digest
        from app.services.outline_attribution import _load_outline

        topic, _, title = target.partition("::")
        framework = _load_outline(topic)
        entry = next((item for item in framework["courses"] if item["title"] == title), None)
        if entry is None or material.get("research_context_hash") != digest(
                course_research_context(framework, entry)):
            raise ValueError("大纲目标或范围已变化，请先审阅冻结材料")
    from app.services.cost_legacy_jobs import block_if_required

    block_if_required(kind, target, expected_action_id)
    action = new_run(binding, previous)
    start_job(kind, target, action_id=int(action["id"]))
    note = ("旧运行已保留，新运行使用独立预算" if not stream_retry else
            "旧草稿与已审规划已保留；仅重试首节流式失败，新运行使用独立预算")
    return {"ok": True, "status": "running", "note": note,
            "action_id": int(action["id"])}


def _retryable_empty_author_failure(binding: dict[str, Any]) -> bool:
    from app.core.prep_state import state_path

    try:
        state = json.loads(state_path(binding).read_bytes())
        if (state.get("binding_id") != binding["id"]
                or state.get("material_hash") != binding["material_hash"]
                or state.get("stop_code") != "author_failed"):
            return False
        locations = state.get("artifact_locations", {})
        checkpoint = Path(str(locations.get("checkpoint", "")))
        review_path = Path(str(locations.get("review", "")))
        if (not checkpoint.resolve().is_relative_to(settings.data_dir.resolve())
                or not review_path.resolve().is_relative_to(settings.data_dir.resolve())):
            return False
        saved = json.loads(checkpoint.read_bytes())
        runtime = saved.get("runtime", {})
        review = json.loads(review_path.read_bytes())
        failures = {stage: entries for stage, entries in runtime.get("call_failures", {}).items()
                    if entries}
        if (saved.get("material_hash") != binding["material_hash"]
                or runtime.get("stop_code") != "author_failed"
                or runtime.get("plan_errors") or runtime.get("section_stops")
                or runtime.get("written_sections")
                or not isinstance(saved.get("sections"), list) or not saved["sections"]
                or review.get("status") != "review_passed"
                or review.get("material_hash") != binding["material_hash"]
                or review.get("errors") or len(failures) != 1):
            return False
        stage, entries = next(iter(failures.items()))
        if (not stage.startswith("section:") or not entries
                or any(not entry.get("retryable")
                       or entry.get("kind") not in {"stream_error", "stream_transport_error"}
                       for entry in entries)):
            return False
        course_pathname = Path(settings.courses_dir) / f"{binding['course_id']}.csl.json"
        course = json.loads(course_pathname.read_bytes())
        return (course.get("meta", {}).get("job_binding_id") == binding["id"]
                and isinstance(course.get("sections"), list) and not course["sections"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def _validate_material_supplement(
    previous: dict[str, Any], material: dict[str, Any],
) -> None:
    import copy

    from app.services.evidence import material_evidence

    if (previous.get("research_context_hash") != material.get("research_context_hash")
            or previous.get("research_context") != material.get("research_context")):
        raise ValueError("追加材料不能改变既有课程目标或调研边界")
    for key in set(previous) - {"groups", "sources", "source_snapshots", "evidence",
                                "evidence_review"}:
        if previous.get(key) != material.get(key):
            raise ValueError(f"追加材料不能改变既有材料字段:{key}")
    old_groups = previous.get("groups", [])
    new_groups = copy.deepcopy(material.get("groups", []))
    if len(old_groups) != len(new_groups):
        raise ValueError("只允许向既有材料组追加一条证据")
    changed_groups = []
    for index, (old_group, new_group) in enumerate(zip(old_groups, new_groups, strict=True)):
        old_points = old_group.get("points", [])
        new_points = new_group.get("points", [])
        if (old_group.get("heading") != new_group.get("heading")
                or new_points[:len(old_points)] != old_points):
            raise ValueError("追加证据不能更改既有材料组或要点")
        if len(new_points) != len(old_points):
            changed_groups.append(index)
        if len(new_points) - len(old_points) not in (0, 1):
            raise ValueError("每次材料修复只允许追加一条要点")
    if len(changed_groups) != 1:
        raise ValueError("追加材料必须且只能向一个既有材料组追加一条要点")
    old_sources = previous.get("sources", [])
    new_sources = material.get("sources", [])
    if (len(new_sources) != len(old_sources) + 1
            or new_sources[:len(old_sources)] != old_sources):
        raise ValueError("只允许追加一个可核对的新来源,不得改动已有来源")
    source = new_sources[-1]
    old_snapshots = previous.get("source_snapshots", {})
    new_snapshots = material.get("source_snapshots", {})
    if (any(new_snapshots.get(url) != value for url, value in old_snapshots.items())
            or set(new_snapshots) != set(old_snapshots) | {source.get("url")}):
        raise ValueError("新来源必须保留原快照并且恰好新增一个已固定正文")
    old_evidence = {item["id"]: item for item in material_evidence(previous)}
    new_evidence = {item["id"]: item for item in material_evidence(material)}
    if set(old_evidence) - set(new_evidence) or any(
            new_evidence[identity] != item for identity, item in old_evidence.items()):
        raise ValueError("追加材料不能修改或删除任何既有证据及审核状态")
    additions = [item for identity, item in new_evidence.items() if identity not in old_evidence]
    point = new_groups[changed_groups[0]]["points"][-1]
    if (len(additions) != 1 or additions[0]["source_id"] != source.get("id")
            or additions[0]["quote_status"] != "matched"
            or additions[0]["support"] not in {"supported", "partial"}
            or not additions[0].get("reviewer") or not additions[0].get("reason")
            or point.get("source_id") != source.get("id")):
        raise ValueError("新增证据必须精确匹配新来源且完成语义审查")


def restart_job_with_material(
    kind: str, target: str, expected_action_id: int, material: dict[str, Any],
) -> dict[str, Any]:
    from app.agent.research import require_reviewed_material, validate_material
    from app.core.artifacts import course_path

    reconcile_job(kind, target)
    previous = latest_job(kind, target)
    if (not previous or previous["status"] not in ("failed", "cancelled", "blocked")
            or previous["id"] != expected_action_id):
        raise ValueError("任务状态已变化，不能重开材料版本")
    if process_alive(kind, target, expected_action_id):
        raise ValueError("旧任务进程仍在运行，不能替换冻结材料")
    binding = get_binding(kind, target)
    if not binding or capability(binding)["stop_code"] != "needs_material":
        raise ValueError("只有经确认的材料缺口任务可以追加材料后重开")
    if material_hash(json.loads(binding["material_json"])) != binding["material_hash"]:
        raise ValueError("旧冻结材料指纹不符，拒绝追加")
    if course_path(settings.web_public_courses, binding["course_id"]).exists():
        raise ValueError("旧课件已有发布副本，拒绝追加覆盖")
    old_material = json.loads(binding["material_json"])
    _validate_material_supplement(old_material, material)
    errors = validate_material(material)
    if errors:
        raise ValueError("追加材料未通过原料门禁:" + ";".join(errors[:3]))
    require_reviewed_material(material)
    if kind != "outline_prep":
        raise ValueError("材料追加重开仅支持保留大纲上下文的 outline_prep")
    from app.agent.research import course_research_context
    from app.core.trace import digest
    from app.services.outline_attribution import _load_outline

    topic, _, title = target.partition("::")
    framework = _load_outline(topic)
    entry = next((item for item in framework["courses"] if item["title"] == title), None)
    if (entry is None or material.get("research_context_hash") != digest(
            course_research_context(framework, entry))):
        raise ValueError("大纲目标已变化，拒绝按旧学习目标重开")
    from app.services.cost_legacy_jobs import block_if_required

    block_if_required(kind, target, expected_action_id)
    action = new_run_with_material(binding, previous, material)
    start_job(kind, target, action_id=int(action["id"]))
    return {"ok": True, "status": "running", "note": "旧材料运行已归档，新材料使用独立预算",
            "action_id": int(action["id"]), "material_hash": action["material_hash"]}


def resume_job(kind: str, target: str) -> dict[str, Any]:
    reconcile_job(kind, target)
    previous = latest_job(kind, target)
    if not previous or previous["status"] == "deleted":
        raise LookupError("任务不存在或已删除")
    if previous["status"] not in ("cancelled", "failed", "blocked"):
        raise ValueError("只有已停止或中断的任务可以继续")
    # SIGTERM 尚未完成时，不允许第二个进程接管同一产物。
    if process_alive(kind, target, int(previous["id"])):
        raise ValueError("任务正在停止，请稍后继续")
    from app.services.cost_legacy_jobs import block_if_required

    block_if_required(kind, target, int(previous["id"]))
    recovery = summary(previous)
    if not recovery["can_resume"]:
        raise ValueError(f"任务不能直接继续:{recovery['stop_code']}；"
                         f"下一步:{recovery['resume_policy']}")
    action = record_action(kind, target, previous.get("label"))
    if action["created"]:
        start_job(kind, target, action_id=int(action["id"]))
    return {"ok": True, "status": "running", "note": "继续已有任务，复用有效检查点",
            "action_id": int(action["id"])}


def delete_job(kind: str, target: str) -> dict[str, Any]:
    row = latest_job(kind, target)
    if not row or row["status"] == "deleted":
        return {"ok": True, "status": "deleted", "note": "任务已删除", "action_id": None}
    if row["status"] in ("queued", "running"):
        cancel_job(kind, target)
    if process_alive(kind, target, int(row["id"])):
        raise ValueError("任务正在停止，请稍后删除；已完成产物已保留")
    # 先终结所有旧尝试，再清理绑定；ensure_active 与事件记录都会拒绝旧进程。
    with _conn() as c:
        c.execute("UPDATE catalog_actions SET status='deleted' WHERE kind=? AND target=?",
                  (kind, target))
    binding = get_binding(kind, target)
    if binding:
        cid = str(binding["course_id"])
        source = settings.courses_dir / f"{cid}.csl.json"
        published = (settings.web_public_courses / f"{cid}.csl.json").exists()
        # 防止同名文件或被人工替换的文件被纳入删除范围。
        if source.exists() and not published:
            course = json.loads(source.read_text(encoding="utf-8"))
            if course.get("meta", {}).get("job_binding_id") == binding["id"]:
                archive = settings.data_dir / "deleted-jobs" / str(row["id"])
                archive.mkdir(parents=True, exist_ok=True)
                paths: list[Path] = [source,
                    settings.data_dir / "research" / f"{cid}.plan.json",
                    settings.data_dir / "publication" / f"{cid}.json",
                    settings.data_dir / "publication" / f"{cid}.checkpoint.json",
                    settings.data_dir / "publication" / f"{cid}.checkpoint.tmp"]
                for path in paths:
                    if path.is_file():
                        shutil.move(str(path), str(archive / path.name))
        with _conn() as c:
            c.execute("DELETE FROM job_bindings WHERE id=?", (binding["id"],))
    return {"ok": True, "status": "deleted",
            "note": "任务已移除，专属未发布草稿已归档；已发布课程与学习记录保留",
            "action_id": int(row["id"])}
