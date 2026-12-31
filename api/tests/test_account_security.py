import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import User
from tests.support import PASSWORD, URL, Env

NEW = "a brand new password"


@pytest.fixture
def ada(env: Env) -> TestClient:
    return env.signed_in("ada@example.com")


def _login(env: Env, password: str) -> TestClient:
    browser = env.browser()
    body = {"email": "ada@example.com", "password": password}
    browser.login_status = browser.post("/api/auth/login", json=body).status_code
    return browser


def _change(client: TestClient, current: str = PASSWORD, new: str = NEW, **kwargs) -> int:
    body = {"current_password": current, "new_password": new}
    return client.post("/api/auth/password", json=body, **kwargs).status_code


def test_password_change_signs_out_every_other_browser(env: Env, ada: TestClient) -> None:
    other = _login(env, PASSWORD)
    stolen = ada.cookies["rcpt_session"]
    assert _change(ada) == 200
    assert ada.get("/api/auth/me").status_code == 200
    assert other.get("/api/auth/me").status_code == 401
    # The old cookie of this same browser stops working too.
    replay = env.client.get("/api/auth/me", headers={"Cookie": f"rcpt_session={stolen}"})
    assert replay.status_code == 401
    assert _login(env, PASSWORD).login_status == 401
    assert _login(env, NEW).login_status == 200


def test_password_change_rules(env: Env, ada: TestClient) -> None:
    assert _change(ada, current="wrong password") == 403
    assert _change(ada, new="short") == 422
    assert _change(env.client) == 401
    assert _change(ada, headers={"Origin": "https://evil.example"}) == 403
    assert _login(env, PASSWORD).login_status == 200


@pytest.mark.parametrize("path", ["/api/auth/password", "/api/auth/delete"])
def test_api_tokens_cannot_take_over_the_account(env: Env, ada: TestClient, path: str) -> None:
    made = ada.post("/api/tokens", json={"name": "t", "scopes": ["links:write"]}).json()
    body = {"current_password": PASSWORD, "new_password": NEW, "delete_links": True}
    headers = {"Authorization": f"Bearer {made['token']}"}
    assert env.client.post(path, json=body, headers=headers).status_code == 401


def test_guessing_the_current_password_is_limited(env: Env, ada: TestClient) -> None:
    assert [_change(ada, current="wrong password") for _ in range(11)] == [403] * 10 + [429]
    # Both actions share the limit, and the right password has to wait as well.
    body = {"current_password": PASSWORD, "delete_links": False}
    assert ada.post("/api/auth/delete", json=body).status_code == 429


def test_deletion_needs_the_password_and_a_choice(env: Env, ada: TestClient) -> None:
    wrong = {"current_password": "wrong password", "delete_links": True}
    assert ada.post("/api/auth/delete", json=wrong).status_code == 403
    assert ada.post("/api/auth/delete", json={"current_password": PASSWORD}).status_code == 422
    evil = {"Origin": "https://evil.example"}
    right = {"current_password": PASSWORD, "delete_links": True}
    assert ada.post("/api/auth/delete", json=right, headers=evil).status_code == 403
    with env.sf() as db:
        assert db.execute(select(User)).scalars().all()
    assert env.client.get("/" + env.create()[0]).headers["location"] == URL
