"""学习沉淀写回(P3·N1)—— 学完一节课,三源蒸馏成笔记,确认闸后写回 vault。

三源:课件骨架(讲了什么) / SQLite 对话(我问过什么) / grade 轨迹(纠偏了什么)。
分流:vault 无同主题笔记 → 新建整篇;已有 → 末尾追加日期块(易审校不污染原结构)。
铁律:vault 只读,唯此模块经**人确认**后写,且仅限 新笔记/追加块/待探勾选 三种动作。
蒸馏 = 单次 LLM 调用(无再决策,不进循环)。

用法:
    uv run python -m app.note_writer <course_id> [--dry]   # --dry 只出草稿不问
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.cost_runtime import CostControlStop, controlled, suspend_activity
from app.core.learning_store import grade_history
from app.core.llm import get_llm_client
from app.core.memory import list_sessions, session_history
from app.core.trace import digest
from app.services.cost_execution import Operation, begin, known_operation
from app.services.course_reader import load_course

# ---------- 收集:三源会话事实 ----------


def _course_of(course_id: str) -> dict[str, Any]:
    return load_course(course_id)


def _render_course(course: dict[str, Any]) -> str:
    """课件骨架给 LLM:讲过的话就是「讲了什么」的第一手事实。v2 节→块,v1 页兼容。"""
    lines = [f"# {course['title']}(场景:{course['scenario']})"]
    if course.get("version") == 2:
        for i, sec in enumerate(course.get("sections", []), 1):
            lines.append(f"\n[第{i}节] {sec.get('heading', '')}")
            for b in sec.get("blocks", []):
                bt = b.get("type")
                if bt in ("p", "callout"):
                    lines.append(f"  {b.get('text', '')}")
                elif bt == "diagram":
                    # mermaid 全文进蒸馏源:Obsidian 原生渲染,笔记里图不缺
                    cap = b.get("caption") or "—"
                    lines.append(
                        f"  ```mermaid\n  {b.get('code', '')}\n  ```\n  (图题:{cap})"
                    )
                elif bt == "code":
                    lines.append(
                        f"  ```{b.get('language', '')}\n  {b.get('code', '')}\n  ```"
                    )
                elif bt == "table":
                    header = b.get("header", [])
                    if header:
                        lines.append("  | " + " | ".join(map(str, header)) + " |")
                        lines.append("  |" + "---|" * len(header))
                    for row in b.get("rows", []):
                        lines.append("  | " + " | ".join(map(str, row)) + " |")
                elif bt == "quiz":
                    rule = b.get("pass_rule") or "—"
                    lines.append(f"  ◆检查点:{b.get('question', '')}(标准:{rule})")
                elif bt == "flashcards":
                    lines.extend(
                        f"  ▫闪卡:{card.get('front', '')} → {card.get('back', '')}"
                        for card in b.get("cards", [])
                    )
        return "\n".join(lines)
    for i, page in enumerate(course.get("pages", []), 1):
        lines.append(f"\n[第{i}页] {page.get('title') or page.get('eyebrow') or page['id']}")
        for s in page["script"]:
            lines.append(f"  {s['text']}")
        if page.get("checkpoint"):
            cp = page["checkpoint"]
            lines.append(f"  ◆检查点:{cp['question']}(标准:{cp.get('pass_rule', '—')})")
    return "\n".join(lines)


def _render_dialogs(course_id: str, limit: int = 10) -> str:
    """该课的答疑问答(我问过什么——最个性化的部分)。"""
    out: list[str] = []
    for s in list_sessions(course_id)[:limit]:
        for t in session_history(s["id"]):
            tag = "问" if t["role"] == "user" else "答"
            out.append(f"{tag}:{t['content'][:300]}")
    return "\n".join(out) or "(本轮没有提问记录)"


def _render_grades(course_id: str) -> str:
    """检查点批改(哪里被纠偏——最值得复习的地方)。"""
    out = []
    for g in grade_history(course_id):
        score = g.get("score")
        score_s = f"{score}分 · " if score is not None else ""
        precise = str(g.get("precise") or "")[:150]
        out.append(
            f"[{g.get('verdict')}{(' ' + score_s) if score_s else ''}"
            f"{g.get('page_id')}]:复述「{g.get('answer', '')[:80]}」"
            # comment 已三行制(✓/✗/→):笔记只留首行「对在哪」,旧单行 trace 向后兼容
            f"→ {g.get('comment', '').split(chr(10))[0][:120]}"
            + (f"  ▸标准表述:{precise}" if precise else "")
        )
    return "\n".join(out) or "(没有检查点批改记录)"


# ---------- 落点:目录解析 + 新建/追加分流 ----------


def _norm(seg: str) -> str:
    return re.sub(r"^\d+-", "", seg)


def _dir_for_topic(topic: str) -> tuple[Path, bool]:
    """topic(如 Agent / harness / Runtime)→ vault 真实目录(编号目录靠归一匹配)。"""
    want = "/".join(_norm(s) for s in topic.split(" / "))
    kb = settings.kb_dir
    for d in [p for p in kb.rglob("*") if p.is_dir()]:
        rel = d.relative_to(kb).as_posix()
        if "/".join(_norm(s) for s in rel.split("/")) == want:
            return d, True
    return kb, False  # 找不到 → 落根(闸里明示,人确认)


def _existing_note(title: str) -> Path | None:
    """vault 里已有同名笔记?(决定新建还是追加)"""
    for md in settings.kb_dir.rglob(f"{title}.md"):
        if "待探" not in md.name:
            return md
    return None


def _todo_edit(title: str) -> tuple[Path, str, str] | None:
    """待探行勾选:找到含该主题的待探行 → (文件, 原行, 新行)。"""
    import time

    today = time.strftime("%Y-%m-%d")
    stem = title.split("(")[0].strip()
    for md in settings.kb_dir.rglob("*待探*.md"):
        try:
            text = md.read_text(encoding="utf-8")
        except OSError:
            continue
        for ln in text.splitlines():
            if ln.strip().startswith("- [ ]") and stem in ln:
                new = ln.replace("- [ ]", "- [x]", 1).rstrip()
                new = f"{new}({today})→ [[{stem}]] ✅"
                return md, ln, new
    return None


# ---------- 蒸馏:单次 LLM ----------

_NEW_PROMPT = """你是笔记整理员,把一节 AI 课的学习过程蒸馏成一份符合学员 vault 风格的笔记。
只整理「发生过的事实」,不添加课程外的新知识;巩固区必须留空(动脑活不代填)。

