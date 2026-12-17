from dataclasses import dataclass
from typing import Any

from app.schemas import Knowledge

DEFAULT_DEPTH = "能上手"


@dataclass(frozen=True)
class DepthRule:
    concepts: tuple[int, int]
    practices: tuple[int, int]
    insights: tuple[int, int]
    concept_fields: tuple[str, ...]
    practice_fields: tuple[str, ...]
    code_count: int
    pages: tuple[int, int]
    route_nodes: tuple[int, int]
    pages_per_entry: int = 1


RULES = {
    "了解": DepthRule((2, 3), (1, 2), (0, 2), (), (), 0, (6, 10), (3, 6)),
    "能上手": DepthRule(
        (3, 4),
        (2, 3),
        (1, 3),
        ("prerequisites", "boundaries"),
        ("verify",),
        1,
        (9, 13),
        (5, 10),
    ),
    "能独立做项目": DepthRule(
        (4, 4),
        (3, 3),
        (2, 3),
        ("prerequisites", "boundaries", "tradeoffs"),
        ("verify",),
        2,
        (19, 20),
        (7, 14),
        2,
    ),
    "精通": DepthRule(
        (5, 5),
        (3, 3),
        (3, 3),
        ("prerequisites", "boundaries", "tradeoffs", "internals"),
        ("verify",),
        2,
        (22, 22),
        (8, 20),
        2,
    ),
}


def effective_depth(draft: dict[str, Any]) -> str:
    depth = draft.get("depth", {}).get("value") or DEFAULT_DEPTH
    if depth not in RULES:
        raise ValueError("depth 必须是了解、能上手、能独立做项目、精通之一")
    return str(depth)


def expected_pages(knowledge: Knowledge, depth: str) -> int:
    return (
        3
        + (len(knowledge.concepts) + len(knowledge.practices)) * RULES[depth].pages_per_entry
        + len(knowledge.pitfalls)
        + len(knowledge.experiences)
    )


def depth_instruction(depth: str) -> str:
    rule = RULES[depth]
    return (
        f"概念 {rule.concepts[0]}–{rule.concepts[1]}；实践 {rule.practices[0]}–"
        f"{rule.practices[1]}；坑+经验 {rule.insights[0]}–{rule.insights[1]}；"
        f"概念必填 {','.join(rule.concept_fields) or 'title/body'}；"
        f"实践必填 {','.join(rule.practice_fields) or 'title/body'}；"
        f"带代码实践至少 {rule.code_count}；课件 {rule.pages[0]}–{rule.pages[1]} 页；"
        f"路线 {rule.route_nodes[0]}–{rule.route_nodes[1]} 节。"
    )


def validate_depth(knowledge: Knowledge, depth: str) -> None:
    rule = RULES[depth]
    problems = []
    for label, count, bounds in (
        ("概念", len(knowledge.concepts), rule.concepts),
        ("实践", len(knowledge.practices), rule.practices),
        ("坑+经验", len(knowledge.pitfalls) + len(knowledge.experiences), rule.insights),
    ):
        if count > bounds[1]:
            problems.append(f"{label} {count} 超出上限 {bounds[1]}")
        elif count < bounds[0]:
            problems.append(f"{label} {count}/{bounds[0]}（最多 {bounds[1]}）")
    codes = sum(bool(entry.code.strip()) for entry in knowledge.practices)
    if codes < rule.code_count:
        problems.append(f"带代码实践 {codes}/{rule.code_count}")
    for label, entries, fields in (
        ("概念", knowledge.concepts, rule.concept_fields),
        ("实践", knowledge.practices, rule.practice_fields),
    ):
        for index, entry in enumerate(entries, 1):
            missing = [field for field in fields if not getattr(entry, field).strip()]
            if missing:
                problems.append(f"{label}{index} 缺少 {','.join(missing)}")
    pages = expected_pages(knowledge, depth)
    if not rule.pages[0] <= pages <= rule.pages[1]:
        problems.append(f"课件 {pages}/{rule.pages[0]}–{rule.pages[1]} 页")
    if problems:
        raise ValueError("深度不足或超出范围：" + "；".join(problems))
