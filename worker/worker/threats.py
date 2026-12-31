"""Import threat feeds, and block links that match one or lead through an open redirect.

A failed or suspicious update leaves the previous copy of a feed in place. The hashing matches
api/app/threats.py, which checks new destinations.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlsplit

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from worker.fetcher import FetchResult, fetch_url
from worker.risk import _extract_registrable_domain
from worker.webhooks import queue_event

logger = logging.getLogger("receipts.worker.threats")

FEED_CONTENT_TYPES = frozenset({"text/plain", "text/csv", "application/octet-stream"})
MAX_FEED_BYTES = 50 * 1024 * 1024
FEED_DEADLINE_SECONDS = 60.0
# A copy that lost more than this share of its entries is treated as a broken download.
MAX_SHRINK = 0.8
_SCAN_BATCH = 2000
_HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*$")


def _digest(kind: str, value: str) -> str:
    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()


def host_key(host: str) -> str:
    return _digest("host", host.lower().rstrip("."))


def url_key(url: str) -> str | None:
    """Hash a URL so that small spelling differences do not matter.

    Scheme, default port and fragment are ignored; host case and an empty path are normalised.
    """
    try:
        parsed = urlsplit(url.strip())
        host, port = (parsed.hostname or "").lower().rstrip("."), parsed.port
    except ValueError:
        return None
    if not host:
        return None
    if port not in (None, 80, 443):
        host = f"{host}:{port}"
    query = f"?{parsed.query}" if parsed.query else ""
    return _digest("url", f"{host}{parsed.path or '/'}{query}")


def threat_keys(url: str) -> list[str]:
    """Every entry that would cover this URL: the URL itself, its host and parent domains."""
    exact = url_key(url)
    if exact is None:
        return []
    labels = (urlsplit(url.strip()).hostname or "").lower().rstrip(".").split(".")
    return [exact, *(host_key(".".join(labels[i:])) for i in range(max(1, len(labels) - 1)))]


class ThreatBlockedError(Exception):
    """A check showed that this link must be blocked. The message is the public reason."""


def parse_feeds_setting(value: str) -> dict[str, str]:
    """Read ``name=url`` pairs separated by whitespace."""
    feeds = {}
    for item in value.split():
        name, _, url = item.partition("=")
        if not re.fullmatch(r"[a-z0-9_-]{1,40}", name) or not url.startswith("https://"):
            raise ValueError(f"THREAT_FEEDS entry {item!r} must look like name=https://...")
        feeds[name] = url
    return feeds


def parse_feed(body: str) -> set[str]:
    """Read one URL or host per line. Hosts files and # comments work too."""
    keys = set()
    for line in body.splitlines():
        entry = line.partition("#")[0].strip() if not line.startswith("http") else line.strip()
        if entry.startswith(("0.0.0.0 ", "127.0.0.1 ")):
            entry = entry.split()[1]
        if entry.lower().startswith(("http://", "https://")):
            key = url_key(entry)
            if key is not None:
                keys.add(key)
        elif _HOST_RE.match(entry.lower()) and entry != "localhost.localdomain":
            keys.add(host_key(entry))
    return keys


def _fetch_feed(url: str) -> FetchResult:
    return fetch_url(
        url,
        total_deadline_seconds=FEED_DEADLINE_SECONDS,
        max_body_bytes=MAX_FEED_BYTES,
        allowed_content_types=FEED_CONTENT_TYPES,
    )


def import_feed(
    engine: Engine,
    name: str,
    url: str,
    *,
    now: datetime,
    fetch_fn: Callable[[str], FetchResult] = _fetch_feed,
) -> str | None:
    """Replace one feed in a single transaction. Returns an error and changes nothing on failure."""
    error: str | None = None
    try:
        keys = parse_feed(fetch_fn(url).text)
        with engine.begin() as conn:
            old_count = conn.execute(
                text("SELECT entry_count FROM threat_feeds WHERE name = :name FOR UPDATE"),
                {"name": name},
            ).scalar_one()
            if not keys:
                raise ValueError("The feed had no usable entries.")
            if len(keys) < old_count * (1 - MAX_SHRINK):
                raise ValueError(f"The feed shrank from {old_count} to {len(keys)} entries.")
            conn.execute(text("DELETE FROM threat_entries WHERE feed = :name"), {"name": name})
            conn.execute(
                text(
                    "INSERT INTO threat_entries (feed, value_hash) "
                    "SELECT :name, jsonb_array_elements_text(CAST(:keys AS jsonb))"
                ),
                {"name": name, "keys": json.dumps(sorted(keys))},
            )
            conn.execute(
                text(
                    "UPDATE threat_feeds SET last_success_at = :now, last_error = NULL, "
                    "entry_count = :count WHERE name = :name"
                ),
                {"now": now, "count": len(keys), "name": name},
            )
    except Exception as exc:
        error = str(exc) or type(exc).__name__
        logger.warning("Threat feed %s was not updated; keeping the last copy: %s", name, error)
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE threat_feeds SET last_error = :error WHERE name = :name"),
                {"error": error[:500], "name": name},
            )
    return error