课件内容(讲了什么):
{course}

学员的提问与回答(我问过什么):
{dialogs}

检查点批改记录(哪里被纠偏):
{grades}

主题:{title} · 所属层级:{topic}

课件源里的骨架元素必须原样保留(逐字照抄,不许省略或改写):
- ```mermaid 代码块:原样搬进笔记(这是笔记的插图,Obsidian 会渲染成图)
- 表格:用 markdown 表格逐字还原
- 代码块:原样保留
蒸馏只发生在「文字段落」上——图/表/代码是骨架,动了就是丢内容。

只输出 Markdown 笔记本体(从 --- frontmatter 开始,不要额外说明),结构:
---
领域: {domain}
类型: 笔记
状态: 🌱
来源: 课程 {course_id}(AI 课)· {date}
---
# {title}
> 一句话:这节课学了什么
## 核心认知(5~8 条,课件要点蒸馏,重要术语与关联概念用 [[双链]])
## 我问过的(有真实提问才写,没有就删掉这节)
## 纠偏记录(有批改才写,没有就删掉)
## 巩固(留空!只给题目不给答案)
- [ ] 用自己的话默写:{title}最核心的一点
- ________________
## 🔗 关联
[[上游相关概念]](从课件 eyebrow/双链线索里挑 2~3 个)"""

_APPEND_PROMPT = """你是笔记整理员。学员已有笔记《{title}》,今天又上了一节相关 AI 课。
只输出**要追加到笔记末尾的日期块**(增量内容,不重复已有笔记里的点),从 ## 开始,不要额外说明。

已有笔记(避免重复):
{existing}

--- 以下为本课新事实 ---
课件:
{course}

学员提问:
{dialogs}

纠偏记录:
{grades}

输出格式:
## ⏫ {date} 增补(课程《{course_id}»)
### 新学到的(3~6 条,[[双链]]重要概念)
### 新问出的(有才写)
### 巩固(留空,只给题)
"""


def _draft_events_inner(
    course_id: str, feedback: str = ""
) -> Generator[dict[str, Any], None, None]:
    """build_draft 的流式生成器版:yield 进度事件,末尾 yield 草稿(dict)。"""
    import time

    from app.services.catalog import course_topic

    course = _course_of(course_id)
    title = course["title"].split("(")[0].strip() or course["title"]
    topic = course_topic(course_id) or "未分组"
    domain = topic.split(" / ")[0]
    today = time.strftime("%Y-%m-%d")

    existing = _existing_note(title)
    existing_text = existing.read_text(encoding="utf-8") if existing else None
    course_txt = _render_course(course)
    dialogs = _render_dialogs(course_id)
    grades = _render_grades(course_id)

    client = get_llm_client().with_options(timeout=600.0)  # 5.3 思考马拉松,同 build_draft
    if existing:
        prompt = _APPEND_PROMPT.format(
            title=title,
            existing=(existing_text or "")[:4000],
            course=course_txt[:8000],
            dialogs=dialogs[:3000],
            grades=grades[:1500],
            date=today,
            course_id=course_id,
        )
        note_path = existing
        mode = "append"
    else:
        d, found = _dir_for_topic(topic)
        prompt = _NEW_PROMPT.format(
            course=course_txt[:8000],
            dialogs=dialogs[:3000],
            grades=grades[:1500],
            title=title,
            topic=topic,
            domain=domain,
            course_id=course_id,
            date=today,
        )
        note_path = d / f"{title}.md"
        mode = "new" if found else "new-root"

    todo = _todo_edit(course["title"])
    basis = _apply_basis(note_path, existing_text, todo)

    # 重蒸反馈(2026-11-19):学员看过上一版草稿后的修改要求,非空时注入——
    # 「重新生成」不再是纯重掷骰子,意见直达蒸馏 prompt
    if feedback:
        prompt += (
            f"\n\n--- 学员对上一版草稿的修改要求(优先级最高,逐条落实) ---\n{feedback}\n"
        )

    chars = 0
    last_report = 0
    with client.messages.stream(
        model=settings.llm_model,
        max_tokens=32768,  # 5.3 思考马拉松:16384 曾全烧光零文本(同 build_draft)
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        for text in stream.text_stream:
            chars += len(text)
            if chars - last_report >= 200:
                last_report = chars
                yield {"stage": "distill", "chars": chars}
        final = stream.get_final_message()

    content = "".join(b.text for b in final.content if b.type == "text").strip()
    if not content:
        raise RuntimeError(
            f"笔记蒸馏零文本输出(stop={final.stop_reason}, "
            f"blocks={[b.type for b in final.content]})——多为思考块吃尽预算"
        )
    if content.startswith("```"):
        content = content.strip("`").removeprefix("markdown").strip()
    content = re.sub(r"\n## [^\n]+\n+\(无\)\n?", "\n", content)
    yield {
        "stage": "done",
        "draft": {
            "mode": mode,
            "title": title,
            "note_path": str(note_path),
            "content": content,
            "todo_edit": todo,
            "_basis_targets": basis,
        },
    }


