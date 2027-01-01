"""Tests for Part 2 features: Watch (Atom + email), Check URL, and server-generated PNG cards."""

from __future__ import annotations

import re
from collections.abc import Generator
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from shorttrace_fetch import FetchResult
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.alerts import AlertNotifier
from app.config import Settings
from app.db import get_db
from app.mailer import Mailer
from app.main import create_app
from app.models import Base, Change, Link, LinkWatcher, NetChange, Snapshot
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


def _make_env(
    *,
    fetch_fn=None,
    rdap_fetch_fn=None,
) -> tuple[TestClient, sessionmaker[Session], _StubMailer]:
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
    )
    app = create_app(
        settings=cfg,
        mailer=mailer,
        check_fetch_fn=fetch_fn,
        check_rdap_fetch_fn=rdap_fetch_fn,
    )

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app), sf, mailer


def _seed_changed_link(
    sf: sessionmaker[Session],
    *,
    code: str = "chg0001",
    gate_type: str | None = None,
    status: str = "active",
    dismissed: bool = False,
    card_title: str | None = None,
) -> int:
    with sf() as db:
        lnk = Link(
            code=code,
            target_url="https://shop.example/item",
            status=status,
            owner_token_hash=hash_owner_token("owner-tok"),
            gate_type=gate_type,
            gate_hash=hash_owner_token("pw") if gate_type else None,
            card_title=card_title,
        )
        db.add(lnk)
        db.flush()
        s1 = Snapshot(
            link_id=lnk.id,
            fetched_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
            http_status=200,
            final_url=lnk.target_url,
            title="Item",
            paragraphs=["Price ₹1,000"],
            content_hash="h1",
        )
        s2 = Snapshot(
            link_id=lnk.id,
            fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC),
            http_status=200,
            final_url=lnk.target_url,
            title="Item",
            paragraphs=["Price ₹1,500"],
            content_hash="h2",
        )
        db.add_all([s1, s2])
        db.flush()
        db.add(
            Change(
                link_id=lnk.id,
                from_snapshot=s1.id,
                to_snapshot=s2.id,
                kind="price",
                before_excerpt="Price ₹1,000",
                after_excerpt="Price ₹1,500",
                importance="high",
                confirmed=True,
                dismissed=dismissed,
                notice_worthy=True,
            )
        )
        db.add(
            NetChange(
                link_id=lnk.id,
                from_snapshot=s1.id,
                to_snapshot=s2.id,
                kind="price",
                before_excerpt="Price ₹1,000",
                after_excerpt="Price ₹1,500",
                importance="high",
                notice_worthy=True,
                dismissed=dismissed,
            )
        )
        db.commit()
        return lnk.id


def test_atom_feed_and_email_watch_confirm_and_one_click_unsubscribe() -> None:
    client, sf, mailer = _make_env()
    _seed_changed_link(sf, code="wat0001")
    _seed_changed_link(sf, code="gat0001", gate_type="password")
    _seed_changed_link(sf, code="blk0001", status="blocked")

    # 1) Atom feed works for active public link, hides gated/blocked links
    feed = client.get("/api/links/wat0001/feed.atom")
    assert feed.status_code == 200
    assert "application/atom+xml" in feed.headers["content-type"]
    assert "<feed " in feed.text
    assert "Price ₹1,500" in feed.text
    assert client.get("/api/links/gat0001/feed.atom").status_code == 404
    assert client.get("/api/links/blk0001/feed.atom").status_code == 410

    # 2) Email watch sends confirm + one-click unsubscribe headers
    resp = client.post("/api/links/wat0001/watch", json={"email": "reader@example.com"})
    assert resp.status_code == 202
    assert len(mailer.sent) == 1
    to, _subj, body, headers = mailer.sent[0]
    assert to == "reader@example.com"
    assert "List-Unsubscribe" in headers
    assert headers.get("List-Unsubscribe-Post") == "List-Unsubscribe=One-Click"

    confirm_match = re.search(r"/api/watch/confirm\?token=([A-Za-z0-9_-]+)", body)
    unsub_match = re.search(r"/api/watch/unsubscribe\?token=([A-Za-z0-9_-]+)", body)
    assert confirm_match and unsub_match

    # 3) Confirm email via POST (GET only renders confirmation button)
    c_page = client.get(f"/api/watch/confirm?token={confirm_match.group(1)}")
    assert c_page.status_code == 200
    assert 'method="post"' in c_page.text.lower()
    c_resp = client.post("/api/watch/confirm", data={"token": confirm_match.group(1)})
    assert c_resp.status_code == 200
    with sf() as db:
        w = db.execute(select(LinkWatcher)).scalar_one()
        assert w.confirmed is True
        assert w.confirm_token_hash is None

    # 4) One-click POST unsubscribe
    u_resp = client.post(f"/api/watch/unsubscribe?token={unsub_match.group(1)}")
    assert u_resp.status_code == 200
    with sf() as db:
        w = db.execute(select(LinkWatcher)).scalar_one()
        assert w.confirmed is False
        assert w.unsubscribed_at is not None


