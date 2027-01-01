"""Tests for 1-hour idle sleep, 15-minute batch alignment, Redis instant wake,
and zero DB queries/connections while the stack is idle.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, event, text

from worker.config import WorkerSettings
from worker.main import _sleep_until_wake
from worker.queue import next_job_wakeup_seconds
from worker.schedule import (
    CONFIRMATION_DELAY,
    align_to_batch_window,
    compute_confirmation_run_at,
    compute_next_check_at,
    next_batch_boundary,
)


def test_15_minute_batch_alignment_for_rechecks_and_confirmations() -> None:
    # Check every minute across an hour: confirmations are ALWAYS >= 10m and on :00/:15/:30/:45
    base = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)
    for minute in range(60):
        detected = base + timedelta(minutes=minute, seconds=17)
        confirm_at = compute_confirmation_run_at(detected)
        assert confirm_at.second == 0 and confirm_at.microsecond == 0
        assert confirm_at.minute in {0, 15, 30, 45}
        assert confirm_at - detected >= CONFIRMATION_DELAY
        assert confirm_at - detected < timedelta(minutes=25)

    # Rechecks on unaligned creation times also land on 15-minute batch boundaries
    created = datetime(2027, 1, 1, 12, 7, 33, tzinfo=UTC)
    recheck_at = compute_next_check_at(created, created)
    assert recheck_at == datetime(2027, 1, 1, 13, 15, 0, tzinfo=UTC)
    assert recheck_at.minute in {0, 15, 30, 45}

    # Strict next batch boundary is always strictly after now
    now = datetime(2027, 1, 1, 12, 15, 0, tzinfo=UTC)
    assert next_batch_boundary(now, interval_minutes=15) == datetime(
        2027, 1, 1, 12, 30, 0, tzinfo=UTC
    )
    assert align_to_batch_window(now) == now


def test_idle_sleep_is_one_hour_and_redis_wake_wakes_immediately() -> None:
    assert WorkerSettings().worker_idle_sleep_seconds == 3600.0

    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT NOT NULL,
                    run_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    locked_at TEXT
                )
                """
            )
        )
    now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)
    assert next_job_wakeup_seconds(engine, now=now) == 3600.0

    # Fake Redis client whose blpop returns immediately on wake signal
    class _FakeRedis:
        def __init__(self) -> None:
            self.calls = 0

        def blpop(self, key: str, timeout: int = 1):
            self.calls += 1
            return (key, "1")

    fake_redis = _FakeRedis()
    t0 = time.monotonic()
    woke = _sleep_until_wake(3600.0, redis_client=fake_redis, is_running=lambda: True)
    elapsed = time.monotonic() - t0
    assert woke is True
    assert fake_redis.calls == 1
    assert elapsed < 1.0


def test_idle_worker_makes_zero_db_connections_and_queries_while_sleeping() -> None:
    """Count DB connections and SQL queries while an idle worker is asleep."""
    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    status TEXT NOT NULL,
                    run_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    locked_at TEXT
                )
                """
            )
        )

    connections_opened = 0
    queries_executed = 0

    @event.listens_for(engine, "connect")
    def _on_connect(_dbapi_conn, _conn_record):
        nonlocal connections_opened
        connections_opened += 1

    @event.listens_for(engine, "before_cursor_execute")
    def _on_query(_conn, _cursor, _stmt, _params, _ctx, _execmany):
        nonlocal queries_executed
        queries_executed += 1

    # Compute idle sleep (1 wake -> 2 queries for next_pending & oldest_running)
    sleep_for = next_job_wakeup_seconds(engine)
    assert sleep_for == 3600.0

    # Reset counters once asleep, then let the worker sleep for 1.2s before stopping
    connections_opened = 0
    queries_executed = 0
    running = True

    def _stop_soon() -> None:
        nonlocal running
        time.sleep(1.2)
        running = False

    stopper = threading.Thread(target=_stop_soon, daemon=True)
    stopper.start()
    woke = _sleep_until_wake(sleep_for, redis_client=None, is_running=lambda: running)
    stopper.join(timeout=2.0)

    assert woke is False
    assert connections_opened == 0, (
        f"Expected 0 DB connections while idle, got {connections_opened}"
    )
    assert queries_executed == 0, f"Expected 0 SQL queries while idle, got {queries_executed}"
    engine.dispose()