def _build_draft_inner(course_id: str) -> dict[str, Any]:
    """生成写回草稿(不落盘)。返回 {mode, note_path, content, todo_edit}。"""
    import time

    from app.services.catalog import course_topic

    course = _course_of(course_id)
    title = course["title"].split("(")[0].strip() or course["title"]
    # topic 与课程库同一真相源(catalog 推导),文件里缺也不怕
    topic = course_topic(course_id) or "未分组"
    domain = topic.split(" / ")[0]
    today = time.strftime("%Y-%m-%d")

    existing = _existing_note(title)
    existing_text = existing.read_text(encoding="utf-8") if existing else None
    course_txt = _render_course(course)
    dialogs = _render_dialogs(course_id)
    grades = _render_grades(course_id)

    # 离线蒸馏放宽单次超时(同 prep/research);5.3 思考马拉松:16384 曾全烧光零文本
    # (stop=max_tokens, blocks=['thinking']),官方上限 128K、示例用 65536,这档给 32768
    client = get_llm_client().with_options(timeout=600.0)
    if existing:
        prompt = _APPEND_PROMPT.format(
            title=title,
            existing=(existing_text or "")[:4000],
            course=course_txt[:8000],
            dialogs=dialogs[:3000],
            grades=grades[:1500],
            date=today,
            course_id=course_id,
        )
        note_path = existing
        mode = "append"
    else:
        d, found = _dir_for_topic(topic)
        prompt = _NEW_PROMPT.format(
            course=course_txt[:8000],
            dialogs=dialogs[:3000],
            grades=grades[:1500],
            title=title,
            topic=topic,
            domain=domain,
            course_id=course_id,
            date=today,
        )
        note_path = d / f"{title}.md"
        mode = "new" if found else "new-root"

    todo = _todo_edit(course["title"])
    basis = _apply_basis(note_path, existing_text, todo)

    resp = client.messages.create(
        model=settings.llm_model,
        max_tokens=32768,  # 5.3 思考马拉松:16384 曾被全烧光零文本(官方上限 128K)
        messages=[{"role": "user", "content": prompt}],
    )
    content = "".join(b.text for b in resp.content if b.type == "text").strip()
    if not content:
        raise RuntimeError(
            f"笔记蒸馏零文本输出(stop={resp.stop_reason}, "
            f"blocks={[b.type for b in resp.content]})——多为思考块吃尽预算"
        )
    if content.startswith("```"):  # 容忍围栏(同 grader)
        content = content.strip("`").removeprefix("markdown").strip()
    # 删掉空占位节(「(无)」),有真内容的才留
    content = re.sub(r"\n## [^\n]+\n+\(无\)\n?", "\n", content)
    return {
        "mode": mode,
        "title": title,
        "note_path": str(note_path),
        "content": content,
        "todo_edit": todo,
        "_basis_targets": basis,
    }


