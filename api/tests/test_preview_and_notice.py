"""Tests for preview API, net-diff interstitial, 200-char excerpts, risk warnings, and admin."""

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
from app.models import Change, Job, Link, NetChange, Report, RiskCheck, Snapshot
from app.security import hash_owner_token


def _make_client(*, admin_token: str = "") -> tuple[TestClient, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for table in (
        Link.__table__,
        Snapshot.__table__,
        Change.__table__,
        NetChange.__table__,
        RiskCheck.__table__,
        Report.__table__,
        Job.__table__,
    ):
        table.create(bind=engine)

    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    settings = Settings(
        base_url="https://rcpt.example",
        web_base_url="https://app.rcpt.example",
        rate_limit_create_requests=100,
        admin_token=admin_token,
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
    sf: sessionmaker[Session],
    *,
    code: str,
    target_url: str = "https://example.com/product",
    status: str = "active",
    snapshot_skip_reason: str | None = None,
) -> int:
    with sf() as db:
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
    sf: sessionmaker[Session],
    *,
    link_id: int,
    title: str = "Product Page",
    paragraphs: list[str] | None = None,
    fetched_at: datetime | None = None,
    is_candidate: bool = False,
) -> int:
    with sf() as db:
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
    sf: sessionmaker[Session],
    *,
    link_id: int,
    from_snapshot: int,
    to_snapshot: int,
    kind: str,
    before_excerpt: str | None = "Price: ₹49,999",
    after_excerpt: str | None = "Price: ₹59,999",
    importance: str = "high",
    confirmed: bool = True,
    dismissed: bool = False,
    notice_worthy: bool = True,
) -> int:
    with sf() as db:
        change = Change(
            link_id=link_id,
            from_snapshot=from_snapshot,
            to_snapshot=to_snapshot,
            kind=kind,
            before_excerpt=before_excerpt,
            after_excerpt=after_excerpt,
            importance=importance,
            confirmed=confirmed,
            dismissed=dismissed,
            notice_worthy=notice_worthy,
        )
        db.add(change)
        db.commit()
        return change.id


def _seed_net_change(
    sf: sessionmaker[Session],
    *,
    link_id: int,
    from_snapshot: int,
    to_snapshot: int,
    kind: str,
    before_excerpt: str | None = "Price: ₹49,999",
    after_excerpt: str | None = "Price: ₹59,999",
    importance: str = "high",
    notice_worthy: bool = True,
    dismissed: bool = False,
) -> int:
    with sf() as db:
        nc = NetChange(
            link_id=link_id,
            from_snapshot=from_snapshot,
            to_snapshot=to_snapshot,
            kind=kind,
            before_excerpt=before_excerpt,
            after_excerpt=after_excerpt,
            importance=importance,
            notice_worthy=notice_worthy,
            dismissed=dismissed,
        )
        db.add(nc)
        db.commit()
        return nc.id


def _seed_risk(
    sf: sessionmaker[Session],
    *,
    link_id: int,
    level: str,
    reasons: list[str],
) -> int:
    with sf() as db:
        rc = RiskCheck(
            link_id=link_id,
            level=level,
            reasons=reasons,
            checked_at=datetime(2026, 12, 31, 10, 0, tzinfo=UTC),
        )
        db.add(rc)
        db.commit()
        return rc.id


def test_preview_api_covers_all_six_states_and_keeps_snapshot_text_private() -> None:
    client, sf = _make_client()

    _seed_link(sf, code="pend001")
    assert client.get("/api/links/pend001").json()["state"] == "pending"

    lid_u = _seed_link(sf, code="unch001")
    _seed_snapshot(sf, link_id=lid_u, paragraphs=["SECRET FULL SNAPSHOT BODY"])
    r_unch = client.get("/api/links/unch001")
    assert r_unch.json()["state"] == "unchanged"
    assert "SECRET FULL SNAPSHOT BODY" not in r_unch.text

    lid_c = _seed_link(sf, code="chng001")
    s1 = _seed_snapshot(sf, link_id=lid_c, fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC))
    s2 = _seed_snapshot(sf, link_id=lid_c, fetched_at=datetime(2026, 12, 31, 10, 0, tzinfo=UTC))
    _seed_change(sf, link_id=lid_c, from_snapshot=s1, to_snapshot=s2, kind="price", confirmed=True)
    _seed_change(sf, link_id=lid_c, from_snapshot=s1, to_snapshot=s2, kind="date", confirmed=False)
    body_c = client.get("/api/links/chng001").json()
    assert body_c["state"] == "changed"
    assert len(body_c["changes"]) == 1

    _seed_link(sf, code="dead001", status="dead")
    assert client.get("/api/links/dead001").json()["state"] == "dead"

    _seed_link(sf, code="blok001", status="blocked")
    assert client.get("/api/links/blok001").json()["state"] == "blocked"

    _seed_link(
        sf, code="skip001", snapshot_skip_reason="URL contains sensitive query parameter 'api_key'."
    )
    r_skip = client.get("/api/links/skip001").json()
    assert r_skip["state"] == "snapshot_skipped"
    assert "api_key" in r_skip["snapshot_skip_reason"]

    _seed_link(sf, code="dele001", status="deleted")
    assert client.get("/api/links/dele001").status_code == 410
    assert client.get("/api/links/miss001").status_code == 404


