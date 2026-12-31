from collections import Counter

import pytest
from mmdb_writer import MMDBWriter
from netaddr import IPSet
from sqlalchemy import select

from app.models import Job, Link, NetChange, RiskCheck, Snapshot
from app.routing import RuleInput, Visitor, detect_platform, preferred_language, rule_matches
from tests.support import URL, Env

IOS_URL = "https://apps.apple.com/app/id1"
ANDROID_URL = "https://play.google.com/store/apps/details?id=x"
INDIA_URL = "https://example.in/"
CALIFORNIA_URL = "https://example.com/ca"
FRENCH_URL = "https://example.fr/"
A_URL, B_URL = "https://example.com/a", "https://example.com/b"

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148"
IPAD = "Mozilla/5.0 (iPad; CPU OS 16_0 like Mac OS X) Mobile/15E148"
PIXEL = "Mozilla/5.0 (Linux; Android 15; Pixel 9) Chrome/130 Mobile Safari/537.36"
GALAXY_TAB = "Mozilla/5.0 (Linux; Android 14; SM-X910) Chrome/130 Safari/537.36"
WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130"
MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605"
LINUX = "Mozilla/5.0 (X11; Linux x86_64) Firefox/133"

INDIA_IP, CALIFORNIA_IP, TEXAS_IP, UNKNOWN_IP = "1.2.3.4", "2.2.2.2", "2.2.3.3", "9.9.9.9"


@pytest.fixture(scope="module")
def geoip_path(tmp_path_factory: pytest.TempPathFactory) -> str:
    writer = MMDBWriter(ip_version=4, database_type="Test-City")
    writer.insert_network(IPSet([f"{INDIA_IP}/32"]), {"country": {"iso_code": "IN"}})
    for ip, region in ((CALIFORNIA_IP, "CA"), (TEXAS_IP, "TX")):
        writer.insert_network(
            IPSet([f"{ip}/32"]),
            {"country": {"iso_code": "US"}, "subdivisions": [{"iso_code": region}]},
        )
    path = tmp_path_factory.mktemp("geo") / "test.mmdb"
    writer.to_db_file(str(path))
    return str(path)


@pytest.fixture
def geo_env(geoip_path: str, monkeypatch: pytest.MonkeyPatch) -> Env:
    def fake_ip(request, _proxies) -> str:
        return request.headers.get("x-test-ip", UNKNOWN_IP)

    monkeypatch.setattr("app.main.get_client_ip", fake_ip)
    return Env(geoip_db_path=geoip_path)


def _route(env: Env, code: str, headers: dict[str, str], rules=(), variants=()):
    return env.client.put(
        f"/api/links/{code}/rules",
        json={"rules": list(rules), "variants": list(variants)},
        headers=headers,
    )


def _visit(env: Env, code: str, *, ip=UNKNOWN_IP, agent=WINDOWS, language="", client=None):
    headers = {"x-test-ip": ip, "user-agent": agent, "accept-language": language}
    return (client or env.client).get(f"/{code}", headers=headers)


FULL_RULES = [
    # Device rules come first in the list, yet geo rules still win.
    {"os": "ios", "url": IOS_URL},
    {"os": "android", "device": "mobile", "url": ANDROID_URL},
    {"country": "US", "region": "CA", "url": CALIFORNIA_URL},
    {"country": "IN", "url": INDIA_URL},
    {"language": "fr", "url": FRENCH_URL},
]


