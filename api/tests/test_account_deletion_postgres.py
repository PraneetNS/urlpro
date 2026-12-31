"""Account deletion against a real PostgreSQL, which removes dependent rows itself."""

from __future__ import annotations

import os
from collections.abc import Generator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import get_db
from app.main import create_app
from app.models import Base, Link, Snapshot
from tests.support import PASSWORD, URL

ADMIN = {"Authorization": "Bearer admin-secret"}


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    db_url = os.environ.get("DATABASE_URL")
    assert db_url, "DATABASE_URL must be set for PostgreSQL integration tests"
    engine = create_engine(db_url)
    yield engine
    engine.dispose()


class Site:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.run = os.urandom(4).hex()
        self.host = f"go-{self.run}.example.net"
        self.txt: dict[str, list[str]] = {}
        self.app = create_app(
            settings=Settings(
                base_url="https://rcpt.example",
                admin_token="admin-secret",
                rate_limit_create_requests=100_000,
            ),
            txt_lookup=lambda name: self.txt.get(name, []),
        )
        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

        def _db() -> Generator[Session, None, None]:
            with factory() as db:
                yield db

        self.app.dependency_overrides[get_db] = _db
        self.visitor = self.browser()
        self.owner = self.browser()
        # A fresh address each run keeps the sign-up limit out of the way.
        self.email = f"{self.run}@example.com"
        body = {"email": self.email, "password": PASSWORD}
        assert self.owner.post("/api/auth/register", json=body).status_code == 201

    def browser(self, base_url: str = "https://rcpt.example") -> TestClient:
        ip = f"2001:db8:{os.urandom(2).hex()}:{os.urandom(2).hex()}::1"
        return TestClient(self.app, base_url=base_url, follow_redirects=False, client=(ip, 50000))

    def create(self, name: str, **body) -> dict:
        slug = f"{name}-{self.run}"
        resp = self.owner.post("/api/links", json={"url": URL, "slug": slug, **body})
        assert resp.status_code == 201, resp.text
        return resp.json()

    def link(self, code: str) -> Link:
        with Session(self.engine) as db:
            return db.execute(select(Link).where(Link.code == code)).scalar_one()

    def delete_account(self, *, delete_links: bool) -> None:
        body = {"current_password": PASSWORD, "delete_links": delete_links}
        resp = self.owner.post("/api/auth/delete", json=body)
        assert resp.status_code == 204, resp.text

    def fill(self) -> dict[str, dict]:
        """An account that uses every feature."""
        item = self.owner.post("/api/domains", json={"hostname": self.host}).json()
        self.txt[item["txt_name"]] = [item["txt_value"]]
        assert self.owner.post(f"/api/domains/{self.host}/verify").status_code == 200
        made = {n: self.create(n) for n in ("plain", "busy", "blocked", "gone")}
        made["custom"] = self.create("custom", domain=self.host)

        busy = f"/api/links/{made['busy']['code']}"
        rules = {"rules": [{"os": "ios", "url": "https://example.com/ios"}]}
        assert self.owner.put(f"{busy}/rules", json=rules).status_code == 200
        changes = {"gate": {"type": "code"}, "max_clicks": 5, "card_title": "Card"}
        assert self.owner.patch(busy, json=changes).status_code == 200
        assert self.owner.post(f"{busy}/gate-codes", json={"count": 2}).status_code == 201
        assert self.visitor.post(f"{busy}/report", json={"reason": "spam"}).status_code == 201
        with Session(self.engine) as db:
            link_id = self.link(made["busy"]["code"]).id
            db.add(Snapshot(link_id=link_id, http_status=200, final_url=URL, title="Private"))
            db.execute(
                text(
                    "INSERT INTO daily_stats (link_id, day, kind, dimension, value, clicks) "
                    "VALUES (:id, :day, 'human', 'total', '', 3)"
                ),
                {"id": link_id, "day": datetime.now(UTC).date()},
            )
            db.commit()

        blocked = made["blocked"]["code"]
        self.visitor.post(f"/api/admin/links/{blocked}/block", headers=ADMIN)
        assert self.owner.delete(f"/api/links/{made['gone']['code']}").status_code == 200
        page = {"slug": f"page-{self.run}", "title": "Page", "items": []}
        assert self.owner.post("/api/pages", json=page).status_code == 201
        hook = {"url": "https://hooks.example/", "events": ["link.broken"]}
        assert self.owner.post("/api/webhooks", json=hook).status_code == 201
        token = {"name": "t", "scopes": ["links:read"]}
        self.token = self.owner.post("/api/tokens", json=token).json()["token"]
        keyed = {"Idempotency-Key": "k"}
        self.owner.post("/api/links", json={"url": URL}, headers=keyed)
        return made


