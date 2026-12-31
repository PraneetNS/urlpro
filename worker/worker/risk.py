"""Explainable rule-based scam and risk assessment for Receipts (V1, no LightGBM yet).

Returns risk level ('low', 'caution', or 'high') with explicit reasons. Never uses the word 'safe'.
All outbound RDAP lookups go through worker.fetcher so SSRF, IP-pinning, and deadline rules apply.
"""

from __future__ import annotations

import ipaddress
import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urljoin, urlsplit

from rapidfuzz.distance import DamerauLevenshtein

from worker.fetcher import RDAP_CONTENT_TYPES, FetchError, FetchResult, fetch_url

RiskLevel = Literal["low", "caution", "high"]
RdapStatus = Literal["ok", "unknown"]

VERY_NEW_DOMAIN_DAYS = 30
RECENT_DOMAIN_DAYS = 90
LONG_REDIRECT_THRESHOLD = 4

BRAND_OFFICIAL_DOMAINS: dict[str, frozenset[str]] = {
    "google": frozenset({"google.com", "google.co.in", "google.co.uk", "youtube.com", "gmail.com"}),
    "apple": frozenset({"apple.com", "icloud.com"}),
    "microsoft": frozenset({"microsoft.com", "microsoftonline.com", "live.com", "office.com"}),
    "amazon": frozenset({"amazon.com", "amazon.in", "amazon.co.uk", "aws.amazon.com"}),
    "paypal": frozenset({"paypal.com"}),
    "netflix": frozenset({"netflix.com"}),
    "facebook": frozenset({"facebook.com", "meta.com"}),
    "instagram": frozenset({"instagram.com"}),
    "github": frozenset({"github.com"}),
    "linkedin": frozenset({"linkedin.com"}),
    "chase": frozenset({"chase.com"}),
    "bankofamerica": frozenset({"bankofamerica.com"}),
    "hdfcbank": frozenset({"hdfcbank.com"}),
    "icicibank": frozenset({"icicibank.com"}),
    "sbi": frozenset({"sbi.co.in", "onlinesbi.sbi"}),
    "stripe": frozenset({"stripe.com"}),
    "dropbox": frozenset({"dropbox.com"}),
    "docusign": frozenset({"docusign.com", "docusign.net"}),
    "whatsapp": frozenset({"whatsapp.com"}),
    "coinbase": frozenset({"coinbase.com"}),
}

WELL_KNOWN_LOGIN_DOMAINS: frozenset[str] = frozenset(
    {domain for domains in BRAND_OFFICIAL_DOMAINS.values() for domain in domains}
    | {"gitlab.com", "bitbucket.org", "okta.com", "auth0.com", "x.com", "twitter.com"}
)

_MULTI_PART_TLDS: frozenset[str] = frozenset(
    {"co.in", "co.uk", "org.uk", "ac.uk", "com.au", "co.jp", "com.br", "co.nz", "gov.in", "org.in"}
)

# Common Latin/Cyrillic/Greek homoglyph and leetspeak folding for look-alike checks.
_CONFUSABLE_MAP: dict[str, str] = str.maketrans(
    {
        "0": "o",
        "1": "l",
        "3": "e",
        "5": "s",
        "7": "t",
        "а": "a",  # Cyrillic
        "е": "e",
        "о": "o",
        "р": "p",
        "с": "c",
        "х": "x",
        "і": "i",
        "ӏ": "l",
        "α": "a",  # Greek
        "ο": "o",
        "ρ": "p",
    }
)


@dataclass(frozen=True)
class RiskAssessment:
    level: RiskLevel
    reasons: list[str]
    rdap_status: RdapStatus


def _extract_registrable_domain(hostname: str) -> str:
    host = hostname.lower().rstrip(".")
    labels = [p for p in host.split(".") if p]
    if len(labels) <= 2:
        return host
    tail2 = ".".join(labels[-2:])
    if tail2 in _MULTI_PART_TLDS and len(labels) >= 3:
        return ".".join(labels[-3:])
    return tail2


def _is_official_domain(hostname: str, official_domains: frozenset[str]) -> bool:
    host = hostname.lower().rstrip(".")
    return any(host == d or host.endswith(f".{d}") for d in official_domains)


