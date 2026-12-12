import pytest

from app.schemas import Experience, Pitfall
from app.services.deck import (
    compose_slides,
    split_slides,
    validate_model_slides,
    validate_slide_markdown,
)


def _pages(count: int) -> str:
    return "\n\n---\n\n".join(f"## 页面 {index}" for index in range(count))


def test_compose_inserted_source_pages() -> None:
    text = "\n\n---\n\n".join(
        ["# 封面", "## 目标", "## 概念", "## 实践", "<!-- 坑与经验 -->", "## 小结"]
    )
    p = Pitfall(
        title="坑", symptom="症状", cause="原因", fix="避免", source_ids=["S1"], quote="abcdefgh"
    )
    e = Experience(
        title="经验", advice="建议", applies_when="条件", source_ids=["S1"], quote="abcdefgh"
    )
    result = compose_slides(text, [p], [e])
    assert "来源 [S1]" in result
    assert len(validate_slide_markdown(result)) == 7


def test_slide_page_limit() -> None:
    with pytest.raises(ValueError):
        validate_slide_markdown("# one", 6, 25)


def test_compose_replaces_insertion_point_and_removes_model_refs_and_html() -> None:
    text = "\n\n---\n\n".join(
        [
            "# 封面 [S1]",
            "## 目标 <script>alert(1)</script>",
            "## 概念 <!-- 中间注释 -->",
            "## 实践\n\n```python\nprint('[S1]')\n```",
            "<!-- 坑与经验 -->\n\n<!-- 模型插入点讲稿 -->",
            "## 小结",
            "<!-- 坑与经验 -->",
        ]
    )
    pitfall = Pitfall(
        title="经验性标题",
        symptom="可复现症状",
        cause="触发原因",
        fix="避免方法",
        talk="说明 -- 不插入注释文本",
        source_ids=["S1"],
        quote="abcdefgh",
    )
    result = compose_slides(text, [pitfall], [])
    assert "来源 [S1]" in result
    assert "模型插入点讲稿" not in result
    assert "<script>" not in result
    assert "<!-- 中间注释 -->" not in result
    assert "[S1]" not in result.split("来源 [S1]")[0]
    assert len(validate_slide_markdown(result)) == 6


def test_insertion_point_accepts_tight_marker_and_note_and_goes_before_summary() -> None:
    text = "\n\n---\n\n".join(
        [
            "## 封面",
            "## 目标",
            "## 概念",
            "## 实践",
            "## 演练",
            "<!--坑与经验-->\n\n<!--讲稿-->\n",
            "## 小结",
        ]
    )
    pitfall = Pitfall(
        title="可观察的问题",
        symptom="出现症状",
        cause="原因明确",
        fix="先做小范围验证",
        source_ids=["S1"],
        quote="abcdefgh",
    )

    slides = split_slides(compose_slides(text, [pitfall], []))
    assert len(slides) == 7
    assert slides[5].notes == ""
    assert "可观察的问题" in slides[5].segments[0].markdown
    assert "小结" in slides[6].segments[0].markdown


def test_marker_followed_by_page_content_is_not_an_insertion_point() -> None:
    text = _pages(6) + "\n\n---\n\n<!-- 坑与经验 -->\n\n这是一页正文"
    pitfall = Pitfall(
        title="正文之后",
        symptom="症状",
        cause="原因",
        fix="措施",
        source_ids=["S1"],
        quote="abcdefgh",
    )

    slides = split_slides(compose_slides(text, [pitfall], []))
    assert len(slides) == 8
    assert "这是一页正文" in slides[-2].segments[0].markdown
    assert "正文之后" in slides[-1].segments[0].markdown


def test_inserted_entry_sanitizes_multiline_html_comments_and_fake_references() -> None:
    text = _pages(6) + "\n\n---\n\n<!-- 坑与经验 -->"
    pitfall = Pitfall(
        title="标题 <!-- 注入 -->",
        symptom="症状一\n<script>alert(1)</script> [S9]",
        cause="原因",
        fix="修复",
        talk="讲稿 --> 外部文本 <!--",
        source_ids=["S1"],
        quote="abcdefgh",
    )

    result = compose_slides(text, [pitfall], [])
    slides = split_slides(result)
    generated = slides[-1]
    markdown = generated.segments[0].markdown
    assert len(slides) == 7
    assert markdown.count("## 标题") == 1
    assert "<script>" not in markdown
    assert "[S9]" not in markdown
    assert "来源 [S1]" in markdown
    assert generated.notes == "讲稿 外部文本"
    cited_pages = [
        slide
        for slide in slides
        if "[S" in "\n".join(segment.markdown for segment in slide.segments)
    ]
    assert cited_pages == [generated]


def test_model_slide_budget_is_reduced_by_generated_entry_pages() -> None:
    pitfalls = [
        Pitfall(title=f"坑 {index}", symptom="症状", cause="原因", fix="修复") for index in range(6)
    ]
    experiences = [
        Experience(title=f"经验 {index}", advice="建议", applies_when="条件") for index in range(6)
    ]
    with pytest.raises(ValueError, match="清理后课件页数"):
        validate_model_slides(_pages(14), pitfalls, experiences)


@pytest.mark.parametrize("page_count", [5, 26])
def test_model_slide_count_outside_allowed_range_is_rejected(page_count: int) -> None:
    with pytest.raises(ValueError, match="课件页数"):
        validate_model_slides(_pages(page_count), [], [])


def test_unclosed_code_fence_is_rejected() -> None:
    text = _pages(5) + "\n\n---\n\n## 页面 5\n\n```python\nprint('unfinished')"
    with pytest.raises(ValueError):
        validate_model_slides(text, [], [])
