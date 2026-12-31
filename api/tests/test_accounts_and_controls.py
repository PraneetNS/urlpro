import hashlib
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import get_db
from app.main import create_app
from app.models import (
    AttemptCounter,
    Base,
    Change,
    GateCode,
    Job,
    Link,
    LinkEdit,
    NetChange,
    RiskCheck,
    Snapshot,
    User,
    UserSession,
)
from app.security import hash_password, verify_password

URL = "https://example.com/original"
NEW_URL = "https://example.org/replacement"
PASSWORD = "correct horse battery"


class Env:
    def __init__(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        self.sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        self.app = create_app(
            settings=Settings(
                base_url="https://rcpt.example",
                web_base_url="https://app.rcpt.example",
                cors_origins="https://app.rcpt.example",
                rate_limit_create_requests=1000,
                admin_token="admin-secret",
            )
        )

        def _db() -> Generator[Session, None, None]:
            with self.sf() as db:
                yield db

        self.app.dependency_overrides[get_db] = _db
        self.client = self.browser()

    def browser(self) -> TestClient:
        return TestClient(self.app, base_url="https://rcpt.example", follow_redirects=False)

    def create(self, client: TestClient | None = None, **controls) -> tuple[str, dict[str, str]]:
        body = (client or self.client).post("/api/links", json={"url": URL}).json()
        headers = {"X-Owner-Token": body["owner_token"]}
        if controls:
            resp = self.client.patch(f"/api/links/{body['code']}", json=controls, headers=headers)
            assert resp.status_code == 200, resp.text
        return body["code"], headers

    def signed_in(self, email: str) -> TestClient:
        client = self.browser()
        resp = client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
        assert resp.status_code == 201, resp.text
        return client

    def link(self, code: str) -> Link:
        with self.sf() as db:
            return db.execute(select(Link).where(Link.code == code)).scalar_one()

    def rewrite(self, code: str, **values) -> None:
        with self.sf() as db:
            link = db.execute(select(Link).where(Link.code == code)).scalar_one()
            for key, value in values.items():
                setattr(link, key, value)
            db.commit()


@pytest.fixture
def env() -> Env:
    return Env()


def _in(**delta: int) -> str:
    return (datetime.now(UTC) + timedelta(**delta)).isoformat()


# --- Accounts and claiming ---


def test_register_login_logout_and_secrets_are_hashed(env: Env) -> None:
    client = env.browser()
    resp = client.post(
        "/api/auth/register", json={"email": " Ada@Example.com ", "password": PASSWORD}
    )
    assert resp.status_code == 201
    cookie = resp.headers["set-cookie"].lower()
    for attribute in ("httponly", "secure", "samesite=strict", "path=/api"):
        assert attribute in cookie
    assert client.get("/api/auth/me").json() == {"email": "ada@example.com"}

    with env.sf() as db:
        assert PASSWORD not in db.execute(select(User.password_hash)).scalar_one()
        stored = db.execute(select(UserSession.token_hash)).scalar_one()
        assert stored != client.cookies["rcpt_session"]

    old_cookie = client.cookies["rcpt_session"]
    assert client.post("/api/auth/logout").status_code == 200
    # The session is gone on the server too, not just in the browser.
    replay = env.client.get("/api/auth/me", headers={"Cookie": f"rcpt_session={old_cookie}"})
    assert replay.status_code == 401

    good = {"email": "ADA@example.com", "password": PASSWORD}
    assert client.post("/api/auth/login", json=good).status_code == 200
    assert client.get("/api/auth/me").status_code == 200


def test_registration_rejects_duplicates_bad_emails_and_short_passwords(env: Env) -> None:
    env.signed_in("ada@example.com")
    for email, password, expected in (
        ("ADA@example.com", PASSWORD, 409),
        ("not-an-email", PASSWORD, 422),
        ("nul\x00@example.com", PASSWORD, 422),
        ("bob@example.com", "short", 422),
    ):
        resp = env.client.post("/api/auth/register", json={"email": email, "password": password})
        assert resp.status_code == expected


def test_expired_session_is_refused(env: Env) -> None:
    client = env.signed_in("ada@example.com")
    with env.sf() as db:
        db.execute(select(UserSession)).scalar_one().expires_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
        db.commit()
    assert client.get("/api/auth/me").status_code == 401


def test_login_guessing_is_limited_and_unknown_emails_look_the_same(env: Env) -> None:
    env.signed_in("ada@example.com")
    wrong = {"email": "ada@example.com", "password": "wrong password"}
    unknown = {"email": "nobody@example.com", "password": "wrong password"}
    first, second = (env.client.post("/api/auth/login", json=p) for p in (wrong, unknown))
    assert (first.status_code, first.json()) == (second.status_code, second.json())
    assert first.status_code == 401
    for _ in range(8):
        assert env.client.post("/api/auth/login", json=wrong).status_code == 401
    blocked = env.client.post(
        "/api/auth/login", json={"email": "ada@example.com", "password": PASSWORD}
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


def test_correct_logins_are_never_throttled(env: Env) -> None:
    env.signed_in("ada@example.com")
    good = {"email": "ada@example.com", "password": PASSWORD}
    for _ in range(15):
        assert env.client.post("/api/auth/login", json=good).status_code == 200


def test_claim_needs_account_and_owner_token_and_only_one_account_wins(env: Env) -> None:
    code, headers = env.create()
    token = headers["X-Owner-Token"]
    ada, bob = env.signed_in("ada@example.com"), env.signed_in("bob@example.com")
    path = f"/api/links/{code}/claim"

    assert env.client.post(path, json={"owner_token": token}).status_code == 401
    assert ada.post(path, json={"owner_token": "wrong"}).status_code == 403
    assert ada.post(path, json={"owner_token": token}).status_code == 200
    assert ada.post(path, json={"owner_token": token}).status_code == 200
    assert bob.post(path, json={"owner_token": token}).status_code == 409

    assert [item["code"] for item in ada.get("/api/auth/links").json()] == [code]
    assert bob.get("/api/auth/links").json() == []
    # The account now controls the link without the token; another account does not.
    assert ada.patch(f"/api/links/{code}", json={"max_clicks": 5}).status_code == 200
    assert bob.patch(f"/api/links/{code}", json={"max_clicks": 9}).status_code == 403
    assert bob.delete(f"/api/links/{code}").status_code == 403
    assert ada.delete(f"/api/links/{code}").status_code == 200


def test_links_created_while_signed_in_belong_to_the_account(env: Env) -> None:
    ada = env.signed_in("ada@example.com")
    code, _headers = env.create(ada)
    assert [item["code"] for item in ada.get("/api/auth/links").json()] == [code]


def test_cross_site_writes_are_refused(env: Env) -> None:
    ada = env.signed_in("ada@example.com")
    code, _headers = env.create(ada)
    evil = {"Origin": "https://evil.example"}
    ours = {"Origin": "https://app.rcpt.example"}
    assert ada.post(f"/api/links/{code}/disable", headers=evil).status_code == 403
    assert ada.delete(f"/api/links/{code}", headers=evil).status_code == 403
    assert env.link(code).disabled_at is None
    assert ada.post(f"/api/links/{code}/disable", headers=ours).status_code == 200


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("GET", "/manage"),
        ("PATCH", ""),
        ("POST", "/disable"),
        ("POST", "/enable"),
        ("POST", "/gate-codes"),
    ],
)
def test_owner_routes_refuse_strangers(env: Env, method: str, suffix: str) -> None:
    code, _headers = env.create()
    path = f"/api/links/{code}{suffix}"
    body = {} if method != "GET" else None
    assert env.client.request(method, path, json=body).status_code == 401
    bad = {"X-Owner-Token": "wrong"}
    assert env.client.request(method, path, json=body, headers=bad).status_code == 403


