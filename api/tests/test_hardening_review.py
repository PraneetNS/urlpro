"""Failing-first tests for the post-Part-4 hardening review:

1. /api/check uses the single shared hardened fetcher (real sockets: slow DNS, trickled
   headers, trickled body), enforces concurrency limit, and releases DB session before fetch.
2. Watch alerts: re-subscribing never unconfirms or breaks old unsubscribe links, rate-limits
   confirmation emails per recipient as well as per IP, and returns the exact same response
   whether or not an address is already subscribed.
3. GET on /api/watch/confirm and /api/watch/unsubscribe only shows a button (never mutates DB);
   POST performs the action; one-click POST unsubscribe keeps working.
"""

from __future__ import annotations

import asyncio
import re
import socket
import threading
import time
from collections.abc import AsyncIterator, Generator
from datetime import UTC, datetime

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.alerts import AlertNotifier
from app.config import Settings
from app.db import get_db
from app.mailer import Mailer
from app.main import create_app
from app.models import Base, Link, LinkWatcher
from app.security import hash_owner_token


class _StubMailer(Mailer):
    def __init__(self) -> None:
        super().__init__(
            Settings(smtp_host="smtp.example.test", smtp_from="noreply@example.com"),
            AlertNotifier(),
        )
        self.sent: list[tuple[str, str, str, dict[str, str]]] = []

    def send(
        self,
        to: str,
        subject: str,
        body: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> bool:
        self.sent.append((to, subject, body, dict(headers or {})))
        return True


class _LocalSocketRedirectTransport(httpx.AsyncBaseTransport):
    """Routes validated public-IP requests to a real local TCP socket server."""

    def __init__(self, local_port: int) -> None:
        self._local_port = local_port

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        reader, writer = await asyncio.open_connection("127.0.0.1", self._local_port)
        raw_req = (
            f"{request.method} {request.url.raw_path.decode('ascii')} HTTP/1.1\r\n"
            f"Host: {request.headers.get('host', 'example.com')}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(raw_req)
        await writer.drain()

        header_buf = bytearray()
        while b"\r\n\r\n" not in header_buf:
            chunk = await reader.read(1)
            if not chunk:
                break
            header_buf.extend(chunk)

        head_bytes, _, remainder = bytes(header_buf).partition(b"\r\n\r\n")
        header_lines = head_bytes.decode("latin-1").split("\r\n")
        status_code = int(header_lines[0].split(" ", 2)[1])
        headers: dict[str, str] = {}
        for line in header_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip()] = v.strip()

        class _SocketBodyStream(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                if remainder:
                    yield remainder
                while True:
                    data = await reader.read(1)
                    if not data:
                        break
                    yield data

            async def aclose(self) -> None:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

        return httpx.Response(status_code, headers=headers, stream=_SocketBodyStream())


def _start_trickle_tcp_server(mode: str) -> tuple[int, threading.Event, threading.Thread]:
    """Start a real local TCP server that trickles headers or body 1 byte at a time."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(0.2)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def _serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(1.0)
                try:
                    conn.recv(4096)
                except OSError:
                    continue
                try:
                    if mode == "headers":
                        hdr = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n<html></html>"
                        for b in hdr:
                            if stop.is_set():
                                break
                            conn.sendall(bytes([b]))
                            time.sleep(0.04)
                    elif mode == "body":
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n")
                        body = b"<html><body>" + b"x" * 200 + b"</body></html>"
                        for b in body:
                            if stop.is_set():
                                break
                            conn.sendall(bytes([b]))
                            time.sleep(0.04)
                except OSError:
                    pass
        srv.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    return port, stop, t


def _make_env(**kwargs) -> tuple[TestClient, sessionmaker[Session], _StubMailer]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    mailer = _StubMailer()
    cfg = Settings(
        base_url="https://st.example",
        web_base_url="https://st.example",
        admin_token="secret-admin-token-1234",
        trusted_proxies="127.0.0.1,testclient",
    )
    app = create_app(settings=cfg, mailer=mailer, **kwargs)

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app), sf, mailer


def _seed_link(sf: sessionmaker[Session], code: str = "wat9001") -> None:
    with sf() as db:
        db.add(
            Link(
                code=code,
                target_url="https://shop.example/item",
                status="active",
                created_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
                owner_token_hash=hash_owner_token("owner-tok"),
            )
        )
        db.commit()


# ---------------------------------------------------------------------------
# 1. /api/check real sockets (slow DNS, trickled headers, trickled body),
#    concurrency limit, and no DB connection held during fetch
# ---------------------------------------------------------------------------


def test_check_url_real_socket_slow_dns_deadline() -> None:
    def _slow_dns(_host: str, _port: int) -> list[str]:
        time.sleep(2.0)
        return ["93.184.216.34"]

    client, _, _ = _make_env(
        check_resolver=_slow_dns,
        check_deadline_seconds=0.35,
        check_rdap_fetch_fn=lambda _u: (_ for _ in ()).throw(ValueError("skip rdap")),
    )
    t0 = time.monotonic()
    resp = client.post("/api/check", json={"url": "https://slow-dns.example/page"})
    elapsed = time.monotonic() - t0
    assert resp.status_code == 200
    assert resp.json()["fetched"] is False
    assert elapsed < 1.5, f"Slow DNS was not aborted by wall-clock deadline ({elapsed:.2f}s)"


def test_check_url_real_socket_trickled_headers_deadline() -> None:
    port, stop, thread = _start_trickle_tcp_server("headers")
    try:
        client, _, _ = _make_env(
            check_resolver=lambda _h, _p: ["93.184.216.34"],
            check_transport_factory=lambda: _LocalSocketRedirectTransport(port),
            check_deadline_seconds=0.35,
            check_rdap_fetch_fn=lambda _u: (_ for _ in ()).throw(ValueError("skip rdap")),
        )
        t0 = time.monotonic()
        resp = client.post("/api/check", json={"url": "http://trickle-hdr.example/page"})
        elapsed = time.monotonic() - t0
        assert resp.status_code == 200
        assert resp.json()["fetched"] is False
        assert elapsed < 1.5, f"Trickled headers exceeded deadline ({elapsed:.2f}s)"
    finally:
        stop.set()
        thread.join(timeout=1.0)


def test_check_url_real_socket_trickled_body_deadline() -> None:
    port, stop, thread = _start_trickle_tcp_server("body")
    try:
        client, _, _ = _make_env(
            check_resolver=lambda _h, _p: ["93.184.216.34"],
            check_transport_factory=lambda: _LocalSocketRedirectTransport(port),
            check_deadline_seconds=0.35,
            check_rdap_fetch_fn=lambda _u: (_ for _ in ()).throw(ValueError("skip rdap")),
        )
        t0 = time.monotonic()
        resp = client.post("/api/check", json={"url": "http://trickle-body.example/page"})
        elapsed = time.monotonic() - t0
        assert resp.status_code == 200
        assert resp.json()["fetched"] is False
        assert elapsed < 1.5, f"Trickled body exceeded deadline ({elapsed:.2f}s)"
    finally:
        stop.set()
        thread.join(timeout=1.0)


def test_check_url_limits_concurrent_checks() -> None:
    entered = threading.Event()
    release = threading.Event()

    def _blocking_fetch(url: str):
        entered.set()
        release.wait(timeout=5.0)
        raise ValueError("done")

    client, _, _ = _make_env(
        check_fetch_fn=_blocking_fetch,
        check_rdap_fetch_fn=lambda _u: (_ for _ in ()).throw(ValueError("skip")),
        check_max_concurrent=1,
    )

    first_status: list[int] = []

    def _run_first() -> None:
        r = client.post("/api/check", json={"url": "https://first.example/a"})
        first_status.append(r.status_code)

    t = threading.Thread(target=_run_first)
    t.start()
    assert entered.wait(timeout=2.0), "First check never entered fetch"

    second = client.post("/api/check", json={"url": "https://second.example/b"})
    release.set()
    t.join(timeout=2.0)

    assert first_status == [200]
    assert second.status_code in {429, 503}


def test_check_url_does_not_hold_db_connection_while_fetching() -> None:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    open_sessions = 0
    seen_during_fetch: list[int] = []

    class _TrackedSession:
        def __init__(self, inner: Session) -> None:
            self._inner = inner

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def close(self) -> None:
            nonlocal open_sessions
            open_sessions -= 1
            self._inner.close()

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            self.close()

    def _tracked_factory() -> _TrackedSession:
        nonlocal open_sessions
        open_sessions += 1
        return _TrackedSession(sf())

    def _spy_fetch(url: str):
        seen_during_fetch.append(open_sessions)
        raise ValueError("offline")

    cfg = Settings(
        base_url="https://st.example",
        web_base_url="https://st.example",
        admin_token="secret-admin-token-1234",
    )
    app = create_app(
        settings=cfg,
        check_fetch_fn=_spy_fetch,
        check_rdap_fetch_fn=_spy_fetch,
        check_session_factory=_tracked_factory,
    )

    def _override_db() -> Generator[Session, None, None]:
        sess = _tracked_factory()
        try:
            yield sess  # type: ignore[misc]
        finally:
            sess.close()

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)

    resp = client.post("/api/check", json={"url": "https://example.com/page"})
    assert resp.status_code == 200
    assert seen_during_fetch, "Fetch function was not called"
    assert all(count == 0 for count in seen_during_fetch), (
        f"DB session was still held open during fetch: {seen_during_fetch}"
    )


# ---------------------------------------------------------------------------
# 2 & 3. Watch alerts hardening + GET/POST confirm & unsubscribe split
# ---------------------------------------------------------------------------


def test_watch_confirm_and_unsubscribe_get_only_shows_button_post_mutates() -> None:
    client, sf, mailer = _make_env()
    _seed_link(sf, code="wat9002")

    resp = client.post("/api/links/wat9002/watch", json={"email": "alice@example.com"})
    assert resp.status_code == 202
    assert len(mailer.sent) == 1
    body = mailer.sent[0][2]
    confirm_tok = re.search(r"/api/watch/confirm\?token=([A-Za-z0-9_-]+)", body).group(1)
    unsub_tok = re.search(r"/api/watch/unsubscribe\?token=([A-Za-z0-9_-]+)", body).group(1)

    # GET confirm must NOT mutate DB; it only shows a confirmation form/button
    g_conf = client.get(f"/api/watch/confirm?token={confirm_tok}")
    assert g_conf.status_code == 200
    assert "<form" in g_conf.text.lower()
    assert 'method="post"' in g_conf.text.lower()
    assert "<script" not in g_conf.text.lower()
    with sf() as db:
        w = db.execute(select(LinkWatcher)).scalar_one()
        assert w.confirmed is False, "GET /api/watch/confirm must not mutate subscription state"

    # POST confirm performs the action
    p_conf = client.post("/api/watch/confirm", data={"token": confirm_tok})
    assert p_conf.status_code == 200
    with sf() as db:
        w = db.execute(select(LinkWatcher)).scalar_one()
        assert w.confirmed is True

    # GET unsubscribe must NOT mutate DB; it only shows a button
    g_unsub = client.get(f"/api/watch/unsubscribe?token={unsub_tok}")
    assert g_unsub.status_code == 200
    assert "<form" in g_unsub.text.lower()
    assert 'method="post"' in g_unsub.text.lower()
    assert "<script" not in g_unsub.text.lower()
    with sf() as db:
        w = db.execute(select(LinkWatcher)).scalar_one()
        assert w.confirmed is True, "GET /api/watch/unsubscribe must not mutate subscription state"
        assert w.unsubscribed_at is None

    # One-click POST unsubscribe (RFC 8058 query token) performs the action
    p_unsub = client.post(f"/api/watch/unsubscribe?token={unsub_tok}")
    assert p_unsub.status_code == 200
    with sf() as db:
        w = db.execute(select(LinkWatcher)).scalar_one()
        assert w.confirmed is False
        assert w.unsubscribed_at is not None


def test_watch_resubscribe_preserves_confirmed_old_unsubscribe_and_same_response() -> None:
    client, sf, mailer = _make_env()
    _seed_link(sf, code="wat9003")

    r1 = client.post("/api/links/wat9003/watch", json={"email": "bob@example.com"})
    assert r1.status_code == 202
    body1 = mailer.sent[0][2]
    confirm_tok = re.search(r"/api/watch/confirm\?token=([A-Za-z0-9_-]+)", body1).group(1)
    unsub_tok = re.search(r"/api/watch/unsubscribe\?token=([A-Za-z0-9_-]+)", body1).group(1)

    # Confirm via POST
    assert client.post("/api/watch/confirm", data={"token": confirm_tok}).status_code == 200

    # Re-subscribe the already-confirmed email:
    # - exact same status & response body
    # - does NOT unconfirm
    # - does NOT send another email
    # - does NOT rotate/break old unsubscribe token
    r2 = client.post("/api/links/wat9003/watch", json={"email": "bob@example.com"})
    assert r2.status_code == r1.status_code
    assert r2.json() == r1.json()
    assert len(mailer.sent) == 1, "Re-subscribing a confirmed watcher must not send another email"
    with sf() as db:
        w = db.execute(select(LinkWatcher)).scalar_one()
        assert w.confirmed is True, "Re-subscribing must not unconfirm an existing subscription"

    # Old unsubscribe link must still work!
    assert client.post(f"/api/watch/unsubscribe?token={unsub_tok}").status_code == 200
    with sf() as db:
        w = db.execute(select(LinkWatcher)).scalar_one()
        assert w.confirmed is False
        assert w.unsubscribed_at is not None


def test_old_unsubscribe_link_works_after_leaving_and_coming_back() -> None:
    client, sf, mailer = _make_env()
    _seed_link(sf, code="wat9005")
    unsub = re.compile(r"/api/watch/unsubscribe\?token=([A-Za-z0-9_-]+)")

    client.post("/api/links/wat9005/watch", json={"email": "bob@example.com"})
    first = unsub.search(mailer.sent[0][2]).group(1)
    client.post(f"/api/watch/unsubscribe?token={first}")
    client.post("/api/links/wat9005/watch", json={"email": "bob@example.com"})
    assert unsub.search(mailer.sent[1][2]).group(1) == first
    assert client.post(f"/api/watch/unsubscribe?token={first}").status_code == 200


def test_watch_limits_confirmation_emails_per_recipient_across_ips() -> None:
    client, sf, mailer = _make_env()
    _seed_link(sf, code="wat9004")

    # Send from distinct client IPs to the same recipient address
    statuses = []
    for i in range(1, 6):
        resp = client.post(
            "/api/links/wat9004/watch",
            json={"email": "victim@example.com"},
            headers={"X-Forwarded-For": f"198.51.100.{i}"},
        )
        statuses.append(resp.status_code)

    # Must cap confirmation emails per recipient even when client IPs rotate
    assert len(mailer.sent) <= 3, f"Expected per-recipient cap <= 3, got {len(mailer.sent)}"
    assert 429 in statuses, f"Expected 429 when per-recipient limit hit, got {statuses}"