_RECHECK_PROMPT = """你是笔记审校员。学员有一篇已学的笔记,现在拿到了一份基于最新开源实践
(Codex CLI/DeepSeek dsh/Anthropic 工程博客)的外证调研材料。
只输出**要追加到笔记末尾的日期块**——对照笔记原文,给「印证/补充/演进」三类增量;
笔记里已被印证的论断只需一句点名(不重抄),重点是笔记没有的新东西。
原文一字不提修改建议;没增量就只输出一行"(外证完成:本文论断全部被最新实践印证)"。

已有笔记:
{note}

外证材料(最新实践,带来源):
{material}

输出格式(Markdown,从 ## 开始,不要额外说明):
## ⏫ {date} 外证增补(来源:Codex CLI / DeepSeek dsh / Anthropic 工程博客)
### ✅ 被印证的(逐条一句点名,注 [[相关原文小节]])
### ➕ 新补充的(笔记没有的新知识/新数字,重要概念 [[双链]])
### 🔀 已演进的(笔记说法需更新的地方:旧说法 → 现状,带来源)
"""


def _build_recheck_inner(note_rel: str, material_path: str) -> dict[str, Any]:
    """外证增补:已有笔记 + 最新调研材料 → 末尾日期块草稿(不落盘,确认闸后追加)。"""
    import time

    note_path = settings.kb_dir / note_rel
    note_text = note_path.read_text(encoding="utf-8")
    basis = _apply_basis(note_path, note_text, None)
    material = json.loads(Path(material_path).read_text(encoding="utf-8"))

    src_lines = "\n".join(
        f"[{s['id']}] {s['title'][:40]} | {s['url'][:60]}" for s in material["sources"]
    )
    mat_lines = ""
    for g in material["groups"]:
        mat_lines += f"\n## {g['heading']}"
        for p in g["points"]:
            sid = f"(源[{p.get('source_id')}])" if p.get("source_id") else ""
            mat_lines += f"\n- {p['text']}{sid}"

    client = get_llm_client().with_options(timeout=600.0)
    resp = client.messages.create(
        model=settings.llm_model,
        max_tokens=32768,  # 思考模型的思考块也吃预算(5.3 思考马拉松,同蒸馏)
        messages=[
            {
                "role": "user",
                "content": _RECHECK_PROMPT.format(
                    note=note_text[:5000],
                    material=(src_lines + mat_lines)[:7000],
                    date=time.strftime("%Y-%m-%d"),
                ),
            }
        ],
    )
    content = "".join(b.text for b in resp.content if b.type == "text").strip()
    if not content:
        raise RuntimeError(
            f"外证增补零文本输出(stop={resp.stop_reason}, "
            f"blocks={[b.type for b in resp.content]})——多为思考块吃尽预算"
        )
    if content.startswith("```"):
        content = content.strip("`").removeprefix("markdown").strip()
    return {"mode": "append", "note_path": str(note_path), "content": content,
            "todo_edit": None, "_basis_targets": basis}


