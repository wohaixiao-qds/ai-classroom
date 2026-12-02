"""Task-scoped source access for the normal tools; no alternate worker/runtime."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

from app.core.config import settings
from app.schemas.harness import HarnessExecutionPolicy, HarnessFixedSources

_SOURCES: ContextVar[list[dict[str, str]] | None] = ContextVar("harness_sources", default=None)


class FixedSourcesError(ValueError):
    """A bound source corpus cannot be verified; never fall back to live retrieval."""


def load_sources(policy: HarnessFixedSources) -> list[dict[str, str]]:
    root = settings.data_dir / "harness-inputs"
    path = root / policy.bundle_ref
    if root.is_symlink() or any(p.is_symlink() for p in (path, *path.parents) if p != root):
        raise FixedSourcesError("fixed_source_path_invalid")
    try:
        path.resolve().relative_to(root.resolve())
        with path.open("rb") as stream:
            raw = stream.read(2_000_001)
        if (len(raw) > 2_000_000
                or hashlib.sha256(raw).hexdigest() != policy.bundle_sha256):
            raise FixedSourcesError("fixed_source_bundle_hash_mismatch")
        corpus = json.loads(raw)
        if (not isinstance(corpus, dict) or set(corpus) != {"schema_version", "pages"}
                or type(corpus["schema_version"]) is not int or corpus["schema_version"] != 1
                or not isinstance(corpus["pages"], list) or not 1 <= len(corpus["pages"]) <= 100):
            raise FixedSourcesError("fixed_source_bundle_shape_invalid")
        pages: list[dict[str, str]] = []
        urls: set[str] = set()
        for page in corpus["pages"]:
            if (not isinstance(page, dict) or set(page) != {"url", "title", "text", "sha256"}
                    or any(not isinstance(v, str) or not v.strip() for v in page.values())):
                raise FixedSourcesError("fixed_source_page_shape_invalid")
            url = urlsplit(page["url"])
            if (url.scheme not in {"http", "https"} or not url.hostname
                    or url.username or url.password or url.fragment or page["url"] in urls
                    or hashlib.sha256(page["text"].encode()).hexdigest() != page["sha256"]):
                raise FixedSourcesError("fixed_source_page_identity_invalid")
            urls.add(page["url"])
            pages.append(dict(page))
        return pages
    except FixedSourcesError:
        raise
    except (OSError, UnicodeError, ValueError) as error:
        raise FixedSourcesError("fixed_source_bundle_unreadable") from error


def validate_execution_policy(value: Any) -> HarnessExecutionPolicy | None:
    if value is None:
        return None
    policy = HarnessExecutionPolicy.model_validate(value)
    if policy.sources is not None:
        load_sources(policy.sources)
    return policy


@contextmanager
def source_access(policy: HarnessExecutionPolicy | None) -> Iterator[None]:
    pages = load_sources(policy.sources) if policy and policy.sources else None
    token = _SOURCES.set(pages)
    try:
        yield
    finally:
        _SOURCES.reset(token)


def fixed_search() -> str | None:
    pages = _SOURCES.get()
    if pages is None:
        return None
    return "(任务固定来源目录；未联网检索，只能读取以下已冻结历史原文片段)\n" + "\n\n".join(
        f"[{index}] {page['title']}\n{page['url']}\nsha256:{page['sha256']}"
        for index, page in enumerate(pages, 1))


def fixed_fetch(url: str, *, full: bool, capture: dict[str, Any] | None) -> str | None:
    pages = _SOURCES.get()
    if pages is None:
        return None
    page = next((p for p in pages if p["url"] == url), None)
    if page is None:
        return "(抓取失败:task_source_not_allowed；该URL不在本任务冻结来源中，禁止联网补源)"
    if capture is not None:
        capture.update(provider="task_fixed_local", status="unknown",
                       reason="frozen_historical_fragment_not_full_or_current_page")
    body = page["text"] if full else page["text"][:8000]
    return f"[{page['title']} | {url}]\n{body}"
