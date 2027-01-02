"""PostgreSQL integration test: multiple workers never send duplicate watch alert emails."""

from __future__ import annotations

import hashlib
import os
import smtplib
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker.watch_alerts import _default_smtp_send, dispatch_watcher_alerts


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


NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def _seed(engine: Engine) -> tuple[int, int]:
    """A link with one confirmed change, and a confirmed, a pending and a gone watcher."""
    now = NOW
    with engine.begin() as conn:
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
    return int(link_id), int(cid)


def test_concurrent_workers_send_exactly_one_watch_email_per_confirmed_watcher(
    pg_engine: Engine,
) -> None:
    now = NOW
    link_id, cid = _seed(pg_engine)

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


def _add_watcher(engine: Engine, link_id: int, email: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO link_watchers (link_id, email, unsubscribe_token_hash, confirmed, "
                "created_at) VALUES (:lid, :email, :email, TRUE, :at)"
            ),
            {"lid": link_id, "email": email, "at": NOW - timedelta(days=1)},
        )


def test_failed_email_is_sent_by_the_next_check(pg_engine: Engine) -> None:
    link_id, cid = _seed(pg_engine)
    _add_watcher(pg_engine, link_id, "early@example.com")
    with pg_engine.begin() as conn:
        conn.execute(text("UPDATE link_watchers SET confirmed = FALSE WHERE email LIKE 'ok@%'"))
    problems: list[str] = []
    sent: list[str] = []

    def _down(*_args: object) -> None:
        raise ConnectionRefusedError

    def _dispatch(send_fn, ids: list[int], now: datetime) -> int:
        return dispatch_watcher_alerts(
            pg_engine,
            link_id=link_id,
            confirmed_change_ids=ids,
            send_fn=send_fn,
            on_failure=problems.append,
            now=now,
        )

    def _up(to: str, *_args: object) -> None:
        sent.append(to)

    assert _dispatch(_down, [cid], NOW) == 0
    assert len(problems) == 1 and "ConnectionRefusedError" in problems[0]
    assert "early@example.com" not in problems[0]
    # A later check finds nothing new, but still owes this email. It is sent once.
    assert _dispatch(_up, [], NOW + timedelta(hours=6)) == 1
    assert _dispatch(_up, [], NOW + timedelta(hours=7)) == 0
    assert sent == ["early@example.com"]


def test_refused_address_and_old_changes_are_not_retried(pg_engine: Engine) -> None:
    link_id, cid = _seed(pg_engine)
    _add_watcher(pg_engine, link_id, "zoe@example.com")
    tried: list[str] = []

    def _refuse(to: str, *_args: object) -> None:
        tried.append(to)
        raise smtplib.SMTPRecipientsRefused({to: (550, b"no such user")})

    for days, ids in ((0, [cid]), (1, []), (8, [])):
        now = NOW + timedelta(days=days)
        dispatch_watcher_alerts(
            pg_engine, link_id=link_id, confirmed_change_ids=ids, send_fn=_refuse, now=now
        )
    # One bad address does not stop the next one.
    assert tried == ["ok@example.com", "zoe@example.com"]

    with pg_engine.begin() as conn:
        conn.execute(text("DELETE FROM watcher_deliveries"))
    dispatch_watcher_alerts(
        pg_engine,
        link_id=link_id,
        confirmed_change_ids=[],
        send_fn=_refuse,
        now=NOW + timedelta(days=8),
    )
    assert len(tried) == 2


def test_every_alert_has_a_working_unsubscribe_link(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BASE_URL", "https://st.example/")
    monkeypatch.setenv("WEB_BASE_URL", "https://st.example")
    link_id, cid = _seed(pg_engine)
    mails: list[tuple[str, dict[str, str]]] = []
    dispatch_watcher_alerts(
        pg_engine,
        link_id=link_id,
        confirmed_change_ids=[cid],
        send_fn=lambda _to, _subject, body, headers: mails.append((body, headers)),
        now=NOW,
    )
    (body, headers) = mails[0]
    url = headers["List-Unsubscribe"].strip("<>")
    assert url.startswith("https://st.example/api/watch/unsubscribe?token=")
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert url in body and "https://st.example/wpg001+" in body
    with pg_engine.connect() as conn:
        stored = conn.execute(
            text("SELECT unsubscribe_token_hash FROM link_watchers WHERE email = 'ok@example.com'")
        ).scalar_one()
    assert stored == hashlib.sha256(url.partition("token=")[2].encode()).hexdigest()


def test_unsubscribe_header_is_sent_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mail apps ignore the header if Python encodes it to fit on a short line."""
    sent: list[bytes] = []

    class FakeSMTP(smtplib.SMTP):
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.esmtp_features = {}

        def __exit__(self, *_args: object) -> None: ...

        def ehlo_or_helo_if_needed(self) -> None: ...

        def sendmail(self, _from, _to, msg: bytes, *_args: object) -> dict:
            sent.append(msg)
            return {}

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "mail.example")
    monkeypatch.setenv("SMTP_SECURITY", "none")
    url = f"<https://st.example/api/watch/unsubscribe?token={'x' * 43}>"
    _default_smtp_send("a@example.com", "Hi", "Price ₹1", {"List-Unsubscribe": url})
    assert f"List-Unsubscribe: {url}".encode() in sent[0]
