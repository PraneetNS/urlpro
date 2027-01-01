"""Webhook delivery against a real PostgreSQL, with a simulated receiver."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from tests.test_analytics import _event
from worker.analytics import store_events
from worker.fetcher import FetchBlockedError, FetchError, post_json
from worker.queue import ClaimedJob, _insert_risk_check_in_tx, _record_scheduled_failure
from worker.risk import RiskAssessment
from worker.schedule import align_to_batch_window
from worker.webhooks import RETRY_DELAYS, deliver_next, queue_event

T0 = datetime(2027, 1, 1, tzinfo=UTC)
SECRET = "whsec_test"
ALL_EVENTS = ["link.click_milestone", "link.broken", "link.flagged"]


@pytest.fixture
def engine() -> Engine:
    db_url = os.environ.get("DATABASE_URL")
    assert db_url, "DATABASE_URL must be set for the webhook tests"
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE users, links RESTART IDENTITY CASCADE"))
        conn.execute(text("INSERT INTO users (email, password_hash) VALUES ('a@b.example', 'x')"))
        conn.execute(
            text(
                "INSERT INTO links (code, target_url, owner_token_hash, owner_id, parent_id) "
                "VALUES "
                "('hook001', 'https://example.com/', 'h', 1, NULL), "
                "('~child', 'https://example.com/ios', '', NULL, 1), "
                "('anon001', 'https://example.com/', 'h', NULL, NULL)"
            )
        )
    yield engine
    engine.dispose()


def _add_webhook(engine: Engine, events: list[str] = ALL_EVENTS) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO webhooks (user_id, url, secret, events) "
                "VALUES (1, 'https://hooks.example/in?token=abc', :s, CAST(:e AS jsonb))"
            ),
            {"s": SECRET, "e": json.dumps(events)},
        )


def _queue(engine: Engine, key: str = "k1", event: str = "link.broken", link_id: int = 1) -> None:
    with engine.begin() as conn:
        queue_event(conn, link_id=link_id, event=event, event_key=key, data={"n": 1})
        conn.execute(text("UPDATE deliveries SET next_attempt_at = :t"), {"t": T0})


def _deliveries(engine: Engine) -> list:
    with engine.connect() as conn:
        return list(conn.execute(text("SELECT * FROM deliveries ORDER BY id")))


def test_delivery_is_signed_and_marked_delivered(engine: Engine) -> None:
    _add_webhook(engine)
    _queue(engine)
    sent = []
    assert deliver_next(engine, post_fn=lambda *a: sent.append(a) or 204, now=T0) == "delivered"
    url, body, headers = sent[0]
    assert url == "https://hooks.example/in?token=abc"
    sig_parts = headers["ShortTrace-Signature"].split(",")
    timestamp, signature = (part.split("=")[1] for part in sig_parts)
    signed = f"{timestamp}.".encode() + body
    assert signature == hmac.new(SECRET.encode(), signed, hashlib.sha256).hexdigest()
    payload = json.loads(body)
    assert (payload["event"], payload["code"], payload["n"]) == ("link.broken", "hook001", 1)
    assert headers["ShortTrace-Delivery"] == str(payload["id"])
    assert deliver_next(engine, post_fn=lambda *_a: 200, now=T0 + timedelta(days=1)) is None


@pytest.mark.parametrize("failure", [500, 302, FetchError("connection refused")])
def test_failed_deliveries_are_retried_then_given_up(engine: Engine, failure) -> None:
    _add_webhook(engine)
    _queue(engine)
    ids = []

    def post(_url: str, _body: bytes, headers: dict[str, str]) -> int:
        ids.append(headers["ShortTrace-Delivery"])
        if isinstance(failure, Exception):
            raise failure
        return failure

    now = T0
    for delay in RETRY_DELAYS:
        assert deliver_next(engine, post_fn=post, now=now) == "pending"
        next_due = align_to_batch_window(now + delay)
        assert deliver_next(engine, post_fn=post, now=next_due - timedelta(seconds=1)) is None
        now = next_due
    assert deliver_next(engine, post_fn=post, now=now) == "failed"
    assert deliver_next(engine, post_fn=post, now=now + timedelta(days=9)) is None
    assert ids == ["1"] * 6
    assert _deliveries(engine)[0].last_error


def test_retry_can_succeed(engine: Engine) -> None:
    _add_webhook(engine)
    _queue(engine)
    deliver_next(engine, post_fn=lambda *_a: 503, now=T0)
    later = align_to_batch_window(T0 + RETRY_DELAYS[0])
    assert deliver_next(engine, post_fn=lambda *_a: 200, now=later) == "delivered"
    row = _deliveries(engine)[0]
    assert (row.attempts, row.response_status, row.last_error) == (2, 200, None)


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "fd00::1", "100.64.0.1"],
)
def test_private_addresses_are_refused_without_retry(engine: Engine, address: str) -> None:
    _add_webhook(engine)
    _queue(engine)

    def never_connect() -> httpx.AsyncBaseTransport:
        raise AssertionError("must not connect")

    def post(url: str, body: bytes, headers: dict[str, str]) -> int:
        return post_json(
            url,
            body,
            headers,
            # One public answer next to a private one must not help.
            resolver=lambda _h, _p: ["93.184.215.14", address],
            transport_factory=never_connect,
        )

    assert deliver_next(engine, post_fn=post, now=T0) == "failed"
    assert "non-public" in _deliveries(engine)[0].last_error


@pytest.mark.parametrize(
    "url", ["http://hooks.example/", "https://hooks.example:8443/", "https://localhost/"]
)
def test_post_json_refuses_unsafe_urls(url: str) -> None:
    with pytest.raises(FetchBlockedError):
        post_json(url, b"{}", {}, resolver=lambda _h, _p: ["93.184.215.14"])


def test_post_json_connects_to_the_checked_address_and_ignores_redirects() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"location": "http://127.0.0.1/"})

    status = post_json(
        "https://hooks.example/in",
        b'{"a":1}',
        {"ShortTrace-Event": "ping"},
        resolver=lambda _h, _p: ["93.184.215.14"],
        transport_factory=lambda: httpx.MockTransport(handler),
    )
    assert status == 302
    assert len(seen) == 1
    assert seen[0].url.host == "93.184.215.14"
    assert seen[0].headers["host"] == "hooks.example"
    assert seen[0].method == "POST"


def test_two_senders_never_send_the_same_delivery(engine: Engine) -> None:
    _add_webhook(engine)
    for i in range(12):
        _queue(engine, f"k{i}")
    sent: list[str] = []

    def work() -> None:
        while deliver_next(
            engine, post_fn=lambda _u, _b, h: sent.append(h["ShortTrace-Delivery"]) or 200, now=T0
        ):
            pass

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert sorted(sent, key=int) == [str(i) for i in range(1, 13)]


def test_events_reach_only_subscribed_owners_once(engine: Engine) -> None:
    _add_webhook(engine, ["link.broken"])
    _queue(engine, "same")
    _queue(engine, "same")
    _queue(engine, "other", event="link.flagged")
    _queue(engine, "nobody", link_id=3)
    # A routed destination reports as its parent link.
    _queue(engine, "child", link_id=2)
    assert [(d.event_key, d.payload["code"]) for d in _deliveries(engine)] == [
        ("same", "hook001"),
        ("child", "hook001"),
    ]


def test_click_milestones_fire_once_when_passed(engine: Engine) -> None:
    _add_webhook(engine)
    store_events(engine, [_event() for _ in range(99)])
    store_events(engine, [_event(kind="crawler") for _ in range(5)])
    assert _deliveries(engine) == []
    store_events(engine, [_event() for _ in range(3)])
    store_events(engine, [_event() for _ in range(3)])
    assert [d.payload["clicks"] for d in _deliveries(engine)] == [100]


def test_webhook_added_late_does_not_replay_old_milestones(engine: Engine) -> None:
    store_events(engine, [_event() for _ in range(150)])
    _add_webhook(engine)
    store_events(engine, [_event()])
    assert _deliveries(engine) == []


def test_flagged_fires_when_risk_becomes_high_not_on_every_check(engine: Engine) -> None:
    _add_webhook(engine)
    levels = ["low", "high", "high", "low", "high"]
    for minute, level in enumerate(levels):
        with engine.begin() as conn:
            _insert_risk_check_in_tx(
                conn,
                link_id=1,
                assessment=RiskAssessment(level=level, reasons=["Why."], rdap_status="ok"),
                checked_at=T0 + timedelta(minutes=minute),
            )
    flagged = _deliveries(engine)
    assert [d.payload["reasons"] for d in flagged] == [["Why."], ["Why."]]


def test_broken_link_fires_when_marked_dead(engine: Engine) -> None:
    _add_webhook(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO jobs (type, link_id, status, attempts, locked_at) "
                "VALUES ('recheck', 1, 'running', 1, :t)"
            ),
            {"t": T0},
        )
    job = ClaimedJob(
        id=1,
        type="recheck",
        link_id=1,
        attempts=1,
        locked_at=T0,
        target_url="https://example.com/",
        link_status="active",
        snapshot_skip_reason=None,
        link_created_at=T0,
        consecutive_failures=2,
        first_failure_at=T0 - timedelta(hours=30),
    )
    assert _record_scheduled_failure(engine, job, now=T0, error="gone") == "marked_dead"
    assert [d.event for d in _deliveries(engine)] == ["link.broken"]