@pytest.mark.parametrize(
    ("visit", "expected"),
    [
        # Geo and language before device.
        ({"ip": INDIA_IP, "agent": IPHONE}, INDIA_URL),
        ({"language": "fr-CA,en;q=0.8", "agent": PIXEL}, FRENCH_URL),
        # List order decides between two matching geo rules.
        ({"ip": INDIA_IP, "language": "fr"}, INDIA_URL),
        # Region.
        ({"ip": CALIFORNIA_IP, "agent": IPHONE}, CALIFORNIA_URL),
        ({"ip": TEXAS_IP, "agent": IPHONE}, IOS_URL),
        # Device before A/B.
        ({"agent": IPHONE}, IOS_URL),
        ({"agent": IPAD}, IOS_URL),
        ({"agent": PIXEL}, ANDROID_URL),
        # Every condition of a rule must match: a tablet is not a phone.
        ({"agent": GALAXY_TAB}, A_URL),
        # A/B when no rule matches.
        ({"agent": WINDOWS}, A_URL),
        # Only the first choice of language counts.
        ({"language": "en,fr;q=0.9"}, A_URL),
        # Unknown place and nonsense headers fall through.
        ({"ip": "not-an-ip", "language": ";;q=x,*", "agent": ""}, A_URL),
        # Bots skip A/B and get the default.
        ({"agent": "Googlebot/2.1"}, URL),
        ({"agent": "Slackbot-LinkExpanding 1.0", "ip": INDIA_IP}, INDIA_URL),
    ],
)
def test_rule_precedence_and_fallbacks(geo_env: Env, visit: dict, expected: str) -> None:
    code, headers = geo_env.create()
    resp = _route(geo_env, code, headers, FULL_RULES, [{"url": A_URL, "weight": 100}])
    assert resp.status_code == 200, resp.text
    assert resp.json()["warnings"] == []
    seen = _visit(geo_env, code, **visit)
    assert (seen.status_code, seen.headers["location"]) == (302, expected)


def test_no_match_without_variants_uses_the_default(geo_env: Env) -> None:
    code, headers = geo_env.create()
    _route(geo_env, code, headers, FULL_RULES)
    assert _visit(geo_env, code).headers["location"] == URL


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        (IPHONE, ("mobile", "ios")),
        (IPAD, ("tablet", "ios")),
        (PIXEL, ("mobile", "android")),
        (GALAXY_TAB, ("tablet", "android")),
        (WINDOWS, ("desktop", "windows")),
        (MAC, ("desktop", "macos")),
        (LINUX, ("desktop", "linux")),
        ("", ("desktop", None)),
    ],
)
def test_platform_detection(agent: str, expected: tuple) -> None:
    assert detect_platform({"user-agent": agent}) == expected


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("en-US,en;q=0.5", "en-us"),
        ("en;q=0.5,de", "de"),
        ("*, pt-BR;q=0.4", "pt-br"),
        ("fr;q=0", None),
        ("", None),
    ],
)
def test_preferred_language(header: str, expected: str | None) -> None:
    assert preferred_language(header) == expected


@pytest.mark.parametrize(
    ("wanted", "spoken", "matches"),
    [
        ("pt", "pt-br", True),
        ("pt-BR", "pt-br", True),
        ("pt-BR", "pt-pt", False),
        ("pt-BR", "pt", False),
        ("en", "enm", False),
        ("en", None, False),
    ],
)
def test_language_matching(wanted: str, spoken: str | None, matches: bool) -> None:
    rule = RuleInput(url=URL, language=wanted)
    assert rule_matches(rule, Visitor(language=spoken)) is matches


@pytest.mark.parametrize(
    "body",
    [
        {"variants": [{"url": A_URL, "weight": 50}, {"url": B_URL, "weight": 49}]},
        {"variants": [{"url": A_URL, "weight": 60}, {"url": B_URL, "weight": 41}]},
        {"variants": [{"url": A_URL, "weight": 100}, {"url": B_URL, "weight": 0}]},
        {"variants": [{"url": A_URL, "weight": 50}, {"url": A_URL, "weight": 50}]},
        {"rules": [{"url": A_URL}]},
        {"rules": [{"url": A_URL, "os": "ios", "country": "IN"}]},
        {"rules": [{"url": A_URL, "region": "CA"}]},
        {"rules": [{"url": A_URL, "country": "India"}]},
        {"rules": [{"url": A_URL, "os": "beos"}]},
        {"rules": [{"url": "http://10.0.0.1/", "os": "ios"}]},
        {"rules": [{"url": "https://bit.ly/x", "os": "ios"}]},
        {"rules": [{"url": A_URL, "os": "ios"}] * 21},
    ],
)
def test_invalid_routing_is_rejected(env: Env, body: dict) -> None:
    code, headers = env.create()
    assert env.client.put(f"/api/links/{code}/rules", json=body, headers=headers).status_code == 422
    assert env.link(code).has_routing is False