def _legacy_apply_draft(draft: dict[str, Any]) -> None:
    """确认后执行写回:新笔记 / 追加块 / 待探勾选。只这三种动作,别的不碰。"""
    p = Path(draft["note_path"])
    if draft["mode"] == "append":
        with p.open("a", encoding="utf-8") as f:
            f.write("\n\n" + draft["content"] + "\n")
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(draft["content"] + "\n", encoding="utf-8")
    if draft["todo_edit"]:
        md, old, new = draft["todo_edit"]
        md.write_text(
            md.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8"
        )



def known_draft(course_id: str, request_id: str | None,
                *, feedback: str = "") -> Operation | None:
    """Read the original receipt before evaluating the course's current ready Gate."""
    return known_operation(
        kind="job", identity="notes:" + course_id, name="note_draft",
        request_id=request_id, client_inputs={"course_id": course_id, "feedback": feedback},
    )


def prepare_draft(course_id: str, request_id: str | None,
                  *, feedback: str = "") -> Operation:
    inputs = {"course_id": course_id, "feedback": feedback}
    return begin(kind="job", identity="notes:" + course_id, name="note_draft",
                 request_id=request_id, inputs=inputs,
                 input_ref={"course_id": course_id}, client_inputs=inputs)


def _source_hash(course_id: str) -> str:
    return digest({"course": _course_of(course_id), "dialogs": _render_dialogs(course_id),
                   "grades": _render_grades(course_id)})


def _target(path: Path) -> Path:
    path = path.resolve()
    if not path.is_relative_to(settings.kb_dir.resolve()):
        raise ValueError("笔记目标必须位于知识库内")
    return path


def _apply_basis(note: Path, before: str | None,
                 todo: tuple[Path, str, str] | None) -> dict[str, str | None]:
    """Capture the exact files used by the prompt before dispatching the model."""
    target = _target(note)
    actual = target.read_text(encoding="utf-8") if target.exists() else None
    if actual != before:
        raise ValueError("目标笔记已变更，请重新生成草稿")
    basis = {str(target): before}
    if todo:
        path, old, _new = todo
        path = _target(path)
        if path == target:
            raise ValueError("笔记和待探条目不能指向同一文件")
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise ValueError("待探条目已变更，请重新生成草稿")
        basis[str(path)] = text
    return basis


