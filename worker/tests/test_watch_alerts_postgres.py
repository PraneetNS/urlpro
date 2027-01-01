"""PostgreSQL integration test: multiple workers never send duplicate watch alert emails."""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker.watch_alerts import dispatch_watcher_alerts


@pytest.fixture
def pg_engine() -> Engine:
    db_url = os.environ.get("DATABASE_URL")
    assert db_url, "DATABASE_URL must be set for PostgreSQL watch alert tests"
    engine = create_engine(db_url, pool_size=6, max_overflow=4, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE watcher_deliveries, link_watchers, changes, snapshots, links "
                "RESTART IDENTITY CASCADE"
            )
        )
    yield engine
    engine.dispose()


def test_concurrent_workers_send_exactly_one_watch_email_per_confirmed_watcher(
    pg_engine: Engine,
) -> None:
    now = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    with pg_engine.begin() as conn:
        link_id = conn.execute(
            text(
                "INSERT INTO links (code, target_url, status, owner_token_hash) "
                "VALUES ('wpg001', 'https://shop.example/p', 'active', 'h') RETURNING id"
            )
        ).scalar_one()
        s1 = conn.execute(
            text(
                "INSERT INTO snapshots (link_id, fetched_at, http_status, paragraphs) "
                "VALUES (:lid, :ts, 200, '[\"Price 100\"]'::jsonb) RETURNING id"
            ),
            {"lid": link_id, "ts": now},
        ).scalar_one()
        s2 = conn.execute(
            text(
                "INSERT INTO snapshots (link_id, fetched_at, http_status, paragraphs) "
                "VALUES (:lid, :ts, 200, '[\"Price 200\"]'::jsonb) RETURNING id"
            ),
            {"lid": link_id, "ts": now},
        ).scalar_one()
        cid = conn.execute(
            text(
                "INSERT INTO changes "
                "(link_id, from_snapshot, to_snapshot, kind, before_excerpt, after_excerpt, "
                " importance, confirmed, dismissed, notice_worthy) "
                "VALUES (:lid, :s1, :s2, 'price', 'Price 100', 'Price 200', "
                " 'high', TRUE, FALSE, TRUE) RETURNING id"
            ),
            {"lid": link_id, "s1": s1, "s2": s2},
        ).scalar_one()
        # 1 confirmed watcher, 1 unconfirmed, 1 unsubscribed
        conn.execute(
            text(
                "INSERT INTO link_watchers "
                "(link_id, email, unsubscribe_token_hash, confirmed, unsubscribed_at) VALUES "
                "(:lid, 'ok@example.com', 'u1', TRUE, NULL), "
                "(:lid, 'pending@example.com', 'u2', FALSE, NULL), "
                "(:lid, 'gone@example.com', 'u3', TRUE, :ts)"
            ),
            {"lid": link_id, "ts": now},
        )

    sent: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def _send(to: str, _subj: str, _body: str, _hdrs: dict[str, str]) -> None:
        with lock:
            sent.append(to)

    def _worker() -> None:
        barrier.wait()
        dispatch_watcher_alerts(
            pg_engine,
            link_id=int(link_id),
            confirmed_change_ids=[int(cid)],
            send_fn=_send,
            now=now,
        )

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sent == ["ok@example.com"]