def _skeleton(label: str) -> str:
    norm = unicodedata.normalize("NFKC", label.lower()).translate(_CONFUSABLE_MAP)
    return norm.replace("rn", "m").replace("vv", "w")


def _is_ip_literal(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname.strip("[]"))
        return True
    except ValueError:
        return False


def _decode_punycode_host(hostname: str) -> tuple[bool, str]:
    labels = hostname.lower().rstrip(".").split(".")
    has_punycode = any(label.startswith("xn--") for label in labels)
    if not has_punycode:
        return False, hostname.lower().rstrip(".")
    try:
        decoded = hostname.encode("ascii").decode("idna").lower().rstrip(".")
    except UnicodeError:
        decoded = hostname.lower().rstrip(".")
    return True, decoded


def _check_lookalike_brand(hostname: str) -> tuple[str | None, str | None]:
    """Return (brand, reason) if hostname impersonates a known brand, else (None, None)."""
    host = hostname.lower().rstrip(".")
    _has_puny, decoded_host = _decode_punycode_host(host)
    reg_domain = _extract_registrable_domain(decoded_host)
    sld = reg_domain.split(".")[0] if reg_domain else ""
    sld_skel = _skeleton(sld)
    host_skel = _skeleton(decoded_host)

    for brand, official_domains in BRAND_OFFICIAL_DOMAINS.items():
        if _is_official_domain(host, official_domains) or _is_official_domain(
            decoded_host, official_domains
        ):
            return None, None

        if len(brand) >= 4:
            # Brand name embedded in a non-official domain or subdomain (e.g. paypal-login.example)
            if (
                brand in sld_skel
                or f"{brand}." in host_skel
                or f"-{brand}" in host_skel
                or f"{brand}-" in host_skel
            ):
                return brand, f"Domain '{host}' appears to imitate '{brand}' on an unofficial host."

            # Typosquatting distance on SLD skeleton (e.g. paypa1, g00gle, arnazon)
            dist = DamerauLevenshtein.distance(sld_skel, brand)
            max_dist = 1 if len(brand) < 7 else 2
            if 0 < dist <= max_dist and abs(len(sld_skel) - len(brand)) <= 2:
                return brand, f"Domain '{host}' closely resembles the '{brand}' brand domain."

    return None, None


class _PasswordFormParser(HTMLParser):
    """Linear-time HTMLParser that finds password inputs and form action targets."""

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


def lookup_domain_age_days(
    hostname: str,
    *,
    rdap_fetch_fn: Callable[[str], FetchResult] | None = None,
    now: datetime | None = None,
) -> tuple[int | None, RdapStatus]:
    """Query RDAP through the hardened fetcher. Failed lookups return (None, 'unknown')."""
    if _is_ip_literal(hostname):
        return None, "unknown"

    reg_domain = _extract_registrable_domain(hostname)
    if "." not in reg_domain:
        return None, "unknown"

    rdap_url = f"https://rdap.org/domain/{reg_domain}"
    fetcher = rdap_fetch_fn or (
        lambda u: fetch_url(u, allowed_content_types=RDAP_CONTENT_TYPES, total_deadline_seconds=5.0)
    )
    try:
        res = fetcher(rdap_url)
        data = json.loads(res.text)
    except (FetchError, ValueError, TypeError):
        return None, "unknown"

    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return None, "unknown"

    reg_date_str: str | None = None
    for event in events:
        if isinstance(event, dict) and str(event.get("eventAction", "")).lower() == "registration":
            raw_date = event.get("eventDate")
            if isinstance(raw_date, str) and raw_date.strip():
                reg_date_str = raw_date.strip()
                break

    if not reg_date_str:
        return None, "unknown"

    try:
        parsed_dt = datetime.fromisoformat(reg_date_str.replace("Z", "+00:00"))
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=UTC)
    except ValueError:
        return None, "unknown"

    current = now or datetime.now(UTC)
    age_days = max(0, (current - parsed_dt).days)
    return age_days, "ok"


