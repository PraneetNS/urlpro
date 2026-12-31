import ipaddress
import re
from urllib.parse import parse_qsl, urlsplit

MAX_URL_LENGTH = 2048

_SENSITIVE_PARAM_NAMES = {
    "token",
    "access_token",
    "id_token",
    "refresh_token",
    "auth_token",
    "session",
    "session_id",
    "sessionid",
    "sid",
    "key",
    "api_key",
    "apikey",
    "secret",
    "client_secret",
    "password",
    "passwd",
    "pwd",
    "auth",
    "sig",
    "signature",
    "jwt",
    "bearer",
    "reset_token",
    "magic_token",
    "invite_token",
    "x-amz-signature",
    "x-amz-credential",
    "x-amz-security-token",
    "x-goog-signature",
    "x-goog-credential",
}

_SENSITIVE_VALUE_PREFIXES = (
    "ghp_",
    "gho_",
    "github_pat_",
    "sk-",
    "akia",
    "aiza",
    "eyj",
)

_LOCAL_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
}

_LOCAL_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
)

# Matches decimal/hex/octal obfuscated IPv4 literals (e.g. 2130706433, 0x7f000001, 0177.0.0.1)
_OBFUSCATED_IP_LABEL_RE = re.compile(r"^(?:0x[0-9a-f]+|0[0-7]+|[0-9]+)$", re.IGNORECASE)


class URLValidationError(ValueError):
    """Raised when a submitted target URL violates ShortTrace URL policy."""


def _matches_domain(host: str, domains: set[str]) -> bool:
    for domain in domains:
        if host == domain or host.endswith(f".{domain}"):
            return True
    return False


def _check_ip_literal(host: str) -> bool:
    """Return True if host is an IP literal; raise URLValidationError if non-public."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        str(ip) == "168.63.129.16"
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        raise URLValidationError(
            "Private, loopback, link-local, and reserved IP hosts are blocked."
        )
    return True


def _looks_like_obfuscated_ip(host: str) -> bool:
    labels = host.split(".")
    if not labels or len(labels) > 4:
        return False
    return all(_OBFUSCATED_IP_LABEL_RE.match(label) is not None for label in labels)


def validate_target_url(
    raw_url: str,
    *,
    own_domains: set[str],
    blocked_shorteners: set[str],
) -> str:
    url = raw_url.strip()
    if not url:
        raise URLValidationError("URL is required.")
    if len(url) > MAX_URL_LENGTH:
        raise URLValidationError(f"URL must be at most {MAX_URL_LENGTH} characters.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise URLValidationError("URL must not contain control characters.")

    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise URLValidationError("Only http and https URLs are allowed.")

    if parsed.username is not None or parsed.password is not None:
        raise URLValidationError("URLs with embedded credentials are not allowed.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise URLValidationError("URL has an invalid port.") from exc

    if port is not None and port not in {80, 443}:
        raise URLValidationError("Only ports 80 and 443 are allowed.")

    if not parsed.hostname:
        raise URLValidationError("URL must include a valid host.")

    host = parsed.hostname.lower().rstrip(".")
    if not host:
        raise URLValidationError("URL must include a valid host.")

    if host in _LOCAL_HOSTNAMES or any(host.endswith(suffix) for suffix in _LOCAL_SUFFIXES):
        raise URLValidationError("Local and internal hostnames are not allowed.")

    is_ip = _check_ip_literal(host)
    if not is_ip and _looks_like_obfuscated_ip(host):
        raise URLValidationError("Obfuscated numeric IP addresses are not allowed.")

    if _matches_domain(host, own_domains):
        raise URLValidationError("Links to our own domain are not allowed.")

    if _matches_domain(host, blocked_shorteners):
        raise URLValidationError("Links to other URL shorteners are not allowed.")

    if not is_ip and "." not in host:
        raise URLValidationError("Host must be a valid public domain name.")

    return url


def detect_sensitive_url_reason(url: str) -> str | None:
    """Return a human-readable reason if the URL carries tokens or keys, else None."""
    parsed = urlsplit(url)

    for source_name, raw_part in (("query", parsed.query), ("fragment", parsed.fragment)):
        if not raw_part:
            continue
        for key, value in parse_qsl(raw_part, keep_blank_values=True):
            key_lower = key.strip().lower()
            if key_lower in _SENSITIVE_PARAM_NAMES or any(
                marker in key_lower for marker in ("token", "secret", "apikey", "api_key", "passwd")
            ):
                return f"URL contains sensitive {source_name} parameter '{key}'."
            val_lower = value.strip().lower()
            if len(val_lower) >= 16 and any(
                val_lower.startswith(prefix) for prefix in _SENSITIVE_VALUE_PREFIXES
            ):
                return f"URL contains a credential-like value in {source_name} parameter '{key}'."

    return None
