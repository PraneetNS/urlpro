"""Tests for server-rendered theme cookie support (with zero inline scripts)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import get_db
from app.main import create_app
from app.models import Base, BioPage, Change, Link, NetChange, RiskCheck, Snapshot, User
from app.security import hash_owner_token


def _make_client() -> tuple[TestClient, sessionmaker[Session]]:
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
    )
    app = create_app(settings=cfg)

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app), sf


def test_server_rendered_pages_honor_theme_cookie_without_inline_script() -> None:
    client, sf = _make_client()
    with sf() as db:
        # 1) Change notice link
        l_chg = Link(
            code="thmchg1",
            target_url="https://shop.example/p",
            status="active",
            owner_token_hash=hash_owner_token("tok1"),
        )
        db.add(l_chg)
        db.flush()
        s1 = Snapshot(
            link_id=l_chg.id,
            fetched_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
            http_status=200,
            final_url=l_chg.target_url,
            title="Item",
            paragraphs=["Price $10"],
            content_hash="h1",
        )
        s2 = Snapshot(
            link_id=l_chg.id,
            fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC),
            http_status=200,
            final_url=l_chg.target_url,
            title="Item",
            paragraphs=["Price $20"],
            content_hash="h2",
        )
        db.add_all([s1, s2])
        db.flush()
        db.add(
            Change(
                link_id=l_chg.id,
                from_snapshot=s1.id,
                to_snapshot=s2.id,
                kind="price",
                before_excerpt="Price $10",
                after_excerpt="Price $20",
                importance="high",
                confirmed=True,
                notice_worthy=True,
            )
        )
        db.add(
            NetChange(
                link_id=l_chg.id,
                from_snapshot=s1.id,
                to_snapshot=s2.id,
                kind="price",
                before_excerpt="Price $10",
                after_excerpt="Price $20",
                importance="high",
                notice_worthy=True,
            )
        )

        # 2) Risk warning link
        l_risk = Link(
            code="thmrsk1",
            target_url="https://paypal-login.evil.example/",
            status="active",
            owner_token_hash=hash_owner_token("tok2"),
        )
        db.add(l_risk)
        db.flush()
        db.add(
            RiskCheck(
                link_id=l_risk.id,
                level="high",
                reasons=["Look-alike brand domain."],
                checked_at=datetime.now(UTC),
            )
        )

        # 3) Password gate link
        l_gate = Link(
            code="thmgat1",
            target_url="https://docs.example/secret",
            status="active",
            owner_token_hash=hash_owner_token("tok3"),
            gate_type="password",
            gate_hash=hash_owner_token("pw"),
        )
        db.add(l_gate)

        # 4) Expired message page
        l_exp = Link(
            code="thmexp1",
            target_url="https://docs.example/old",
            status="active",
            owner_token_hash=hash_owner_token("tok4"),
            expires_at=datetime.now(UTC) - timedelta(hours=1),
        )
        db.add(l_exp)

        # 5) Bio page
        user = User(email="bio@example.com", password_hash="x")
        db.add(user)
        db.flush()
        db.add(BioPage(user_id=user.id, slug="thm-bio", title="My Links", bio="Hello", items=[]))
        db.commit()

    paths = ["/thmchg1", "/thmrsk1", "/thmgat1", "/thmexp1", "/p/thm-bio"]

    for path in paths:
        r_dark = client.get(
            path, cookies={"shorttrace_theme": "dark"}, follow_redirects=False
        )
        assert '<html lang="en" data-theme="dark">' in r_dark.text, f"Missing dark theme on {path}"
        assert "<script" not in r_dark.text.lower(), f"Inline script found on {path}"

        r_light = client.get(
            path, cookies={"shorttrace_theme": "light"}, follow_redirects=False
        )
        assert '<html lang="en" data-theme="light">' in r_light.text, (
            f"Missing light theme on {path}"
        )
        assert "<script" not in r_light.text.lower(), f"Inline script found on {path}"

        # Hostile cookie value must be ignored, never reflected
        r_bad = client.get(
            path,
            cookies={"shorttrace_theme": 'dark"><script>alert(1)</script>'},
            follow_redirects=False,
        )
        assert '<html lang="en">' in r_bad.text
        assert "<script" not in r_bad.text.lower()
