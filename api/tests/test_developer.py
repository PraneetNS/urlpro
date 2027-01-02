import xml.etree.ElementTree as ElementTree
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import ApiToken, Delivery, IdempotencyKey, Link, Webhook
from tests.support import URL, Env

HOST = "go.example.net"


@pytest.fixture
def ada(env: Env) -> TestClient:
    return env.signed_in("ada@example.com")


def _verify(env: Env, client: TestClient, hostname: str = HOST) -> None:
    item = client.post("/api/domains", json={"hostname": hostname}).json()
    env.txt[item["txt_name"]] = [item["txt_value"]]
    assert client.post(f"/api/domains/{hostname}/verify").status_code == 200


def _token(client: TestClient, *scopes: str, **extra) -> dict[str, str]:
    body = {"name": "ci", "scopes": list(scopes), **extra}
    resp = client.post("/api/tokens", json=body)
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def _count(env: Env, model: type) -> int:
    with env.sf() as db:
        return db.execute(select(func.count()).select_from(model)).scalar_one()


# --- Custom link names ---


def test_custom_name_needs_an_account_and_is_unique(env: Env, ada: TestClient) -> None:
    body = {"url": URL, "slug": "Spring-Sale"}
    assert env.client.post("/api/links", json=body).status_code == 401
    created = ada.post("/api/links", json=body).json()
    assert created["short_url"] == "https://rcpt.example/Spring-Sale"
    assert env.client.get("/Spring-Sale").headers["location"] == URL
    assert ada.post("/api/links", json=body).status_code == 409


@pytest.mark.parametrize(
    "slug",
    ["admin", "API", "manage", "stats", "ab", "-x-", "a/b", "a+b", "~abc", "x" * 33, "", "é1é"],
)
def test_reserved_and_malformed_names_are_refused(ada: TestClient, slug: str) -> None:
    assert ada.post("/api/links", json={"url": URL, "slug": slug}).status_code == 422


# --- Domains ---


def test_domain_needs_proof_of_ownership(env: Env, ada: TestClient) -> None:
    item = ada.post("/api/domains", json={"hostname": f" {HOST.upper()}. "}).json()
    assert (item["hostname"], item["verified"]) == (HOST, False)
    assert item["txt_name"] == f"_shorttrace.{HOST}"
    assert ada.post("/api/links", json={"url": URL, "domain": HOST}).status_code == 422

    env.txt[item["txt_name"]] = ["something else"]
    assert ada.post(f"/api/domains/{HOST}/verify").status_code == 409
    assert env.client.get(f"/internal/tls-check?domain={HOST}").status_code == 404

    env.txt[item["txt_name"]].append(item["txt_value"])
    assert ada.post(f"/api/domains/{HOST}/verify").json()["verified"] is True
    assert env.client.get(f"/internal/tls-check?domain={HOST}").status_code == 200
    assert ada.post("/api/links", json={"url": URL, "domain": HOST}).status_code == 201


def test_unverified_domain_serves_nothing(env: Env, ada: TestClient) -> None:
    ada.post("/api/domains", json={"hostname": HOST})
    code, _headers = env.create()
    visitor = env.browser(f"https://{HOST}")
    for path in (f"/{code}", f"/{code}+", "/", "/health", "/api/info", "/docs", "/openapi.json"):
        resp = visitor.get(path)
        assert resp.status_code == 404 or path.endswith("+"), path
        assert URL not in resp.text
    assert visitor.post(f"/{code}", data={"secret": "x"}).status_code == 404


def test_custom_domain_serves_only_its_own_links(env: Env, ada: TestClient) -> None:
    _verify(env, ada)
    main_code, _headers = env.create()
    there = {"url": "https://example.com/there", "slug": "same-name"}
    here = {"url": "https://example.com/here", "slug": "same-name"}
    made = ada.post("/api/links", json={**there, "domain": HOST}).json()
    assert made["short_url"] == f"https://{HOST}/same-name"
    # The same name can exist once per domain.
    assert ada.post("/api/links", json=here).status_code == 201

    visitor = env.browser(f"https://{HOST}")
    assert visitor.get("/same-name").headers["location"] == there["url"]
    assert env.client.get("/same-name").headers["location"] == here["url"]
    assert visitor.get(f"/{main_code}").status_code == 404
    for path in ("/", "/health", "/api/info", "/api/links/same-name", "/account", "/openapi.json"):
        assert visitor.get(path).status_code == 404, path
    receipt = visitor.get("/same-name+").headers["location"]
    assert receipt == f"https://app.rcpt.example/same-name+?domain={HOST}"