# --- Destination edits ---


def test_destination_edit_is_logged_public_and_rechecked(env: Env) -> None:
    code, headers = env.create()
    env.rewrite(code, status="dead", consecutive_failures=3)
    with env.sf() as db:
        link_id = env.link(code).id
        old = Snapshot(link_id=link_id, http_status=200, final_url=URL, title="Old page")
        candidate = Snapshot(link_id=link_id, http_status=200, final_url=URL, is_candidate=True)
        db.add_all([old, candidate])
        db.flush()
        pair = {"link_id": link_id, "from_snapshot": old.id, "importance": "high"}
        db.add_all(
            [
                Change(
                    **pair,
                    to_snapshot=old.id,
                    kind="price",
                    before_excerpt="$10",
                    after_excerpt="$20",
                    confirmed=True,
                ),
                Change(**pair, to_snapshot=candidate.id, kind="date", confirmed=False),
                NetChange(**pair, to_snapshot=old.id, kind="price", notice_worthy=True),
            ]
        )
        db.commit()

    resp = env.client.patch(f"/api/links/{code}", json={"target_url": NEW_URL}, headers=headers)
    assert resp.status_code == 200, resp.text

    # The old page's notice no longer applies, so the visit goes straight to the new page.
    visit = env.client.get(f"/{code}")
    assert (visit.status_code, visit.headers["location"]) == (302, NEW_URL)

    preview = env.client.get(f"/api/links/{code}").json()
    assert preview["target_url"] == NEW_URL
    assert (preview["state"], preview["title"]) == ("pending", None)
    assert [(e["old_url"], e["new_url"]) for e in preview["edits"]] == [(URL, NEW_URL)]
    assert preview["edits"][0]["edited_at"]
    # Editing must not wipe a change we already confirmed.
    assert [(c["kind"], c["earlier_destination"]) for c in preview["changes"]] == [("price", True)]

    with env.sf() as db:
        jobs = db.execute(select(Job).order_by(Job.id)).scalars().all()
        assert [(j.type, j.status) for j in jobs] == [
            ("initial_snapshot", "completed"),
            ("initial_snapshot", "pending"),
        ]
    link = env.link(code)
    assert (link.status, link.consecutive_failures, link.destination_rev) == ("active", 0, 1)


