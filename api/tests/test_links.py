import socket
import urllib.request
from collections.abc import Callable, Generator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import get_db
from app.main import create_app
from app.models import Change, Job, Link, NetChange, Report, RiskCheck, Snapshot
from app.rate_limit import InMemoryRateLimiter, get_client_ip
from app.security import CODE_ALPHABET, CODE_LENGTH, generate_code, hash_owner_token


def _make_test_client(
    *,
    settings: Settings | None = None,
    code_generator: Callable[[], str] = generate_code,
    rate_limiter: InMemoryRateLimiter | None = None,
) -> tuple[TestClient, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for tbl in (
        Link.__table__,
        Snapshot.__table__,
        Change.__table__,
        NetChange.__table__,
        RiskCheck.__table__,
        Report.__table__,
        Job.__table__,
    ):
        tbl.create(bind=engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    cfg = settings or Settings(
        base_url="https://rcpt.example",
        own_domains="short.example",
        blocked_shortener_domains="bit.ly,tinyurl.com,customshort.example",
        rate_limit_create_requests=50,
        rate_limit_create_window_seconds=60,
        trusted_proxies="",
    )
    app = create_app(
        settings=cfg,
        code_generator=code_generator,
        rate_limiter=rate_limiter,
    )

    def _override_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app), session_factory


def test_create_redirect_delete_lifecycle() -> None:
    client, session_factory = _make_test_client()

    create_resp = client.post("/api/links", json={"url": "https://example.com/article?id=42"})
    assert create_resp.status_code == 201
    body = create_resp.json()
    code = body["code"]
    owner_token = body["owner_token"]

    assert len(code) == CODE_LENGTH
    assert all(ch in CODE_ALPHABET for ch in code)
    assert body["short_url"] == f"https://rcpt.example/{code}"
    assert body["target_url"] == "https://example.com/article?id=42"
    assert len(owner_token) >= 32

    # Only the hash is stored in the database, never the raw owner token.
    with session_factory() as db:
        row = db.execute(select(Link).where(Link.code == code)).scalar_one()
        assert row.owner_token_hash != owner_token
        assert row.owner_token_hash == hash_owner_token(owner_token)
        assert row.status == "active"

    # Active link redirects with 302.
    redir_resp = client.get(f"/{code}", follow_redirects=False)
    assert redir_resp.status_code == 302
    assert redir_resp.headers["location"] == "https://example.com/article?id=42"

    # Delete with valid owner token.
    del_resp = client.delete(
        f"/api/links/{code}",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert del_resp.status_code == 200
    assert del_resp.json() == {"code": code, "status": "deleted"}

    # Deleted link returns 410 Gone.
    gone_resp = client.get(f"/{code}", follow_redirects=False)
    assert gone_resp.status_code == 410


def test_unknown_and_blocked_links() -> None:
    client, session_factory = _make_test_client()

    assert client.get("/nope123", follow_redirects=False).status_code == 404

    with session_factory() as db:
        db.add(
            Link(
                code="blk1234",
                target_url="https://example.com/bad",
                status="blocked",
                owner_token_hash=hash_owner_token("secret"),
            )
        )
        db.commit()

    assert client.get("/blk1234", follow_redirects=False).status_code == 410

    # Dead links still redirect (302) for now.
    with session_factory() as db:
        db.add(
            Link(
                code="ded1234",
                target_url="https://example.com/maybe-dead",
                status="dead",
                owner_token_hash=hash_owner_token("secret"),
            )
        )
        db.commit()

    dead_resp = client.get("/ded1234", follow_redirects=False)
    assert dead_resp.status_code == 302
    assert dead_resp.headers["location"] == "https://example.com/maybe-dead"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "example.com/no-scheme",
        "javascript:alert(1)",
        "ftp://example.com/file.txt",
        "file:///etc/passwd",
        "data:text/html,<h1>hi</h1>",
        "https://user:pass@example.com/secret",
        "https://user@example.com/secret",
        "https://example.com:8443/custom-port",
        "http://localhost/admin",
        "http://sub.localhost/admin",
        "http://printer.local/status",
        "http://metadata.internal/compute",
        "http://127.0.0.1/admin",
        "http://10.0.0.5/internal",
        "http://172.16.0.1/internal",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://168.63.129.16/",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://intranet/page",
    ],
)
def test_rejects_invalid_schemes_credentials_and_local_hosts(bad_url: str) -> None:
    client, _ = _make_test_client()
    resp = client.post("/api/links", json={"url": bad_url})
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "self_or_shortener_url",
    [
        "https://rcpt.example/abc1234",
        "https://sub.rcpt.example/abc1234",
        "https://short.example/abc1234",
        "https://bit.ly/3xyz",
        "https://www.tinyurl.com/abc",
        "https://customshort.example/abc",
    ],
)
def test_rejects_self_links_and_blocked_shorteners(self_or_shortener_url: str) -> None:
    client, _ = _make_test_client()
    resp = client.post("/api/links", json={"url": self_or_shortener_url})
    assert resp.status_code == 422


