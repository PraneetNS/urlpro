"""Real PostgreSQL tests for limits that must hold under parallel requests."""

from __future__ import annotations

import os
import threading
from collections import Counter
from collections.abc import Callable, Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import get_db
from app.main import create_app
from app.models import Link

URL = "https://example.com/original"


@pytest.fixture
def engine() -> Generator[Engine, None, None]:
    db_url = os.environ.get("DATABASE_URL")
    assert db_url, "DATABASE_URL must be set for PostgreSQL integration tests"
    engine = create_engine(db_url, pool_size=30, max_overflow=10)
    yield engine
    engine.dispose()


def _clients(engine: Engine, ip: str = "testclient", **settings) -> list[TestClient]:
    """Separate app instances share nothing but the database, like separate API processes."""
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _db() -> Generator[Session, None, None]:
        with factory() as db:
            yield db

    clients = []
    for _ in range(4):
        app = create_app(
            settings=Settings(base_url="https://rcpt.example", cors_origins="", **settings)
        )
        app.dependency_overrides[get_db] = _db
        clients.append(
            TestClient(
                app, base_url="https://rcpt.example", follow_redirects=False, client=(ip, 50000)
            )
        )
    return clients


@pytest.fixture
def clients(engine: Engine) -> list[TestClient]:
    return _clients(engine, rate_limit_create_requests=100_000)


def _create(client: TestClient, **controls) -> tuple[str, dict[str, str]]:
    body = client.post("/api/links", json={"url": URL}).json()
    headers = {"X-Owner-Token": body["owner_token"]}
    if controls:
        resp = client.patch(f"/api/links/{body['code']}", json=controls, headers=headers)
        assert resp.status_code == 200, resp.text
    return body["code"], headers


def _together(count: int, call: Callable[[int], int]) -> Counter[int]:
    barrier = threading.Barrier(count)
    results: list[int] = []

    def run(i: int) -> None:
        barrier.wait(timeout=20)
        results.append(call(i))

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(results) == count
    return Counter(results)


def test_parallel_visits_never_exceed_the_click_cap(
    engine: Engine, clients: list[TestClient]
) -> None:
    code, _headers = _create(clients[0], max_clicks=7)
    results = _together(40, lambda i: clients[i % 4].get(f"/{code}").status_code)
    assert results == {302: 7, 410: 33}
    with Session(engine) as db:
        assert db.execute(select(Link.click_count).where(Link.code == code)).scalar_one() == 7


def test_one_time_code_opens_once_under_parallel_use(clients: list[TestClient]) -> None:
    # Fewer requests than the guessing limit, so every loser is refused by the code itself.
    code, headers = _create(clients[0], gate={"type": "code"})
    path = f"/api/links/{code}/gate-codes"
    secret = clients[0].post(path, json={}, headers=headers).json()["codes"][0]
    results = _together(
        5, lambda i: clients[i % 4].post(f"/{code}", data={"secret": secret}).status_code
    )
    assert results == {303: 1, 403: 4}


def test_parallel_gate_guesses_share_one_limit_across_processes(clients: list[TestClient]) -> None:
    code, _headers = _create(clients[0], gate={"type": "password", "password": "open sesame"})
    results = _together(
        24, lambda i: clients[i % 4].post(f"/{code}", data={"secret": f"guess {i}"}).status_code
    )
    assert results == {403: 5, 429: 19}


def test_parallel_edits_are_all_logged_in_an_unbroken_chain(clients: list[TestClient]) -> None:
    code, headers = _create(clients[0])
    results = _together(
        8,
        lambda i: (
            clients[i % 4]
            .patch(
                f"/api/links/{code}",
                json={"target_url": f"https://example.com/v{i}"},
                headers=headers,
            )
            .status_code
        ),
    )
    assert results == {200: 8}
    preview = clients[0].get(f"/api/links/{code}").json()
    edits = preview["edits"][::-1]
    assert len(edits) == 8
    assert edits[0]["old_url"] == URL
    assert edits[-1]["new_url"] == preview["target_url"]
    for earlier, later in zip(edits, edits[1:], strict=False):
        assert earlier["new_url"] == later["old_url"]


