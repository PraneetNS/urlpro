"""Tests for Phase 3 change detection fixtures, embedding ranking, schedule, and robots.txt."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.fixtures_change_detection import FIXTURES, ChangeFixture
from tests.fixtures_real_world import REAL_WORLD_FIXTURES
from worker.diff import NOTICE_WORTHY_KINDS, detect_changes
from worker.extractor import extract_content
from worker.fetcher import FetchError, FetchResult, FetchStatusError
from worker.robots import check_robots_txt
from worker.schedule import compute_next_check_at, should_mark_dead


def _offline_hash_embed(texts: list[str]) -> list[list[float]]:
    """Deterministic offline bag-of-trigrams embedding for unit tests (zero internet)."""
    dim = 64
    vectors: list[list[float]] = []
    for text in texts:
        vec = [0.0] * dim
        lower = text.lower()
        for idx in range(max(1, len(lower) - 2)):
            tri = lower[idx : idx + 3]
            bucket = sum(ord(ch) * (i + 1) for i, ch in enumerate(tri)) % dim
            vec[bucket] += 1.0
        vectors.append(vec)
    return vectors


def test_fixture_suite_has_at_least_30_pairs() -> None:
    assert len(FIXTURES) >= 30
    assert len(REAL_WORLD_FIXTURES) >= 20


@pytest.mark.parametrize("fixture", REAL_WORLD_FIXTURES, ids=lambda f: f.name)
def test_real_world_fixture_through_real_extractor(fixture: ChangeFixture) -> None:
    before_page = extract_content(fixture.before_html, "text/html")
    after_page = extract_content(fixture.after_html, "text/html")

    changes = detect_changes(
        before_page.title,
        before_page.paragraphs,
        after_page.title,
        after_page.paragraphs,
        embed_fn=_offline_hash_embed,
    )

    if fixture.expect_flagged:
        assert changes, f"False negative on {fixture.name} ({fixture.category})"
        found_kinds = {c.kind for c in changes}
        allowed_kinds = (
            fixture.expected_kinds | {"price", "percentage", "duration", "number"}
            if fixture.category == "price"
            else fixture.expected_kinds
        )
        assert found_kinds & allowed_kinds, (
            f"Fixture {fixture.name}: expected one of {allowed_kinds}, got {found_kinds}"
        )
        if fixture.category in {"price", "date", "negation", "obligation"}:
            assert any(c.importance == "high" for c in changes), (
                f"Fixture {fixture.name} ({fixture.category}) must be marked high importance"
            )
    else:
        assert changes == [], f"False positive on noise fixture {fixture.name}: {changes}"


def test_number_words_and_obligation_words_are_high_importance() -> None:
    num_word_changes = detect_changes(
        "Policy",
        ["Returns are accepted within thirty days of purchase."],
        "Policy",
        ["Returns are accepted within seven days of purchase."],
        embed_fn=_offline_hash_embed,
    )
    assert len(num_word_changes) == 1
    assert num_word_changes[0].kind == "duration"
    assert num_word_changes[0].importance == "high"
    assert num_word_changes[0].kind in NOTICE_WORTHY_KINDS

    obligation_changes = detect_changes(
        "Terms",
        ["The provider shall notify users before terminating accounts."],
        "Terms",
        ["The provider may notify users before terminating accounts."],
        embed_fn=_offline_hash_embed,
    )
    assert len(obligation_changes) == 1
    assert obligation_changes[0].importance == "high"
    assert obligation_changes[0].kind in NOTICE_WORTHY_KINDS


def test_availability_and_notice_rule_distinction_from_bare_numbers() -> None:
    avail = detect_changes(
        "Store",
        ["Item status: In stock and ships immediately."],
        "Store",
        ["Item status: Out of stock and ships immediately."],
        embed_fn=_offline_hash_embed,
    )
    assert len(avail) == 1
    assert avail[0].kind == "availability"
    assert avail[0].importance == "high"
    assert avail[0].kind in NOTICE_WORTHY_KINDS

    bare_num = detect_changes(
        "Docs",
        ["See Section 4 for diagram examples."],
        "Docs",
        ["See Section 5 for diagram examples."],
        embed_fn=_offline_hash_embed,
    )
    assert len(bare_num) == 1
    assert bare_num[0].kind == "number"
    assert bare_num[0].kind not in NOTICE_WORTHY_KINDS


def test_excerpts_capped_at_200_chars_with_changed_words_visible() -> None:
    prefix = "This is a long introductory legal paragraph explaining general platform terms. " * 6
    before = f"{prefix}Annual renewal fee is ₹49,999 per seat under standard enterprise terms."
    after = f"{prefix}Annual renewal fee is ₹69,999 per seat under standard enterprise terms."
    assert len(before) > 500

    changes = detect_changes("Terms", [before], "Terms", [after], embed_fn=_offline_hash_embed)
    assert len(changes) == 1
    assert changes[0].before_excerpt is not None
    assert changes[0].after_excerpt is not None
    assert len(changes[0].before_excerpt) <= 200
    assert len(changes[0].after_excerpt) <= 200
    assert "49,999" in changes[0].before_excerpt
    assert "69,999" in changes[0].after_excerpt


def test_price_roles_kept_and_equal_values_not_deduplicated() -> None:
    before_html = (
        "<html><head><title>Laptop</title></head><body>"
        "<main><article><p>Fast laptop with crisp display and long battery life.</p></article>"
        "<aside><div class='current-price'>₹49,999</div>"
        "<div class='list-price'><s>₹59,999</s></div></aside></main></body></html>"
    )
    after_html = (
        "<html><head><title>Laptop</title></head><body>"
        "<main><article><p>Fast laptop with crisp display and long battery life.</p></article>"
        "<aside><div class='current-price'>₹59,999</div>"
        "<div class='list-price'><s>₹59,999</s></div></aside></main></body></html>"
    )
    before_page = extract_content(before_html, "text/html")
    after_page = extract_content(after_html, "text/html")
    changes = detect_changes(
        before_page.title,
        before_page.paragraphs,
        after_page.title,
        after_page.paragraphs,
        embed_fn=_offline_hash_embed,
    )
    assert len(changes) == 1
    assert changes[0].kind == "price"
    assert changes[0].importance == "high"
    assert changes[0].before_excerpt and "49,999" in changes[0].before_excerpt
    assert changes[0].after_excerpt and "59,999" in changes[0].after_excerpt


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda f: f.name)
def test_change_detection_fixture_through_real_extractor(fixture: ChangeFixture) -> None:
    before_page = extract_content(fixture.before_html, "text/html")
    after_page = extract_content(fixture.after_html, "text/html")

    changes = detect_changes(
        before_page.title,
        before_page.paragraphs,
        after_page.title,
        after_page.paragraphs,
        embed_fn=_offline_hash_embed,
    )

    if fixture.expect_flagged:
        assert changes, f"False negative on {fixture.name} ({fixture.category})"
        found_kinds = {c.kind for c in changes}
        allowed_kinds = (
            fixture.expected_kinds | {"price", "percentage", "duration", "number"}
            if fixture.category == "price"
            else fixture.expected_kinds
        )
        assert found_kinds & allowed_kinds, (
            f"Fixture {fixture.name}: expected one of {allowed_kinds}, got {found_kinds}"
        )
        if fixture.category in {"price", "date", "negation"}:
            assert any(c.importance == "high" for c in changes), (
                f"Fixture {fixture.name} ({fixture.category}) must be marked high importance"
            )
    else:
        assert changes == [], f"False positive on noise fixture {fixture.name}: {changes}"


def test_high_embedding_similarity_never_dismisses_an_edit() -> None:
    # Even if embeddings return identical vectors (similarity = 1.0), an edit is NEVER dismissed.
    def _identical_embed(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]

    changes = detect_changes(
        "Policy",
        ["Users are eligible for priority assistance."],
        "Policy",
        ["Users are eligible for standard assistance."],
        embed_fn=_identical_embed,
    )
    assert len(changes) == 1
    assert changes[0].kind == "edited"
    assert changes[0].importance == "low"

    # And a negation edit is ALWAYS high importance even if embeddings are identical.
    neg_changes = detect_changes(
        "Policy",
        ["Users are eligible for priority assistance."],
        "Policy",
        ["Users are not eligible for priority assistance."],
        embed_fn=_identical_embed,
    )
    assert len(neg_changes) == 1
    assert neg_changes[0].kind == "negation"
    assert neg_changes[0].importance == "high"


def test_check_schedule_with_fake_clock() -> None:
    created = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)

    # Initial -> 1 hour
    assert compute_next_check_at(created, created) == created + timedelta(hours=1)
    # At 1 hour -> 6 hours
    assert compute_next_check_at(created, created + timedelta(hours=1)) == created + timedelta(
        hours=6
    )
    # At 6 hours -> 24 hours
    assert compute_next_check_at(created, created + timedelta(hours=6)) == created + timedelta(
        hours=24
    )
    # At 24 hours (day 1) through day 29 -> daily (+24h)
    day_1 = created + timedelta(hours=24)
    assert compute_next_check_at(created, day_1) == day_1 + timedelta(hours=24)
    day_29 = created + timedelta(days=29)
    assert compute_next_check_at(created, day_29) == day_29 + timedelta(hours=24)
    # At day 30 and beyond -> weekly (+7 days)
    day_30 = created + timedelta(days=30)
    assert compute_next_check_at(created, day_30) == day_30 + timedelta(days=7)


def test_should_mark_dead_requires_three_failures_over_24_hours() -> None:
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)

    # 3 failures within 2 hours -> NOT dead
    assert should_mark_dead(3, t0, t0 + timedelta(hours=2)) is False
    # 2 failures over 30 hours -> NOT dead
    assert should_mark_dead(2, t0, t0 + timedelta(hours=30)) is False
    # 3 failures spread over exactly 24 hours -> DEAD
    assert should_mark_dead(3, t0, t0 + timedelta(hours=24)) is True


def test_robots_txt_allow_disallow_4xx_and_5xx() -> None:
    seen_urls: list[str] = []

    def _allow_fetch(url: str) -> FetchResult:
        seen_urls.append(url)
        return FetchResult(
            final_url=url,
            http_status=200,
            content_type="text/plain",
            text="User-agent: *\nDisallow: /private/\n",
            byte_length=35,
        )

    assert check_robots_txt("https://site.example/public/page", fetch_fn=_allow_fetch) == "allow"
    assert seen_urls[-1] == "https://site.example/robots.txt"
    assert (
        check_robots_txt("https://site.example/private/secret", fetch_fn=_allow_fetch) == "disallow"
    )

    # 4xx means allowed
    def _404_fetch(_url: str) -> FetchResult:
        raise FetchStatusError(404)

    assert check_robots_txt("https://site.example/any", fetch_fn=_404_fetch) == "allow"

    # 5xx or fetch error means skip this round
    def _503_fetch(_url: str) -> FetchResult:
        raise FetchStatusError(503)

    assert check_robots_txt("https://site.example/any", fetch_fn=_503_fetch) == "skip_round"

    def _net_err(_url: str) -> FetchResult:
        raise FetchError("timeout")

    assert check_robots_txt("https://site.example/any", fetch_fn=_net_err) == "skip_round"


@pytest.mark.parametrize(
    "added_clause",
    [
        "A $15 monthly maintenance charge now applies to all accounts.",
        "A late cancellation fee applies to bookings cancelled within 24 hours.",
        "This promotional offer expires on 2026-09-01.",
        "Refunds are no longer available after download.",
        "Customers must verify their identity before requesting a payout.",
    ],
)
def test_added_clauses_with_price_fee_date_negation_or_obligation_are_notice_worthy(
    added_clause: str,
) -> None:
    changes = detect_changes(
        "Terms",
        ["Welcome to our service overview."],
        "Terms",
        ["Welcome to our service overview.", added_clause],
        embed_fn=_offline_hash_embed,
    )
    assert len(changes) == 1
    assert changes[0].kind == "added"
    assert changes[0].notice_worthy is True
    assert changes[0].importance == "high"


def test_benign_added_clause_is_not_notice_worthy() -> None:
    changes = detect_changes(
        "About",
        ["Welcome to our service overview."],
        "About",
        ["Welcome to our service overview.", "We love hearing feedback from our community."],
        embed_fn=_offline_hash_embed,
    )
    assert len(changes) == 1
    assert changes[0].kind == "added"
    assert changes[0].notice_worthy is False