def test_code_collision_retries_and_succeeds() -> None:
    codes = iter(["Dup1234", "Dup1234", "New5678"])
    client, _ = _make_test_client(code_generator=lambda: next(codes))

    first = client.post("/api/links", json={"url": "https://example.com/1"})
    assert first.status_code == 201
    assert first.json()["code"] == "Dup1234"

    second = client.post("/api/links", json={"url": "https://example.com/2"})
    assert second.status_code == 201
    assert second.json()["code"] == "New5678"


def test_code_collision_exhaustion_returns_503() -> None:
    client, _ = _make_test_client(code_generator=lambda: "Same123")

    first = client.post("/api/links", json={"url": "https://example.com/1"})
    assert first.status_code == 201

    second = client.post("/api/links", json={"url": "https://example.com/2"})
    assert second.status_code == 503


def test_delete_requires_valid_owner_token() -> None:
    client, _ = _make_test_client()
    created = client.post("/api/links", json={"url": "https://example.com/doc"}).json()
    code = created["code"]

    # Missing token -> 401
    assert client.delete(f"/api/links/{code}").status_code == 401

    # Wrong token -> 403 and link remains active
    wrong = client.delete(
        f"/api/links/{code}",
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert wrong.status_code == 403
    assert client.get(f"/{code}", follow_redirects=False).status_code == 302

    # Unknown link -> 404
    missing = client.delete(
        "/api/links/noSuch1",
        headers={"Authorization": "Bearer some-token"},
    )
    assert missing.status_code == 404


def test_rate_limit_enforced_and_ignores_untrusted_xff() -> None:
    now = [1000.0]
    limiter = InMemoryRateLimiter(max_requests=2, window_seconds=60, clock=lambda: now[0])
    client, _ = _make_test_client(rate_limiter=limiter)

    assert client.post("/api/links", json={"url": "https://example.com/1"}).status_code == 201
    assert client.post("/api/links", json={"url": "https://example.com/2"}).status_code == 201

    # Spoofed X-Forwarded-For must NOT bypass the limit when trusted_proxies is empty.
    blocked = client.post(
        "/api/links",
        json={"url": "https://example.com/3"},
        headers={"X-Forwarded-For": "203.0.113.99"},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1

    # Advancing past the window allows new requests.
    now[0] += 61.0
    assert client.post("/api/links", json={"url": "https://example.com/4"}).status_code == 201


def test_rate_limit_respects_xff_only_when_proxy_trusted() -> None:
    limiter = InMemoryRateLimiter(max_requests=1, window_seconds=60)
    # TestClient peer host is "testclient"; verify IP-based proxy trust via direct unit check too.
    settings = Settings(
        base_url="https://rcpt.example",
        trusted_proxies="127.0.0.1/32",
    )
    client, _ = _make_test_client(settings=settings, rate_limiter=limiter)
    # Peer is "testclient" (not 127.0.0.1), so XFF is still ignored.
    assert (
        client.post(
            "/api/links",
            json={"url": "https://example.com/1"},
            headers={"X-Forwarded-For": "198.51.100.1"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/links",
            json={"url": "https://example.com/2"},
            headers={"X-Forwarded-For": "198.51.100.2"},
        ).status_code
        == 429
    )

    # Direct verification of trusted proxy extraction when peer IP is trusted.
    class _Client:
        host = "127.0.0.1"

    class _Req:
        client = _Client()
        headers = {"x-forwarded-for": "198.51.100.7, 10.0.0.2"}

    assert get_client_ip(_Req(), ["127.0.0.1/32", "10.0.0.0/8"]) == "198.51.100.7"  # type: ignore[arg-type]
    assert get_client_ip(_Req(), []) == "127.0.0.1"  # type: ignore[arg-type]


def test_create_and_redirect_make_no_outbound_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _make_test_client()

    def _forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"Outbound network request is forbidden: {args} {kwargs}")

    monkeypatch.setattr(socket, "create_connection", _forbid)
    monkeypatch.setattr(socket, "getaddrinfo", _forbid)
    monkeypatch.setattr(urllib.request, "urlopen", _forbid)
    monkeypatch.setattr(httpx, "get", _forbid)
    monkeypatch.setattr(httpx, "request", _forbid)

    create_resp = client.post("/api/links", json={"url": "https://example.com/no-fetch"})
    assert create_resp.status_code == 201
    code = create_resp.json()["code"]

    redir_resp = client.get(f"/{code}", follow_redirects=False)
    assert redir_resp.status_code == 302
    assert redir_resp.headers["location"] == "https://example.com/no-fetch"


def test_redirect_does_not_capture_health_or_api_routes() -> None:
    client, _ = _make_test_client()

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"

    # GET /api/links returns 405 Method Not Allowed (handled by /api/links, not /{code}).
    api_resp = client.get("/api/links")
    assert api_resp.status_code == 405


def test_create_enqueues_initial_snapshot_job_in_same_transaction() -> None:
    client, session_factory = _make_test_client()

    resp = client.post("/api/links", json={"url": "https://example.com/public-article"})
    assert resp.status_code == 201
    body = resp.json()
    assert body["snapshot_skipped"] is False
    assert body["warnings"] == []

    with session_factory() as db:
        link = db.execute(select(Link).where(Link.code == body["code"])).scalar_one()
        assert link.snapshot_skip_reason is None
        jobs = db.execute(select(Job).where(Job.link_id == link.id)).scalars().all()
        assert len(jobs) == 1
        assert jobs[0].type == "initial_snapshot"
        assert jobs[0].status == "pending"
        assert jobs[0].attempts == 0


@pytest.mark.parametrize(
    "sensitive_url",
    [
        "https://example.com/doc?api_key=secret123456",
        "https://example.com/callback?access_token=abc123",
        "https://example.com/reset#token=my-secret-token",
        "https://example.com/app?auth=ghp_1234567890abcdef123456",
    ],
)
def test_sensitive_url_warns_records_reason_and_skips_snapshot_job(sensitive_url: str) -> None:
    client, session_factory = _make_test_client()

    resp = client.post("/api/links", json={"url": sensitive_url})
    assert resp.status_code == 201
    body = resp.json()
    assert body["snapshot_skipped"] is True
    assert len(body["warnings"]) == 1
    assert "will not fetch or snapshot" in body["warnings"][0]

    with session_factory() as db:
        link = db.execute(select(Link).where(Link.code == body["code"])).scalar_one()
        assert link.snapshot_skip_reason is not None
        jobs = db.execute(select(Job).where(Job.link_id == link.id)).scalars().all()
        assert jobs == []


def test_create_runs_url_only_risk_rules_synchronously_for_every_link_including_tokens() -> None:
    client, session_factory = _make_test_client()

    # 1) Raw IP -> immediately high risk before worker ever runs, and /{code} shows warning!
    ip_resp = client.post("/api/links", json={"url": "http://93.184.216.34/login"})
    assert ip_resp.status_code == 201
    ip_code = ip_resp.json()["code"]
    preview_ip = client.get(f"/api/links/{ip_code}").json()
    assert preview_ip["risk"] is not None
    assert preview_ip["risk"]["level"] == "high"
    warn = client.get(f"/{ip_code}", follow_redirects=False)
    assert warn.status_code == 200
    assert "RISK LEVEL: HIGH" in warn.text

    # 2) Token URL with look-alike brand -> gets synchronous URL-only risk check, NO job queued!
    tok_resp = client.post(
        "/api/links",
        json={"url": "https://paypa1.com/signin?access_token=secret123"},
    )
    assert tok_resp.status_code == 201
    tok_code = tok_resp.json()["code"]
    preview_tok = client.get(f"/api/links/{tok_code}").json()
    assert preview_tok["risk"] is not None
    assert preview_tok["risk"]["level"] == "caution"
    with session_factory() as db:
        link = db.execute(select(Link).where(Link.code == tok_code)).scalar_one()
        assert db.execute(select(Job).where(Job.link_id == link.id)).scalars().all() == []

    # 3) Normal URL -> low risk stored immediately.
    ok_resp = client.post("/api/links", json={"url": "https://pineapple.com/store"})
    assert ok_resp.status_code == 201
    ok_code = ok_resp.json()["code"]
    preview_ok = client.get(f"/api/links/{ok_code}").json()
    assert preview_ok["risk"] is not None
    assert preview_ok["risk"]["level"] == "low"
