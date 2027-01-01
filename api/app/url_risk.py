"""Synchronous URL-only risk rules executed at link creation (zero network calls)."""

from __future__ import annotations

import ipaddress
import unicodedata
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

RiskLevel = Literal["low", "caution", "high"]

BRAND_OFFICIAL_DOMAINS: dict[str, frozenset[str]] = {
    "google": frozenset(
        {
            "google.com",
            "google.co.in",
            "google.co.uk",
            "google.fr",
            "google.de",
            "google.es",
            "google.it",
            "google.ca",
            "google.co.jp",
            "google.com.au",
            "google.com.br",
            "youtube.com",
            "gmail.com",
        }
    ),
    "apple": frozenset({"apple.com", "apple.co.uk", "apple.de", "apple.fr", "icloud.com"}),
    "microsoft": frozenset({"microsoft.com", "microsoftonline.com", "live.com", "office.com"}),
    "amazon": frozenset(
        {
            "amazon.com",
            "amazon.in",
            "amazon.co.uk",
            "amazon.de",
            "amazon.fr",
            "amazon.es",
            "amazon.it",
            "amazon.ca",
            "amazon.co.jp",
            "amazon.com.au",
            "amazon.com.br",
            "aws.amazon.com",
        }
    ),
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

_MULTI_PART_TLDS: frozenset[str] = frozenset(
    {"co.in", "co.uk", "org.uk", "ac.uk", "com.au", "co.jp", "com.br", "co.nz", "gov.in", "org.in"}
)

_BRAND_LURE_WORDS: frozenset[str] = frozenset(
    {
        "login",
        "logon",
        "signin",
        "verify",
        "verification",
        "kyc",
        "secure",
        "security",
        "update",
        "account",
        "support",
        "billing",
        "recover",
        "recovery",
        "auth",
        "authenticate",
        "reset",
        "confirm",
        "unlock",
        "wallet",
        "password",
        "banking",
    }
)

_CONFUSABLE_MAP: dict[str, str] = str.maketrans(
    {
        "0": "o",
        "1": "l",
        "3": "e",
        "5": "s",
        "7": "t",
        "а": "a",
        "е": "e",
        "о": "o",
        "р": "p",
        "с": "c",
        "х": "x",
        "і": "i",
        "ӏ": "l",
        "α": "a",
        "ο": "o",
        "ρ": "p",
    }
)


@dataclass(frozen=True)
class UrlRiskResult:
    level: RiskLevel
    reasons: list[str]


def _damerau_levenshtein(a: str, b: str) -> int:
    la, lb = len(a), len(b)
    dp = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        dp[i][0] = i
    for j in range(lb + 1):
        dp[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                dp[i][j] = min(dp[i][j], dp[i - 2][j - 2] + 1)
    return dp[la][lb]


def _extract_registrable_domain(hostname: str) -> str:
    host = hostname.lower().rstrip(".")
    labels = [p for p in host.split(".") if p]
    if len(labels) <= 2:
        return host
    tail2 = ".".join(labels[-2:])
    if tail2 in _MULTI_PART_TLDS and len(labels) >= 3:
        return ".".join(labels[-3:])
    return tail2


def _non_tld_labels(hostname: str) -> list[str]:
    host = hostname.lower().rstrip(".")
    labels = [p for p in host.split(".") if p]
    if len(labels) <= 1:
        return labels
    tail2 = ".".join(labels[-2:])
    if tail2 in _MULTI_PART_TLDS and len(labels) >= 3:
        return labels[:-2]
    return labels[:-1]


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


def _contains_official_domain_as_subdomain(
    decoded_host: str, official_domains: frozenset[str]
) -> str | None:
    labels = [p for p in decoded_host.lower().rstrip(".").split(".") if p]
    if len(labels) < 3:
        return None
    skel_labels = [_skeleton(p) for p in labels]
    prefix_joined = ".".join(skel_labels[:-1])
    for official in official_domains:
        if (
            prefix_joined == official
            or prefix_joined.startswith(f"{official}.")
            or prefix_joined.endswith(f".{official}")
            or f".{official}." in prefix_joined
        ):
            return official
    return None


def _check_lookalike_brand(hostname: str) -> tuple[str | None, bool]:
    host = hostname.lower().rstrip(".")
    _has_puny, decoded_host = _decode_punycode_host(host)
    labels = _non_tld_labels(decoded_host)
    tokens: list[str] = []
    for label in labels:
        tokens.append(label)
        if "-" in label:
            tokens.extend(part for part in label.split("-") if part)
    token_skels = [_skeleton(tok) for tok in dict.fromkeys(tokens) if tok]
    has_lure_word = any(tok in _BRAND_LURE_WORDS for tok in token_skels)

    for brand, official_domains in BRAND_OFFICIAL_DOMAINS.items():
        if _is_official_domain(host, official_domains) or _is_official_domain(
            decoded_host, official_domains
        ):
            return None, False
        embedded_official = _contains_official_domain_as_subdomain(decoded_host, official_domains)
        if embedded_official is not None:
            return (
                f"Domain '{host}' embeds official domain '{embedded_official}' "
                f"as a subdomain of an unofficial host.",
                True,
            )
        if len(brand) < 4:
            continue
        if any(skel == brand for skel in token_skels):
            if has_lure_word:
                return (
                    f"Domain '{host}' combines '{brand}' with login/verification lure terms "
                    f"on an unofficial host.",
                    True,
                )
            return f"Domain '{host}' resembles the '{brand}' brand on an unofficial host.", False
        max_dist = 1 if len(brand) < 7 else 2
        for skel in token_skels:
            if abs(len(skel) - len(brand)) > max_dist:
                continue
            dist = _damerau_levenshtein(skel, brand)
            if 0 < dist <= max_dist:
                if has_lure_word:
                    return (
                        f"Domain '{host}' combines a '{brand}' look-alike with "
                        f"login/verification lure terms.",
                        True,
                    )
                return f"Domain '{host}' closely resembles the '{brand}' brand domain.", False
    return None, False


def assess_url_risk(target_url: str) -> UrlRiskResult:
    """Evaluate synchronous URL-only risk rules (raw IP, punycode, brand resemblance)."""
    parsed = urlsplit(target_url)
    host = (parsed.hostname or "").lower().rstrip(".")
    high_reasons: list[str] = []
    caution_reasons: list[str] = []

    if host:
        if _is_ip_literal(host):
            high_reasons.append(f"Destination uses a raw IP address ({host}) instead of a domain.")
        else:
            has_punycode, _decoded = _decode_punycode_host(host)
            if has_punycode:
                caution_reasons.append(
                    f"Domain '{host}' uses punycode (xn--) internationalized encoding."
                )
            brand_reason, brand_is_high = _check_lookalike_brand(host)
            if brand_reason:
                if brand_is_high:
                    high_reasons.append(brand_reason)
                else:
                    caution_reasons.append(brand_reason)

    reasons = high_reasons + caution_reasons
    if high_reasons or len(caution_reasons) >= 2:
        level: RiskLevel = "high"
    elif caution_reasons:
        level = "caution"
    else:
        level = "low"
        reasons = ["No automated risk signals detected at check time."]
    return UrlRiskResult(level=level, reasons=reasons)
