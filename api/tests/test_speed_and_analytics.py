"""Cache and event stream tests against a real Redis named by TEST_REDIS_URL."""

import json
import os
import time
from datetime import UTC, datetime, timedelta

import pytest
import redis
from pydantic import ValidationError

from app.alerts import AlertNotifier
from app.analytics import referrer_host
from app.config import Settings
from app.hot_cache import EVENT_STREAM, CachedRedirect, HotCache
from app.models import DailyStat, RiskCheck
from tests.support import PASSWORD, URL, Env

NEW_URL = "https://example.org/new"
DEAD_REDIS = "redis://127.0.0.1:1/0"
EDGE = {
    "edge_cache_seconds": 60,
    "edge_purge_url": "https://cdn.example/purge",
    "edge_purge_token": "edge-token",
}


@pytest.fixture
def redis_url() -> str:
    url = os.environ.get("TEST_REDIS_URL")
    assert url, "TEST_REDIS_URL must be set for the cache and analytics tests"
    return url


@pytest.fixture
def client(redis_url: str) -> redis.Redis:
    client = redis.Redis.from_url(redis_url, decode_responses=True)
    client.delete(EVENT_STREAM)
    return client


@pytest.fixture
def fast(redis_url: str, client: redis.Redis) -> Env:
    return Env(redis_url=redis_url)


def _events(client: redis.Redis) -> list[dict[str, str]]:
    return [fields for _id, fields in client.xrange(EVENT_STREAM)]


def _is_cached(client: redis.Redis, code: str) -> bool:
    return bool(client.exists(f"receipts:hot:{code}"))


def test_second_visit_is_answered_without_the_database(fast: Env, client: redis.Redis) -> None:
    code, _headers = fast.create()
    assert fast.client.get(f"/{code}").headers["location"] == URL
    assert _is_cached(client, code)
    # Change the row behind the cache's back: a cache hit cannot see it.
    fast.rewrite(code, target_url=NEW_URL)
    hit = fast.client.get(f"/{code}")
    assert (hit.status_code, hit.headers["location"]) == (302, URL)
    assert 0 < client.ttl(f"receipts:hot:{code}") <= 30


def test_permanent_redirect_keeps_its_status_when_cached(fast: Env) -> None:
    code, _headers = fast.create(redirect_type=301)
    first, second = (fast.client.get(f"/{code}") for _ in range(2))
    assert (first.status_code, second.status_code) == (301, 301)
    assert first.headers["cache-control"] == second.headers["cache-control"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (("POST", "/disable", None), 410),
        (("DELETE", "", None), 410),
        (("PATCH", "", {"expires_at": "2999-01-01T00:00:00Z"}), 302),
        (("PATCH", "", {"gate": {"type": "code"}}), 200),
        (("PUT", "/rules", {"variants": [{"url": NEW_URL, "weight": 100}]}), 302),
    ],
)
def test_every_owner_change_takes_effect_at_once(
    fast: Env, client: redis.Redis, change: tuple, expected: int
) -> None:
    code, headers = fast.create()
    fast.client.get(f"/{code}")
    assert _is_cached(client, code)
    method, suffix, body = change
    path = f"/api/links/{code}{suffix}"
    assert fast.client.request(method, path, json=body, headers=headers).status_code == 200
    assert fast.client.get(f"/{code}").status_code == expected
    # Links with rules never enter the cache.
    assert not _is_cached(client, code)


def test_edit_and_admin_block_take_effect_at_once(fast: Env) -> None:
    code, headers = fast.create()
    fast.client.get(f"/{code}")
    fast.client.patch(f"/api/links/{code}", json={"target_url": NEW_URL}, headers=headers)
    assert fast.client.get(f"/{code}").headers["location"] == NEW_URL
    assert fast.client.get(f"/{code}").headers["location"] == NEW_URL
    admin = {"Authorization": "Bearer admin-secret"}
    fast.client.post(f"/api/admin/links/{code}/block", headers=admin)
    assert fast.client.get(f"/{code}").status_code == 410


