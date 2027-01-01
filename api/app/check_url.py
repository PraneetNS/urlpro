"""Check a URL without shortening it (hardened SSRF-safe fetch + explainable risk rules).

Never fetches token URLs, never uses external AI APIs, never says 'safe'.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import ssl
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Annotated, Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

from fastapi import Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_db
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

ALLOWED_PORTS: frozenset[int] = frozenset({80, 443})
MAX_REDIRECTS: int = 5
TOTAL_DEADLINE_SECONDS: float = 10.0
MAX_BODY_BYTES: int = 2 * 1024 * 1024
VERY_NEW_DOMAIN_DAYS: int = 30
RECENT_DOMAIN_DAYS: int = 90
LONG_REDIRECT_THRESHOLD: int = 4

WELL_KNOWN_LOGIN_DOMAINS: frozenset[str] = frozenset(
    {domain for domains in BRAND_OFFICIAL_DOMAINS.values() for domain in domains}
    | {"gitlab.com", "bitbucket.org", "okta.com", "auth0.com", "x.com", "twitter.com"}
)

_METADATA_NETS = (
    ipaddress.ip_network("169.254.169.254/32"),
    ipaddress.ip_network("169.254.170.2/32"),
    ipaddress.ip_network("168.63.129.16/32"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)


@dataclass(frozen=True)
class HardenedFetchOutcome:
    final_url: str
    http_status: int
    content_type: str
    text: str
    redirect_count: int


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


def _is_public_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str.strip("[]"))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if any(addr in net for net in _METADATA_NETS):
        return False
    return bool(addr.is_global) and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _resolve_public_ips(hostname: str, port: int) -> list[str]:
    ascii_host = hostname.encode("idna").decode("ascii")
    infos = socket.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for _fam, _type, _proto, _canon, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if not _is_public_ip(ip_str):
            raise ValueError(f"Host '{hostname}' resolves to non-public address.")
        if ip_str not in ips:
            ips.append(ip_str)
    if not ips:
        raise ValueError(f"Could not resolve host '{hostname}'.")
    # IPv4 first
    ips.sort(key=lambda ip: 0 if ":" not in ip else 1)
    return ips


def _user_agent() -> str:
    contact = os.environ.get("BOT_CONTACT_URL", "").strip()
    return f"ShortTraceBot/0.1 (+{contact})" if contact else "ShortTraceBot/0.1"


def hardened_fetch_text(
    url: str,
    *,
    allowed_content_types: frozenset[str] = frozenset(
        {"text/html", "application/xhtml+xml", "text/plain"}
    ),
    deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
) -> HardenedFetchOutcome:
    """SSRF-hardened manual-redirect HTTP/HTTPS fetch using IP pinning and 2 MiB caps."""
    import http.client

    deadline = time.monotonic() + deadline_seconds
    current = url
    redirects = 0

    for _ in range(MAX_REDIRECTS + 1):
        if detect_sensitive_url_reason(current) is not None:
            raise ValueError("Refused sensitive URL on redirect.")

        parsed = urlsplit(current)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("Only http and https schemes are allowed.")
        if parsed.username or parsed.password or not parsed.hostname:
            raise ValueError("Invalid URL authority.")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if port not in ALLOWED_PORTS:
            raise ValueError("Only ports 80 and 443 are allowed.")

        ascii_host = parsed.hostname.encode("idna").decode("ascii")
        ips = _resolve_public_ips(parsed.hostname, port)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        resp = None
        last_err: Exception | None = None
        for ip in ips:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Fetch deadline exceeded.")
            conn_timeout = min(3.0, remaining)
            conn: http.client.HTTPConnection | None = None
            try:
                if parsed.scheme == "https":
                    ctx = ssl.create_default_context()
                    raw_sock = socket.create_connection((ip, port), timeout=conn_timeout)
                    raw_sock.settimeout(remaining)
                    tls_sock = ctx.wrap_socket(raw_sock, server_hostname=ascii_host)
                    conn = http.client.HTTPSConnection(ascii_host, port, timeout=remaining)
                    conn.sock = tls_sock
                else:
                    conn = http.client.HTTPConnection(ip, port, timeout=conn_timeout)
                    conn.connect()
                    if conn.sock is not None:
                        conn.sock.settimeout(remaining)

                host_header = ascii_host if port in (80, 443) else f"{ascii_host}:{port}"
                conn.request(
                    "GET",
                    path,
                    headers={
                        "Host": host_header,
                        "User-Agent": _user_agent(),
                        "Accept": ", ".join(sorted(allowed_content_types)),
                        "Accept-Encoding": "gzip, deflate",
                        "Connection": "close",
                    },
                )
                resp = conn.getresponse()
                status_code = resp.status

                if status_code in {301, 302, 303, 307, 308}:
                    loc = resp.getheader("Location")
                    conn.close()
                    if not loc or redirects >= MAX_REDIRECTS:
                        raise ValueError("Too many redirects or missing Location header.")
                    next_url = urljoin(current, loc.strip())
                    np = urlsplit(next_url)
                    current = urlunsplit((np.scheme, np.netloc, np.path or "/", np.query, ""))
                    redirects += 1
                    resp = None
                    break

                if status_code != 200:
                    conn.close()
                    raise ValueError(f"HTTP {status_code}")

                ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
                if ctype not in allowed_content_types:
                    conn.close()
                    raise ValueError(f"Disallowed content type: {ctype}")

                encoding = (resp.getheader("Content-Encoding") or "").strip().lower()
                decomp = None
                if encoding == "gzip":
                    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                elif encoding == "deflate":
                    decomp = zlib.decompressobj(zlib.MAX_WBITS)

                wire_total = 0
                out_chunks: list[bytes] = []
                out_total = 0
                while True:
                    if time.monotonic() > deadline:
                        raise TimeoutError("Fetch deadline exceeded.")
                    chunk = resp.read(16384)
                    if not chunk:
                        break
                    wire_total += len(chunk)
                    if wire_total > MAX_BODY_BYTES:
                        raise ValueError("Response exceeded 2 MiB wire limit.")
                    if decomp is not None:
                        piece = decomp.decompress(chunk, MAX_BODY_BYTES - out_total + 1)
                        out_total += len(piece)
                        if out_total > MAX_BODY_BYTES:
                            raise ValueError("Decompressed response exceeded 2 MiB limit.")
                        out_chunks.append(piece)
                    else:
                        out_total += len(chunk)
                        if out_total > MAX_BODY_BYTES:
                            raise ValueError("Response exceeded 2 MiB limit.")
                        out_chunks.append(chunk)

                if decomp is not None:
                    tail = decomp.flush(MAX_BODY_BYTES - out_total + 1)
                    out_total += len(tail)
                    if out_total > MAX_BODY_BYTES or not decomp.eof:
                        raise ValueError("Invalid or oversized compressed stream.")
                    out_chunks.append(tail)

                conn.close()
                text_body = b"".join(out_chunks).decode("utf-8", errors="replace")
                return HardenedFetchOutcome(
                    final_url=current,
                    http_status=200,
                    content_type=ctype,
                    text=text_body,
                    redirect_count=redirects,
                )
            except Exception as exc:
                last_err = exc
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                continue

        if resp is None and last_err is not None and redirects == 0:
            raise last_err

    raise ValueError("Too many redirects.")


def _lookup_rdap_age_days(
    hostname: str,
    *,
    rdap_fetch_fn: Callable[[str], HardenedFetchOutcome] | None = None,
    now: datetime | None = None,
) -> tuple[int | None, Literal["ok", "unknown"]]:
    if _is_ip_literal(hostname):
        return None, "unknown"
    reg = _extract_registrable_domain(hostname)
    if "." not in reg:
        return None, "unknown"
    fetcher = rdap_fetch_fn or (
        lambda u: hardened_fetch_text(
            u,
            allowed_content_types=frozenset({"application/rdap+json", "application/json"}),
            deadline_seconds=5.0,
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
    db: Session,
    fetch_fn: Callable[[str], HardenedFetchOutcome] | None = None,
    rdap_fetch_fn: Callable[[str], HardenedFetchOutcome] | None = None,
    now: datetime | None = None,
) -> CheckUrlResponse:
    """Evaluate URL + optional hardened fetch risk without creating a link."""
    url_risk = assess_url_risk(target_url)
    high_reasons: list[str] = []
    caution_reasons: list[str] = []
    warnings: list[str] = []

    if url_risk.level == "high":
        high_reasons.extend(url_risk.reasons)
    elif url_risk.level == "caution":
        caution_reasons.extend(url_risk.reasons)

    threat_match = find_threat(db, target_url)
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

    fetcher = fetch_fn or hardened_fetch_text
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
            final_host, rdap_fetch_fn=rdap_fetch_fn, now=now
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
    fetch_fn: Callable[[str], HardenedFetchOutcome] | None = None,
    rdap_fetch_fn: Callable[[str], HardenedFetchOutcome] | None = None,
) -> None:
    @app.post("/api/check", response_model=CheckUrlResponse, tags=["risk"])
    def check_url(
        payload: CheckUrlRequest,
        request: Request,
        db: Annotated[Session, Depends(get_db)],
    ) -> CheckUrlResponse:
        client_ip = get_client_ip(request, cfg.trusted_proxy_list)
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

        return evaluate_url_check(
            target_url=target_url,
            db=db,
            fetch_fn=fetch_fn,
            rdap_fetch_fn=rdap_fetch_fn,
        )
