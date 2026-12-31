"""Tests for Phase 4 preview API, notice interstitial rules, escaping, and reporting."""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import get_db
from app.main import create_app
from app.models import Change, Job, Link, Report, Snapshot
from app.security import hash_owner_token


def _make_client() -> tuple[TestClient, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        Link.__table__,
        Snapshot.__table__,
        Change.__table__,
        Report.__table__,
        Job.__table__,
    ):
        table.create(bind=engine)

    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    settings = Settings(
        base_url="https://rcpt.example",
        web_base_url="https://app.rcpt.example",
        rate_limit_create_requests=100,
    )
    app = create_app(settings=settings)

    def _override_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app), session_factory


def _seed_link(
    session_factory: sessionmaker[Session],
    *,
    code: str,
    target_url: str = "https://example.com/product",
    status: str = "active",
    snapshot_skip_reason: str | None = None,
) -> int:
    with session_factory() as db:
        link = Link(
            code=code,
            target_url=target_url,
            status=status,
            owner_token_hash=hash_owner_token("owner-secret"),
            snapshot_skip_reason=snapshot_skip_reason,
        )
        db.add(link)
        db.commit()
        return link.id


def _seed_snapshot(
    session_factory: sessionmaker[Session],
    *,
    link_id: int,
    title: str = "Product Page",
    paragraphs: list[str] | None = None,
    fetched_at: datetime | None = None,
    is_candidate: bool = False,
) -> int:
    with session_factory() as db:
        snap = Snapshot(
            link_id=link_id,
            fetched_at=fetched_at or datetime(2026, 12, 31, 10, 0, tzinfo=UTC),
            http_status=200,
            final_url="https://example.com/product",
            title=title,
            paragraphs=paragraphs or ["Private full paragraph text that must not leak."],
            content_hash="abc123",
            is_candidate=is_candidate,
        )
        db.add(snap)
        db.commit()
        return snap.id


def _seed_change(
    session_factory: sessionmaker[Session],
    *,
    link_id: int,
    from_snapshot: int,
    to_snapshot: int,
    kind: str,
    before_excerpt: str | None = "Price: ₹49,999",
    after_excerpt: str | None = "Price: ₹59,999",
    importance: str = "high",
    confirmed: bool = True,
) -> int:
    with session_factory() as db:
        change = Change(
            link_id=link_id,
            from_snapshot=from_snapshot,
            to_snapshot=to_snapshot,
            kind=kind,
            before_excerpt=before_excerpt,
            after_excerpt=after_excerpt,
            importance=importance,
            confirmed=confirmed,
        )
        db.add(change)
        db.commit()
        return change.id


def test_preview_api_covers_all_six_states_and_keeps_snapshot_text_private() -> None:
    client, sf = _make_client()

    # 1) pending
    _seed_link(sf, code="pend001")
    r_pend = client.get("/api/links/pend001")
    assert r_pend.status_code == 200
    assert r_pend.json()["state"] == "pending"
    assert r_pend.json()["changes"] == []

    # 2) unchanged
    lid_u = _seed_link(sf, code="unch001")
    _seed_snapshot(sf, link_id=lid_u, paragraphs=["SECRET FULL SNAPSHOT BODY"])
    r_unch = client.get("/api/links/unch001")
    assert r_unch.status_code == 200
    assert r_unch.json()["state"] == "unchanged"
    assert "SECRET FULL SNAPSHOT BODY" not in r_unch.text

    # 3) changed (only confirmed changes returned; candidate snapshots ignored)
    lid_c = _seed_link(sf, code="chng001")
    s1 = _seed_snapshot(sf, link_id=lid_c, fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC))
    s2 = _seed_snapshot(sf, link_id=lid_c, fetched_at=datetime(2026, 12, 31, 10, 0, tzinfo=UTC))
    _seed_change(sf, link_id=lid_c, from_snapshot=s1, to_snapshot=s2, kind="price", confirmed=True)
    _seed_change(
        sf, link_id=lid_c, from_snapshot=s1, to_snapshot=s2, kind="date", confirmed=False
    )
    r_chng = client.get("/api/links/chng001")
    assert r_chng.status_code == 200
    body_c = r_chng.json()
    assert body_c["state"] == "changed"
    assert body_c["notice_worthy"] is True
    assert len(body_c["changes"]) == 1
    assert body_c["changes"][0]["kind"] == "price"

    # 4) dead
    _seed_link(sf, code="dead001", status="dead")
    assert client.get("/api/links/dead001").json()["state"] == "dead"

    # 5) blocked
    _seed_link(sf, code="blok001", status="blocked")
    assert client.get("/api/links/blok001").json()["state"] == "blocked"

    # 6) snapshot_skipped
    _seed_link(
        sf,
        code="skip001",
        snapshot_skip_reason="URL contains sensitive query parameter 'api_key'.",
    )
    r_skip = client.get("/api/links/skip001").json()
    assert r_skip["state"] == "snapshot_skipped"
    assert "api_key" in r_skip["snapshot_skip_reason"]

    # deleted -> 410, unknown -> 404
    _seed_link(sf, code="dele001", status="deleted")
    assert client.get("/api/links/dele001").status_code == 410
    assert client.get("/api/links/miss001").status_code == 404