def test_risky_links_are_not_cached(fast: Env, client: redis.Redis) -> None:
    code, _headers = fast.create()
    with fast.sf() as db:
        db.add(RiskCheck(link_id=fast.link(code).id, level="high", reasons=["Test."]))
        db.commit()
    assert "suspicious" in fast.client.get(f"/{code}").text
    assert not _is_cached(client, code)


def _cache(url: str, post_fn=None, **settings) -> HotCache:
    cfg = Settings(redis_url=url, base_url="https://rcpt.example", **settings)
    return HotCache(cfg, AlertNotifier(), post_fn=post_fn)


def test_slow_reader_cannot_restore_a_purged_link(redis_url: str) -> None:
    cache = _cache(redis_url)
    entry = CachedRedirect(1, URL, 302)
    code = f"race{time.time_ns()}"
    # A reader looks, the owner kills the link, then the reader stores what it had read.
    seen = cache.lookup(code)
    cache.purge(code)
    cache.store(code, entry, seen.generation)
    assert cache.lookup(code).entry is None
    # Without a purge in between, storing works.
    cache.store(code, entry, cache.lookup(code).generation)
    assert cache.lookup(code).entry == entry


def test_purge_that_failed_is_finished_before_the_next_read(redis_url: str) -> None:
    cache = _cache(redis_url)
    code = f"late{time.time_ns()}"
    cache.store(code, CachedRedirect(1, URL, 302), cache.lookup(code).generation)
    working, cache._redis = cache._redis, redis.Redis.from_url(DEAD_REDIS)
    cache.purge(code)
    cache._redis, cache._down_until = working, 0.0
    assert cache.lookup(code).entry is None


def test_everything_works_with_redis_down() -> None:
    env = Env(redis_url=DEAD_REDIS)
    code, headers = env.create()
    started = time.monotonic()
    for _ in range(20):
        assert env.client.get(f"/{code}").status_code == 302
    assert time.monotonic() - started < 5
    assert env.client.post(f"/api/links/{code}/disable", headers=headers).status_code == 200
    assert env.client.get(f"/{code}").status_code == 410


# --- Edge ---


