"""Hardened outbound HTTP/HTTPS fetcher for Receipts.

This is the ONLY module allowed to make outbound page requests.
Address blocking is hardcoded and cannot be disabled by any setting or environment variable.
"""

from __future__ import annotations

import ipaddress
import socket
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
ALLOWED_PORTS: frozenset[int] = frozenset({80, 443})
MAX_REDIRECTS: int = 5
TOTAL_DEADLINE_SECONDS: float = 10.0
MAX_BODY_BYTES: int = 2 * 1024 * 1024  # 2 MiB decompressed cap
ALLOWED_CONTENT_TYPES: frozenset[str] = frozenset(
    {"text/html", "application/xhtml+xml", "text/plain"}
)
REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
USER_AGENT: str = "ReceiptsBot/0.1 (+https://receipts.invalid/bot)"

_BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
    }
)
_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
)
_METADATA_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("169.254.169.254/32"),
    ipaddress.ip_network("169.254.170.2/32"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)

Resolver = Callable[[str, int], list[str]]
Clock = Callable[[], float]


class FetchError(Exception):
    """Base error for hardened fetch failures."""


class FetchBlockedError(FetchError):
    """Raised when a URL, scheme, port, host, or resolved IP violates SSRF policy."""


class FetchRedirectError(FetchError):
    """Raised when redirect limits or Location headers are invalid."""


class FetchTimeoutError(FetchError):
    """Raised when the total fetch deadline is exceeded."""


class FetchTooLargeError(FetchError):
    """Raised when the decompressed response body exceeds the 2 MiB limit."""


class FetchContentTypeError(FetchError):
    """Raised when the response Content-Type is not HTML or plain text."""


@dataclass(frozen=True)
class FetchResult:
    final_url: str
    http_status: int
    content_type: str
    text: str
    byte_length: int


def default_resolver(hostname: str, port: int) -> list[str]:
    """Resolve hostname to unique IP address strings using system getaddrinfo."""
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FetchError(f"DNS resolution failed for {hostname!r}: {exc}") from exc

    addresses: list[str] = []
    for _family, _type, _proto, _canonname, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if ip_str not in addresses:
            addresses.append(ip_str)
    return addresses


def _is_non_public_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if any(addr in net for net in _METADATA_NETWORKS):
        return True
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    )