def test_returning_visitors_keep_their_variant(env: Env) -> None:
    code, headers = env.create()
    split = [{"url": URL, "weight": 50}, {"url": B_URL, "weight": 50}]
    _route(env, code, headers, variants=split)
    seen = Counter()
    for _ in range(40):
        browser = env.browser()
        first = browser.get(f"/{code}").headers["location"]
        seen[first] += 1
        assert {browser.get(f"/{code}").headers["location"] for _ in range(5)} == {first}
    assert set(seen) == {URL, B_URL}

    # New weights move new visitors only.
    loyal = env.browser()
    while loyal.get(f"/{code}").headers["location"] != B_URL:
        loyal.cookies.clear()
    lopsided = [{"url": URL, "weight": 99}, {"url": B_URL, "weight": 1}]
    _route(env, code, headers, variants=lopsided)
    assert {loyal.get(f"/{code}").headers["location"] for _ in range(20)} == {B_URL}
    # A variant that is gone is replaced.
    _route(env, code, headers, variants=[{"url": A_URL, "weight": 100}])
    assert loyal.get(f"/{code}").headers["location"] == A_URL


def test_weights_are_respected(env: Env) -> None:
    code, headers = env.create()
    _route(
        env, code, headers, variants=[{"url": A_URL, "weight": 80}, {"url": B_URL, "weight": 20}]
    )
    counts = Counter(env.browser().get(f"/{code}").headers["location"] for _ in range(600))
    assert 420 < counts[A_URL] < 540


def test_every_destination_is_scanned_and_warned_about_on_its_own(env: Env) -> None:
    code, headers = env.create()
    risky = "https://paypal-login.example.net/verify"
    _route(env, code, headers, [{"os": "ios", "url": risky}, {"os": "android", "url": ANDROID_URL}])
    with env.sf() as db:
        children = db.execute(select(Link).where(Link.parent_id.is_not(None))).scalars().all()
        assert {c.target_url for c in children} == {risky, ANDROID_URL}
        for child in children:
            assert db.execute(select(Job.type).where(Job.link_id == child.id)).scalar_one() == (
                "initial_snapshot"
            )
            assert db.execute(select(RiskCheck).where(RiskCheck.link_id == child.id)).one()
        child_code = children[0].code

    warned = env.client.get(f"/{code}", headers={"user-agent": IPHONE})
    assert "suspicious destination" in warned.text
    assert env.client.get(f"/{code}", headers={"user-agent": PIXEL}).status_code == 302
    routes = env.client.get(f"/api/links/{code}").json()["routes"]
    assert [(r["when"], r["url"], r["risk_level"]) for r in routes] == [
        ("iOS", risky, "high"),
        ("Android", ANDROID_URL, "low"),
    ]
    # The hidden link behind a route cannot be reached or managed directly.
    assert env.client.get(f"/{child_code}").status_code == 404
    assert env.client.get(f"/api/links/{child_code}").status_code == 404


def test_change_on_a_routed_page_is_noticed_only_there(env: Env) -> None:
    code, headers = env.create()
    _route(env, code, headers, [{"os": "ios", "url": IOS_URL}])
    with env.sf() as db:
        child = db.execute(select(Link).where(Link.parent_id.is_not(None))).scalar_one()
        snaps = [
            Snapshot(link_id=child.id, http_status=200, final_url=IOS_URL, title=t) for t in "ab"
        ]
        db.add_all(snaps)
        db.flush()
        db.add(
            NetChange(
                link_id=child.id,
                from_snapshot=snaps[0].id,
                to_snapshot=snaps[1].id,
                kind="price",
                before_excerpt="$1",
                after_excerpt="$9",
                importance="high",
                notice_worthy=True,
            )
        )
        db.commit()
    assert "changed since" in env.client.get(f"/{code}", headers={"user-agent": IPHONE}).text
    assert env.client.get(f"/{code}", headers={"user-agent": WINDOWS}).status_code == 302