def test_owner_controls_address_the_right_domain(env: Env, ada: TestClient) -> None:
    _verify(env, ada)
    for body in ({}, {"domain": HOST}):
        ada.post("/api/links", json={"url": URL, "slug": "same-name", **body})
    path = "/api/links/same-name"
    assert ada.post(f"{path}/disable?domain={HOST}").json()["domain"] == HOST
    assert env.browser(f"https://{HOST}").get("/same-name").status_code == 410
    assert env.client.get("/same-name").status_code == 302
    assert env.client.get(f"{path}?domain={HOST}").json()["availability"] == "disabled"
    assert env.client.get(f"{path}?domain=other.example").status_code == 404


def test_watching_addresses_the_right_domain(env: Env, ada: TestClient) -> None:
    _verify(env, ada)
    for body in ({}, {"domain": HOST}):
        ada.post("/api/links", json={"url": URL, "slug": "same-name", **body})
    path = "/api/links/same-name"
    ada.post(f"{path}/disable")
    # The link of the same name on our own domain is disabled. This one is not.
    feed = env.client.get(f"{path}/feed.atom?domain={HOST}")
    assert feed.status_code == 200
    assert f"https://app.rcpt.example/same-name+?domain={HOST}" in feed.text
    assert env.client.get(f"{path}/feed.atom").status_code == 410
    watch = {"email": "eve@example.com"}
    # 503: this link may be watched, but the test server sends no email.
    assert env.client.post(f"{path}/watch?domain={HOST}", json=watch).status_code == 503
    assert env.client.post(f"{path}/watch", json=watch).status_code == 410


def test_only_one_account_can_verify_a_domain(env: Env, ada: TestClient) -> None:
    bob = env.signed_in("bob@example.com")
    # Asking first does not reserve the name.
    item = bob.post("/api/domains", json={"hostname": HOST}).json()
    _verify(env, ada)
    env.txt[item["txt_name"]] = [item["txt_value"]]
    assert bob.post(f"/api/domains/{HOST}/verify").status_code == 409
    assert bob.post("/api/links", json={"url": URL, "domain": HOST}).status_code == 422


def test_domain_with_links_cannot_be_removed(env: Env, ada: TestClient) -> None:
    _verify(env, ada)
    ada.post("/api/links", json={"url": URL, "slug": "busy", "domain": HOST})
    assert ada.delete(f"/api/domains/{HOST}").status_code == 409
    ada.delete(f"/api/links/busy?domain={HOST}")
    assert ada.delete(f"/api/domains/{HOST}").status_code == 204
    assert env.client.get(f"/internal/tls-check?domain={HOST}").status_code == 404


@pytest.mark.parametrize(
    "hostname",
    [
        "localhost",
        "10.0.0.1",
        "rcpt.example",
        "x.rcpt.example",
        "bit.ly",
        "a b.example",
        "",
        "-a.example",
    ],
)
def test_bad_domain_names_are_refused(ada: TestClient, hostname: str) -> None:
    assert ada.post("/api/domains", json={"hostname": hostname}).status_code == 422


def test_links_cannot_point_at_a_custom_domain(env: Env, ada: TestClient) -> None:
    _verify(env, ada)
    assert ada.post("/api/links", json={"url": f"https://{HOST}/loop"}).status_code == 422


# --- API tokens ---


def test_token_is_shown_once_and_acts_for_the_account(env: Env, ada: TestClient) -> None:
    write = _token(ada, "links:write")
    raw = write["Authorization"].split()[1]
    assert raw not in ada.get("/api/tokens").text
    with env.sf() as db:
        assert db.execute(select(ApiToken.token_hash)).scalar_one() != raw
    code = env.client.post("/api/links", json={"url": URL}, headers=write).json()["code"]
    assert [link["code"] for link in ada.get("/api/auth/links").json()] == [code]
    assert env.client.delete(f"/api/links/{code}", headers=write).status_code == 200