@pytest.mark.parametrize(
    ("notice_kind", "before_p", "after_p"),
    [
        ("price", ["Plan costs ₹49,999 per year."], ["Plan costs ₹59,999 per year."]),
        ("percentage", ["Discount is 20% off."], ["Discount is 10% off."]),
        ("duration", ["Returns allowed within 30 days."], ["Returns allowed within 7 days."]),
        ("date", ["Deadline is 2026-03-31."], ["Deadline is 2026-02-15."]),
        ("negation", ["Subscriptions are refundable."], ["Subscriptions are not refundable."]),
        ("obligation", ["Company shall notify users."], ["Company may notify users."]),
        ("availability", ["Status: In stock now."], ["Status: Out of stock now."]),
        ("removed", ["Clause one.", "Liability indemnity clause."], ["Clause one."]),
        ("added", ["Terms"], ["Terms", "A $15 monthly fee now applies."]),
    ],
)
def test_interstitial_shown_for_all_notice_worthy_change_kinds(
    notice_kind: str, before_p: list[str], after_p: list[str]
) -> None:
    client, sf = _make_client()
    code = f"n_{notice_kind[:5]}"
    lid = _seed_link(sf, code=code)
    s1 = _seed_snapshot(
        sf, link_id=lid, paragraphs=before_p, fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC)
    )
    s2 = _seed_snapshot(
        sf, link_id=lid, paragraphs=after_p, fetched_at=datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    )
    _seed_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind=notice_kind,
        confirmed=True,
        notice_worthy=True,
    )
    _seed_net_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind=notice_kind,
        before_excerpt=None if notice_kind == "added" else before_p[-1],
        after_excerpt=None if notice_kind == "removed" else after_p[-1],
        notice_worthy=True,
    )

    resp = client.get(f"/{code}", follow_redirects=False)
    assert resp.status_code == 200
    assert "noindex" in resp.headers["x-robots-tag"].lower()
    assert '<meta name="robots" content="noindex, nofollow" />' in resp.text
    assert "Continue to page" in resp.text
    assert "We saw on" in resp.text
    assert "UTC" in resp.text


@pytest.mark.parametrize(
    ("non_notice_kind", "before_p", "after_p"),
    [
        ("number", ["See Section 4 for details."], ["See Section 5 for details."]),
        ("edited", ["Our friendly team helps quickly."], ["Our support team helps swiftly."]),
    ],
)
def test_non_notice_changes_redirect_directly_without_interstitial(
    non_notice_kind: str, before_p: list[str], after_p: list[str]
) -> None:
    client, sf = _make_client()
    code = f"r_{non_notice_kind[:5]}"
    lid = _seed_link(sf, code=code)
    s1 = _seed_snapshot(
        sf, link_id=lid, paragraphs=before_p, fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC)
    )
    s2 = _seed_snapshot(
        sf, link_id=lid, paragraphs=after_p, fetched_at=datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    )
    _seed_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind=non_notice_kind,
        before_excerpt=before_p[0],
        after_excerpt=after_p[0],
        importance="medium",
        confirmed=True,
        notice_worthy=False,
    )
    _seed_net_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind=non_notice_kind,
        before_excerpt=before_p[0],
        after_excerpt=after_p[0],
        importance="medium",
        notice_worthy=False,
    )

    redir = client.get(f"/{code}", follow_redirects=False)
    assert redir.status_code == 302
    assert redir.headers["location"] == "https://example.com/product"

    preview = client.get(f"/api/links/{code}").json()
    assert preview["state"] == "changed"
    assert len(preview["changes"]) == 1


