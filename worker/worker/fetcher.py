"""Hardened outbound HTTP/HTTPS fetcher for ShortTrace.

This is the ONLY module allowed to make outbound page requests.
Address blocking is hardcoded and cannot be disabled by any setting or environment variable.
"""

from __future__ import annotations

import asyncio
import codecs
import ipaddress
import os
import socket
import threading
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

import httpx

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
ALLOWED_PORTS: frozenset[int] = frozenset({80, 443})
MAX_REDIRECTS: int = 5
TOTAL_DEADLINE_SECONDS: float = 10.0
CONNECT_TIMEOUT_SECONDS: float = 3.0
MAX_BODY_BYTES: int = 2 * 1024 * 1024  # 2 MiB cap (both compressed wire and decompressed)
ALLOWED_CONTENT_TYPES: frozenset[str] = frozenset(
    {"text/html", "application/xhtml+xml", "text/plain"}
)
RDAP_CONTENT_TYPES: frozenset[str] = frozenset({"application/rdap+json", "application/json"})
REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
USER_AGENT_PREFIX: str = "ShortTraceBot/0.1"


def get_user_agent(contact_url: str | None = None) -> str:
    """Build bot User-Agent using configurable BOT_CONTACT_URL (no .invalid placeholder)."""
    val = contact_url if contact_url is not None else os.environ.get("BOT_CONTACT_URL", "")
    raw = val.strip()
    if raw:
        return f"{USER_AGENT_PREFIX} (+{raw})"
    return USER_AGENT_PREFIX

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
    ipaddress.ip_network("169.254.169.254/32"),  # AWS / GCP / Azure IMDS
    ipaddress.ip_network("169.254.170.2/32"),  # AWS ECS task metadata
    ipaddress.ip_network("168.63.129.16/32"),  # Azure WireServer / platform virtual IP
    ipaddress.ip_network("100.100.100.200/32"),  # Alibaba Cloud metadata
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS IPv6 IMDS
)

