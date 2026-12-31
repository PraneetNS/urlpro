"""Match destinations against locally stored threat feeds, and refuse open redirects.

The hashing matches worker/worker/threats.py, which imports the feeds.
"""

import hashlib
import re
from urllib.parse import parse_qsl, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ThreatEntry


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


def find_threat(db: Session, url: str) -> str | None:
    """Name a feed that lists this URL, if any."""
    return db.execute(
        select(ThreatEntry.feed).where(ThreatEntry.value_hash.in_(threat_keys(url))).limit(1)
    ).scalar_one_or_none()


# Public pages that send visitors on to any address given in the URL.
_KNOWN_REDIRECTORS = re.compile(
    r"^(?:(?:www\.)?google\.[a-z.]+/url|(?:www\.)?youtube\.com/redirect|"
    r"(?:l|lm)\.(?:facebook|instagram)\.com/|out\.reddit\.com/|t\.umblr\.com/redirect|"
    r"slack-redir\.net/link|(?:www\.)?href\.li/|(?:www\.)?linkedin\.com/redir/|"
    r"(?:www\.)?steamcommunity\.com/linkfilter|vk\.com/away\.php|(?:www\.)?bing\.com/ck/)",
    re.IGNORECASE,
)
_REDIRECT_PATH = re.compile(
    r"/(?:redirect|redir|out|away|goto|jump|leave|exit|click)(?:\.\w+)?/?$", re.IGNORECASE
)


def open_redirect_target(url: str) -> str | None:
    """The host an open redirect would lead to, judged from the URL alone.

    The worker catches the rest by watching where a page really leads.
    """
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if _KNOWN_REDIRECTORS.match(f"{host}{parsed.path}"):
        return "another address"
    if not _REDIRECT_PATH.search(parsed.path):
        return None
    for _name, value in parse_qsl(parsed.query):
        if value.lower().startswith(("http://", "https://", "//")):
            try:
                target = (urlsplit(value).hostname or "").lower()
            except ValueError:
                continue
            if target and target.split(".")[-2:] != host.split(".")[-2:]:
                return target
    return None
