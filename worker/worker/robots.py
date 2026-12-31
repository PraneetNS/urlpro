"""robots.txt compliance for scheduled checks, fetched exclusively through fetcher.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from worker.fetcher import (
    FetchError,
    FetchResult,
    FetchStatusError,
    fetch_url,
    get_user_agent,
)

RobotsDecision = Literal["allow", "disallow", "skip_round"]


def robots_url_for(target_url: str) -> str:
    parsed = urlsplit(target_url)
    return urlunsplit((parsed.scheme, parsed.netloc, "/robots.txt", "", ""))


def check_robots_txt(
    target_url: str,
    *,
    fetch_fn: Callable[[str], FetchResult] = fetch_url,
) -> RobotsDecision:
    """Check whether scheduled fetching of target_url is permitted by robots.txt.

    - HTTP 200: honour robots.txt rules for ShortTraceBot.
    - HTTP 4xx: allowed.
    - HTTP 5xx or transport/fetch error: skip this round (do not count as failure).
    """
    r_url = robots_url_for(target_url)
    try:
        res = fetch_fn(r_url)
    except FetchStatusError as exc:
        if 400 <= exc.status_code < 500:
            return "allow"
        return "skip_round"
    except FetchError:
        return "skip_round"

    parser = RobotFileParser()
    parser.parse(res.text.splitlines())
    if parser.can_fetch(get_user_agent(), target_url):
        return "allow"
    return "disallow"
