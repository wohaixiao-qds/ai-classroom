import pytest

from app.search import check_url


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://127.0.0.1/admin",
        "http://10.0.0.1/",
        "http://169.254.1.1/",
        "http://224.0.0.1/",
        "http://192.0.2.1/",
    ],
)
def test_non_public_or_unsupported_urls_are_rejected(url: str) -> None:
    with pytest.raises(ValueError):
        check_url(url)


def test_hostname_with_any_private_dns_answer_is_rejected() -> None:
    with pytest.raises(ValueError, match="公网"):
        check_url("https://example.test/page", lambda _: ["8.8.8.8", "10.0.0.5"])


def test_hostname_with_all_public_dns_answers_is_allowed() -> None:
    check_url("https://example.test/page", lambda _: ["8.8.8.8", "2606:4700:4700::1111"])