def test_routing_edits_are_public_and_unchanged_destinations_keep_history(env: Env) -> None:
    code, headers = env.create()
    ios, android = {"os": "ios", "url": IOS_URL}, {"os": "android", "url": ANDROID_URL}
    _route(env, code, headers, [ios, android])
    with env.sf() as db:
        before = {r.target_url: r.id for r in db.execute(select(Link.target_url, Link.id))}
    managed = _route(env, code, headers, [ios]).json()
    assert [r["url"] for r in managed["rules"]] == [IOS_URL]
    with env.sf() as db:
        rows = db.execute(select(Link).where(Link.parent_id.is_not(None))).scalars().all()
        assert {r.target_url: (r.id, r.status) for r in rows} == {
            IOS_URL: (before[IOS_URL], "active"),
            ANDROID_URL: (before[ANDROID_URL], "deleted"),
        }
    edits = env.client.get(f"/api/links/{code}").json()["edits"]
    assert [(e["old_url"], e["new_url"]) for e in edits] == [
        (ANDROID_URL, None),
        (None, ANDROID_URL),
        (None, IOS_URL),
    ]


def test_routing_and_301_exclude_each_other(env: Env) -> None:
    rules = [{"os": "ios", "url": IOS_URL}]
    code, headers = env.create(redirect_type=301)
    assert _route(env, code, headers, rules).status_code == 409
    assert env.link(code).has_routing is False

    code, headers = env.create()
    _route(env, code, headers, rules)
    path = f"/api/links/{code}"
    assert env.client.patch(path, json={"redirect_type": 301}, headers=headers).status_code == 409
    # Clearing the rules is an edit too, so 301 stays refused.
    _route(env, code, headers)
    assert env.client.patch(path, json={"redirect_type": 301}, headers=headers).status_code == 409


def test_gate_and_cap_come_before_routing(env: Env) -> None:
    code, headers = env.create(gate={"type": "password", "password": "open sesame"}, max_clicks=1)
    _route(env, code, headers, [{"os": "ios", "url": IOS_URL}])
    phone = {"user-agent": IPHONE}
    assert IOS_URL not in env.client.get(f"/{code}", headers=phone).text
    preview = env.client.get(f"/api/links/{code}")
    assert "apps.apple.com" not in preview.text
    assert preview.json()["has_routing"] is True

    form = {"secret": "open sesame"}
    opened = env.client.post(f"/{code}", data=form, headers=phone)
    assert (opened.status_code, opened.headers["location"]) == (303, IOS_URL)
    assert env.client.post(f"/{code}", data=form, headers=phone).status_code == 410


def test_blocking_covers_routed_destinations_and_costs_no_click(env: Env) -> None:
    code, headers = env.create(max_clicks=5)
    _route(env, code, headers, [{"os": "ios", "url": IOS_URL}])
    with env.sf() as db:
        db.execute(select(Link).where(Link.parent_id.is_not(None))).scalar_one().status = "blocked"
        db.commit()
    assert env.client.get(f"/{code}", headers={"user-agent": IPHONE}).status_code == 410
    assert env.link(code).click_count == 0

    env.client.post(
        f"/api/admin/links/{code}/block", headers={"Authorization": "Bearer admin-secret"}
    )
    with env.sf() as db:
        assert set(db.execute(select(Link.status)).scalars()) == {"blocked"}
    assert env.client.get(f"/{code}").status_code == 410


def test_new_routed_destinations_share_the_edit_limit(env: Env) -> None:
    code, headers = env.create()
    results = []
    for batch in range(4):
        rules = [{"os": "ios", "url": f"https://example.com/{batch}/{i}"} for i in range(10)]
        results.append(_route(env, code, headers, rules).status_code)
    assert results == [200, 200, 200, 429]


def test_country_rule_without_geoip_database_warns(env: Env) -> None:
    code, headers = env.create()
    body = _route(env, code, headers, [{"country": "IN", "url": INDIA_URL}]).json()
    assert "no GeoIP database" in body["warnings"][0]
    assert env.client.get(f"/{code}").headers["location"] == URL