def _rows_naming(engine: Engine, column: str, value: object) -> dict[str, int]:
    """Count rows that still refer to something, in every table with that column."""
    found = {}
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            if column in table.columns:
                count = conn.execute(
                    select(func.count()).select_from(table).where(table.c[column] == value)
                ).scalar_one()
                if count:
                    found[table.name] = count
    return found


@pytest.mark.parametrize("delete_links", [False, True])
def test_nothing_of_the_account_remains(engine: Engine, delete_links: bool) -> None:
    site = Site(engine)
    made = site.fill()
    with engine.connect() as conn:
        user_id = conn.execute(
            text("SELECT id FROM users WHERE email = :e"), {"e": site.email}
        ).scalar_one()
    assert len(_rows_naming(engine, "user_id", user_id)) >= 5

    old_cookie = site.owner.cookies["rcpt_session"]
    site.delete_account(delete_links=delete_links)

    assert _rows_naming(engine, "email", site.email) == {}
    assert _rows_naming(engine, "user_id", user_id) == {}
    assert _rows_naming(engine, "owner_id", user_id) == {}
    assert _rows_naming(engine, "scope", f"user:{user_id}") == {}
    for headers in (
        {"Cookie": f"rcpt_session={old_cookie}"},
        {"Authorization": f"Bearer {site.token}"},
    ):
        assert site.visitor.get("/api/auth/links", headers=headers).status_code == 401
    assert site.visitor.get(f"/p/page-{site.run}").status_code == 404
    # The custom domain and everything on it stop at once.
    assert site.browser(f"https://{site.host}").get(f"/{made['custom']['code']}").status_code == 404
    tls = site.visitor.get("/internal/tls-check", params={"domain": site.host})
    assert tls.status_code == 404
    # Deleting an account must not lift a block.
    blocked = made["blocked"]["code"]
    assert site.visitor.get(f"/{blocked}").status_code == 410
    assert site.link(blocked).target_url == URL
    # The same address can sign up again.
    body = {"email": site.email, "password": PASSWORD}
    assert site.browser().post("/api/auth/register", json=body).status_code == 201


def test_kept_links_work_and_answer_only_to_their_owner_token(engine: Engine) -> None:
    site = Site(engine)
    made = site.fill()
    site.delete_account(delete_links=False)
    plain, busy = made["plain"], made["busy"]["code"]
    assert site.visitor.get(f"/{plain['code']}").headers["location"] == URL
    assert "one-time code" in site.visitor.get(f"/{busy}").text
    headers = {"X-Owner-Token": plain["owner_token"]}
    path = f"/api/links/{plain['code']}/disable"
    assert site.visitor.post(path).status_code == 401
    assert site.visitor.post(path, headers=headers).status_code == 200


def test_deleted_links_are_emptied_and_their_names_stay_taken(engine: Engine) -> None:
    site = Site(engine)
    made = site.fill()
    link_id = site.link(made["busy"]["code"]).id
    assert len(_rows_naming(engine, "link_id", link_id)) >= 8
    site.delete_account(delete_links=True)

    for name in ("plain", "busy", "gone"):
        link = site.link(made[name]["code"])
        assert (link.status, link.target_url, link.owner_token_hash) == ("deleted", "", "")
        assert (link.gate_type, link.card_title, link.max_clicks) == (None, None, None)
        assert _rows_naming(engine, "link_id", link.id) == {}
        assert _rows_naming(engine, "parent_id", link.id) == {}
        assert site.visitor.get(f"/{made[name]['code']}").status_code == 410
        headers = {"X-Owner-Token": made[name]["owner_token"]}
        path = f"/api/links/{made[name]['code']}/manage"
        assert site.visitor.get(path, headers=headers).status_code == 403
    # Someone else cannot take over a name that was shared before.
    other = Site(engine).owner
    body = {"url": URL, "slug": made["plain"]["code"]}
    assert other.post("/api/links", json=body).status_code == 409


def test_other_accounts_are_untouched(engine: Engine) -> None:
    ada, bob = Site(engine), Site(engine)
    ada.fill()
    bobs = bob.fill()
    ada.delete_account(delete_links=True)
    assert len(bob.owner.get("/api/auth/links").json()) == 5
    assert bob.visitor.get(f"/{bobs['plain']['code']}").headers["location"] == URL
    assert bob.owner.get("/api/domains").json()[0]["verified"] is True
