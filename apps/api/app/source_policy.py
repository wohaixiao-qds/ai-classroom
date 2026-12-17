from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

TIER_A_DOMAINS = (
    "docs.python.org",
    "developer.mozilla.org",
    "nodejs.org",
    "react.dev",
    "vuejs.org",
    "go.dev",
    "pkg.go.dev",
    "doc.rust-lang.org",
    "kubernetes.io",
    "docs.docker.com",
    "postgresql.org",
    "sqlite.org",
    "redis.io",
    "fastapi.tiangolo.com",
    "docs.pydantic.dev",
    "git-scm.com",
    "learn.microsoft.com",
    "docs.aws.amazon.com",
    "cloud.google.com",
)
TIER_B_DOMAINS = (
    "github.com",
    "stackoverflow.com",
    "martinfowler.com",
    "12factor.net",
    "web.dev",
    "css-tricks.com",
    "smashingmagazine.com",
    "infoq.com",
    "thoughtworks.com",
    "arxiv.org",
)


def host_for_url(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.").rstrip(".")
    except ValueError:
        return ""


def tier_for_url(url: str) -> str:
    host = host_for_url(url)
    for tier, domains in (("A", TIER_A_DOMAINS), ("B", TIER_B_DOMAINS)):
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return tier
    return "C"


def parse_published_at(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
    except (ValueError, TypeError):
        return None


def is_fresh(value: str | None, today: date | None = None) -> bool:
    today = today or datetime.now(UTC).date()
    published = parse_published_at(value)
    return published is not None and today - timedelta(days=730) <= published <= today + timedelta(
        days=1
    )


def source_eligible(source: dict[str, Any], today: date | None = None) -> tuple[bool, str]:
    if source.get("status") != "ok":
        return False, str(source.get("detail") or "正文未获取")
    if len(str(source.get("text", "")).strip()) < 300:
        return False, "正文不足 300 字"
    if tier_for_url(str(source.get("url", ""))) != "A" and not is_fresh(
        source.get("published_at"), today
    ):
        return False, "来源时效不符合：需要 24 个月内的发布日期"
    return True, ""


def source_capacity_full(sources: list[dict[str, Any]]) -> bool:
    return sum(
        bool(source.get("label")) and source_eligible(source)[0] for source in sources
    ) >= 6