def test_out_of_scope_tokens_are_refused(env: Env, ada: TestClient) -> None:
    code = ada.post("/api/links", json={"url": URL}).json()["code"]
    calls = [
        ("links:write", "POST", "/api/links", {"url": URL}),
        ("links:write", "POST", "/api/links/bulk", {"links": [{"url": URL}]}),
        ("links:write", "PATCH", f"/api/links/{code}", {"max_clicks": 5}),
        ("links:write", "PUT", f"/api/links/{code}/rules", {}),
        ("links:write", "POST", f"/api/links/{code}/disable", None),
        ("links:read", "GET", f"/api/links/{code}/manage", None),
        ("links:read", "GET", "/api/auth/links", None),
        ("stats:read", "GET", f"/api/links/{code}/stats", None),
        ("domains", "GET", "/api/domains", None),
        ("domains", "POST", "/api/domains", {"hostname": HOST}),
        ("webhooks", "GET", "/api/webhooks", None),
    ]
    scopes = {"links:read", "links:write", "stats:read", "domains", "webhooks"}
    for needed, method, path, body in calls:
        others = _token(ada, *(scopes - {needed}))
        refused = env.client.request(method, path, json=body, headers=others)
        assert refused.status_code == 403, (method, path)
        assert needed in refused.json()["detail"]
        allowed = env.client.request(method, path, json=body, headers=_token(ada, needed))
        assert allowed.status_code < 300, (method, path, allowed.text)
        for token in ada.get("/api/tokens").json():
            ada.delete(f"/api/tokens/{token['id']}")


def test_tokens_cannot_manage_tokens_or_other_accounts(env: Env, ada: TestClient) -> None:
    everything = _token(ada, "links:read", "links:write", "stats:read", "domains", "webhooks")
    assert env.client.get("/api/tokens", headers=everything).status_code == 401
    more = {"name": "x", "scopes": ["links:write"]}
    assert env.client.post("/api/tokens", json=more, headers=everything).status_code == 401
    bob_code = env.signed_in("bob@example.com").post("/api/links", json={"url": URL}).json()["code"]
    path = f"/api/links/{bob_code}/disable"
    assert env.client.post(path, headers=everything).status_code == 403


def test_revoked_expired_and_unknown_tokens_are_refused(env: Env, ada: TestClient) -> None:
    good = _token(ada, "links:read", expires_in_days=1)
    assert env.client.get("/api/auth/links", headers=good).status_code == 200
    with env.sf() as db:
        db.execute(select(ApiToken)).scalar_one().expires_at = datetime.now(UTC) - timedelta(days=1)
        db.commit()
    assert env.client.get("/api/auth/links", headers=good).status_code == 401
    revoked = _token(ada, "links:read")
    for item in ada.get("/api/tokens").json():
        assert ada.delete(f"/api/tokens/{item['id']}").status_code == 204
    # A bad token is an error, not an anonymous request.
    for headers in (revoked, {"Authorization": "Bearer rcpt_nope"}):
        resp = env.client.post("/api/links", json={"url": URL}, headers=headers)
        assert resp.status_code == 401


# --- Idempotency ---


def test_repeated_key_creates_one_link(env: Env) -> None:
    headers = {"Idempotency-Key": "order-1"}
    first, second = (
        env.client.post("/api/links", json={"url": URL}, headers=headers).json() for _ in range(2)
    )
    assert first["code"] == second["code"]
    assert (first["replayed"], second["replayed"]) == (False, True)
    # The owner token is not stored, so it cannot be shown again.
    assert first["owner_token"] and second["owner_token"] is None
    with env.sf() as db:
        stored = db.execute(select(IdempotencyKey)).scalar_one()
        assert first["owner_token"] not in str(stored.response)
        assert "order-1" not in stored.key_hash
    assert _count(env, Link) == 1


def test_key_is_bound_to_its_request_and_its_owner(env: Env, ada: TestClient) -> None:
    headers = {"Idempotency-Key": "k"}
    assert ada.post("/api/links", json={"url": URL}, headers=headers).status_code == 201
    other = {"url": "https://example.com/other"}
    assert ada.post("/api/links", json=other, headers=headers).status_code == 422
    bob = env.signed_in("bob@example.com")
    assert bob.post("/api/links", json=other, headers=headers).json()["replayed"] is False


def test_failed_request_leaves_the_key_free_and_old_keys_expire(env: Env) -> None:
    headers = {"Idempotency-Key": "k"}
    assert (
        env.client.post("/api/links", json={"url": "ftp://x"}, headers=headers).status_code == 422
    )
    assert env.client.post("/api/links", json={"url": URL}, headers=headers).status_code == 201
    with env.sf() as db:
        db.execute(select(IdempotencyKey)).scalar_one().created_at -= timedelta(hours=25)
        db.commit()
    again = env.client.post("/api/links", json={"url": URL}, headers=headers).json()
    assert again["replayed"] is False
    assert (
        env.client.post(
            "/api/links", json={"url": URL}, headers={"Idempotency-Key": " "}
        ).status_code
        == 422
    )


# --- Bulk ---