def test_every_edit_is_kept_and_same_url_is_not_an_edit(env: Env) -> None:
    code, headers = env.create()
    urls = [f"https://example.com/v{i}" for i in range(3)]
    for url in [*urls, urls[-1]]:
        resp = env.client.patch(f"/api/links/{code}", json={"target_url": url}, headers=headers)
        assert resp.status_code == 200
    edits = env.client.get(f"/api/links/{code}").json()["edits"]
    assert [e["new_url"] for e in edits] == urls[::-1]


def test_edited_destination_gets_its_own_risk_check(env: Env) -> None:
    code, headers = env.create()
    risky = "https://paypal-login.example.net/verify"
    env.client.patch(f"/api/links/{code}", json={"target_url": risky}, headers=headers)
    warned = env.client.get(f"/{code}")
    assert warned.status_code == 200
    assert "suspicious destination" in warned.text
    # A warning about the old page does not stick to a new one.
    env.client.patch(f"/api/links/{code}", json={"target_url": NEW_URL}, headers=headers)
    assert env.client.get(f"/{code}").status_code == 302
    with env.sf() as db:
        assert len(db.execute(select(RiskCheck)).scalars().all()) == 3


@pytest.mark.parametrize(
    "url",
    ["ftp://example.com/x", "http://127.0.0.1/", "https://bit.ly/x", "https://rcpt.example/a", ""],
)
def test_edit_applies_the_same_url_rules_as_creation(env: Env, url: str) -> None:
    code, headers = env.create()
    resp = env.client.patch(f"/api/links/{code}", json={"target_url": url}, headers=headers)
    assert resp.status_code == 422
    assert env.link(code).target_url == URL


def test_edit_to_url_with_token_is_not_fetched(env: Env) -> None:
    code, headers = env.create()
    url = "https://example.com/doc?api_key=secret123"
    body = env.client.patch(f"/api/links/{code}", json={"target_url": url}, headers=headers).json()
    assert "will not fetch" in body["warnings"][0]
    with env.sf() as db:
        assert db.execute(select(Job).where(Job.status == "pending")).first() is None


def test_edits_are_limited_per_link(env: Env) -> None:
    code, headers = env.create()
    results = [
        env.client.patch(
            f"/api/links/{code}", json={"target_url": f"https://example.com/{i}"}, headers=headers
        ).status_code
        for i in range(31)
    ]
    assert results == [200] * 30 + [429]


def test_owner_cannot_edit_away_an_admin_block(env: Env) -> None:
    code, headers = env.create()
    env.client.post(
        f"/api/admin/links/{code}/block", headers={"Authorization": "Bearer admin-secret"}
    )
    resp = env.client.patch(f"/api/links/{code}", json={"target_url": NEW_URL}, headers=headers)
    assert resp.status_code == 403
    env.client.post(f"/api/links/{code}/enable", headers=headers)
    assert env.client.get(f"/{code}").status_code == 410


