"""Analytics tests against a real PostgreSQL and Redis."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest
import redis
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker import analytics
from worker.alerts import AlertNotifier
from worker.config import WorkerSettings
from worker.hot_cache import CachePurger


@pytest.fixture
def engine() -> Engine:
    db_url = os.environ.get("DATABASE_URL")
    assert db_url, "DATABASE_URL must be set for the analytics tests"
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE links RESTART IDENTITY CASCADE"))
        conn.execute(
            text(
                "INSERT INTO links (code, target_url, owner_token_hash) "
                "VALUES ('stat001', 'https://example.com/', 'hash')"
            )
        )
    yield engine
    engine.dispose()


@pytest.fixture
def client() -> redis.Redis:
    url = os.environ.get("TEST_REDIS_URL")
    assert url, "TEST_REDIS_URL must be set for the analytics tests"
    client = redis.Redis.from_url(url, decode_responses=True)
    client.delete(analytics.STREAM)
    analytics.ensure_group(client)
    return client


def _event(**changes: str) -> dict[str, str]:
    return {
        "event_id": str(uuid.uuid4()),
        "link_id": "1",
        "destination_id": "1",
        "occurred_at": datetime(2026, 12, 31, 23, 30, tzinfo=UTC).isoformat(),
        "kind": "human",
        "country": "IN",
        "device": "mobile",
        "referrer": "news.example",
        "source": "link",
        **changes,
    }


def _totals(engine: Engine) -> dict[tuple[str, str, str], int]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT kind, dimension, value, clicks FROM daily_stats"))
        return {(r.kind, r.dimension, r.value): r.clicks for r in rows}


def test_events_become_daily_totals_with_bots_apart(engine: Engine, client: redis.Redis) -> None:
    for event in (_event(), _event(country="", source="qr"), _event(kind="crawler")):
        client.xadd(analytics.STREAM, event)
    assert analytics.consume_once(engine, client) == 3
    totals = _totals(engine)
    assert totals["human", "total", ""] == 2
    assert totals["crawler", "total", ""] == 1
    assert totals["human", "country", "IN"] == 1
    assert totals["human", "country", ""] == 1
    assert totals["human", "source", "qr"] == 1
    # A later batch adds to the same day.
    client.xadd(analytics.STREAM, _event())
    analytics.consume_once(engine, client)
    assert _totals(engine)["human", "total", ""] == 3
    assert client.xlen(analytics.STREAM) == 0


def test_crash_after_commit_does_not_count_twice(
    engine: Engine, client: redis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(4):
        client.xadd(analytics.STREAM, _event())
    real_store = analytics.store_events

    def store_then_crash(*args) -> int:
        real_store(*args)
        raise RuntimeError("killed before the acknowledgement")

    monkeypatch.setattr(analytics, "store_events", store_then_crash)
    with pytest.raises(RuntimeError):
        analytics.consume_once(engine, client)
    assert _totals(engine)["human", "total", ""] == 4

    monkeypatch.setattr(analytics, "store_events", real_store)
    # The restarted process is handed the same events again.
    assert analytics.consume_once(engine, client) == 4
    assert _totals(engine)["human", "total", ""] == 4
    assert client.xpending(analytics.STREAM, analytics.GROUP)["pending"] == 0


def test_crash_before_commit_loses_nothing(
    engine: Engine, client: redis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.xadd(analytics.STREAM, _event())
    with monkeypatch.context() as patch:
        patch.setattr(
            analytics, "store_events", lambda *_a: (_ for _ in ()).throw(RuntimeError("down"))
        )
        with pytest.raises(RuntimeError):
            analytics.consume_once(engine, client)
    assert _totals(engine) == {}
    analytics.consume_once(engine, client)
    assert _totals(engine)["human", "total", ""] == 1


def test_same_event_sent_twice_counts_once(engine: Engine, client: redis.Redis) -> None:
    event = _event()
    client.xadd(analytics.STREAM, event)
    client.xadd(analytics.STREAM, event)
    analytics.consume_once(engine, client)
    assert _totals(engine)["human", "total", ""] == 1


def test_bad_events_do_not_block_good_ones(engine: Engine, client: redis.Redis) -> None:
    for event in (
        {"junk": "1"},
        _event(kind="alien"),
        _event(event_id="x"),
        _event(link_id="999"),
        _event(occurred_at="yesterday"),
        _event(),
    ):
        client.xadd(analytics.STREAM, event)
    assert analytics.consume_once(engine, client) == 6
    assert _totals(engine)["human", "total", ""] == 1
    assert client.xlen(analytics.STREAM) == 0


def test_old_visits_are_pruned_but_totals_stay(engine: Engine) -> None:
    analytics.store_events(engine, [_event(occurred_at="2020-01-01T00:00:00+00:00")])
    analytics.prune_events(engine, 90)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM click_events")).scalar_one() == 0
    assert _totals(engine)["human", "total", ""] == 1


def test_worker_check_purges_the_cached_link(engine: Engine, client: redis.Redis) -> None:
    client.set("receipts:hot:stat001", "cached")
    before = int(client.get("receipts:gen:stat001") or 0)
    settings = WorkerSettings(redis_url=os.environ["TEST_REDIS_URL"])
    CachePurger(settings, AlertNotifier()).purge_link(engine, 1)
    assert client.get("receipts:hot:stat001") is None
    assert int(client.get("receipts:gen:stat001")) == before + 1
