"""Positive and negative tests for every Phase 5 explainable scam/risk rule."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from worker.fetcher import FetchError, FetchResult
from worker.risk import assess_risk


def _rdap_ok(age_days: int, now: datetime):
    reg_dt = (now - timedelta(days=age_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = json.dumps({"events": [{"eventAction": "registration", "eventDate": reg_dt}]})

    def _fetch(url: str) -> FetchResult:
        return FetchResult(
            final_url=url,
            http_status=200,
            content_type="application/rdap+json",
            text=payload,
            byte_length=len(payload),
        )

    return _fetch


def _rdap_fail(_url: str) -> FetchResult:
    raise FetchError("RDAP lookup failed")


def _assert_never_says_safe(level: str, reasons: list[str]) -> None:
    assert "safe" not in level.lower()
    for reason in reasons:
        assert "safe" not in reason.lower()


@pytest.mark.parametrize(
    "phishing_url",
    [
        "https://paypa1.com/account",
        "https://g00gle.com/account",
    ],
)
def test_lookalike_brand_domains_positive(phishing_url: str) -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    # Plain resemblance alone is 'caution'.
    res = assess_risk(target_url=phishing_url, rdap_fetch_fn=_rdap_fail, now=now)
    assert res.level == "caution"
    assert res.reasons
    _assert_never_says_safe(res.level, res.reasons)

    # Resemblance + another signal (e.g. very new domain or password field) is 'high'.
    res_high = assess_risk(target_url=phishing_url, rdap_fetch_fn=_rdap_ok(5, now), now=now)
    assert res_high.level == "high"
    _assert_never_says_safe(res_high.level, res_high.reasons)


@pytest.mark.parametrize(
    "high_brand_url",
    [
        "https://paypal.com.evil.example/signin",
        "https://accounts.google.com.phish.example/auth",
        "https://apple-verify-security.example/signin",
        "https://hdfcbank-kyc-update.example/verify",
        "https://paypal-login.example/home",
    ],
)
def test_brand_subdomain_or_lure_word_is_high_immediately(high_brand_url: str) -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    res = assess_risk(target_url=high_brand_url, rdap_fetch_fn=_rdap_ok(1000, now), now=now)
    assert res.level == "high", f"{high_brand_url} should be high: {res.reasons}"
    _assert_never_says_safe(res.level, res.reasons)


@pytest.mark.parametrize(
    "legit_url",
    [
        "https://www.paypal.com/signin",
        "https://accounts.google.com/ServiceLogin",
        "https://appleid.apple.com/auth/authorize",
        "https://www.hdfcbank.com/personal",
        "https://example.org/blog/post",
    ],
)
def test_lookalike_brand_domains_negative(legit_url: str) -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    res = assess_risk(target_url=legit_url, rdap_fetch_fn=_rdap_ok(1000, now), now=now)
    assert res.level == "low"
    _assert_never_says_safe(res.level, res.reasons)


def test_punycode_positive_and_negative() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    # Benign IDN punycode -> caution
    caution_res = assess_risk(
        target_url="https://xn--bcher-kva.example/shop",
        rdap_fetch_fn=_rdap_ok(500, now),
        now=now,
    )
    assert caution_res.level == "caution"
    assert any("punycode" in r.lower() for r in caution_res.reasons)
    _assert_never_says_safe(caution_res.level, caution_res.reasons)

    # Normal ASCII domain -> low
    ok_res = assess_risk(
        target_url="https://books.example/shop",
        rdap_fetch_fn=_rdap_ok(500, now),
        now=now,
    )
    assert ok_res.level == "low"


def test_raw_ip_positive_and_negative() -> None:
    ip_res = assess_risk(target_url="http://93.184.216.34/login", rdap_fetch_fn=_rdap_fail)
    assert ip_res.level == "high"
    assert any("raw ip" in r.lower() for r in ip_res.reasons)
    _assert_never_says_safe(ip_res.level, ip_res.reasons)

    domain_res = assess_risk(target_url="https://example.com/page", rdap_fetch_fn=_rdap_fail)
    assert domain_res.level == "low"


def test_rdap_very_new_domain_old_domain_and_failed_rdap_is_unknown_not_risk() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)

    # Very new domain (5 days old) -> high
    new_res = assess_risk(
        target_url="https://fresh-site.example/deal",
        rdap_fetch_fn=_rdap_ok(5, now),
        now=now,
    )
    assert new_res.level == "high"
    assert new_res.rdap_status == "ok"
    assert any("5 days ago" in r for r in new_res.reasons)

    # Recently registered (45 days old) -> caution
    recent_res = assess_risk(
        target_url="https://recent-site.example/deal",
        rdap_fetch_fn=_rdap_ok(45, now),
        now=now,
    )
    assert recent_res.level == "caution"
    assert recent_res.rdap_status == "ok"

    # Established domain (400 days old) -> low
    old_res = assess_risk(
        target_url="https://established.example/deal",
        rdap_fetch_fn=_rdap_ok(400, now),
        now=now,
    )
    assert old_res.level == "low"
    assert old_res.rdap_status == "ok"

    # Failed RDAP lookup -> rdap_status='unknown', adds ZERO risk!
    failed_res = assess_risk(
        target_url="https://rdap-down.example/deal",
        rdap_fetch_fn=_rdap_fail,
        now=now,
    )
    assert failed_res.rdap_status == "unknown"
    assert failed_res.level == "low"
    _assert_never_says_safe(failed_res.level, failed_res.reasons)


def test_long_redirect_chain_positive_and_negative() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)

    long_res = assess_risk(
        target_url="https://start.example/a",
        final_url="https://dest.example/b",
        redirect_count=4,
        rdap_fetch_fn=_rdap_ok(500, now),
        now=now,
    )
    assert long_res.level == "caution"
    assert any("redirected 4 times" in r.lower() for r in long_res.reasons)

    short_res = assess_risk(
        target_url="https://start.example/a",
        final_url="https://dest.example/b",
        redirect_count=1,
        rdap_fetch_fn=_rdap_ok(500, now),
        now=now,
    )
    assert short_res.level == "low"


def test_password_fields_phishing_vs_well_known_legitimate_login_pages() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    login_html = (
        "<html><head><title>Sign in</title></head><body>"
        '<form action="/auth" method="post">'
        '<input type="email" name="u"><input type="password" name="p">'
        "</form></body></html>"
    )

    # Well-known legitimate login pages must NOT be marked high (remain low).
    for legit_login in (
        "https://accounts.google.com/signin",
        "https://github.com/login",
        "https://login.microsoftonline.com/common/oauth2",
        "https://appleid.apple.com/sign-in",
        "https://www.paypal.com/signin",
    ):
        res = assess_risk(
            target_url=legit_login,
            final_url=legit_login,
            html_text=login_html,
            page_title="Sign in",
            rdap_fetch_fn=_rdap_ok(2000, now),
            now=now,
        )
        assert res.level == "low", (
            f"Legitimate login {legit_login} flagged as {res.level}: {res.reasons}"
        )

    # Password field on an unrelated domain referencing PayPal -> high!
    phish_html = (
        "<html><head><title>Sign in to PayPal</title></head><body>"
        '<form action="/steal" method="post">'
        '<input type="password" name="pwd"></form></body></html>'
    )
    phish_res = assess_risk(
        target_url="https://unrelated-portal.example/auth",
        html_text=phish_html,
        page_title="Sign in to PayPal",
        rdap_fetch_fn=_rdap_ok(500, now),
        now=now,
    )
    assert phish_res.level == "high"
    assert any("paypal" in r.lower() for r in phish_res.reasons)

    # Cross-domain password form submission -> high!
    cross_html = (
        "<html><body><form action='https://harvester.example/collect' method='post'>"
        "<input type='password' name='p'></form></body></html>"
    )
    cross_res = assess_risk(
        target_url="https://accounts.google.com/fake-embed",
        html_text=cross_html,
        rdap_fetch_fn=_rdap_ok(2000, now),
        now=now,
    )
    assert cross_res.level == "high"
    assert any("different domain" in r.lower() for r in cross_res.reasons)


@pytest.mark.parametrize(
    "benign_url",
    [
        "https://apply.com/jobs",
        "https://pineapple.com/store",
        "https://snapple.com/drinks",
        "https://applebees.com/menu",
        "https://amazon.de/dp/B0001",
        "https://google.fr/search?q=test",
    ],
)
def test_brand_false_positives_are_never_high(benign_url: str) -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    res = assess_risk(target_url=benign_url, rdap_fetch_fn=_rdap_ok(1000, now), now=now)
    assert res.level != "high", f"{benign_url} should not be high: {res.reasons}"
    _assert_never_says_safe(res.level, res.reasons)


def test_brand_resemblance_alone_is_caution_and_escalates_only_with_second_signal() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    # Resemblance alone -> caution, NOT high.
    alone = assess_risk(
        target_url="https://paypa1.com/account",
        rdap_fetch_fn=_rdap_ok(1000, now),
        now=now,
    )
    assert alone.level == "caution"

    # Resemblance + very new domain -> high.
    with_new = assess_risk(
        target_url="https://paypa1.com/account",
        rdap_fetch_fn=_rdap_ok(5, now),
        now=now,
    )
    assert with_new.level == "high"

    # Resemblance + password field -> high.
    with_pw = assess_risk(
        target_url="https://paypa1.com/account",
        html_text='<html><body><form><input type="password"></form></body></html>',
        rdap_fetch_fn=_rdap_ok(1000, now),
        now=now,
    )
    assert with_pw.level == "high"