def update_due_feeds(
    engine: Engine,
    feeds: dict[str, str],
    *,
    interval: timedelta,
    now: datetime | None = None,
    fetch_fn: Callable[[str], FetchResult] = _fetch_feed,
) -> tuple[list[int], list[str]]:
    """Import every feed that is due, then block matching links.

    Returns the blocked link ids and any errors. Several workers can call this: claiming a
    feed is one atomic update.
    """
    current = now or datetime.now(UTC)
    with engine.begin() as conn:
        for name in feeds:
            conn.execute(
                text("INSERT INTO threat_feeds (name) VALUES (:name) ON CONFLICT DO NOTHING"),
                {"name": name},
            )
        # A feed that is no longer configured stops applying.
        conn.execute(
            text("DELETE FROM threat_feeds WHERE NOT (name = ANY(:names))"), {"names": list(feeds)}
        )
        due = list(
            conn.execute(
                text(
                    "UPDATE threat_feeds SET last_attempt_at = :now "
                    "WHERE last_attempt_at IS NULL OR last_attempt_at <= :cutoff RETURNING name"
                ),
                {"now": current, "cutoff": current - interval},
            ).scalars()
        )
    errors = {n: import_feed(engine, n, feeds[n], now=current, fetch_fn=fetch_fn) for n in due}
    blocked = scan_links(engine, now=current) if any(e is None for e in errors.values()) else []
    return blocked, [f"{name}: {error}" for name, error in errors.items() if error]


def find_feed(conn: Connection, urls: Iterable[str]) -> str | None:
    keys = [key for url in urls for key in threat_keys(url)]
    return conn.execute(
        text("SELECT feed FROM threat_entries WHERE value_hash = ANY(:keys) LIMIT 1"),
        {"keys": keys},
    ).scalar_one_or_none()


def scan_links(engine: Engine, *, now: datetime) -> list[int]:
    """Check every live link, including where its page was last seen to lead."""
    blocked: list[int] = []
    last_id = 0
    while True:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT l.id, l.target_url, s.final_url
                    FROM links l
                    LEFT JOIN LATERAL (
                        SELECT final_url FROM snapshots
                        WHERE link_id = l.id AND destination_rev = l.destination_rev
                        ORDER BY fetched_at DESC, id DESC LIMIT 1
                    ) s ON TRUE
                    WHERE l.id > :last_id AND l.status IN ('active', 'dead') AND NOT l.threat_exempt
                    ORDER BY l.id LIMIT :batch
                    """
                ),
                {"last_id": last_id, "batch": _SCAN_BATCH},
            ).all()
            if not rows:
                return blocked
            last_id = rows[-1].id
            owners: dict[str, set[int]] = {}
            for row in rows:
                for url in filter(None, (row.target_url, row.final_url)):
                    for key in threat_keys(url):
                        owners.setdefault(key, set()).add(row.id)
            hits = conn.execute(
                text("SELECT feed, value_hash FROM threat_entries WHERE value_hash = ANY(:keys)"),
                {"keys": list(owners)},
            ).all()
        matches = {link_id: hit.feed for hit in hits for link_id in owners[hit.value_hash]}
        for link_id, feed in sorted(matches.items()):
            with engine.begin() as conn:
                if block_link(conn, link_id, reason=listed_reason(feed), now=now):
                    blocked.append(link_id)


def listed_reason(feed: str) -> str:
    return f"The destination is on the '{feed}' threat list."


def block_link(conn: Connection, link_id: int, *, reason: str, now: datetime) -> bool:
    """Block a link and its routed destinations, record why, and tell the owner."""
    changed = conn.execute(
        text(
            """
            UPDATE links SET status = 'blocked', next_check_at = NULL
            WHERE id = :id AND status IN ('active', 'dead') AND NOT threat_exempt
            """
        ),
        {"id": link_id},
    ).rowcount
    if not changed:
        return False
    conn.execute(
        text(
            "UPDATE links SET status = 'blocked', next_check_at = NULL "
            "WHERE parent_id = :id AND status IN ('active', 'dead')"
        ),
        {"id": link_id},
    )
    risk_id = conn.execute(
        text(
            """
            INSERT INTO risk_checks (link_id, level, reasons, checked_at, destination_rev)
            SELECT id, 'high', CAST(:reasons AS jsonb), :now, destination_rev
            FROM links WHERE id = :id
            RETURNING id
            """
        ),
        {"id": link_id, "reasons": json.dumps([reason]), "now": now},
    ).scalar_one()
    queue_event(
        conn,
        link_id=link_id,
        event="link.flagged",
        event_key=f"flagged:{link_id}:{risk_id}",
        data={"level": "blocked", "reasons": [reason]},
    )
    logger.info("Blocked link %s: %s", link_id, reason)
    return True


def is_open_redirect(target_url: str, final_url: str) -> bool:
    """The shared page sent us to a different site that was named in its own address."""
    target_site = _extract_registrable_domain(urlsplit(target_url).hostname or "")
    final_site = _extract_registrable_domain(urlsplit(final_url).hostname or "")
    if not final_site or target_site == final_site:
        return False
    for _name, value in parse_qsl(urlsplit(target_url).query):
        if value.lower().startswith(("http://", "https://", "//")):
            try:
                named = urlsplit(value).hostname or ""
            except ValueError:
                continue
            if _extract_registrable_domain(named) == final_site:
                return True
    return False


def check_fetched(engine: Engine, link_id: int, target_url: str, result: FetchResult) -> None:
    """Raise ThreatBlockedError if where a page led us means the link must be blocked."""
    with engine.connect() as conn:
        exempt = conn.execute(
            text("SELECT threat_exempt FROM links WHERE id = :id"), {"id": link_id}
        ).scalar_one()
        if exempt:
            return
        feed = find_feed(conn, {target_url, result.final_url, *result.redirect_chain})
    if feed is not None:
        raise ThreatBlockedError(listed_reason(feed))
    if is_open_redirect(target_url, result.final_url):
        raise ThreatBlockedError(
            "The link goes through an open redirect, which hides where it really leads."
        )