# --- 301 or 302 ---


def test_301_is_opt_in_and_cached_for_a_bounded_time(env: Env) -> None:
    code, headers = env.create()
    assert env.client.get(f"/{code}").status_code == 302
    body = env.client.patch(f"/api/links/{code}", json={"redirect_type": 301}, headers=headers)
    assert "Browsers may remember" in body.json()["warnings"][0]
    visit = env.client.get(f"/{code}")
    assert (visit.status_code, visit.headers["location"]) == (301, URL)
    assert visit.headers["cache-control"] == "private, max-age=86400"


@pytest.mark.parametrize(
    "control",
    [
        {"starts_at": _in(hours=1)},
        {"expires_at": _in(hours=1)},
        {"max_clicks": 3},
        {"gate": {"type": "password", "password": "open sesame"}},
        {"gate": {"type": "code"}},
        {"target_url": NEW_URL},
    ],
)
def test_301_is_refused_with_any_rule_gate_or_edit(env: Env, control: dict) -> None:
    permanent = {"redirect_type": 301}
    # Rule first, 301 second.
    code, headers = env.create(**control)
    resp = env.client.patch(f"/api/links/{code}", json=permanent, headers=headers)
    assert resp.status_code == 409
    assert env.link(code).redirect_type == 302
    # 301 first, rule second: refused, and nothing is half-applied.
    code, headers = env.create(**permanent)
    assert env.client.patch(f"/api/links/{code}", json=control, headers=headers).status_code == 409
    link = env.link(code)
    assert (link.redirect_type, link.target_url, link.gate_type) == (301, URL, None)
    with env.sf() as db:
        assert db.execute(select(LinkEdit).where(LinkEdit.link_id == link.id)).first() is None
    # Both at once.
    code, headers = env.create()
    both = {**permanent, **control}
    assert env.client.patch(f"/api/links/{code}", json=both, headers=headers).status_code == 409


# --- Schedule, expiry and kill switch ---


def test_schedule_and_expiry(env: Env) -> None:
    code, headers = env.create(starts_at=_in(hours=1), expires_at=_in(hours=2))
    early = env.client.get(f"/{code}")
    assert early.status_code == 403
    assert "not active yet" in early.text
    assert URL not in early.text
    preview = env.client.get(f"/api/links/{code}")
    assert preview.json()["availability"] == "scheduled"
    assert preview.json()["continue_url"] is None
    assert URL not in preview.text

    now = datetime.now(UTC)
    env.rewrite(code, starts_at=now - timedelta(hours=1))
    assert env.client.get(f"/{code}").status_code == 302
    env.rewrite(code, expires_at=now)
    late = env.client.get(f"/{code}")
    assert (late.status_code, "expired" in late.text) == (410, True)

    clear = {"starts_at": None, "expires_at": None}
    assert env.client.patch(f"/api/links/{code}", json=clear, headers=headers).status_code == 200
    assert env.client.get(f"/{code}").status_code == 302


@pytest.mark.parametrize(
    "payload",
    [
        {"expires_at": _in(hours=-1)},
        {"starts_at": _in(hours=3), "expires_at": _in(hours=2)},
        {"starts_at": "2030-01-01T00:00:00"},
        {"max_clicks": 0},
        {"redirect_type": 307},
        {"redirect_type": None},
        {"gate": {"type": "password", "password": "short"}},
        {"gate": {"type": "password"}},
        {"unknown": 1},
    ],
)
def test_invalid_controls_are_rejected(env: Env, payload: dict) -> None:
    code, headers = env.create()
    resp = env.client.patch(f"/api/links/{code}", json=payload, headers=headers)
    assert resp.status_code == 422


def test_owner_kill_switch_stops_the_link_at_once_and_can_be_undone(env: Env) -> None:
    code, headers = env.create()
    assert env.client.get(f"/{code}").status_code == 302
    env.client.post(f"/api/links/{code}/disable", headers=headers)
    stopped = env.client.get(f"/{code}")
    assert stopped.status_code == 410
    assert URL not in stopped.text
    assert env.client.get(f"/api/links/{code}").json()["continue_url"] is None
    env.client.post(f"/api/links/{code}/enable", headers=headers)
    assert env.client.get(f"/{code}").status_code == 302


