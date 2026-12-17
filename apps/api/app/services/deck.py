import re
from dataclasses import dataclass
from typing import Any

from app.depth import RULES, expected_pages
from app.knowledge_fields import FACTUAL_FIELDS
from app.schemas import Experience, Knowledge, Pitfall, Segment, Slide


@dataclass
class RawDeck:
    pages: list[str]
    frontmatter: str


def _strip_frontmatter(text: str) -> tuple[str, str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.splitlines()
    first = lines[0].rstrip() if lines else ""
    if (
        first.startswith("---")
        and (len(first) < 4 or first[3] != "-")
        and len(lines) >= 2
        and lines[1].strip()
    ):
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return "\n".join(lines[i + 1 :]), "\n".join(lines[: i + 1]) + "\n"
        return "\n".join(lines[1:]), first + "\n"
    return text, ""


def _normalize_breaks(text: str) -> str:
    lines = text.splitlines()
    result: list[str] = []
    fence: str | None = None
    comment = False
    for raw in lines:
        line = raw.rstrip()
        if comment:
            result.append(line)
            if "-->" in line:
                comment = False
            continue
        if fence is None and "<!--" in line and "-->" not in line:
            comment = True
            result.append(line)
            continue
        if line.startswith("```"):
            marker = line[: len(line) - len(line.lstrip("`"))]
            fence = (
                None if fence and marker.startswith(fence) else (marker if fence is None else fence)
            )
            result.append(line)
            continue
        if fence is None and line.startswith("---"):
            if result and result[-1] != "":
                result.append("")
            result.append("---")
            result.append("")
        else:
            result.append(line)
    return "\n".join(result)


def _raw_deck(text: str) -> RawDeck:
    body, frontmatter = _strip_frontmatter(text)
    body = _normalize_breaks(body)
    pages: list[str] = []
    current: list[str] = []
    fence: str | None = None
    comment = False
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if comment:
            current.append(line)
            if "-->" in line:
                comment = False
            i += 1
            continue
        if line.startswith("```"):
            marker = line[: len(line) - len(line.lstrip("`"))]
            if fence is None:
                fence = marker
            elif marker.startswith(fence):
                fence = None
            current.append(line)
            i += 1
            continue
        if fence is None and "<!--" in line and "-->" not in line:
            comment = True
            current.append(line)
            i += 1
            continue
        if fence is None and line.startswith("---"):
            if len(line) < 4 or line[3] != "-":
                if i + 1 < len(lines) and lines[i + 1].strip():
                    i += 1
                    while i < len(lines) and lines[i].strip() != "---":
                        i += 1
                    i += 1
                    current = []
                    continue
            page = "\n".join(current).strip()
            if page:
                pages.append(page)
            current = []
        else:
            current.append(line)
        i += 1
    page = "\n".join(current).strip()
    if page:
        pages.append(page)
    return RawDeck(pages=pages, frontmatter=frontmatter)


def _segments(page: str) -> Slide:
    page, notes = _split_notes(page)
    segments: list[Segment] = []
    plain: list[str] = []
    reveal: list[str] | None = None
    fence: str | None = None

    def flush_plain() -> None:
        if plain and "\n".join(plain).strip():
            segments.append(Segment(markdown="\n".join(plain).strip(), reveal=False))
        plain.clear()

    for line in page.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            value = marker.group(1)
            if fence is None:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = None
            (reveal if reveal is not None else plain).append(line)
        elif fence is None and line.strip() == "<v-clicks>" and reveal is None:
            reveal = []
            if plain and plain[-1].strip():
                plain.append("")
        elif fence is None and line.strip() == "</v-clicks>":
            if reveal is not None:
                flush_plain()
                if reveal and "\n".join(reveal).strip():
                    segments.append(Segment(markdown="\n".join(reveal).strip(), reveal=True))
                reveal = None
                plain.append("")
        else:
            (reveal if reveal is not None else plain).append(line)
    if reveal is not None:
        plain.extend(reveal)
    flush_plain()
    return Slide(segments=segments, notes=notes)


def _split_notes(page: str) -> tuple[str, str]:
    match = re.search(r"(?:^|\n)<!--((?:(?!-->).)*)-->[ \t]*$", page, re.S)
    if match:
        return page[: match.start()].rstrip(), match.group(1).strip()
    return page, ""


def split_slides(text: str) -> list[Slide]:
    return [_segments(page) for page in _raw_deck(text).pages]


def _clean(text: str) -> str:
    code: list[str] = []

    def keep(match: re.Match[str]) -> str:
        code.append(match.group())
        return f"\x00CODE{len(code) - 1}\x00"

    text = re.sub(r"```.*?```|`[^`]*`", keep, text, flags=re.S)
    text = re.sub(r"\[S\d+\]", "", text)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<(?!(?:/?v-clicks\s*>))[^>]+>", "", text)
    for index, value in enumerate(code):
        text = text.replace(f"\x00CODE{index}\x00", value)
    return re.sub(r"\[S\d+\]", "", text).strip()


def validate_slide_markdown(text: str, min_pages: int = 6, max_pages: int = 25) -> list[Slide]:
    slides = split_slides(text)
    model_pages = len(slides) - sum(_is_insertion_point(page) for page in _raw_deck(text).pages)
    if not min_pages <= model_pages <= max_pages:
        raise ValueError(f"课件页数应在 {min_pages} 到 {max_pages} 页")
    for slide in slides:
        body = "\n".join(segment.markdown for segment in slide.segments)
        _validate_fences(body)
    return slides


def _validate_fences(markdown: str) -> None:
    fence: str | None = None
    for line in markdown.splitlines():
        match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if not match:
            continue
        marker = match.group(1)
        if fence is None:
            fence = marker
        elif marker[0] == fence[0] and len(marker) >= len(fence):
            fence = None
    if fence is not None:
        raise ValueError("代码围栏没有闭合")


def _is_insertion_point(page: str) -> bool:
    return re.fullmatch(
        r"\s*<!--[ \t]*坑与经验[ \t]*-->\s*(?:<!--(?:(?!-->).)*-->\s*)?", page, re.S
    ) is not None


def escape_fact_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for old, new in (
        ("<!--", "&lt;!--"),
        ("-->", "--&gt;"),
        ("<v-clicks>", "&lt;v-clicks&gt;"),
        ("</v-clicks>", "&lt;/v-clicks&gt;"),
    ):
        text = text.replace(old, new)
    # Citation-looking literals must not forge a source line's provenance.
    text = re.sub(r"\[S(\d+)\]", r"&#91;S\1&#93;", text)
    return "\n".join(
        re.sub(r"^(\s*)-", r"\1\\-", line) if line.lstrip().startswith("---") else line
        for line in text.split("\n")
    )


def _entry_slide(entry: Pitfall | Experience) -> str:
    if isinstance(entry, Pitfall):
        kind = "pitfall"
        labels = {"symptom": "症状", "cause": "原因", "fix": "怎么避免"}
    else:
        kind = "experience"
        labels = {"advice": "建议", "applies_when": "适用条件"}
    body = "## " + escape_fact_text(entry.title)
    for field in FACTUAL_FIELDS[kind]:
        if field != "title":
            body += f"\n\n**{labels[field]}**：" + escape_fact_text(getattr(entry, field))
    return body


def _code_block(code: str) -> str:
    length = max([2, *(len(match.group()) for match in re.finditer(r"`+", code))]) + 1
    fence = "`" * length
    return f"{fence}python\n{code}\n{fence}"


def compose_from_knowledge(
    knowledge: Knowledge,
    node_title: str,
    node_goal: str,
    depth: str,
    evidence_map: dict[str, Any],
) -> str:
    rule = RULES[depth]
    pages = [
        f"# {escape_fact_text(node_title)}\n\n目标：{escape_fact_text(node_goal)}\n\n深度：{depth}",
        f"## 本节目标\n\n{escape_fact_text(node_goal)}",
    ]
    expectations: list[tuple[int, str, set[str]]] = []

    def append_fact(entry: Any, body: str) -> None:
        if any(eid not in evidence_map for eid in entry.evidence_ids):
            raise ValueError(f"知识点 {entry.id} 缺少证据来源")
        labels = {
            evidence_map[eid]["source_label"] for eid in entry.evidence_ids if eid in evidence_map
        }
        if not labels or any(not re.fullmatch(r"S[1-9]\d*", label) for label in labels):
            raise ValueError(f"知识点 {entry.id} 缺少证据来源")
        source_line = "来源 " + " ".join(
            f"[{label}]" for label in sorted(labels, key=lambda s: int(s[1:]))
        )
        pages.append(body + "\n\n" + source_line)
        expectations.append((len(pages) - 1, source_line, labels))

    for entry in knowledge.concepts:
        body = f"## {escape_fact_text(entry.title)}\n\n{escape_fact_text(entry.body)}"
        if depth != "了解":
            body += (
                f"\n\n前置：{escape_fact_text(entry.prerequisites)}"
                f"\n\n边界：{escape_fact_text(entry.boundaries)}"
            )
        append_fact(entry, body)
        if rule.pages_per_entry == 2:
            append_fact(
                entry,
                f"## {escape_fact_text(entry.title)}：取舍与内部"
                f"\n\n取舍：{escape_fact_text(entry.tradeoffs)}"
                f"\n\n内部：{escape_fact_text(entry.internals)}",
            )
    for practice in knowledge.practices:
        body = f"## {escape_fact_text(practice.title)}\n\n{escape_fact_text(practice.body)}"
        if practice.code:
            body += "\n\n" + _code_block(practice.code)
        if rule.pages_per_entry == 1 and depth != "了解":
            body += "\n\n验证：" + escape_fact_text(practice.verify)
        append_fact(practice, body)
        if rule.pages_per_entry == 2:
            append_fact(
                practice,
                f"## {escape_fact_text(practice.title)}：验证"
                f"\n\n{escape_fact_text(practice.verify)}",
            )
    insights: list[Pitfall | Experience] = [*knowledge.pitfalls, *knowledge.experiences]
    for insight in insights:
        append_fact(insight, _entry_slide(insight))
    pages.append(
        "## 本节要点\n\n"
        + "\n".join(
            "- " + escape_fact_text(entry.title)
            for entry in [*knowledge.concepts, *knowledge.practices]
        )
    )
    result = "\n\n---\n\n".join(pages)
    slides = validate_slide_markdown(result, min_pages=rule.pages[0], max_pages=rule.pages[1])
    expected = expected_pages(knowledge, depth)
    if len(slides) != expected or len(pages) != expected:
        raise ValueError("程序拼装页数与知识点不一致")
    raw_pages = _raw_deck(result).pages
    for index, line, labels in expectations:
        if not raw_pages[index].endswith(line) or set(re.findall(r"\[(S\d+)\]", line)) != labels:
            raise ValueError("程序拼装事实页来源与知识点不一致")
    return result