@pytest.mark.parametrize(
    "notice_kind",
    [
        "price",
        "percentage",
        "duration",
        "date",
        "negation",
        "obligation",
        "availability",
        "removed",
    ],
)
def test_interstitial_shown_for_all_notice_worthy_change_kinds(notice_kind: str) -> None:
    client, sf = _make_client()
    lid = _seed_link(sf, code=f"n_{notice_kind[:5]}")
    s1 = _seed_snapshot(sf, link_id=lid, fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC))
    s2 = _seed_snapshot(sf, link_id=lid, fetched_at=datetime(2026, 12, 31, 10, 0, tzinfo=UTC))
    _seed_change(
        sf, link_id=lid, from_snapshot=s1, to_snapshot=s2, kind=notice_kind, confirmed=True
    )

    resp = client.get(f"/n_{notice_kind[:5]}", follow_redirects=False)
    assert resp.status_code == 200
    assert "noindex" in resp.headers["x-robots-tag"].lower()
    assert '<meta name="robots" content="noindex, nofollow" />' in resp.text
    assert "Continue to page" in resp.text
    assert "We saw on" in resp.text
    assert "UTC" in resp.text


@pytest.mark.parametrize("non_notice_kind", ["number", "edited", "title", "added"])
def test_non_notice_changes_redirect_directly_without_interstitial(non_notice_kind: str) -> None:
    client, sf = _make_client()
    lid = _seed_link(sf, code=f"r_{non_notice_kind[:5]}")
    s1 = _seed_snapshot(sf, link_id=lid)
    s2 = _seed_snapshot(sf, link_id=lid)
    _seed_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind=non_notice_kind,
        before_excerpt="Version 2 release notes",
        after_excerpt="Version 3 release notes",
        importance="medium",
        confirmed=True,
    )

    # Direct 302 redirect on /{code} (no interstitial).
    redir = client.get(f"/r_{non_notice_kind[:5]}", follow_redirects=False)
    assert redir.status_code == 302
    assert redir.headers["location"] == "https://example.com/product"

    # Still listed on /{code}+ preview API!
    preview = client.get(f"/api/links/r_{non_notice_kind[:5]}").json()
    assert preview["state"] == "changed"
    assert preview["notice_worthy"] is False
    assert len(preview["changes"]) == 1


def test_interstitial_escapes_hostile_html_in_title_and_excerpts() -> None:
    client, sf = _make_client()
    lid = _seed_link(sf, code="xss0001")
    s1 = _seed_snapshot(sf, link_id=lid, title='<script>alert("t")</script>')
    s2 = _seed_snapshot(sf, link_id=lid, title='<script>alert("t")</script>')
    _seed_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind="price",
        before_excerpt='<img src=x onerror="alert(1)"> ₹100',
        after_excerpt='<script>steal()</script> ₹200',
        confirmed=True,
    )

    resp = client.get("/xss0001", follow_redirects=False)
    assert resp.status_code == 200
    assert "<script>" not in resp.text
    assert "<img " not in resp.text
    assert "&lt;script&gt;alert(&quot;t&quot;)&lt;/script&gt;" in resp.text
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in resp.text


def test_plus_preview_route_redirects_to_web_with_noindex() -> None:
    client, _sf = _make_client()
    resp = client.get("/abc1234+", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "https://app.rcpt.example/abc1234+"
    assert "noindex" in resp.headers["x-robots-tag"].lower()


def test_report_not_a_real_change_persists_report() -> None:
    client, sf = _make_client()
    lid = _seed_link(sf, code="rep0001")
    s1 = _seed_snapshot(sf, link_id=lid)
    s2 = _seed_snapshot(sf, link_id=lid)
    cid = _seed_change(sf, link_id=lid, from_snapshot=s1, to_snapshot=s2, kind="price")

    resp = client.post(
        "/api/links/rep0001/report",
        json={"reason": "not_a_real_change", "change_id": cid},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["link_code"] == "rep0001"
    assert body["change_id"] == cid
    assert body["reason"] == "not_a_real_change"

    with sf() as db:
        rows = db.execute(select(Report).where(Report.link_id == lid)).scalars().all()
        assert len(rows) == 1
        assert rows[0].change_id == cid
        assert rows[0].reason == "not_a_real_change"

    # Rejects empty reason and unknown change_id.
    assert client.post("/api/links/rep0001/report", json={"reason": "   "}).status_code == 422
    assert (
        client.post(
            "/api/links/rep0001/report",
            json={"reason": "not_a_real_change", "change_id": 999999},
        ).status_code
        == 404
    )