_SENSITIVE_PARAM_NAMES: frozenset[str] = frozenset(
    {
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
)
_SENSITIVE_VALUE_PREFIXES: tuple[str, ...] = (
    "ghp_",
    "gho_",
    "github_pat_",
    "sk-",
    "akia",
    "aiza",
    "eyj",
)

Resolver = Callable[[str, int], list[str]]
TransportFactory = Callable[[], httpx.AsyncBaseTransport]


class FetchError(Exception):
    """Base error for hardened fetch failures."""


class FetchBlockedError(FetchError):
    """Raised when a URL, scheme, port, host, or resolved IP violates SSRF policy."""


class FetchSensitiveURLError(FetchBlockedError):
    """Raised when an initial URL, redirect target, or final URL carries tokens or keys."""


class FetchRedirectError(FetchError):
    """Raised when redirect limits or Location headers are invalid."""


class FetchStatusError(FetchError):
    """Raised when the final response status is not HTTP 200."""

    def __init__(self, status_code: int, message: str | None = None) -> None:
        self.status_code = status_code
        super().__init__(message or f"Unexpected HTTP status {status_code}; only 200 is accepted.")


class FetchTimeoutError(FetchError):
    """Raised when the total wall-clock fetch deadline is exceeded."""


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
    redirect_count: int = 0
    redirect_chain: tuple[str, ...] = ()


def detect_sensitive_url_reason(url: str) -> str | None:
    """Return a reason string if the URL appears to carry tokens or keys, else None."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None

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


def _encode_idna_hostname(hostname: str) -> str:
    """IDNA-encode a hostname to ASCII punycode; keep IP literals as-is."""
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        return hostname

    try:
        ascii_host = hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise FetchError(f"Invalid internationalized hostname {hostname!r}: {exc}") from exc

    if not ascii_host:
        raise FetchBlockedError("URL is missing a valid hostname.")
    return ascii_host


def _parse_and_validate_url(url: str) -> tuple[str, str, int, str, str]:
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise FetchError(f"Invalid URL {url!r}: {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise FetchBlockedError(f"Disallowed URL scheme: {scheme!r}")

    if parsed.username is not None or parsed.password is not None:
        raise FetchBlockedError("URLs with embedded credentials are not allowed.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise FetchError("Invalid port in URL.") from exc

    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    if effective_port not in ALLOWED_PORTS:
        raise FetchBlockedError(f"Disallowed port: {effective_port}")

    if not parsed.hostname:
        raise FetchBlockedError("URL is missing a hostname.")

    raw_host = parsed.hostname.lower().rstrip(".")
    ascii_host = _encode_idna_hostname(raw_host)

    if ascii_host in _BLOCKED_HOSTNAMES or any(
        ascii_host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES
    ):
        raise FetchBlockedError(f"Blocked local/internal hostname: {ascii_host!r}")

    path = parsed.path or "/"
    return scheme, ascii_host, effective_port, path, parsed.query


def _resolve_in_daemon_thread(
    resolver: Resolver,
    ascii_host: str,
    port: int,
) -> asyncio.Future[list[str]]:
    """Run blocking DNS resolution in a daemon thread so asyncio.run never blocks on shutdown."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[list[str]] = loop.create_future()

    def _target() -> None:
        try:
            result = resolver(ascii_host, port)
        except BaseException as exc:
            try:
                if not fut.cancelled():
                    loop.call_soon_threadsafe(fut.set_exception, exc)
            except RuntimeError:
                pass
        else:
            try:
                if not fut.cancelled():
                    loop.call_soon_threadsafe(fut.set_result, result)
            except RuntimeError:
                pass

    threading.Thread(target=_target, daemon=True).start()
    return fut


async def _resolve_and_validate_host(
    ascii_host: str,
    port: int,
    resolver: Resolver,
) -> list[str]:
    """Resolve host, refuse if ANY IP is non-public, and return validated IPs (IPv4 first)."""
    try:
        ipaddress.ip_address(ascii_host)
    except ValueError:
        addresses = await _resolve_in_daemon_thread(resolver, ascii_host, port)
    else:
        addresses = [ascii_host]

    if not addresses:
        raise FetchError(f"DNS resolution returned no addresses for {ascii_host!r}")

    ipv4_addrs: list[str] = []
    ipv6_addrs: list[str] = []
    seen: set[str] = set()
    for ip_str in addresses:
        addr = validate_public_ip(ip_str)
        normalized = str(addr)
        if normalized in seen:
            continue
        seen.add(normalized)
        if isinstance(addr, ipaddress.IPv4Address):
            ipv4_addrs.append(normalized)
        else:
            ipv6_addrs.append(normalized)

    return ipv4_addrs + ipv6_addrs


def _parse_content_type(
    header_value: str | None,
    *,
    allowed_content_types: frozenset[str] = ALLOWED_CONTENT_TYPES,
) -> tuple[str, str | None]:
    if not header_value:
        raise FetchContentTypeError("Missing Content-Type header.")

    parts = [part.strip() for part in header_value.split(";")]
    media_type = parts[0].lower()
    if media_type not in allowed_content_types:
        raise FetchContentTypeError(f"Disallowed Content-Type: {media_type!r}")

    charset: str | None = None
    for param in parts[1:]:
        key, sep, value = param.partition("=")
        if sep and key.strip().lower() == "charset":
            candidate = value.strip().strip('"').strip("'")
            if candidate:
                charset = candidate
            break
    return media_type, charset


class _MetaCharsetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.charset: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.charset is not None or tag.lower() != "meta":
            return
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        if attr_map.get("charset"):
            self.charset = attr_map["charset"]
            return
        if attr_map.get("http-equiv", "").lower() == "content-type" and attr_map.get("content"):
            for part in attr_map["content"].split(";")[1:]:
                key, sep, value = part.partition("=")
                if sep and key.strip().lower() == "charset":
                    candidate = value.strip().strip('"').strip("'")
                    if candidate:
                        self.charset = candidate
                    return


def _detect_html_meta_charset(body_bytes: bytes) -> str | None:
    parser = _MetaCharsetParser()
    try:
        parser.feed(body_bytes[:4096].decode("latin-1"))
        parser.close()
    except Exception:
        return None
    return parser.charset


async def _read_body_with_limits(
    response: httpx.Response,
    *,
    max_body_bytes: int,
) -> bytes:
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_body_bytes:
                raise FetchTooLargeError("Response Content-Length exceeds 2 MiB limit.")
        except ValueError:
            pass

    encoding = (response.headers.get("content-encoding") or "identity").strip().lower()
    if encoding in {"", "identity"}:
        decompressor = None
    elif encoding == "gzip":
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        decompressor = zlib.decompressobj(zlib.MAX_WBITS)
    else:
        raise FetchError(f"Unsupported Content-Encoding: {encoding!r}")

    chunks: list[bytes] = []
    total_raw_bytes = 0
    total_bytes = 0
    saw_compressed_bytes = False
    member_active = False

    def _decompress_feed(raw_data: bytes) -> None:
        nonlocal decompressor, total_bytes, saw_compressed_bytes, member_active
        assert decompressor is not None
        pending = raw_data
        while pending:
            saw_compressed_bytes = True
            member_active = True
            remaining = max_body_bytes - total_bytes
            data = decompressor.decompress(pending, remaining + 1)
            if len(data) > remaining or decompressor.unconsumed_tail:
                raise FetchTooLargeError("Decompressed response exceeded 2 MiB body limit.")
            if data:
                chunks.append(data)
                total_bytes += len(data)

            if decompressor.eof:
                leftover = decompressor.unused_data
                member_active = False
                if leftover:
                    if encoding == "gzip":
                        # Start next gzip member cleanly (RFC 1952 multi-member gzip).
                        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
                        pending = leftover
                        continue
                    raise FetchError("Unexpected trailing data after end of deflate stream.")
                pending = b""
            else:
                pending = b""

    try:
        async for raw_chunk in response.aiter_raw():
            if not raw_chunk:
                continue

            total_raw_bytes += len(raw_chunk)
            if total_raw_bytes > max_body_bytes:
                raise FetchTooLargeError("Compressed response exceeded 2 MiB wire limit.")

            if decompressor is None:
                chunks.append(raw_chunk)
                total_bytes += len(raw_chunk)
            else:
                if decompressor.eof:
                    if encoding == "gzip":
                        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    else:
                        raise FetchError("Unexpected trailing data after end of deflate stream.")
                _decompress_feed(raw_chunk)

        if decompressor is not None:
            if not saw_compressed_bytes or member_active or not decompressor.eof:
                remaining = max_body_bytes - total_bytes
                tail = decompressor.flush(remaining + 1)
                if len(tail) > remaining:
                    raise FetchTooLargeError("Decompressed response exceeded 2 MiB body limit.")
                if tail:
                    chunks.append(tail)
                    total_bytes += len(tail)
                if not decompressor.eof:
                    raise FetchError(f"Truncated {encoding} response stream (missing EOF).")
    except httpx.TimeoutException as exc:
        raise FetchTimeoutError("Fetch timed out.") from exc
    except zlib.error as exc:
        raise FetchError(f"Invalid compressed response body: {exc}") from exc

    return b"".join(chunks)


def _decode_body(body_bytes: bytes, media_type: str, header_charset: str | None) -> str:
    chosen = header_charset
    if chosen is None and media_type in {"text/html", "application/xhtml+xml"}:
        chosen = _detect_html_meta_charset(body_bytes)
    if not chosen:
        chosen = "utf-8"

    try:
        codecs.lookup(chosen)
        effective_charset = chosen
    except LookupError:
        effective_charset = "utf-8"

    return body_bytes.decode(effective_charset, errors="replace")


async def fetch_url_async(
    url: str,
    *,
    resolver: Resolver = default_resolver,
    transport: httpx.AsyncBaseTransport | None = None,
    transport_factory: TransportFactory | None = None,
    total_deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
    connect_timeout_seconds: float = CONNECT_TIMEOUT_SECONDS,
    max_body_bytes: int = MAX_BODY_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    allowed_content_types: frozenset[str] = ALLOWED_CONTENT_TYPES,
) -> FetchResult:
    """Fetch a web page safely under one hard wall-clock deadline."""
    current_url = url.strip()
    chain: list[str] = []

    try:
        async with asyncio.timeout(total_deadline_seconds):
            for hop in range(max_redirects + 1):
                chain.append(current_url)
                sensitive_reason = detect_sensitive_url_reason(current_url)
                if sensitive_reason is not None:
                    raise FetchSensitiveURLError(sensitive_reason)

                scheme, ascii_host, port, path, query = _parse_and_validate_url(current_url)
                validated_ips = await _resolve_and_validate_host(ascii_host, port, resolver)

                is_default_port = (scheme == "http" and port == 80) or (
                    scheme == "https" and port == 443
                )
                host_header = ascii_host if is_default_port else f"{ascii_host}:{port}"
                accept_header = (
                    "application/rdap+json, application/json"
                    if allowed_content_types == RDAP_CONTENT_TYPES
                    else "text/html,application/xhtml+xml,text/plain;q=0.9"
                )
                headers = {
                    "Host": host_header,
                    "User-Agent": get_user_agent(),
                    "Accept": accept_header,
                    "Accept-Encoding": "gzip, deflate, identity",
                }
                extensions: dict[str, object] = {}
                if scheme == "https":
                    extensions["sni_hostname"] = ascii_host

                last_connect_error: Exception | None = None
                redirect_target: str | None = None

                for validated_ip in validated_ips:
                    pinned_host = f"[{validated_ip}]" if ":" in validated_ip else validated_ip
                    pinned_url = urlunsplit((scheme, f"{pinned_host}:{port}", path, query, ""))

                    hop_transport = transport_factory() if transport_factory else transport
                    # Fresh client per hop/attempt: never reuse TLS connections or cookies
                    # across hostnames on a shared IP.
                    async with httpx.AsyncClient(
                        trust_env=False,
                        follow_redirects=False,
                        transport=hop_transport,
                    ) as client:
                        try:
                            per_attempt_connect = min(
                                connect_timeout_seconds, total_deadline_seconds
                            )
                            async with client.stream(
                                "GET",
                                pinned_url,
                                headers=headers,
                                extensions=extensions,
                                timeout=httpx.Timeout(
                                    total_deadline_seconds,
                                    connect=per_attempt_connect,
                                ),
                            ) as response:
                                if response.status_code in REDIRECT_STATUS_CODES:
                                    if hop >= max_redirects:
                                        raise FetchRedirectError(
                                            f"Too many redirects (maximum {max_redirects})."
                                        )
                                    location = response.headers.get("location")
                                    if not location:
                                        raise FetchRedirectError(
                                            "Redirect response missing Location header."
                                        )
                                    redirect_target = urljoin(current_url, location)
                                    break

                                if response.status_code != 200:
                                    raise FetchStatusError(response.status_code)

                                final_sensitive = detect_sensitive_url_reason(current_url)
                                if final_sensitive is not None:
                                    raise FetchSensitiveURLError(final_sensitive)

                                media_type, header_charset = _parse_content_type(
                                    response.headers.get("content-type"),
                                    allowed_content_types=allowed_content_types,
                                )
                                body_bytes = await _read_body_with_limits(
                                    response,
                                    max_body_bytes=max_body_bytes,
                                )
                                decoded_text = _decode_body(
                                    body_bytes, media_type, header_charset
                                )

                                return FetchResult(
                                    final_url=current_url,
                                    http_status=response.status_code,
                                    content_type=media_type,
                                    text=decoded_text,
                                    byte_length=len(body_bytes),
                                    redirect_count=hop,
                                    redirect_chain=tuple(chain),
                                )
                        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                            last_connect_error = exc
                            continue
                        except httpx.TimeoutException as exc:
                            raise FetchTimeoutError("Fetch timed out.") from exc
                        except (httpx.InvalidURL, httpx.HTTPError, UnicodeError) as exc:
                            raise FetchError(f"HTTP fetch error: {exc}") from exc

                if redirect_target is not None:
                    current_url = redirect_target
                    continue

                if last_connect_error is not None:
                    raise FetchError(
                        f"Failed to connect to any validated address for {ascii_host!r}: "
                        f"{last_connect_error}"
                    ) from last_connect_error

            raise FetchRedirectError(f"Too many redirects (maximum {max_redirects}).")
    except TimeoutError as exc:
        raise FetchTimeoutError(
            f"Total wall-clock fetch deadline ({total_deadline_seconds}s) exceeded."
        ) from exc


def fetch_url(
    url: str,
    *,
    resolver: Resolver = default_resolver,
    transport: httpx.AsyncBaseTransport | None = None,
    transport_factory: TransportFactory | None = None,
    total_deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
    connect_timeout_seconds: float = CONNECT_TIMEOUT_SECONDS,
    max_body_bytes: int = MAX_BODY_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    allowed_content_types: frozenset[str] = ALLOWED_CONTENT_TYPES,
) -> FetchResult:
    """Synchronous entry point for the hardened async fetcher."""
    return asyncio.run(
        fetch_url_async(
            url,
            resolver=resolver,
            transport=transport,
            transport_factory=transport_factory,
            total_deadline_seconds=total_deadline_seconds,
            connect_timeout_seconds=connect_timeout_seconds,
            max_body_bytes=max_body_bytes,
            max_redirects=max_redirects,
            allowed_content_types=allowed_content_types,
        )
    )


async def post_json_async(
    url: str,
    body: bytes,
    headers: dict[str, str],
    *,
    resolver: Resolver = default_resolver,
    transport_factory: TransportFactory | None = None,
    total_deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
) -> int:
    """POST JSON to a user-supplied address under the same address rules as page fetches.

    Returns the HTTP status. Redirects are not followed and the response body is not read.
    """
    scheme, ascii_host, port, path, query = _parse_and_validate_url(url)
    if scheme != "https":
        raise FetchBlockedError("Webhook addresses must use https.")
    try:
        async with asyncio.timeout(total_deadline_seconds):
            last_error: Exception | None = None
            for ip in await _resolve_and_validate_host(ascii_host, port, resolver):
                pinned_host = f"[{ip}]" if ":" in ip else ip
                async with httpx.AsyncClient(
                    trust_env=False,
                    follow_redirects=False,
                    transport=transport_factory() if transport_factory else None,
                ) as client:
                    try:
                        async with client.stream(
                            "POST",
                            urlunsplit((scheme, f"{pinned_host}:{port}", path, query, "")),
                            content=body,
                            headers={
                                **headers,
                                "Host": ascii_host if port == 443 else f"{ascii_host}:{port}",
                                "User-Agent": get_user_agent(),
                                "Content-Type": "application/json",
                            },
                            extensions={"sni_hostname": ascii_host},
                            timeout=httpx.Timeout(
                                total_deadline_seconds, connect=CONNECT_TIMEOUT_SECONDS
                            ),
                        ) as response:
                            return response.status_code
                    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                        last_error = exc
                    except (httpx.InvalidURL, httpx.HTTPError, UnicodeError) as exc:
                        raise FetchError(f"HTTP request error: {exc}") from exc
            raise FetchError(f"Could not connect to {ascii_host!r}: {last_error}")
    except TimeoutError as exc:
        raise FetchTimeoutError("The receiver took too long to answer.") from exc


def post_json(
    url: str,
    body: bytes,
    headers: dict[str, str],
    *,
    resolver: Resolver = default_resolver,
    transport_factory: TransportFactory | None = None,
) -> int:
    """Synchronous entry point for post_json_async."""
    return asyncio.run(
        post_json_async(
            url, body, headers, resolver=resolver, transport_factory=transport_factory
        )
    )