def _saved_draft(draft: dict[str, Any], operation: Operation) -> dict[str, Any]:
    """Persist the exact preview plus deterministic, optimistic file changes."""
    value = dict(draft)
    target = _target(Path(value["note_path"]))
    basis = value.pop("_basis_targets")
    for filename, expected in basis.items():
        path = _target(Path(filename))
        actual = path.read_text(encoding="utf-8") if path.exists() else None
        if actual != expected:
            raise ValueError("笔记或待探条目已变更，请重新生成草稿")
    before = basis[str(target)]
    after = ((before or "") + "\n\n" + value["content"] + "\n"
             if value["mode"] == "append" else value["content"] + "\n")
    changes = [{"path": str(target), "before_hash": digest(before), "after": after}]
    todo = value.get("todo_edit")
    if todo:
        todo_path, old, new = todo
        todo_path = _target(Path(todo_path))
        todo_before = basis[str(todo_path)]
        if not isinstance(todo_before, str):
            raise ValueError("待探文件已不存在，请重新预览")
        if old not in todo_before:
            raise ValueError("待探条目已变更，请重新预览")
        changes.append({"path": str(todo_path), "before_hash": digest(todo_before),
                        "after": todo_before.replace(old, new, 1)})
        value["todo_edit"] = [str(todo_path), old, new]
    value["draft_hash"] = digest({key: value.get(key) for key in
                                  ("mode", "title", "note_path", "content", "todo_edit")})
    value["draft_id"] = operation.binding["operation_id"] if operation.binding else None
    value["cost_scope_key"] = operation.binding["scope_key"] if operation.binding else None
    value["_apply_targets"] = changes
    return value


def draft_events(course_id: str, feedback: str = "", *, request_id: str | None = None,
                 operation: Operation | None = None) -> Generator[dict[str, Any], None, None]:
    op = operation or prepare_draft(course_id, request_id, feedback=feedback)
    try:
        if op.replay:
            yield {"stage": "done", "draft": op.cached()}
            return
        with op.execution():
            before = _source_hash(course_id)
            draft: dict[str, Any] | None = None
            with closing(_draft_events_inner(course_id, feedback)) as events:
                with suspend_activity():
                    yield {"stage": "collect", "cost_scope_key": (
                        op.binding["scope_key"] if op.binding else None)}
                for event in events:
                    if event.get("stage") == "done":
                        draft = event["draft"]
                        break
                    with suspend_activity():
                        yield event
            if draft is None:
                raise RuntimeError("笔记生成结束但没有草稿")
            if _source_hash(course_id) != before:
                raise ValueError("学习材料已有更新，请重新生成草稿")
            saved = _saved_draft(draft, op)
        op.finish(saved)
        yield {"stage": "done", "draft": saved}
    except CostControlStop as error:
        op.failed(error)
        raise
    except GeneratorExit:
        op.cancel()
        raise
    except Exception as error:
        op.failed(error)
        yield {"stage": "error", "message": str(error)[:200]}


def build_draft(course_id: str, *, request_id: str | None = None) -> dict[str, Any]:
    operation = prepare_draft(course_id, request_id)
    if operation.replay:
        return operation.cached()
    try:
        with operation.execution():
            before = _source_hash(course_id)
            draft = _build_draft_inner(course_id)
            if _source_hash(course_id) != before:
                raise ValueError("学习材料已有更新，请重新生成草稿")
            saved = _saved_draft(draft, operation)
        return operation.finish(saved)
    except BaseException as error:
        operation.failed(error)
        raise


def build_recheck(note_rel: str, material_path: str,
                  *, request_id: str | None = None) -> dict[str, Any]:
    target = _target(settings.kb_dir / note_rel)
    material = Path(material_path).resolve()
    operation = begin(kind="job", identity="note-recheck:" + digest(str(target)),
                      name="note_recheck", request_id=request_id,
                      inputs={"note": str(target), "material": str(material)},
                      input_ref={"note_hash": digest(str(target))})
    if operation.replay:
        return operation.cached()
    try:
        with operation.execution():
            before = digest([target.read_bytes().hex(), material.read_bytes().hex()])
            draft = _build_recheck_inner(note_rel, material_path)
            if digest([target.read_bytes().hex(), material.read_bytes().hex()]) != before:
                raise ValueError("外证输入已变更，请重新生成草稿")
            saved = _saved_draft(draft, operation)
        return operation.finish(saved)
    except BaseException as error:
        operation.failed(error)
        raise