def assess_risk(
    *,
    target_url: str,
    final_url: str | None = None,
    redirect_count: int = 0,
    html_text: str | None = None,
    page_title: str | None = None,
    rdap_fetch_fn: Callable[[str], FetchResult] | None = None,
    now: datetime | None = None,
) -> RiskAssessment:
    """Evaluate all explainable V1 scam/risk rules and return low, caution, or high."""
    effective_url = final_url or target_url
    parsed_target = urlsplit(target_url)
    parsed_final = urlsplit(effective_url)
    target_host = (parsed_target.hostname or "").lower().rstrip(".")
    final_host = (parsed_final.hostname or "").lower().rstrip(".")
    hosts_to_check = [h for h in dict.fromkeys([target_host, final_host]) if h]

    high_reasons: list[str] = []
    caution_reasons: list[str] = []

    # Rule 1: Raw IP address
    for host in hosts_to_check:
        if _is_ip_literal(host):
            high_reasons.append(f"Destination uses a raw IP address ({host}) instead of a domain.")
            break

    # Rule 2: Punycode (xn--)
    for host in hosts_to_check:
        has_punycode, _decoded = _decode_punycode_host(host)
        if has_punycode:
            caution_reasons.append(
                f"Domain '{host}' uses punycode (xn--) internationalized encoding."
            )
            break

    # Rule 3: Look-alike brand domain
    for host in hosts_to_check:
        if _is_ip_literal(host):
            continue
        _brand, brand_reason = _check_lookalike_brand(host)
        if brand_reason:
            high_reasons.append(brand_reason)
            break

    # Rule 4: Very new domain via RDAP (failed RDAP = 'unknown', never risk)
    rdap_status: RdapStatus = "unknown"
    if final_host and not _is_ip_literal(final_host):
        age_days, rdap_status = lookup_domain_age_days(
            final_host, rdap_fetch_fn=rdap_fetch_fn, now=now
        )
        if age_days is not None:
            if age_days < VERY_NEW_DOMAIN_DAYS:
                high_reasons.append(
                    f"Domain '{_extract_registrable_domain(final_host)}' was registered "
                    f"{age_days} days ago (very new domain)."
                )
            elif age_days < RECENT_DOMAIN_DAYS:
                caution_reasons.append(
                    f"Domain '{_extract_registrable_domain(final_host)}' was registered "
                    f"{age_days} days ago (recently registered)."
                )

    # Rule 5: Long redirect chain
    if redirect_count >= LONG_REDIRECT_THRESHOLD:
        caution_reasons.append(
            f"Link redirected {redirect_count} times before reaching its destination."
        )

    # Rule 6: Password fields on unrelated domains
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

            cross_domain_action: str | None = None
            for action in parser.form_actions:
                action_url = urljoin(effective_url, action)
                action_host = (urlsplit(action_url).hostname or "").lower().rstrip(".")
                if action_host and _extract_registrable_domain(action_host) != final_reg:
                    cross_domain_action = action_host
                    break

            if cross_domain_action:
                high_reasons.append(
                    f"Password form submits credentials to a different domain "
                    f"('{cross_domain_action}')."
                )
            elif not is_known_login:
                text_sample = f"{page_title or ''} {html_text[:4000]}".lower()
                impersonated_brand: str | None = None
                for brand, official_domains in BRAND_OFFICIAL_DOMAINS.items():
                    if (
                        len(brand) >= 4
                        and brand in text_sample
                        and not _is_official_domain(final_host, official_domains)
                    ):
                        impersonated_brand = brand
                        break
                if impersonated_brand:
                    high_reasons.append(
                        f"Password input on unrelated domain '{final_host}' "
                        f"referencing '{impersonated_brand}'."
                    )
                else:
                    caution_reasons.append(
                        f"Page on '{final_host}' contains a password input field."
                    )

    reasons = high_reasons + caution_reasons
    if high_reasons or len(caution_reasons) >= 2:
        level: RiskLevel = "high"
    elif caution_reasons:
        level = "caution"
    else:
        level = "low"
        reasons = ["No automated risk signals detected at check time."]

    return RiskAssessment(level=level, reasons=reasons, rdap_status=rdap_status)
