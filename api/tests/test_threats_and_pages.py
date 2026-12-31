import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import Job, RiskCheck, ThreatEntry, ThreatFeed
from app.threats import host_key, open_redirect_target, threat_keys, url_key
from tests.support import URL, Env

ADMIN = {"Authorization": "Bearer admin-secret"}
SLACK = {"user-agent": "Slackbot-LinkExpanding 1.0"}
HOSTILE = "<script>alert(1)</script><img src=x onerror=alert(1)>\"'&"


@pytest.fixture
def ada(env: Env) -> TestClient:
    return env.signed_in("ada@example.com")


def _list_threats(env: Env, *keys: str) -> None:
    with env.sf() as db:
        db.add(ThreatFeed(name="demo", entry_count=len(keys)))
        db.flush()
        db.add_all(ThreatEntry(feed="demo", value_hash=key) for key in keys)
        db.commit()


# --- Threat feeds ---


def test_keys_match_the_worker() -> None:
    # The same values are checked in worker/tests/test_threats_postgres.py.
    assert url_key("HTTPS://Evil.example:443/a?b=1#frag") == url_key("http://evil.example/a?b=1")
    assert url_key("http://evil.example/a?b=1") == (
        "e6f66d6b0cd172b1f4cbc9e169862965563abb12eacf97eeb89b3d91aa8fef84"
    )
    assert host_key("Evil.Example.") == (
        "06336f2ffbcf40e5c3b1fc216f682a9b9e70edeae352fc37a35658a1f2a7a979"
    )
    assert host_key("example.co") in threat_keys("https://a.b.example.co/x")
    assert host_key("co") not in threat_keys("https://a.b.example.co/x")


def test_listed_destinations_are_refused_everywhere(env: Env) -> None:
    _list_threats(env, host_key("evil.example"), url_key("https://ok.example/bad"))
    code, headers = env.create()
    for url in ("https://www.evil.example/x", "http://ok.example/bad#top"):
        assert env.client.post("/api/links", json={"url": url}).status_code == 422
        path = f"/api/links/{code}"
        assert env.client.patch(path, json={"target_url": url}, headers=headers).status_code == 422
        rules = {"rules": [{"os": "ios", "url": url}]}
        resp = env.client.put(f"{path}/rules", json=rules, headers=headers)
        assert resp.status_code == 422
        assert "threat list" in resp.json()["detail"]
    assert env.client.post("/api/links", json={"url": "https://ok.example/"}).status_code == 201


@pytest.mark.parametrize(
    ("url", "refused"),
    [
        ("https://www.google.com/url?q=https://evil.test/", True),
        ("https://www.google.co.in/url?q=https://evil.test/", True),
        ("https://l.facebook.com/l.php?u=https%3A%2F%2Fevil.test%2F", True),
        ("https://shop.example/redirect?to=https://evil.test/", True),
        ("https://shop.example/out.php?u=//evil.test/", True),
        ("https://shop.example/redirect?to=https://help.shop.example/", False),
        ("https://shop.example/redirect?to=/cart", False),
        ("https://web.archive.org/web/2020/https://a.test/", False),
        ("https://shop.example/article?ref=https://evil.test/", False),
        ("https://www.google.com/search?q=https://evil.test/", False),
        ("https://www.youtube.com/watch?v=abc", False),
    ],
)
def test_open_redirects_are_refused(env: Env, url: str, refused: bool) -> None:
    assert (open_redirect_target(url) is not None) is refused
    assert env.client.post("/api/links", json={"url": url}).status_code == (422 if refused else 201)


def test_admin_can_overrule_a_block_until_the_address_changes(env: Env) -> None:
    code, headers = env.create()
    env.client.post(f"/api/admin/links/{code}/block", headers=ADMIN)
    assert env.client.get(f"/{code}").status_code == 410
    path = f"/api/admin/links/{code}/unblock"
    assert env.client.post(path).status_code == 401
    assert env.client.post(path, headers=ADMIN).json()["status"] == "active"
    assert env.client.get(f"/{code}").status_code == 302
    assert env.link(code).threat_exempt is True
    with env.sf() as db:
        assert "recheck" in db.execute(select(Job.type)).scalars().all()
    edit = {"target_url": "https://example.org/next"}
    env.client.patch(f"/api/links/{code}", json=edit, headers=headers)
    assert env.link(code).threat_exempt is False


def test_admin_sees_feed_health(env: Env) -> None:
    _list_threats(env, host_key("evil.example"))
    assert env.client.get("/api/admin/threat-feeds").status_code == 401
    (feed,) = env.client.get("/api/admin/threat-feeds", headers=ADMIN).json()
    assert (feed["name"], feed["entries"]) == ("demo", 1)


# --- Preview cards ---


