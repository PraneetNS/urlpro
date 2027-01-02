"""Tests for worker sleep-until-next-job, DB wake frequency, snapshot pruning, and 30-day clicks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

from worker.config import WorkerSettings
from worker.queue import next_job_wakeup_seconds, prune_finished_jobs, prune_snapshots


def _setup_sqlite():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    target_url TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    destination_rev INTEGER NOT NULL DEFAULT 0
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    type TEXT NOT NULL,
                    link_id INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    run_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    locked_at TEXT
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    link_id INTEGER NOT NULL,
                    fetched_at TEXT NOT NULL,
                    destination_rev INTEGER NOT NULL DEFAULT 0,
                    is_candidate BOOLEAN NOT NULL DEFAULT 0
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    link_id INTEGER NOT NULL,
                    from_snapshot INTEGER,
                    to_snapshot INTEGER
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE net_changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    link_id INTEGER NOT NULL,
                    from_snapshot INTEGER,
                    to_snapshot INTEGER
                )
                """
            )
        )
    return engine


def test_worker_sleeps_until_next_job_is_due_instead_of_constant_polling() -> None:
    engine = _setup_sqlite()
    now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)

    # 1) Empty queue: sleeps full max_sleep_seconds (300s = 12 DB wakes/hr)
    assert next_job_wakeup_seconds(engine, max_sleep_seconds=300.0, now=now) == 300.0

    # 2) Pending job due in 42 seconds -> wakes right at 42s
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO jobs (type, link_id, status, run_at, attempts) "
                "VALUES ('recheck', 1, 'pending', :run_at, 0)"
            ),
            {"run_at": (now + timedelta(seconds=42)).isoformat()},
        )
    assert next_job_wakeup_seconds(engine, max_sleep_seconds=300.0, now=now) == 42.0

    # 3) Pending job already overdue -> wakes immediately (0.0s)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO jobs (type, link_id, status, run_at, attempts) "
                "VALUES ('initial_snapshot', 2, 'pending', :run_at, 0)"
            ),
            {"run_at": (now - timedelta(seconds=5)).isoformat()},
        )
    assert next_job_wakeup_seconds(engine, max_sleep_seconds=300.0, now=now) == 0.0


def test_prune_snapshots_keeps_first_latest_candidates_and_change_refs_only() -> None:
    engine = _setup_sqlite()
    t0 = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO links (id, code, target_url) VALUES (1, 'Ab3xZ', 'https://a.test')"))
        # s1: first accepted (KEEP)
        # s2: middle unreferenced (DELETE)
        # s3: referenced by changes (KEEP)
        # s4: middle unreferenced (DELETE)
        # s5: latest accepted (KEEP)
        # s6: pending candidate (KEEP)
        for idx, is_cand in [(1, 0), (2, 0), (3, 0), (4, 0), (5, 0), (6, 1)]:
            conn.execute(
                text(
                    "INSERT INTO snapshots "
                    "(id, link_id, fetched_at, destination_rev, is_candidate) "
                    "VALUES (:id, 1, :ts, 0, :cand)"
                ),
                {"id": idx, "ts": (t0 + timedelta(hours=idx)).isoformat(), "cand": is_cand},
            )
        conn.execute(
            text(
                "INSERT INTO changes (link_id, from_snapshot, to_snapshot) VALUES (1, 1, 3)"
            )
        )

    deleted = prune_snapshots(engine, link_id=1)
    assert deleted == 2

    with engine.connect() as conn:
        remaining = [
            r[0]
            for r in conn.execute(
                text("SELECT id FROM snapshots WHERE link_id = 1 ORDER BY id")
            ).all()
        ]
    assert remaining == [1, 3, 5, 6]


def test_default_click_retention_is_30_days() -> None:
    assert WorkerSettings().click_event_retention_days == 30


def test_prune_handles_more_rows_than_one_statement_allows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("worker.queue.PRUNE_BATCH", 3)
    engine = _setup_sqlite()
    t0 = datetime(2027, 1, 1, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO links (id, code, target_url) VALUES (1, 'a', 'b')"))
        conn.execute(
            text(
                "INSERT INTO snapshots (id, link_id, fetched_at, destination_rev, is_candidate) "
                "VALUES (:id, 1, :ts, 0, 0)"
            ),
            [{"id": i, "ts": (t0 + timedelta(hours=i)).isoformat()} for i in range(1, 11)],
        )
    assert prune_snapshots(engine) == 8
    with engine.connect() as conn:
        left = conn.execute(text("SELECT id FROM snapshots ORDER BY id")).scalars().all()
    assert left == [1, 10]


def test_finished_jobs_are_deleted_after_a_while() -> None:
    engine = _setup_sqlite()
    now = datetime(2027, 1, 31, tzinfo=UTC)
    rows = [("completed", 8), ("completed", 6), ("failed", 31), ("failed", 8), ("pending", 60)]
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO jobs (type, link_id, status, run_at, attempts) "
                "VALUES ('recheck', :days, :status, :run_at, 0)"
            ),
            [
                {"status": status, "days": days, "run_at": now - timedelta(days=days)}
                for status, days in rows
            ],
        )
    assert prune_finished_jobs(engine, now=now) == 2
    with engine.connect() as conn:
        left = conn.execute(text("SELECT link_id FROM jobs ORDER BY link_id")).scalars().all()
    assert left == [6, 8, 60]