# --- Click caps ---


def test_click_cap_counts_people_not_previews_or_bots(env: Env) -> None:
    code, headers = env.create(max_clicks=2)
    for request_headers in (
        {"User-Agent": "Slackbot-LinkExpanding 1.0"},
        {"User-Agent": "WhatsApp/2.23"},
        {"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1)"},
        {"Sec-Purpose": "prefetch"},
    ):
        shown = env.client.get(f"/{code}", headers=request_headers)
        assert shown.status_code == 200
        # A bot name must not be a way to get the destination for free.
        assert URL not in shown.text
    env.client.get(f"/{code}+")
    env.client.get(f"/api/links/{code}")
    assert env.link(code).click_count == 0

    cubot_phone = {"User-Agent": "Mozilla/5.0 (Linux; Android 13; CUBOT P80) Mobile"}
    assert env.client.get(f"/{code}", headers=cubot_phone).status_code == 302
    assert env.client.get(f"/{code}").status_code == 302
    used_up = env.client.get(f"/{code}")
    assert (used_up.status_code, "click limit" in used_up.text) == (410, True)

    env.client.patch(f"/api/links/{code}", json={"max_clicks": 3}, headers=headers)
    assert env.client.get(f"/{code}").status_code == 302


def test_warning_page_uses_a_click_because_it_reveals_the_destination(env: Env) -> None:
    code, _headers = env.create(max_clicks=1)
    with env.sf() as db:
        db.add(RiskCheck(link_id=env.link(code).id, level="high", reasons=["Test reason."]))
        db.commit()
    assert "Test reason." in env.client.get(f"/{code}").text
    assert env.client.get(f"/{code}").status_code == 410


# --- Gates ---


def _open(client: TestClient, code: str, secret: str):
    return client.post(f"/{code}", data={"secret": secret})


def test_password_gate_protects_destination_everywhere(env: Env) -> None:
    code, headers = env.create(gate={"type": "password", "password": "open sesame"})
    env.client.patch(f"/api/links/{code}", json={"target_url": NEW_URL}, headers=headers)
    with env.sf() as db:
        link_id = env.link(code).id
        db.add(
            Snapshot(
                link_id=link_id,
                http_status=200,
                final_url=NEW_URL,
                title="Secret title",
                destination_rev=1,
            )
        )
        reason = "Domain 'example.org' looks odd."
        db.add(RiskCheck(link_id=link_id, level="caution", reasons=[reason], destination_rev=1))
        db.commit()

    for resp in (
        env.client.get(f"/{code}"),
        env.client.get(f"/api/links/{code}"),
        _open(env.client, code, "wrong one"),
    ):
        for private in ("example.org", "example.com", "Secret title", "open sesame"):
            assert private not in resp.text
    preview = env.client.get(f"/api/links/{code}").json()
    # The edit itself stays visible, only the addresses are held back.
    assert len(preview["edits"]) == 1
    assert preview["destination_hidden"] is True
    assert preview["risk"]["level"] == "caution"
    assert preview["continue_url"] == f"https://rcpt.example/{code}"

    opened = _open(env.client, code, "open sesame")
    assert (opened.status_code, opened.headers["location"]) == (303, NEW_URL)
    assert "open sesame" not in str(env.link(code).gate_hash)


def test_gate_guessing_is_limited_even_with_the_right_password(env: Env) -> None:
    code, _headers = env.create(gate={"type": "password", "password": "open sesame"})
    for _ in range(10):
        assert _open(env.client, code, "open sesame").status_code == 303
    for _ in range(5):
        assert _open(env.client, code, "wrong one").status_code == 403
    blocked = _open(env.client, code, "open sesame")
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0
    # Another link is unaffected, and the block ends with its window.
    other, _headers = env.create(gate={"type": "password", "password": "open sesame"})
    assert _open(env.client, other, "open sesame").status_code == 303
    with env.sf() as db:
        for row in db.execute(select(AttemptCounter)).scalars():
            row.window_start -= 901
        db.commit()
    assert _open(env.client, code, "open sesame").status_code == 303


