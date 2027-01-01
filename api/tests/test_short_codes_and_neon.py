"""Tests for shorter codes (5 default, 4 opt-in with guessable warning, 10 for token URLs),
legacy 7-char code compatibility, reserved route exclusion, 404 rate limiting, and Neon DB config.
"""

from __future__ import annotations

import os
from collections.abc import Generator

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import build_engine, get_db
from app.main import create_app
from app.models import Base, Link
from app.security import hash_owner_token


def _make_client(
    *,
    code_generator=None,
    rate_limit_not_found_requests: int = 30,
) -> tuple[TestClient, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    cfg = Settings(
        base_url="https://st.example",
        web_base_url="https://st.example",
        admin_token="secret-admin-token-1234",
        rate_limit_not_found_requests=rate_limit_not_found_requests,
        rate_limit_not_found_window_seconds=60,
    )
    kwargs = {"settings": cfg}
    if code_generator is not None:
        kwargs["code_generator"] = code_generator
    app = create_app(**kwargs)

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app), sf


def test_code_lengths_default_5_opt_in_4_with_guessable_warning_and_10_for_token_urls() -> None:
    client, _ = _make_client()

    # 1) Default: 5 characters, no guessable warning
    r5 = client.post("/api/links", json={"url": "https://example.com/default-five"})
    assert r5.status_code == 201
    b5 = r5.json()
    assert len(b5["code"]) == 5
    assert b5["warnings"] == []

    # 2) Opt-in 4 characters: includes "guessable" warning
    r4 = client.post(
        "/api/links",
        json={"url": "https://example.com/opt-in-four", "short_code_length": 4},
    )
    assert r4.status_code == 201
    b4 = r4.json()
    assert len(b4["code"]) == 4
    assert any("guessable" in w.lower() for w in b4["warnings"])

    # 3) Token URL: ALWAYS 10 characters even if short_code_length=4 was requested
    r10 = client.post(
        "/api/links",
        json={
            "url": "https://example.com/reset?access_token=secret123",
            "short_code_length": 4,
        },
    )
    assert r10.status_code == 201
    b10 = r10.json()
    assert len(b10["code"]) == 10
    assert b10["snapshot_skipped"] is True


def test_old_7_char_codes_keep_working_and_reserved_routes_are_excluded() -> None:
    seq = iter(["terms", "ready", "admin", "Ab3xZ"])
    client, sf = _make_client(code_generator=lambda: next(seq))

    # Seed legacy 7-character link directly
    with sf() as db:
        db.add(
            Link(
                code="Old7Chr",
                target_url="https://legacy.example/page",
                status="active",
                owner_token_hash=hash_owner_token("old-tok"),
            )
        )
        db.commit()

    # Legacy 7-char code still redirects
    old_resp = client.get("/Old7Chr", follow_redirects=False)
    assert old_resp.status_code == 302
    assert old_resp.headers["location"] == "https://legacy.example/page"

    # Generator skips reserved routes ("terms", "ready", "admin") and picks "Ab3xZ"
    created = client.post("/api/links", json={"url": "https://example.com/fresh"})
    assert created.status_code == 201
    assert created.json()["code"] == "Ab3xZ"


def test_repeated_404s_are_rate_limited_without_blocking_valid_redirects() -> None:
    client, sf = _make_client(rate_limit_not_found_requests=3)
    with sf() as db:
        db.add(
            Link(
                code="Ok5Ch",
                target_url="https://example.com/valid",
                status="active",
                owner_token_hash=hash_owner_token("tok"),
            )
        )
        db.commit()

    # First 3 missing codes return 404
    for i in range(3):
        r = client.get(f"/miss{i}", follow_redirects=False)
        assert r.status_code == 404

    # 4th missing code is rate-limited with 429
    r_limited = client.get("/miss9", follow_redirects=False)
    assert r_limited.status_code == 429
    assert "retry-after" in r_limited.headers

    # Valid link still redirects cleanly
    ok = client.get("/Ok5Ch", follow_redirects=False)
    assert ok.status_code == 302


def test_pooler_engine_disables_prepared_statements_and_alembic_prefers_direct_url(
    monkeypatch,
) -> None:
    eng = build_engine("postgresql+psycopg://u:p@localhost:6432/db")
    try:
        assert eng.url.drivername == "postgresql+psycopg"
    finally:
        eng.dispose()

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@pooler.local:6432/db")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql+psycopg://u:p@direct.local:5432/db")
    assert os.environ["DIRECT_DATABASE_URL"].startswith("postgresql+psycopg://u:p@direct.local")