def validate_public_ip(ip_str: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Validate that an IP address (and any embedded IPv4 address) is globally routable."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise FetchBlockedError(f"Invalid resolved IP address: {ip_str!r}") from exc

    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [addr]
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            candidates.append(addr.ipv4_mapped)
        if addr.sixtofour is not None:
            candidates.append(addr.sixtofour)
        if addr.teredo is not None:
            candidates.extend(addr.teredo)

    for candidate in candidates:
        if _is_non_public_ip(candidate):
            raise FetchBlockedError(f"Refused non-public IP address: {ip_str}")

    return addr


def _parse_and_validate_url(url: str) -> tuple[str, str, int, str, str]:
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise FetchBlockedError(f"Disallowed URL scheme: {scheme!r}")

    if parsed.username is not None or parsed.password is not None:
        raise FetchBlockedError("URLs with embedded credentials are not allowed.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise FetchBlockedError("Invalid port in URL.") from exc

    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    if effective_port not in ALLOWED_PORTS:
        raise FetchBlockedError(f"Disallowed port: {effective_port}")

    if not parsed.hostname:
        raise FetchBlockedError("URL is missing a hostname.")

    hostname = parsed.hostname.lower().rstrip(".")
    if hostname in _BLOCKED_HOSTNAMES or any(
        hostname.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES
    ):
        raise FetchBlockedError(f"Blocked local/internal hostname: {hostname!r}")

    path = parsed.path or "/"
    return scheme, hostname, effective_port, path, parsed.query


def _resolve_and_validate_host(hostname: str, port: int, resolver: Resolver) -> str:
    # If the host is already an IP literal, validate it directly without DNS.
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        addresses = resolver(hostname, port)
    else:
        addresses = [hostname]

    if not addresses:
        raise FetchError(f"DNS resolution returned no addresses for {hostname!r}")

    validated: list[str] = []
    for ip_str in addresses:
        addr = validate_public_ip(ip_str)
        validated.append(str(addr))

    return validated[0]


def _parse_content_type(header_value: str | None) -> tuple[str, str]:
    if not header_value:
        raise FetchContentTypeError("Missing Content-Type header.")

    parts = [part.strip() for part in header_value.split(";")]
    media_type = parts[0].lower()
    if media_type not in ALLOWED_CONTENT_TYPES:
        raise FetchContentTypeError(f"Disallowed Content-Type: {media_type!r}")

    charset = "utf-8"
    for param in parts[1:]:
        key, sep, value = param.partition("=")
        if sep and key.strip().lower() == "charset":
            candidate = value.strip().strip('"').strip("'")
            if candidate:
                charset = candidate
            break
    return media_type, charset


def _read_body_with_limits(
    response: httpx.Response,
    *,
    deadline: float,
    clock: Clock,
    max_body_bytes: int,
) -> bytes:
    encoding = (response.headers.get("content-encoding") or "identity").strip().lower()
    if encoding in {"", "identity"}:
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > max_body_bytes:
                    raise FetchTooLargeError("Response Content-Length exceeds 2 MiB limit.")
            except ValueError:
                pass
        decompressor = None
    elif encoding == "gzip":
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        decompressor = zlib.decompressobj(zlib.MAX_WBITS)
    else:
        raise FetchError(f"Unsupported Content-Encoding: {encoding!r}")

    chunks: list[bytes] = []
    total_bytes = 0

    try:
        for raw_chunk in response.iter_raw(chunk_size=16384):
            if clock() > deadline:
                raise FetchTimeoutError("Total fetch deadline exceeded while reading body.")
            if not raw_chunk:
                continue

            remaining = max_body_bytes - total_bytes
            if decompressor is None:
                if len(raw_chunk) > remaining:
                    raise FetchTooLargeError("Response exceeded 2 MiB body limit.")
                chunks.append(raw_chunk)
                total_bytes += len(raw_chunk)
            else:
                # Decompress incrementally with max_length so compressed bombs cannot
                # expand in memory beyond the remaining budget.
                data = decompressor.decompress(raw_chunk, remaining + 1)
                if len(data) > remaining or decompressor.unconsumed_tail:
                    raise FetchTooLargeError(
                        "Decompressed response exceeded 2 MiB body limit."
                    )
                chunks.append(data)
                total_bytes += len(data)

        if decompressor is not None:
            remaining = max_body_bytes - total_bytes
            tail = decompressor.flush(remaining + 1)
            if len(tail) > remaining:
                raise FetchTooLargeError("Decompressed response exceeded 2 MiB body limit.")
            chunks.append(tail)
            total_bytes += len(tail)
    except httpx.TimeoutException as exc:
        raise FetchTimeoutError("Fetch timed out.") from exc
    except zlib.error as exc:
        raise FetchError(f"Invalid compressed response body: {exc}") from exc

    if clock() > deadline:
        raise FetchTimeoutError("Total fetch deadline exceeded.")

    return b"".join(chunks)


def fetch_url(
    url: str,
    *,
    resolver: Resolver = default_resolver,
    transport: httpx.BaseTransport | None = None,
    clock: Clock = time.monotonic,
    total_deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
    max_body_bytes: int = MAX_BODY_BYTES,
    max_redirects: int = MAX_REDIRECTS,
) -> FetchResult:
    """Fetch a web page safely with SSRF, redirect, deadline, size, and MIME protections."""
    deadline = clock() + total_deadline_seconds
    current_url = url.strip()

    with httpx.Client(
        trust_env=False,
        follow_redirects=False,
        transport=transport,
    ) as client:
        for hop in range(max_redirects + 1):
            remaining = deadline - clock()
            if remaining <= 0:
                raise FetchTimeoutError("Total fetch deadline exceeded.")

            scheme, hostname, port, path, query = _parse_and_validate_url(current_url)
            validated_ip = _resolve_and_validate_host(hostname, port, resolver)

            pinned_host = f"[{validated_ip}]" if ":" in validated_ip else validated_ip
            pinned_netloc = f"{pinned_host}:{port}"
            pinned_url = urlunsplit((scheme, pinned_netloc, path, query, ""))

            is_default_port = (scheme == "http" and port == 80) or (
                scheme == "https" and port == 443
            )
            host_header = hostname if is_default_port else f"{hostname}:{port}"
            headers = {
                "Host": host_header,
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
                "Accept-Encoding": "gzip, deflate, identity",
            }
            extensions: dict[str, object] = {}
            if scheme == "https":
                extensions["sni_hostname"] = hostname

            timeout = httpx.Timeout(
                remaining,
                connect=remaining,
                read=remaining,
                write=remaining,
                pool=remaining,
            )

            try:
                with client.stream(
                    "GET",
                    pinned_url,
                    headers=headers,
                    extensions=extensions,
                    timeout=timeout,
                ) as response:
                    if clock() > deadline:
                        raise FetchTimeoutError("Total fetch deadline exceeded.")

                    if response.status_code in REDIRECT_STATUS_CODES:
                        if hop >= max_redirects:
                            raise FetchRedirectError(
                                f"Too many redirects (maximum {max_redirects})."
                            )
                        location = response.headers.get("location")
                        if not location:
                            raise FetchRedirectError("Redirect response missing Location header.")
                        current_url = urljoin(current_url, location)
                        continue

                    media_type, charset = _parse_content_type(
                        response.headers.get("content-type")
                    )
                    body_bytes = _read_body_with_limits(
                        response,
                        deadline=deadline,
                        clock=clock,
                        max_body_bytes=max_body_bytes,
                    )
                    try:
                        decoded_text = body_bytes.decode(charset, errors="replace")
                    except LookupError:
                        decoded_text = body_bytes.decode("utf-8", errors="replace")

                    return FetchResult(
                        final_url=current_url,
                        http_status=response.status_code,
                        content_type=media_type,
                        text=decoded_text,
                        byte_length=len(body_bytes),
                    )
            except httpx.TimeoutException as exc:
                raise FetchTimeoutError("Fetch timed out.") from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"HTTP transport error: {exc}") from exc

    raise FetchRedirectError(f"Too many redirects (maximum {max_redirects}).")