def test_net_diff_interstitial_a_b_a_shows_no_interstitial_and_a_b_c_shows_a_to_c() -> None:
    client, sf = _make_client()

    # Case 1: A -> B -> A shows NO interstitial (302), while /{code}+ keeps full history.
    lid_aba = _seed_link(sf, code="netaba1")
    a1 = _seed_snapshot(
        sf,
        link_id=lid_aba,
        paragraphs=["Laptop costs ₹49,999."],
        fetched_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
    )
    b1 = _seed_snapshot(
        sf,
        link_id=lid_aba,
        paragraphs=["Laptop costs ₹59,999."],
        fetched_at=datetime(2026, 12, 30, 12, 0, tzinfo=UTC),
    )
    a2 = _seed_snapshot(
        sf,
        link_id=lid_aba,
        paragraphs=["Laptop costs ₹49,999."],
        fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC),
    )
    _seed_change(
        sf,
        link_id=lid_aba,
        from_snapshot=a1,
        to_snapshot=b1,
        kind="price",
        before_excerpt="Laptop costs ₹49,999.",
        after_excerpt="Laptop costs ₹59,999.",
    )
    _seed_change(
        sf,
        link_id=lid_aba,
        from_snapshot=b1,
        to_snapshot=a2,
        kind="price",
        before_excerpt="Laptop costs ₹59,999.",
        after_excerpt="Laptop costs ₹49,999.",
    )

    resp_aba = client.get("/netaba1", follow_redirects=False)
    assert resp_aba.status_code == 302
    assert len(client.get("/api/links/netaba1").json()["changes"]) == 2

    # Case 2: A -> B -> C shows net diff A -> C (₹49,999 -> ₹69,999); /{code}+ keeps full history.
    lid_abc = _seed_link(sf, code="netabc1")
    sa = _seed_snapshot(
        sf,
        link_id=lid_abc,
        paragraphs=["Laptop costs ₹49,999."],
        fetched_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
    )
    sb = _seed_snapshot(
        sf,
        link_id=lid_abc,
        paragraphs=["Laptop costs ₹59,999."],
        fetched_at=datetime(2026, 12, 30, 12, 0, tzinfo=UTC),
    )
    sc = _seed_snapshot(
        sf,
        link_id=lid_abc,
        paragraphs=["Laptop costs ₹69,999."],
        fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC),
    )
    _seed_change(
        sf,
        link_id=lid_abc,
        from_snapshot=sa,
        to_snapshot=sb,
        kind="price",
        before_excerpt="Laptop costs ₹49,999.",
        after_excerpt="Laptop costs ₹59,999.",
    )
    _seed_change(
        sf,
        link_id=lid_abc,
        from_snapshot=sb,
        to_snapshot=sc,
        kind="price",
        before_excerpt="Laptop costs ₹59,999.",
        after_excerpt="Laptop costs ₹69,999.",
    )
    # Worker stored net_changes for A -> C; API reads stored net_changes only.
    _seed_net_change(
        sf,
        link_id=lid_abc,
        from_snapshot=sa,
        to_snapshot=sc,
        kind="price",
        before_excerpt="Laptop costs ₹49,999.",
        after_excerpt="Laptop costs ₹69,999.",
        notice_worthy=True,
    )

    resp_abc = client.get("/netabc1", follow_redirects=False)
    assert resp_abc.status_code == 200
    assert "49,999" in resp_abc.text
    assert "69,999" in resp_abc.text
    assert "59,999" not in resp_abc.text
    assert len(client.get("/api/links/netabc1").json()["changes"]) == 2


def test_public_excerpts_capped_at_200_chars_keeping_changed_words_visible() -> None:
    client, sf = _make_client()
    lid = _seed_link(sf, code="cap2001")
    prefix = "This long legal preamble describes general service obligations and terms. " * 6
    long_before = f"{prefix}Subscription fee is ₹49,999 per year."
    long_after = f"{prefix}Subscription fee is ₹79,999 per year."
    s1 = _seed_snapshot(
        sf,
        link_id=lid,
        paragraphs=[long_before],
        fetched_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
    )
    s2 = _seed_snapshot(
        sf,
        link_id=lid,
        paragraphs=[long_after],
        fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC),
    )
    _seed_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind="price",
        before_excerpt=long_before,
        after_excerpt=long_after,
    )

    preview = client.get("/api/links/cap2001").json()
    ch = preview["changes"][0]
    assert len(ch["before_excerpt"]) <= 200
    assert len(ch["after_excerpt"]) <= 200
    assert "49,999" in ch["before_excerpt"]
    assert "79,999" in ch["after_excerpt"]


def test_high_risk_warning_takes_priority_over_change_notice() -> None:
    client, sf = _make_client()
    lid = _seed_link(sf, code="riskhi1", target_url="https://paypa1.com/login")
    s1 = _seed_snapshot(
        sf,
        link_id=lid,
        paragraphs=["Price ₹100"],
        fetched_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
    )
    s2 = _seed_snapshot(
        sf,
        link_id=lid,
        paragraphs=["Price ₹200"],
        fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC),
    )
    _seed_change(sf, link_id=lid, from_snapshot=s1, to_snapshot=s2, kind="price", confirmed=True)
    _seed_risk(
        sf,
        link_id=lid,
        level="high",
        reasons=["Domain 'paypa1.com' closely resembles the 'paypal' brand domain."],
    )

    resp = client.get("/riskhi1", follow_redirects=False)
    assert resp.status_code == 200
    assert "noindex" in resp.headers["x-robots-tag"].lower()
    assert "RISK LEVEL: HIGH" in resp.text
    assert "paypa1.com" in resp.text
    assert "safe" not in resp.text.lower()
    # High-risk warning took priority over the change notice!
    assert "This page changed since this link was shared" not in resp.text