def test_chat_apps_get_the_card_and_people_get_the_redirect(env: Env) -> None:
    code, headers = env.create(card_title="Spring <Sale>", card_description="Half price")
    card = env.client.get(f"/{code}", headers=SLACK)
    assert card.status_code == 200
    assert '<meta property="og:title" content="Spring &lt;Sale&gt;" />' in card.text
    # The card cannot hide which site it opens.
    assert "Half price (opens example.com)" in card.text
    assert env.client.get(f"/{code}").headers["location"] == URL
    assert env.client.get(f"/{code}", headers={"Sec-Purpose": "prefetch"}).status_code == 302

    env.client.patch(f"/api/links/{code}", json={"card_title": None}, headers=headers)
    assert env.client.get(f"/{code}", headers=SLACK).headers["location"] == URL


def test_card_text_is_escaped(env: Env) -> None:
    code, _headers = env.create(card_title=HOSTILE, card_description=HOSTILE)
    text = env.client.get(f"/{code}", headers=SLACK).text
    assert "<script" not in text and "<img" not in text


def test_no_card_for_risky_or_gated_links(env: Env) -> None:
    risky, _headers = env.create(card_title="Great offer")
    with env.sf() as db:
        db.add(RiskCheck(link_id=env.link(risky).id, level="high", reasons=["Test."]))
        db.commit()
    assert "Great offer" not in env.client.get(f"/{risky}", headers=SLACK).text
    gated, _headers = env.create(card_title="Great offer", gate={"type": "code"})
    assert "Great offer" not in env.client.get(f"/{gated}", headers=SLACK).text


# --- Bio pages ---


def _page(client: TestClient, **changes):
    body = {"slug": "ada", "title": "Ada", "bio": "Hello", "items": [], **changes}
    return client.post("/api/pages", json=body)


def test_page_lists_own_links_through_short_links(env: Env, ada: TestClient) -> None:
    code = ada.post("/api/links", json={"url": URL}).json()["code"]
    made = _page(ada, items=[{"title": "My site", "code": code}]).json()
    assert made["url"] == "https://rcpt.example/p/ada"
    page = env.client.get("/p/ada")
    assert f'<a href="https://rcpt.example/{code}"' in page.text
    # The destination is not linked directly, so its checks cannot be skipped.
    assert URL not in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]

    ada.post(f"/api/links/{code}/disable")
    assert "My site" not in env.client.get("/p/ada").text


def test_page_content_is_escaped(env: Env, ada: TestClient) -> None:
    code = ada.post("/api/links", json={"url": URL}).json()["code"]
    items = [{"title": HOSTILE, "code": code}]
    assert _page(ada, title=HOSTILE, bio=f"{HOSTILE}\nline two", items=items).status_code == 201
    text = env.client.get("/p/ada").text
    assert "<script" not in text and "<img" not in text
    assert text.count("&lt;script&gt;alert(1)&lt;/script&gt;") == 4
    assert "<br />line two" in text


def test_pages_only_take_own_links_and_free_names(env: Env, ada: TestClient) -> None:
    bob = env.signed_in("bob@example.com")
    bobs = bob.post("/api/links", json={"url": URL}).json()["code"]
    assert _page(ada, items=[{"title": "x", "code": bobs}]).status_code == 422
    assert _page(ada, items=[{"title": "x", "code": "nope123"}]).status_code == 404
    assert _page(env.client).status_code == 401
    assert _page(ada).status_code == 201
    assert _page(bob).status_code == 409
    assert _page(bob, slug="admin").status_code == 422
    assert _page(bob, slug="a b").status_code == 422
    body = {"title": "Mine now"}
    assert bob.put("/api/pages/ada", json=body).status_code == 404
    assert bob.delete("/api/pages/ada").status_code == 404
    assert ada.put("/api/pages/ada", json=body).json()["title"] == "Mine now"
    assert ada.delete("/api/pages/ada").status_code == 204
    assert env.client.get("/p/ada").status_code == 404


def test_admin_can_block_a_page(env: Env, ada: TestClient) -> None:
    _page(ada)
    assert env.client.post("/api/admin/pages/ada/block").status_code == 401
    env.client.post("/api/admin/pages/ada/block", headers=ADMIN)
    assert env.client.get("/p/ada").status_code == 410
    assert ada.get("/api/pages").json()[0]["blocked"] is True


def test_token_scopes_cover_pages(env: Env, ada: TestClient) -> None:
    made = ada.post("/api/tokens", json={"name": "r", "scopes": ["links:read"]}).json()
    headers = {"Authorization": f"Bearer {made['token']}"}
    assert env.client.get("/api/pages", headers=headers).status_code == 200
    body = {"slug": "tok", "title": "t"}
    assert env.client.post("/api/pages", json=body, headers=headers).status_code == 403
