from typing import Any

from app.search import extract_text


def test_extract_falls_back_to_html_text_when_markdown_is_too_short(monkeypatch: Any) -> None:
    calls: list[str] = []

    def extract(html: str, **kwargs: Any) -> str:
        calls.append("markdown")
        assert kwargs == {
            "output_format": "markdown",
            "include_comments": False,
            "fast": True,
            "url": "https://example.test",
        }
        return "short"

    def html2txt(html: str) -> str:
        calls.append("fallback")
        return "body " * 80

    monkeypatch.setattr("app.search.trafilatura.extract", extract)
    monkeypatch.setattr("app.search.trafilatura.html2txt", html2txt)
    page = extract_text("<html></html>", "https://example.test")
    assert page.status == "ok"
    assert len(page.text) <= 6000
    assert calls == ["markdown", "fallback"]


def test_extract_marks_short_pages() -> None:
    page = extract_text("<p>short</p>", "https://example.test")
    assert page.status == "too_short"