def test_check_url_without_shortening_never_fetches_tokens_and_never_says_safe() -> None:
    fetch_calls: list[str] = []

    def _fake_fetch(url: str) -> FetchResult:
        fetch_calls.append(url)
        html_text = (
            "<html><head><title>PayPal Sign in</title></head>"
            '<body><form action="/steal"><input type="password"></form></body></html>'
        )
        return FetchResult(
            final_url=url,
            http_status=200,
            content_type="text/html",
            text=html_text,
            byte_length=len(html_text.encode("utf-8")),
            redirect_count=0,
        )

    def _rdap_fail(_u: str) -> FetchResult:
        raise ValueError("offline")

    client, sf, _ = _make_env(fetch_fn=_fake_fetch, rdap_fetch_fn=_rdap_fail)

    # 1) Token URL is NEVER fetched!
    tok_resp = client.post(
        "/api/check",
        json={"url": "https://example.com/reset?access_token=secret123"},
    )
    assert tok_resp.status_code == 200
    tok_body = tok_resp.json()
    assert tok_body["fetched"] is False
    assert fetch_calls == []
    assert "safe" not in tok_body["level"].lower()
    assert all("safe" not in r.lower() for r in tok_body["reasons"])

    # 2) Unrelated domain with PayPal password form -> high, without creating any link!
    phish_resp = client.post(
        "/api/check",
        json={"url": "https://unrelated-portal.example/auth"},
    )
    assert phish_resp.status_code == 200
    phish_body = phish_resp.json()
    assert phish_body["fetched"] is True
    assert phish_body["level"] == "high"
    assert "safe" not in str(phish_body).lower()
    with sf() as db:
        assert db.execute(select(Link)).scalars().all() == []


def test_server_png_card_privacy_and_custom_card_priority() -> None:
    client, sf, _ = _make_env()
    _seed_changed_link(sf, code="png0001")
    _seed_changed_link(sf, code="pnggat1", gate_type="password")
    _seed_changed_link(sf, code="pngblk1", status="blocked")
    _seed_changed_link(sf, code="pngdis1", dismissed=True)
    _seed_changed_link(sf, code="pngcus1", card_title="Owner Custom Card")

    # Changed public link -> valid PNG!
    png_resp = client.get("/api/links/png0001/card.png")
    assert png_resp.status_code == 200
    assert png_resp.headers["content-type"] == "image/png"
    assert png_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

    # Chat unfurler gets og:image pointing to card.png
    unfurl = client.get(
        "/png0001",
        headers={"User-Agent": "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)"},
        follow_redirects=False,
    )
    assert unfurl.status_code == 200
    assert "/api/links/png0001/card.png" in unfurl.text

    # Gated, blocked, dismissed, and custom-card links NEVER expose the change PNG!
    assert client.get("/api/links/pnggat1/card.png").status_code == 404
    assert client.get("/api/links/pngblk1/card.png").status_code == 410
    assert client.get("/api/links/pngdis1/card.png").status_code == 404
    assert client.get("/api/links/pngcus1/card.png").status_code == 404

    # Owner's custom preview card takes priority over the change card!
    custom_unfurl = client.get(
        "/pngcus1",
        headers={"User-Agent": "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)"},
        follow_redirects=False,
    )
    assert custom_unfurl.status_code == 200
    assert "Owner Custom Card" in custom_unfurl.text
    assert "/api/links/pngcus1/card.png" not in custom_unfurl.text