def read_saved_draft(course_id: str, draft_id: str, draft_hash: str) -> dict[str, Any]:
    from app.core import harness_store
    from app.core.harness_store import HarnessConflict

    with harness_store._read_connection() as db:
        row = db.execute(
            "SELECT result_json,input_ref_json,status,operation FROM cost_operations "
            "WHERE operation_id=? AND scope_key=?",
            (draft_id, "job:notes:" + course_id),
        ).fetchone()
        if not row or row["status"] != "succeeded" or row["operation"] != "note_draft":
            raise HarnessConflict("草稿尚未成功保存，请重新打开预览")
        value: dict[str, Any] = json.loads(row["result_json"])
        if value.get("draft_id") != draft_id or value.get("draft_hash") != draft_hash:
            raise HarnessConflict("确认的草稿版本已不匹配，请刷新预览")
        return value


def apply_draft(draft: dict[str, Any]) -> None:
    """Apply a confirmed preview exactly once by comparing before/after file hashes."""
    import fcntl

    changes = draft.get("_apply_targets")
    if not changes:
        if controlled():
            raise ValueError("统一成本政策需要已保存的草稿版本，请重新打开预览")
        _legacy_apply_draft(draft)
        return
    lock_path = settings.data_dir / "note-apply.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pending: list[tuple[Path, str]] = []
        for change in changes:
            path = _target(Path(change["path"]))
            actual = path.read_text(encoding="utf-8") if path.exists() else None
            if digest(actual) == digest(change["after"]):
                continue  # Includes recovery after file commit but before HTTP receipt.
            if digest(actual) != change["before_hash"]:
                raise ValueError("目标笔记已变更，请重新打开预览；未覆盖原编辑")
            pending.append((path, change["after"]))
        for path, text in pending:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             delete=False) as output:
                temporary = Path(output.name)
                try:
                    output.write(text)
                    output.flush()
                    os.fsync(output.fileno())
                    os.replace(temporary, path)
                finally:
                    if temporary.exists():
                        temporary.unlink()

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="学习沉淀写回(P3):草稿→确认→落盘")
    ap.add_argument("course_id", nargs="?", help="按课件写回(学完闸由 API 层把关)")
    ap.add_argument("--recheck", metavar="NOTE", help="外证增补模式:vault 笔记相对路径")
    ap.add_argument("--material", help="外证材料 JSON 路径(--recheck 时必填)")
    ap.add_argument("--dry", action="store_true", help="只看草稿,不询问不落盘")
    ap.add_argument("--request-id", help="同一生成请求重试时保留原编号")
    a = ap.parse_args()

    if a.recheck:
        if not a.material:
            ap.error("--recheck 需要同时给 --material <调研材料.json>")
        d = build_recheck(a.recheck, a.material, request_id=a.request_id)
    elif a.course_id:
        d = build_draft(a.course_id, request_id=a.request_id)
    else:
        ap.error("给 course_id,或 --recheck NOTE --material MAT")
    print(f"模式:{'追加到已有笔记' if d['mode'] == 'append' else '新建笔记'}")
    print(f"落点:{d['note_path']}")
    if d["todo_edit"]:
        md, old, new = d["todo_edit"]
        print(f"待探勾选({Path(md).name}):\n  - {old.strip()}\n  + {new.strip()}")
    print("\n----- 草稿 -----\n")
    print(d["content"])
    print("\n----- 草稿结束 -----")
    if a.dry:
        print("(--dry:未写回)")
    else:
        if input("\n确认写回 vault? [y/N] ").strip().lower() == "y":
            apply_draft(d)
            print(f"✅ 已写回:{d['note_path']}")
        else:
            print("已取消,vault 未动")
