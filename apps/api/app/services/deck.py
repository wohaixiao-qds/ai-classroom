import re
from dataclasses import dataclass

from app.schemas import Experience, Pitfall, Segment, Slide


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
        if "<!--" in line and "-->" not in line:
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


def _one_line(text: str) -> str:
    text = re.sub(r"\[S\d+\]", "", text)
    text = text.replace("<!--", "").replace("-->", "")
    text = re.sub(r"<[^>]*>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _entry_slide(entry: Pitfall | Experience) -> str:
    if isinstance(entry, Pitfall):
        rows = [("症状", entry.symptom), ("原因", entry.cause), ("怎么避免", entry.fix)]
    else:
        rows = [("建议", entry.advice), ("适用条件", entry.applies_when)]
    title = _one_line(entry.title)
    items = [f"- **{label}**：{_one_line(value)}" for label, value in rows]
    body = "## " + title + "\n\n" + "\n".join(items)
    ids = " ".join(f"[{source}]" for source in entry.source_ids if re.fullmatch(r"S\d+", source))
    if ids:
        body += f"\n\n来源 {ids}"
    talk = _one_line(entry.talk)
    if talk:
        body += "\n\n<!-- " + talk.replace("--", "-") + " -->"
    return body


def _clean_model_deck(
    model_text: str, pitfalls: list[Pitfall], experiences: list[Experience]
) -> tuple[RawDeck, int | None]:
    raw_deck = _raw_deck(model_text)
    titles = {_one_line(item.title) for item in pitfalls}
    titles.update(_one_line(item.title) for item in experiences)
    cleaned_pages: list[str] = []
    insertion_position: int | None = None
    for page in raw_deck.pages:
        if _is_insertion_point(page):
            if insertion_position is None:
                insertion_position = len(cleaned_pages)
            continue
        body, raw_notes = _split_notes(page)
        notes = _one_line(raw_notes) if raw_notes.strip() != "坑与经验" else ""
        clean = _clean(body)
        first_heading = next(
            (line.lstrip("# ").strip() for line in clean.splitlines() if line.strip()), ""
        )
        if first_heading in titles:
            continue
        if clean.strip():
            if notes:
                clean += "\n\n<!-- " + notes.replace("--", "-") + " -->"
            cleaned_pages.append(clean.strip())
    return RawDeck(pages=cleaned_pages, frontmatter=raw_deck.frontmatter), insertion_position


def validate_model_slides(
    model_text: str, pitfalls: list[Pitfall], experiences: list[Experience]
) -> None:
    deck, _ = _clean_model_deck(model_text, pitfalls, experiences)
    budget = 25 - len(pitfalls) - len(experiences)
    if not 6 <= len(deck.pages) <= budget:
        raise ValueError(f"清理后课件页数应在 6 到 {budget} 页")
    for page in deck.pages:
        _validate_fences(page)


def compose_slides(model_text: str, pitfalls: list[Pitfall], experiences: list[Experience]) -> str:
    raw_deck, insertion_position = _clean_model_deck(model_text, pitfalls, experiences)
    cleaned_pages = raw_deck.pages
    generated = [_entry_slide(entry) for entry in pitfalls]
    generated += [_entry_slide(entry) for entry in experiences]
    if generated:
        position = insertion_position if insertion_position is not None else len(cleaned_pages)
        cleaned_pages[position:position] = generated
    result = (raw_deck.frontmatter + "\n" if raw_deck.frontmatter else "") + "\n\n---\n\n".join(
        cleaned_pages
    )
    final_slides = validate_slide_markdown(result, min_pages=6, max_pages=25)
    markdown_pages = [
        "\n".join(segment.markdown for segment in slide.segments) for slide in final_slides
    ]
    source_page_indexes = [
        index
        for index, page in enumerate(markdown_pages)
        if re.search(r"\n来源 (?:\[S\d+\] ?)+$", page)
    ]
    valid_labels = {source for entry in pitfalls for source in entry.source_ids}
    valid_labels.update(source for entry in experiences for source in entry.source_ids)
    all_refs = re.findall(r"\[S\d+\]", "\n".join(markdown_pages))
    ref_page_indexes = [
        index for index, page in enumerate(markdown_pages) if re.search(r"\[S\d+\]", page)
    ]
    if (
        len(source_page_indexes) != len(generated)
        or ref_page_indexes != source_page_indexes
        or any(ref[1:-1] not in valid_labels for ref in all_refs)
    ):
        raise ValueError("最终课件中的坑与经验页数量不正确")
    for generated_page in generated:
        if cleaned_pages.count(generated_page) != 1:
            raise ValueError("最终课件中的每条坑与经验应恰好一页")
    return result