def test_interstitial_escapes_hostile_html_in_title_and_excerpts() -> None:
    client, sf = _make_client()
    lid = _seed_link(sf, code="xss0001")
    s1 = _seed_snapshot(
        sf,
        link_id=lid,
        title='<script>alert("t")</script>',
        paragraphs=['<img src=x onerror="alert(1)"> ₹100'],
        fetched_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
    )
    s2 = _seed_snapshot(
        sf,
        link_id=lid,
        title='<script>alert("t")</script>',
        paragraphs=["<script>steal()</script> ₹200"],
        fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC),
    )
    _seed_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind="price",
        before_excerpt='<img src=x onerror="alert(1)"> ₹100',
        after_excerpt="<script>steal()</script> ₹200",
        confirmed=True,
    )
    _seed_net_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind="price",
        before_excerpt='<img src=x onerror="alert(1)"> ₹100',
        after_excerpt="<script>steal()</script> ₹200",
        notice_worthy=True,
    )

    resp = client.get("/xss0001", follow_redirects=False)
    assert resp.status_code == 200
    assert "<script>" not in resp.text
    assert "<img " not in resp.text
    assert "&lt;script&gt;alert(&quot;t&quot;)&lt;/script&gt;" in resp.text


def test_admin_routes_refuse_unauthenticated_and_support_dismiss_and_block() -> None:
    # 1) No default password: when admin_token is empty, admin routes return 503.
    unconfigured_client, _ = _make_client(admin_token="")
    assert unconfigured_client.get("/api/admin/reports").status_code == 503

    # 2) Configured admin_token: missing or wrong token returns 401.
    client, sf = _make_client(admin_token="super-secret-admin-key")
    assert client.get("/api/admin/reports").status_code == 401
    assert (
        client.get("/api/admin/reports", headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )

    # Seed a link with a confirmed change and a "not_a_real_change" report.
    lid = _seed_link(sf, code="adm0001")
    s1 = _seed_snapshot(
        sf,
        link_id=lid,
        paragraphs=["Fee ₹100"],
        fetched_at=datetime(2026, 12, 30, 8, 0, tzinfo=UTC),
    )
    s2 = _seed_snapshot(
        sf,
        link_id=lid,
        paragraphs=["Fee ₹200"],
        fetched_at=datetime(2026, 12, 31, 8, 0, tzinfo=UTC),
    )
    cid = _seed_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind="price",
        before_excerpt="Fee ₹100",
        after_excerpt="Fee ₹200",
        confirmed=True,
        notice_worthy=True,
    )
    _seed_net_change(
        sf,
        link_id=lid,
        from_snapshot=s1,
        to_snapshot=s2,
        kind="price",
        before_excerpt="Fee ₹100",
        after_excerpt="Fee ₹200",
        notice_worthy=True,
    )
    rep_resp = client.post(
        "/api/links/adm0001/report",
        json={"reason": "not_a_real_change", "change_id": cid},
    )
    assert rep_resp.status_code == 201

    auth = {"Authorization": "Bearer super-secret-admin-key"}
    reports = client.get("/api/admin/reports", headers=auth).json()
    assert len(reports) == 1
    assert reports[0]["reason"] == "not_a_real_change"
    assert reports[0]["change_id"] == cid

    # Dismissing the change removes it from preview & interstitial and resolves the report.
    dismiss_resp = client.post(f"/api/admin/changes/{cid}/dismiss", headers=auth)
    assert dismiss_resp.status_code == 200
    assert client.get("/api/links/adm0001").json()["changes"] == []
    assert client.get("/adm0001", follow_redirects=False).status_code == 302
    assert client.get("/api/admin/reports", headers=auth).json() == []

    # Blocking the link ensures GET /{code} returns 410 and NEVER redirects.
    block_resp = client.post("/api/admin/links/adm0001/block", headers=auth)
    assert block_resp.status_code == 200
    blocked_redir = client.get("/adm0001", follow_redirects=False)
    assert blocked_redir.status_code == 410
    assert "location" not in {k.lower() for k in blocked_redir.headers.keys()}

    with sf() as db:
        row = db.execute(select(Link).where(Link.code == "adm0001")).scalar_one()
        assert row.status == "blocked"


def test_api_has_no_duplicate_change_classifier() -> None:
    import app.notice as notice_mod

    assert not hasattr(notice_mod, "compute_net_notice_changes")
    assert not hasattr(notice_mod, "_classify_net_pair")
