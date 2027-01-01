"""Check a URL without shortening it using the single shared hardened fetcher.

Never fetches token URLs, never uses external AI APIs, never says 'safe'.
Limits concurrent checks and closes the DB session before performing outbound fetches.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urljoin, urlsplit

from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel
from shorttrace_fetch import (
    RDAP_CONTENT_TYPES,
    TOTAL_DEADLINE_SECONDS,
    FetchResult,
    Resolver,
    TransportFactory,
    default_resolver,
    fetch_url,
)
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_db, get_session_factory
from app.rate_limit import get_client_ip
from app.threats import find_threat, open_redirect_target
from app.throttle import Limit, client_subject, reserve_attempt
from app.url_risk import (
    BRAND_OFFICIAL_DOMAINS,
    RiskLevel,
    _extract_registrable_domain,
    _is_ip_literal,
    _is_official_domain,
    assess_url_risk,
)
from app.validation import URLValidationError, detect_sensitive_url_reason, validate_target_url

VERY_NEW_DOMAIN_DAYS: int = 30
RECENT_DOMAIN_DAYS: int = 90
LONG_REDIRECT_THRESHOLD: int = 4
DEFAULT_MAX_CONCURRENT_CHECKS: int = 8

WELL_KNOWN_LOGIN_DOMAINS: frozenset[str] = frozenset(
    {domain for domains in BRAND_OFFICIAL_DOMAINS.values() for domain in domains}
    | {"gitlab.com", "bitbucket.org", "okta.com", "auth0.com", "x.com", "twitter.com"}
)


class CheckUrlRequest(BaseModel):
    url: str


class CheckUrlResponse(BaseModel):
    url: str
    final_url: str
    level: RiskLevel
    reasons: list[str]
    rdap_status: Literal["ok", "unknown"]
    fetched: bool
    warnings: list[str] = []


class _PasswordFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.has_password_field = False
        self.form_actions: list[str] = []
        self._current_form_action: str | None = None
        self._in_form = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        if lower == "form":
            self._in_form = True
            self._current_form_action = attr_map.get("action") or None
        elif lower == "input" and attr_map.get("type", "").lower() == "password":
            self.has_password_field = True
            if self._in_form and self._current_form_action:
                self.form_actions.append(self._current_form_action)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form":
            self._in_form = False
            self._current_form_action = None


def _lookup_rdap_age_days(
    hostname: str,
    *,
    rdap_fetch_fn: Callable[[str], FetchResult] | None = None,
    resolver: Resolver = default_resolver,
    transport_factory: TransportFactory | None = None,
    deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
    now: datetime | None = None,
) -> tuple[int | None, Literal["ok", "unknown"]]:
    if _is_ip_literal(hostname):
        return None, "unknown"
    reg = _extract_registrable_domain(hostname)
    if "." not in reg:
        return None, "unknown"
    fetcher = rdap_fetch_fn or (
        lambda u: fetch_url(
            u,
            resolver=resolver,
            transport_factory=transport_factory,
            allowed_content_types=RDAP_CONTENT_TYPES,
            total_deadline_seconds=min(5.0, deadline_seconds),
        )
    )
    try:
        res = fetcher(f"https://rdap.org/domain/{reg}")
        data = json.loads(res.text)
    except Exception:
        return None, "unknown"

    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return None, "unknown"
    for event in events:
        if isinstance(event, dict) and str(event.get("eventAction", "")).lower() == "registration":
            raw_date = event.get("eventDate")
            if isinstance(raw_date, str) and raw_date.strip():
                try:
                    dt = datetime.fromisoformat(raw_date.strip().replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=UTC)
                    cur = now or datetime.now(UTC)
                    return max(0, (cur - dt).days), "ok"
                except ValueError:
                    return None, "unknown"
    return None, "unknown"


def evaluate_url_check(
    *,
    target_url: str,
    threat_match: str | None = None,
    fetch_fn: Callable[[str], FetchResult] | None = None,
    rdap_fetch_fn: Callable[[str], FetchResult] | None = None,
    resolver: Resolver = default_resolver,
    transport_factory: TransportFactory | None = None,
    deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
    now: datetime | None = None,
) -> CheckUrlResponse:
    """Evaluate URL + optional hardened fetch risk without creating a link or holding a DB conn."""
    url_risk = assess_url_risk(target_url)
    high_reasons: list[str] = []
    caution_reasons: list[str] = []
    warnings: list[str] = []

    if url_risk.level == "high":
        high_reasons.extend(url_risk.reasons)
    elif url_risk.level == "caution":
        caution_reasons.extend(url_risk.reasons)

    if threat_match is not None:
        high_reasons.append(f"Matched threat feed '{threat_match}'.")
    if open_redirect_target(target_url) is not None:
        high_reasons.append("URL appears to be an open redirect.")

    sensitive = detect_sensitive_url_reason(target_url)
    if sensitive is not None:
        warnings.append(f"{sensitive} ShortTrace did not fetch this page.")
        reasons = high_reasons + caution_reasons
        level: RiskLevel = (
            "high"
            if high_reasons or len(caution_reasons) >= 2
            else ("caution" if caution_reasons else "low")
        )
        if not reasons:
            reasons = ["No automated URL risk signals detected; page was not fetched."]
        return CheckUrlResponse(
            url=target_url,
            final_url=target_url,
            level=level,
            reasons=reasons,
            rdap_status="unknown",
            fetched=False,
            warnings=warnings,
        )

    fetcher = fetch_fn or (
        lambda u: fetch_url(
            u,
            resolver=resolver,
            transport_factory=transport_factory,
            total_deadline_seconds=deadline_seconds,
        )
    )
    fetched = False
    final_url = target_url
    html_text: str | None = None
    redirect_count = 0
    try:
        res = fetcher(target_url)
        fetched = True
        final_url = res.final_url
        redirect_count = res.redirect_count
        if "html" in res.content_type:
            html_text = res.text
    except Exception:
        warnings.append("Page could not be fetched; showing URL-based signals only.")

    final_host = (urlsplit(final_url).hostname or "").lower().rstrip(".")
    if final_url != target_url:
        final_risk = assess_url_risk(final_url)
        if final_risk.level == "high":
            for r in final_risk.reasons:
                if r not in high_reasons:
                    high_reasons.append(r)
        elif final_risk.level == "caution":
            for r in final_risk.reasons:
                if r not in caution_reasons:
                    caution_reasons.append(r)

    if redirect_count >= LONG_REDIRECT_THRESHOLD:
        caution_reasons.append(
            f"Link redirected {redirect_count} times before reaching its destination."
        )

    rdap_status: Literal["ok", "unknown"] = "unknown"
    if final_host and not _is_ip_literal(final_host):
        age_days, rdap_status = _lookup_rdap_age_days(
            final_host,
            rdap_fetch_fn=rdap_fetch_fn,
            resolver=resolver,
            transport_factory=transport_factory,
            deadline_seconds=deadline_seconds,
            now=now,
        )
        if age_days is not None:
            reg = _extract_registrable_domain(final_host)
            if age_days < VERY_NEW_DOMAIN_DAYS:
                high_reasons.append(
                    f"Domain '{reg}' was registered {age_days} days ago (very new domain)."
                )
            elif age_days < RECENT_DOMAIN_DAYS:
                caution_reasons.append(
                    f"Domain '{reg}' was registered {age_days} days ago (recently registered)."
                )

    if html_text:
        parser = _PasswordFormParser()
        try:
            parser.feed(html_text)
            parser.close()
        except Exception:
            pass
        if parser.has_password_field:
            final_reg = _extract_registrable_domain(final_host)
            is_known_login = _is_official_domain(final_host, WELL_KNOWN_LOGIN_DOMAINS)
            cross_host: str | None = None
            for action in parser.form_actions:
                ah = (urlsplit(urljoin(final_url, action)).hostname or "").lower().rstrip(".")
                if ah and _extract_registrable_domain(ah) != final_reg:
                    cross_host = ah
                    break
            if cross_host:
                high_reasons.append(
                    f"Password form submits credentials to a different domain ('{cross_host}')."
                )
            elif not is_known_login:
                sample = html_text[:4000].lower()
                impersonated = next(
                    (
                        b
                        for b, domains in BRAND_OFFICIAL_DOMAINS.items()
                        if len(b) >= 4
                        and re.search(rf"\b{re.escape(b)}\b", sample)
                        and not _is_official_domain(final_host, domains)
                    ),
                    None,
                )
                if impersonated:
                    high_reasons.append(
                        f"Password input on unrelated domain '{final_host}' "
                        f"referencing '{impersonated}'."
                    )
                else:
                    caution_reasons.append(
                        f"Page on '{final_host}' contains a password input field."
                    )

    reasons = high_reasons + caution_reasons
    if high_reasons or len(caution_reasons) >= 2:
        final_level: RiskLevel = "high"
    elif caution_reasons:
        final_level = "caution"
    else:
        final_level = "low"
        reasons = ["No automated risk signals detected at check time."]

    return CheckUrlResponse(
        url=target_url,
        final_url=final_url,
        level=final_level,
        reasons=reasons,
        rdap_status=rdap_status,
        fetched=fetched,
        warnings=warnings,
    )


def mount_check_route(
    app: FastAPI,
    cfg: Settings,
    *,
    fetch_fn: Callable[[str], FetchResult] | None = None,
    rdap_fetch_fn: Callable[[str], FetchResult] | None = None,
    resolver: Resolver = default_resolver,
    transport_factory: TransportFactory | None = None,
    deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
    max_concurrent: int = DEFAULT_MAX_CONCURRENT_CHECKS,
    session_factory: Callable[[], Session] | None = None,
) -> None:
    concurrency_sem = threading.BoundedSemaphore(max(1, max_concurrent))

    @contextmanager
    def _short_db() -> Iterator[Session]:
        if session_factory is not None:
            with session_factory() as db:
                yield db
            return
        override = app.dependency_overrides.get(get_db)
        if override is not None:
            gen = override()
            db = next(gen)
            try:
                yield db
            finally:
                try:
                    next(gen)
                except StopIteration:
                    pass
            return
        with get_session_factory()() as db:
            yield db

    @app.post("/api/check", response_model=CheckUrlResponse, tags=["risk"])
    def check_url(payload: CheckUrlRequest, request: Request) -> CheckUrlResponse:
        client_ip = get_client_ip(request, cfg.trusted_proxy_list)

        # Acquire a DB session ONLY for rate-limit and threat-feed lookup, then close it
        # BEFORE any outbound network I/O begins.
        with _short_db() as db:
            wait = reserve_attempt(
                db,
                [Limit("check", client_subject(client_ip), max_attempts=10, window_seconds=60)],
            )
            if wait is not None:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Rate limit exceeded. Try again later.",
                    headers={"Retry-After": str(wait)},
                )

            try:
                target_url = validate_target_url(
                    payload.url,
                    own_domains=cfg.own_domain_set,
                    blocked_shorteners=cfg.blocked_shortener_set,
                )
            except URLValidationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=str(exc),
                ) from exc

            threat_match = find_threat(db, target_url)

        # DB session is now closed. Enforce bounded concurrency for outbound fetches.
        if not concurrency_sem.acquire(blocking=False):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Too many URL checks in progress. Try again shortly.",
                headers={"Retry-After": "2"},
            )
        try:
            return evaluate_url_check(
                target_url=target_url,
                threat_match=threat_match,
                fetch_fn=fetch_fn,
                rdap_fetch_fn=rdap_fetch_fn,
                resolver=resolver,
                transport_factory=transport_factory,
                deadline_seconds=deadline_seconds,
            )
        finally:
            concurrency_sem.release()