def test_gate_has_a_ceiling_per_link_across_many_addresses(env: Env) -> None:
    code, _headers = env.create(gate={"type": "password", "password": "open sesame"})
    with env.sf() as db:
        from app.link_controls import gate_limits
        from app.throttle import reserve_attempt

        link = env.link(code)
        results = [
            reserve_attempt(db, gate_limits(link, f"198.51.{i // 250}.{i % 250}"))
            for i in range(101)
        ]
    assert results[:100] == [None] * 100
    assert results[100] is not None


def test_one_time_codes_work_once_and_are_stored_hashed(env: Env) -> None:
    code, headers = env.create(gate={"type": "code"})
    path = f"/api/links/{code}/gate-codes"
    codes = env.client.post(path, json={"count": 2}, headers=headers).json()["codes"]
    assert len(set(codes)) == 2
    with env.sf() as db:
        stored = db.execute(select(GateCode.code_hash)).scalars().all()
        assert not set(stored) & set(codes)

    assert _open(env.client, code, codes[0].lower().replace("-", " ")).status_code == 303
    assert _open(env.client, code, codes[0]).status_code == 403
    manage = env.client.get(f"/api/links/{code}/manage", headers=headers).json()
    assert manage["unused_gate_codes"] == 1
    # Turning the gate off cancels codes that were already handed out.
    env.client.patch(f"/api/links/{code}", json={"gate": None}, headers=headers)
    env.client.patch(f"/api/links/{code}", json={"gate": {"type": "code"}}, headers=headers)
    assert _open(env.client, code, codes[1]).status_code == 403


def test_code_for_one_link_does_not_open_another(env: Env) -> None:
    first, headers = env.create(gate={"type": "code"})
    second, _headers = env.create(gate={"type": "code"})
    path = f"/api/links/{first}/gate-codes"
    code = env.client.post(path, json={}, headers=headers).json()["codes"][0]
    assert _open(env.client, second, code).status_code == 403
    assert _open(env.client, first, code).status_code == 303


def test_full_link_does_not_burn_a_one_time_code(env: Env) -> None:
    code, headers = env.create(gate={"type": "code"}, max_clicks=1)
    path = f"/api/links/{code}/gate-codes"
    codes = env.client.post(path, json={"count": 2}, headers=headers).json()["codes"]
    assert _open(env.client, code, codes[0]).status_code == 303
    assert _open(env.client, code, codes[1]).status_code == 410
    env.client.patch(f"/api/links/{code}", json={"max_clicks": 2}, headers=headers)
    assert _open(env.client, code, codes[1]).status_code == 303


def test_wrong_gate_answers_do_not_use_clicks(env: Env) -> None:
    code, _headers = env.create(gate={"type": "password", "password": "open sesame"}, max_clicks=1)
    env.client.get(f"/{code}")
    _open(env.client, code, "wrong one")
    assert env.link(code).click_count == 0
    assert _open(env.client, code, "open sesame").status_code == 303


def test_blocked_and_expired_come_before_the_gate(env: Env) -> None:
    code, _headers = env.create(gate={"type": "password", "password": "open sesame"})
    env.rewrite(code, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    assert _open(env.client, code, "open sesame").status_code == 410
    env.rewrite(code, expires_at=None, status="blocked")
    assert _open(env.client, code, "open sesame").status_code == 410


def test_oversized_gate_form_is_refused(env: Env) -> None:
    code, _headers = env.create(gate={"type": "password", "password": "open sesame"})
    assert _open(env.client, code, "x" * 5000).status_code == 413


def test_reserved_page_names_are_never_used_as_codes(env: Env) -> None:
    names = iter(["account", "Privacy", "Ok12345"])
    app = create_app(settings=Settings(), code_generator=lambda: next(names))
    app.dependency_overrides = env.app.dependency_overrides
    assert TestClient(app).post("/api/links", json={"url": URL}).json()["code"] == "Ok12345"


@pytest.mark.real_password_cost
def test_password_hashing_uses_the_production_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    used = {}
    real = hashlib.scrypt

    def spy(password: bytes, **params) -> bytes:
        used.update(params)
        return real(password, **params)

    monkeypatch.setattr("app.security.hashlib.scrypt", spy)
    stored = hash_password(PASSWORD)
    assert (used["n"], used["r"], used["p"]) == (2**14, 8, 5)
    assert verify_password(PASSWORD, stored)
    assert not verify_password(PASSWORD + "x", stored)
    assert hash_password(PASSWORD) != stored
