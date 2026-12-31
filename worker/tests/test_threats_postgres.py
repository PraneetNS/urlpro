"""Threat feeds and open-redirect blocking against a real PostgreSQL."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker.fetcher import FetchError, FetchResult
from worker.queue import claim_next_job, process_job
from worker.risk import RiskAssessment
from worker.threats import (
    host_key,
    is_open_redirect,
    parse_feed,
    parse_feeds_setting,
    threat_keys,
    update_due_feeds,
    url_key,
)

T0 = datetime(2027, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
FEEDS = {"demo": "https://feeds.example/list.txt"}


@pytest.fixture
def engine() -> Engine:
    db_url = os.environ.get("DATABASE_URL")
    assert db_url, "DATABASE_URL must be set for the threat feed tests"
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE users, links, threat_feeds RESTART IDENTITY CASCADE"))
    yield engine
    engine.dispose()


def _add_link(engine: Engine, code: str, url: str, **extra: object) -> int:
    values = {"parent_id": None, "threat_exempt": False, "status": "active", **extra}
    with engine.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO links (code, target_url, owner_token_hash, parent_id, threat_exempt, "
                "status) VALUES (:code, :url, 'h', :parent_id, :threat_exempt, :status) "
                "RETURNING id"
            ),
            {"code": code, "url": url, **values},
        ).scalar_one()


def _feed(body: str):
    def fetch(url: str) -> FetchResult:
        assert url == FEEDS["demo"]
        return FetchResult(url, 200, "text/plain", body, len(body))

    return fetch


def _update(engine: Engine, body, now: datetime = T0) -> tuple[list[int], list[str]]:
    fetch = body if callable(body) else _feed(body)
    return update_due_feeds(engine, FEEDS, interval=HOUR, now=now, fetch_fn=fetch)


def _statuses(engine: Engine) -> dict[str, str]:
    with engine.connect() as conn:
        return dict(conn.execute(text("SELECT code, status FROM links")).all())


def _state(engine: Engine) -> tuple[int, str | None, datetime | None]:
    with engine.connect() as conn:
        entries = conn.execute(text("SELECT count(*) FROM threat_entries")).scalar_one()
        feed = conn.execute(text("SELECT last_error, last_success_at FROM threat_feeds")).one()
    return entries, feed.last_error, feed.last_success_at


def test_keys_match_the_api() -> None:
    # The same values are checked in api/tests/test_threats_and_pages.py.
    assert url_key("HTTPS://Evil.example:443/a?b=1#frag") == url_key("http://evil.example/a?b=1")
    assert url_key("http://evil.example/a?b=1") == (
        "e6f66d6b0cd172b1f4cbc9e169862965563abb12eacf97eeb89b3d91aa8fef84"
    )
    assert host_key("Evil.Example.") == (
        "06336f2ffbcf40e5c3b1fc216f682a9b9e70edeae352fc37a35658a1f2a7a979"
    )
    assert host_key("example.co") in threat_keys("https://a.b.example.co/x")
    assert host_key("co") not in threat_keys("https://a.b.example.co/x")


def test_feed_formats() -> None:
    body = """# comment
http://evil.example/login?x=1#frag
https://other.example
bad.example  # trailing note
0.0.0.0 hosts.example
127.0.0.1 localhost