@pytest.mark.parametrize(
    "rule",
    [
        "max_clicks = 5",
        "expires_at = now()",
        "gate_type = 'code'",
        "destination_rev = 1",
        "has_routing = true",
    ],
)
def test_database_itself_refuses_301_with_rules(
    engine: Engine, clients: list[TestClient], rule: str
) -> None:
    code, _headers = _create(clients[0], redirect_type=301)
    with pytest.raises(IntegrityError, match="ck_links_permanent_plain"), engine.begin() as conn:
        conn.execute(text(f"UPDATE links SET {rule} WHERE code = :code"), {"code": code})


def test_parallel_requests_with_one_idempotency_key_create_one_link(
    engine: Engine, clients: list[TestClient]
) -> None:
    headers = {"Idempotency-Key": f"race-{os.urandom(8).hex()}"}
    codes: list[str] = []

    def create(i: int) -> int:
        url = f"https://example.com/{headers['Idempotency-Key']}"
        resp = clients[i % 4].post("/api/links", json={"url": url}, headers=headers)
        codes.append(resp.json()["code"])
        return resp.status_code

    assert _together(8, create) == {201: 8}
    assert len(set(codes)) == 1
    with Session(engine) as db:
        found = db.execute(select(Link).where(Link.target_url.endswith(headers["Idempotency-Key"])))
        assert len(found.all()) == 1


def _new_ip() -> str:
    """An address no earlier test run has used up."""
    return f"2001:db8:{os.urandom(2).hex()}:{os.urandom(2).hex()}::1"


@pytest.mark.parametrize("endpoint", ["create", "report", "admin"])
def test_request_limits_are_shared_by_all_processes(engine: Engine, endpoint: str) -> None:
    code, _headers = _create(_clients(engine, _new_ip())[0])
    limits = {f"rate_limit_{endpoint}_requests": 7}
    limited = _clients(engine, _new_ip(), admin_token="the-real-admin-token", **limits)

    def call(i: int) -> int:
        client = limited[i % 4]
        if endpoint == "create":
            return client.post("/api/links", json={"url": URL}).status_code
        if endpoint == "report":
            return client.post(f"/api/links/{code}/report", json={"reason": "spam"}).status_code
        guess = {"Authorization": f"Bearer guess-{i}"}
        return client.get("/api/admin/reports", headers=guess).status_code

    accepted = 401 if endpoint == "admin" else 201
    assert _together(28, call) == {accepted: 7, 429: 21}
    # Another visitor is not affected.
    other = _clients(engine, _new_ip(), **limits)[0]
    assert other.post("/api/links", json={"url": URL}).status_code == 201


def test_one_ipv6_network_counts_as_one_visitor(engine: Engine) -> None:
    network = _new_ip().removesuffix("1")
    results = [
        _clients(engine, f"{network}{i:x}", rate_limit_create_requests=2)[0]
        .post("/api/links", json={"url": URL})
        .status_code
        for i in range(1, 4)
    ]
    assert results == [201, 201, 429]


def test_reset_token_works_once_under_parallel_use(engine: Engine) -> None:
    from datetime import UTC, datetime, timedelta

    from app.models import PasswordReset, User
    from app.security import hash_token

    token = os.urandom(16).hex()
    with Session(engine) as db:
        user = User(email=f"{token}@example.com", password_hash="x")
        db.add(user)
        db.flush()
        expires_at = datetime.now(UTC) + timedelta(hours=1)
        db.add(PasswordReset(user_id=user.id, token_hash=hash_token(token), expires_at=expires_at))
        db.commit()
    clients = _clients(engine, _new_ip())
    body = {"token": token, "new_password": "a brand new password"}
    results = _together(8, lambda i: clients[i % 4].post("/api/auth/reset", json=body).status_code)
    assert results == {200: 1, 400: 7}