def test_bulk_creates_good_links_and_reports_bad_ones(env: Env, ada: TestClient) -> None:
    body = {
        "links": [
            {"url": URL, "slug": "bulk-one"},
            {"url": "http://127.0.0.1/"},
            {"url": URL, "slug": "bulk-one"},
            {"url": "https://example.com/two"},
        ]
    }
    headers = {"Idempotency-Key": "batch-1"}
    first = ada.post("/api/links/bulk", json=body, headers=headers).json()
    assert [bool(r["error"]) for r in first["results"]] == [False, True, True, False]
    assert ada.post("/api/links/bulk", json=body, headers=headers).json() == first
    assert _count(env, Link) == 2
    assert env.client.post("/api/links/bulk", json=body).status_code == 401
    too_many = {"links": [{"url": URL}] * 101}
    assert ada.post("/api/links/bulk", json=too_many).status_code == 422


def test_bulk_counts_every_link_towards_the_hourly_limit(ada: TestClient, monkeypatch) -> None:
    monkeypatch.setattr("app.developer.BULK_LINKS_PER_HOUR", 5)
    body = {"links": [{"url": URL}] * 3}
    assert ada.post("/api/links/bulk", json=body).status_code == 200
    assert ada.post("/api/links/bulk", json=body).status_code == 429


# --- QR codes ---


def test_qr_code_is_plain_svg_for_editable_links(env: Env, monkeypatch) -> None:
    encoded = []
    import segno

    real = segno.make
    monkeypatch.setattr("app.main.segno.make", lambda t, **k: encoded.append(t) or real(t, **k))
    code, headers = env.create()
    resp = env.client.get(f"/api/links/{code}/qr.svg")
    assert resp.headers["content-type"] == "image/svg+xml"
    root = ElementTree.fromstring(resp.text)
    assert root.tag.endswith("svg")
    assert "<script" not in resp.text
    assert encoded == [f"https://rcpt.example/{code}?s=qr"]
    assert env.client.get(f"/{code}?s=qr").headers["location"] == URL

    env.client.patch(f"/api/links/{code}", json={"redirect_type": 301}, headers=headers)
    assert env.client.get(f"/api/links/{code}/qr.svg").status_code == 409


def test_qr_marker_survives_the_gate(env: Env) -> None:
    code, _headers = env.create(gate={"type": "password", "password": "open sesame"})
    assert f'action="/{code}?s=qr"' in env.client.get(f"/{code}?s=qr").text
    assert f'action="/{code}"' in env.client.get(f"/{code}").text


# --- Webhooks ---


def test_webhook_secret_is_shown_once_and_only_owners_see_it(env: Env, ada: TestClient) -> None:
    body = {"url": "https://hooks.example/in", "events": ["link.broken", "link.flagged"]}
    made = ada.post("/api/webhooks", json=body).json()
    assert made["secret"].startswith("whsec_")
    assert "secret" not in ada.get("/api/webhooks").text
    bob = env.signed_in("bob@example.com")
    assert bob.get("/api/webhooks").json() == []
    assert bob.delete(f"/api/webhooks/{made['id']}").status_code == 404
    assert bob.get(f"/api/webhooks/{made['id']}/deliveries").status_code == 404

    assert ada.post(f"/api/webhooks/{made['id']}/test").status_code == 202
    listed = ada.get(f"/api/webhooks/{made['id']}/deliveries").json()
    assert [(d["event"], d["status"]) for d in listed] == [("ping", "pending")]
    assert ada.delete(f"/api/webhooks/{made['id']}").status_code == 204
    assert _count(env, Webhook) == 0


@pytest.mark.parametrize(
    "url",
    ["http://hooks.example/", "https://10.0.0.1/", "https://localhost/", "https://rcpt.example/x"],
)
def test_unsafe_webhook_addresses_are_refused(ada: TestClient, url: str) -> None:
    body = {"url": url, "events": ["link.broken"]}
    assert ada.post("/api/webhooks", json=body).status_code == 422


def test_admin_block_notifies_the_owner(env: Env, ada: TestClient) -> None:
    ada.post("/api/webhooks", json={"url": "https://a.example/", "events": ["link.flagged"]})
    ada.post("/api/webhooks", json={"url": "https://b.example/", "events": ["link.broken"]})
    code = ada.post("/api/links", json={"url": URL}).json()["code"]
    admin = {"Authorization": "Bearer admin-secret"}
    env.client.post(f"/api/admin/links/{code}/block", headers=admin)
    with env.sf() as db:
        (delivery,) = db.execute(select(Delivery)).scalars()
        assert (delivery.payload["code"], delivery.payload["level"]) == (code, "blocked")
