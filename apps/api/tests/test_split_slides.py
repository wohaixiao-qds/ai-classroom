import json
from pathlib import Path

import pytest

from app.services.deck import split_slides

FIXTURES = Path(__file__).parent / "fixtures" / "slides"


@pytest.mark.parametrize("source", sorted(FIXTURES.glob("*.md")), ids=lambda path: path.stem)
def test_slide_input_matches_expected_json(source: Path) -> None:
    markdown = source.read_bytes().decode("utf-8")
    expected = json.loads(source.with_suffix(".json").read_text(encoding="utf-8"))
    actual = [slide.model_dump() for slide in split_slides(markdown)]
    assert actual == expected


def test_frontmatter_and_fenced_breaks() -> None:
    text = "---\ntitle: 示例\n---\n\n# 正文\n\n---\n\n```md\n---\n```\n\n<!-- 讲稿 -->"
    slides = split_slides(text)
    assert len(slides) == 2
    assert "title: 示例" not in slides[0].segments[0].markdown
    assert slides[-1].notes == "讲稿"


def test_reveals_and_crlf() -> None:
    slides = split_slides("# A\r\n\r\n<v-clicks>\r\n- one\r\n- two\r\n</v-clicks>")
    assert slides[0].segments[-1].reveal is True


def test_frontmatter_is_removed_before_pagelines_are_normalized() -> None:
    slides = split_slides("---\ntitle: 示例\n---\n\n---\n# 正文")
    assert len(slides) == 1
    assert slides[0].segments[0].markdown == "# 正文"


def test_unclosed_frontmatter_does_not_hide_body() -> None:
    slides = split_slides("---\ntitle: 没有结束\n# 正文\n这部分仍是正文")
    assert len(slides) == 1
    assert "title: 没有结束" in slides[0].segments[0].markdown
    assert "# 正文" in slides[0].segments[0].markdown


def test_unmatched_reveal_markers_are_ignored() -> None:
    opening = split_slides("<v-clicks>\n- one\n- two")[0]
    closing = split_slides("- one\n</v-clicks>\n- two")[0]
    assert len(opening.segments) == 1 and not opening.segments[0].reveal
    assert "- one\n- two" in opening.segments[0].markdown
    assert len(closing.segments) == 1 and not closing.segments[0].reveal
    assert "</v-clicks>" not in closing.segments[0].markdown


def test_reveal_markers_inside_code_fence_are_literal() -> None:
    slide = split_slides("```html\n<v-clicks>\n</v-clicks>\n```")[0]
    assert len(slide.segments) == 1
    assert slide.segments[0].reveal is False
    assert "<v-clicks>" in slide.segments[0].markdown