def test_only_plain_links_may_be_kept_at_the_edge(
    redis_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(HotCache, "_purge_edge", lambda _self, _code: None)
    env = Env(redis_url=redis_url, **EDGE)
    plain, _headers = env.create()
    for _ in range(2):
        assert env.client.get(f"/{plain}").headers["cdn-cache-control"] == "public, max-age=60"
    for controls in ({"max_clicks": 5}, {"expires_at": "2999-01-01T00:00:00Z"}):
        ruled, _headers = env.create(**controls)
        assert "cdn-cache-control" not in env.client.get(f"/{ruled}").headers


def test_edge_purge_names_the_link_and_retries(redis_url: str) -> None:
    calls = []

    def post(url: str, body: bytes, headers: dict[str, str]) -> None:
        calls.append((url, json.loads(body), headers["Authorization"]))
        if len(calls) < 3:
            raise OSError("temporary")

    _cache(redis_url, post, **EDGE).purge("Ab12Cd3")
    files = ["https://rcpt.example/Ab12Cd3", "https://rcpt.example/Ab12Cd3?s=qr"]
    assert calls == [(EDGE["edge_purge_url"], {"files": files}, "Bearer edge-token")] * 3


def test_edge_caching_without_a_way_to_purge_is_refused() -> None:
    with pytest.raises(ValidationError, match="EDGE_PURGE_URL"):
        Settings(edge_cache_seconds=60)


# --- Events ---


@pytest.mark.parametrize(
    ("agent", "kind"),
    [
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148", "human"),
        ("Mozilla/5.0 (Linux; Android 13; CUBOT P80) Mobile", "human"),
        ("Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)", "preview"),
        ("WhatsApp/2.23.20.0", "preview"),
        # What iMessage sends.
        ("Mozilla/5.0 (Macintosh) facebookexternalhit/1.1 Facebot Twitterbot/1.0", "preview"),
        ("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", "crawler"),
        ("curl/8.9.1", "crawler"),
    ],
)
def test_visits_are_classified(fast: Env, client: redis.Redis, agent: str, kind: str) -> None:
    code, _headers = fast.create()
    fast.client.get(f"/{code}", headers={"user-agent": agent})
    assert [e["kind"] for e in _events(client)] == [kind]


def test_event_has_what_we_count_and_no_ip_address(fast: Env, client: redis.Redis) -> None:
    code, _headers = fast.create()
    headers = {
        "referer": "https://News.example.com/private/path?user=ada",
        "user-agent": "Mozilla/5.0 (Windows NT 10.0)",
    }
    # Once from the database, once from the cache.
    for suffix in ("", "?s=qr"):
        fast.client.get(f"/{code}{suffix}", headers=headers)
    events = _events(client)
    assert len({e.pop("event_id") for e in events}) == 2
    for event in events:
        assert datetime.fromisoformat(event.pop("occurred_at")).tzinfo is not None
    link_id = str(fast.link(code).id)
    expected = {
        "link_id": link_id,
        "destination_id": link_id,
        "kind": "human",
        "country": "",
        "device": "desktop",
        "referrer": "news.example.com",
    }
    assert events == [{**expected, "source": "link"}, {**expected, "source": "qr"}]


def test_refused_visits_are_not_counted(fast: Env, client: redis.Redis) -> None:
    code, headers = fast.create(gate={"type": "password", "password": "open sesame"})
    fast.client.get(f"/{code}")
    fast.client.post(f"/{code}", data={"secret": "wrong"})
    assert _events(client) == []
    fast.client.post(f"/{code}", data={"secret": "open sesame"})
    assert len(_events(client)) == 1


@pytest.mark.parametrize(
    ("header", "host"),
    [
        ("https://a.example/x?y", "a.example"),
        ("android-app://com.google.android.gm/", "com.google.android.gm"),
        ("http://[bad", None),
        ("https://<script>/", None),
        ("", None),
        (None, None),
    ],
)
def test_referrer_keeps_only_the_host(header: str | None, host: str | None) -> None:
    assert referrer_host(header) == host


# --- Statistics ---


def test_stats_are_for_owners_and_keep_bots_apart(env: Env) -> None:
    code, headers = env.create()
    link_id = env.link(code).id
    today = datetime.now(UTC).date()
    rows = [
        (today, "human", "total", "", 5),
        (today - timedelta(days=1), "human", "total", "", 2),
        (today - timedelta(days=40), "human", "total", "", 90),
        (today, "preview", "total", "", 3),
        (today, "crawler", "total", "", 4),
        (today, "human", "country", "IN", 4),
        (today, "human", "country", "", 3),
        (today, "crawler", "country", "US", 4),
        (today, "human", "source", "qr", 1),
        (today, "human", "destination", str(link_id), 7),
    ]
    with env.sf() as db:
        db.add_all(
            DailyStat(link_id=link_id, day=d, kind=k, dimension=dim, value=v, clicks=n)
            for d, k, dim, v, n in rows
        )
        db.commit()

    path = f"/api/links/{code}/stats"
    assert env.client.get(path).status_code == 401
    stats = env.client.get(path, params={"days": 7}, headers=headers).json()
    assert (stats["human"], stats["preview"], stats["crawler"]) == (7, 3, 4)
    assert [d["human"] for d in stats["days"]] == [0, 0, 0, 0, 0, 2, 5]
    assert stats["countries"] == [{"value": "IN", "clicks": 4}, {"value": "", "clicks": 3}]
    assert stats["sources"] == [{"value": "qr", "clicks": 1}]
    assert stats["destinations"] == [{"value": URL, "clicks": 7}]
    assert stats["enabled"] is False
    assert env.client.get(path, params={"days": 366}, headers=headers).status_code == 422


def test_deleting_an_account_clears_its_links_from_the_cache(
    fast: Env, client: redis.Redis
) -> None:
    ada = fast.signed_in("ada@example.com")
    code, _headers = fast.create(ada)
    fast.client.get(f"/{code}")
    assert _is_cached(client, code)
    body = {"current_password": PASSWORD, "delete_links": True}
    assert ada.post("/api/auth/delete", json=body).status_code == 204
    assert not _is_cached(client, code)
    assert fast.client.get(f"/{code}").status_code == 410