not a host
<html>
"""
    assert parse_feed(body) == {
        url_key("http://evil.example/login?x=1"),
        url_key("https://other.example/"),
        host_key("bad.example"),
        host_key("hosts.example"),
    }


@pytest.mark.parametrize("value", ["demo", "demo=http://x.example/", "De mo=https://x.example/"])
def test_bad_feed_settings_stop_the_worker(value: str) -> None:
    with pytest.raises(ValueError, match="THREAT_FEEDS"):
        parse_feeds_setting(value)


def test_import_blocks_existing_links_and_leaves_the_rest(engine: Engine) -> None:
    _add_link(engine, "byurl", "https://ok.example/bad-page")
    _add_link(engine, "sibling", "https://ok.example/good-page")
    _add_link(engine, "byhost", "https://www.evil.example/anything")
    _add_link(engine, "lookal", "https://notevil.example/")
    _add_link(engine, "exempt", "https://evil.example/cleared", threat_exempt=True)
    parent = _add_link(engine, "parent", "https://fine.example/")
    _add_link(engine, "~child", "https://evil.example/ios", parent_id=parent)
    moved = _add_link(engine, "moved", "https://short.example/x")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO snapshots (link_id, http_status, final_url) "
                "VALUES (:id, 200, 'https://evil.example/landing')"
            ),
            {"id": moved},
        )

    blocked, errors = _update(engine, "http://ok.example/bad-page\nevil.example\n")
    assert errors == []
    assert len(blocked) == 4
    assert _statuses(engine) == {
        "byurl": "blocked",
        "sibling": "active",
        "byhost": "blocked",
        "lookal": "active",
        "exempt": "active",
        # Only the bad route of this link is blocked.
        "parent": "active",
        "~child": "blocked",
        "moved": "blocked",
    }
    with engine.connect() as conn:
        reasons = conn.execute(text("SELECT DISTINCT reasons->>0 FROM risk_checks")).scalars().all()
    assert reasons == ["The destination is on the 'demo' threat list."]


@pytest.mark.parametrize(
    "broken",
    [
        FetchError("connection refused"),
        "",
        "<html><body>Service unavailable</body></html>",
        "only-one.example",
    ],
)
def test_failed_update_keeps_the_last_good_copy(engine: Engine, broken) -> None:
    good = "\n".join(f"bad{i}.example" for i in range(20))
    _update(engine, good)
    before = _state(engine)
    assert before == (20, None, T0)

    def failing(_url: str) -> FetchResult:
        raise broken

    later = T0 + 2 * HOUR
    body = failing if isinstance(broken, Exception) else broken
    blocked, errors = _update(engine, body, now=later)
    assert blocked == []
    assert len(errors) == 1
    entries, error, last_success = _state(engine)
    assert (entries, last_success) == (20, T0)
    assert error
    # The kept copy still works, and the next good download replaces it.
    _add_link(engine, "still", "https://bad3.example/")
    blocked, errors = _update(engine, good + "\nnew.example", now=later + 2 * HOUR)
    assert (len(blocked), errors) == (1, [])
    assert _state(engine) == (21, None, later + 2 * HOUR)


def test_feeds_follow_their_schedule_and_configuration(engine: Engine) -> None:
    calls = []

    def fetch(url: str) -> FetchResult:
        calls.append(url)
        return _feed("bad.example")(url)

    for minutes in (0, 30, 59, 61):
        _update(engine, fetch, now=T0 + timedelta(minutes=minutes))
    assert len(calls) == 2
    # Removing a feed from the settings removes its entries.
    update_due_feeds(engine, {}, interval=HOUR, now=T0)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM threat_entries")).scalar_one() == 0


def test_blocking_tells_the_owner(engine: Engine) -> None:
    link_id = _add_link(engine, "mine", "https://evil.example/")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (email, password_hash) VALUES ('a@b.example', 'x')"))
        conn.execute(text("UPDATE links SET owner_id = 1 WHERE id = :id"), {"id": link_id})
        conn.execute(
            text(
                "INSERT INTO webhooks (user_id, url, secret, events) "
                "VALUES (1, 'https://h.example/', 's', CAST(:e AS jsonb))"
            ),
            {"e": json.dumps(["link.flagged"])},
        )
    _update(engine, "evil.example")
    _update(engine, "evil.example", now=T0 + 2 * HOUR)
    with engine.connect() as conn:
        payloads = conn.execute(text("SELECT payload FROM deliveries")).scalars().all()
    assert [(p["code"], p["level"]) for p in payloads] == [("mine", "blocked")]


@pytest.mark.parametrize(
    ("target", "final", "expected"),
    [
        ("https://a.example/go?u=https://evil.test/x", "https://evil.test/x", True),
        ("https://a.example/go?u=//evil.test/x", "https://www.evil.test/", True),
        # An ordinary redirect that its own address did not ask for.
        ("https://a.example/old", "https://b.test/new", False),
        ("https://a.example/share?u=https://evil.test/", "https://a.example/share", False),
        ("https://login.a.example/?next=https://app.a.example/", "https://app.a.example/", False),
    ],
)
def test_open_redirect_detection(target: str, final: str, expected: bool) -> None:
    assert is_open_redirect(target, final) is expected


@pytest.mark.parametrize("job_type", ["initial_snapshot", "recheck"])
@pytest.mark.parametrize("exempt", [False, True])
@pytest.mark.parametrize(
    ("target", "chain", "reason"),
    [
        ("https://a.example/go?u=https://b.test/", ["https://b.test/"], "open redirect"),
        ("https://a.example/", ["https://evil.example/hop", "https://b.test/"], "'demo'"),
    ],
)
def test_check_blocks_links_by_where_they_lead(
    engine: Engine, job_type: str, exempt: bool, target: str, chain: list[str], reason: str
) -> None:
    _update(engine, "evil.example")
    link_id = _add_link(engine, "leads", target, threat_exempt=exempt)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO jobs (type, link_id, status, run_at) "
                "VALUES (:type, :id, 'pending', :now)"
            ),
            {"type": job_type, "id": link_id, "now": T0},
        )
    html = "<html><head><title>T</title></head><body><p>Some readable text here.</p></body></html>"
    job = claim_next_job(engine, now=T0)
    assert job is not None
    outcome = process_job(
        engine,
        job,
        fetch_fn=lambda _url: FetchResult(
            chain[-1], 200, "text/html", html, len(html), len(chain), (target, *chain)
        ),
        robots_fn=lambda _u: "allow",
        risk_fn=lambda **_k: RiskAssessment(level="low", reasons=[], rdap_status="ok"),
        now=T0,
    )
    with engine.connect() as conn:
        status = conn.execute(text("SELECT status FROM links")).scalar_one()
        reasons = str(conn.execute(text("SELECT reasons FROM risk_checks")).scalars().all())
        snapshots = conn.execute(text("SELECT count(*) FROM snapshots")).scalar_one()
    if exempt:
        assert (outcome, status, snapshots) == ("completed", "active", 1)
    else:
        assert (outcome, status, snapshots) == ("blocked", "blocked", 0)
        assert reason in reasons
