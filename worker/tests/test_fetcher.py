import asyncio
import gzip
import time
import zlib
from collections.abc import AsyncIterator

import httpx
import pytest

from worker.fetcher import (
    MAX_BODY_BYTES,
    FetchBlockedError,
    FetchContentTypeError,
    FetchError,
    FetchRedirectError,
    FetchSensitiveURLError,
    FetchStatusError,
    FetchTimeoutError,
    FetchTooLargeError,
    fetch_url,
    fetch_url_async,
)


def _raw_response(
    status_code: int,
    *,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> httpx.Response:
    return httpx.Response(status_code, headers=headers, stream=httpx.ByteStream(body))


def _const_resolver(*ips: str):
    def _resolve(_host: str, _port: int) -> list[str]:
        return list(ips)

    return _resolve


async def _unused_transport(_request: httpx.Request) -> httpx.Response:
    raise AssertionError("Transport must not be called when host/URL is blocked")


class _LocalSocketRedirectTransport(httpx.AsyncBaseTransport):
    """Test-only transport that routes validated public-IP requests to a local TCP harness.

    This exercises real OS TCP sockets (trickled headers, 1-byte trickled bodies)
    without weakening production address blocking in fetcher.py.
    """

    def __init__(self, local_port: int) -> None:
        self._local_port = local_port

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        reader, writer = await asyncio.open_connection("127.0.0.1", self._local_port)
        raw_req = (
            f"{request.method} {request.url.raw_path.decode('ascii')} HTTP/1.1\r\n"
            f"Host: {request.headers.get('host', 'example.com')}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(raw_req)
        await writer.drain()

        header_buf = bytearray()
        while b"\r\n\r\n" not in header_buf:
            chunk = await reader.read(1)
            if not chunk:
                break
            header_buf.extend(chunk)

        head_bytes, _, remainder = bytes(header_buf).partition(b"\r\n\r\n")
        header_lines = head_bytes.decode("latin-1").split("\r\n")
        status_code = int(header_lines[0].split(" ", 2)[1])
        headers: dict[str, str] = {}
        for line in header_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip()] = v.strip()

        class _SocketBodyStream(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                if remainder:
                    yield remainder
                while True:
                    data = await reader.read(1)
                    if not data:
                        break
                    yield data

            async def aclose(self) -> None:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

        return httpx.Response(status_code, headers=headers, stream=_SocketBodyStream())


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "127.0.0.2",
        "::1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "fc00::1",
        "fd12:3456::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.5",
        "::ffff:169.254.169.254",
        "::ffff:168.63.129.16",
        "169.254.169.254",
        "169.254.170.2",
        "168.63.129.16",
        "100.100.100.200",
        "fd00:ec2::254",
        "0.0.0.0",
        "::",
    ],
)
def test_refuses_non_public_and_metadata_resolved_ips(ip: str) -> None:
    with pytest.raises(FetchBlockedError):
        fetch_url(
            "https://target.example/page",
            resolver=_const_resolver(ip),
            transport=httpx.MockTransport(_unused_transport),
        )


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost/admin",
        "http://sub.localhost/admin",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://service.local/",
        "ftp://example.com/file",
        "file:///etc/passwd",
        "https://example.com:8443/page",
        "http://example.com:8080/page",
        "https://user:pass@example.com/page",
    ],
)
def test_refuses_blocked_hosts_schemes_ports_and_credentials(bad_url: str) -> None:
    with pytest.raises(FetchBlockedError):
        fetch_url(
            bad_url,
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_unused_transport),
        )


def test_refuses_if_any_resolved_address_is_non_public() -> None:
    with pytest.raises(FetchBlockedError):
        fetch_url(
            "https://dual.example/page",
            resolver=_const_resolver("93.184.216.34", "10.0.0.1"),
            transport=httpx.MockTransport(_unused_transport),
        )


def test_pins_validated_ip_keeps_host_and_sni_and_blocks_dns_rebinding() -> None:
    calls: list[str] = []
    seen_requests: list[httpx.Request] = []

    def _rebinding_resolver(host: str, _port: int) -> list[str]:
        calls.append(host)
        if len(calls) == 1:
            return ["93.184.216.34"]
        return ["127.0.0.1"]

    async def _handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.path == "/first":
            return _raw_response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                body=b"<html><body><p>Hello</p></body></html>",
            )
        return _raw_response(302, headers={"Location": "https://rebind.example/step2"})

    result = fetch_url(
        "https://rebind.example/first",
        resolver=_rebinding_resolver,
        transport=httpx.MockTransport(_handler),
    )
    assert result.http_status == 200
    assert len(calls) == 1
    assert seen_requests[0].url.host == "93.184.216.34"
    assert seen_requests[0].headers["host"] == "rebind.example"
    assert seen_requests[0].extensions["sni_hostname"] == "rebind.example"

    # DNS rebinding across a redirect hop: hop 1 is public, hop 2 rebinds to 127.0.0.1.
    calls.clear()
    with pytest.raises(FetchBlockedError):
        fetch_url(
            "https://rebind.example/redirect",
            resolver=_rebinding_resolver,
            transport=httpx.MockTransport(_handler),
        )
    assert len(calls) == 2


def test_refuses_redirect_to_private_address() -> None:
    def _resolver(host: str, _port: int) -> list[str]:
        if host == "public.example":
            return ["93.184.216.34"]
        return ["169.254.169.254"]

    async def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "93.184.216.34"
        return _raw_response(
            302,
            headers={"Location": "http://internal-target.example/latest/meta-data/"},
        )

    with pytest.raises(FetchBlockedError):
        fetch_url(
            "https://public.example/start",
            resolver=_resolver,
            transport=httpx.MockTransport(_handler),
        )


def test_enforces_max_5_redirects() -> None:
    async def _handler(request: httpx.Request) -> httpx.Response:
        hop = int(request.url.path.strip("/") or "0")
        if hop < 5:
            return _raw_response(302, headers={"Location": f"/{hop + 1}"})
        return _raw_response(200, headers={"Content-Type": "text/plain"}, body=b"reached")

    res = fetch_url(
        "https://public.example/0",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_handler),
    )
    assert res.final_url == "https://public.example/5"
    assert res.text == "reached"

    async def _infinite_redirect(_request: httpx.Request) -> httpx.Response:
        return _raw_response(302, headers={"Location": "/next"})

    with pytest.raises(FetchRedirectError):
        fetch_url(
            "https://public.example/start",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_infinite_redirect),
        )


def test_hard_deadline_enforced_on_slow_dns() -> None:
    def _slow_resolver(_host: str, _port: int) -> list[str]:
        time.sleep(1.5)
        return ["93.184.216.34"]

    start = time.monotonic()
    with pytest.raises(FetchTimeoutError):
        fetch_url(
            "https://slow-dns.example/page",
            resolver=_slow_resolver,
            transport=httpx.MockTransport(_unused_transport),
            total_deadline_seconds=0.25,
        )
    assert time.monotonic() - start < 1.2


def test_hard_deadline_enforced_on_trickled_headers_and_body_real_socket() -> None:
    async def _run() -> None:
        # 1) Trickled headers (1 byte every 40ms) over a real local TCP socket.
        async def _trickle_headers(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                await reader.read(4096)
                raw = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\nhello"
                for byte in raw:
                    writer.write(bytes([byte]))
                    await writer.drain()
                    await asyncio.sleep(0.04)
            except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
                pass
            finally:
                writer.close()

        server1 = await asyncio.start_server(_trickle_headers, "127.0.0.1", 0)
        port1 = server1.sockets[0].getsockname()[1]
        async with server1:
            with pytest.raises(FetchTimeoutError):
                await fetch_url_async(
                    "http://trickle-headers.example/page",
                    resolver=_const_resolver("93.184.216.34"),
                    transport=_LocalSocketRedirectTransport(port1),
                    total_deadline_seconds=0.3,
                )

        # 2) Fast headers, then body trickled 1 byte every 40ms over a real local TCP socket.
        async def _trickle_body(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                await reader.read(4096)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n")
                await writer.drain()
                for _ in range(50):
                    writer.write(b"x")
                    await writer.drain()
                    await asyncio.sleep(0.04)
            except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
                pass
            finally:
                writer.close()

        server2 = await asyncio.start_server(_trickle_body, "127.0.0.1", 0)
        port2 = server2.sockets[0].getsockname()[1]
        async with server2:
            with pytest.raises(FetchTimeoutError):
                await fetch_url_async(
                    "http://trickle-body.example/page",
                    resolver=_const_resolver("93.184.216.34"),
                    transport=_LocalSocketRedirectTransport(port2),
                    total_deadline_seconds=0.3,
                )

    asyncio.run(_run())


def test_refuses_oversized_plain_body() -> None:
    oversized = b"a" * (MAX_BODY_BYTES + 1)

    async def _handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(200, headers={"Content-Type": "text/plain"}, body=oversized)

    with pytest.raises(FetchTooLargeError):
        fetch_url(
            "https://big.example/page",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
        )


def test_refuses_compressed_gzip_bomb() -> None:
    raw_bomb = gzip.compress(b"\x00" * (5 * 1024 * 1024))
    assert len(raw_bomb) < 20_000

    async def _handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
            body=raw_bomb,
        )

    with pytest.raises(FetchTooLargeError):
        fetch_url(
            "https://bomb.example/page",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
        )


def test_rejects_truncated_gzip_and_deflate_streams() -> None:
    truncated_gzip = gzip.compress(b"Complete page content here.")[:-6]
    truncated_deflate = zlib.compress(b"Complete page content here.")[:-6]

    async def _gzip_handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/plain", "Content-Encoding": "gzip"},
            body=truncated_gzip,
        )

    async def _deflate_handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/plain", "Content-Encoding": "deflate"},
            body=truncated_deflate,
        )

    with pytest.raises(FetchError, match="Truncated gzip"):
        fetch_url(
            "https://trunc.example/gzip",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_gzip_handler),
        )

    with pytest.raises(FetchError, match="Truncated deflate"):
        fetch_url(
            "https://trunc.example/deflate",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_deflate_handler),
        )


def test_handles_multi_member_gzip_and_caps_multi_member_bomb() -> None:
    multi_ok = gzip.compress(b"first-member-") + gzip.compress(b"second-member")

    async def _ok_handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/plain", "Content-Encoding": "gzip"},
            body=multi_ok,
        )

    res = fetch_url(
        "https://multi.example/ok",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_ok_handler),
    )
    assert res.text == "first-member-second-member"

    multi_bomb = gzip.compress(b"tiny-") + gzip.compress(b"\x00" * (3 * 1024 * 1024))

    async def _bomb_handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/plain", "Content-Encoding": "gzip"},
            body=multi_bomb,
        )

    with pytest.raises(FetchTooLargeError):
        fetch_url(
            "https://multi.example/bomb",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_bomb_handler),
        )


def test_idna_encodes_hostname_for_dns_host_and_sni() -> None:
    resolved_hosts: list[str] = []
    seen_requests: list[httpx.Request] = []

    def _resolver(host: str, _port: int) -> list[str]:
        resolved_hosts.append(host)
        return ["93.184.216.34"]

    async def _handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return _raw_response(200, headers={"Content-Type": "text/plain"}, body=b"ok")

    res = fetch_url(
        "https://bücher.example/page",
        resolver=_resolver,
        transport=httpx.MockTransport(_handler),
    )
    assert res.text == "ok"
    assert resolved_hosts == ["xn--bcher-kva.example"]
    assert seen_requests[0].headers["host"] == "xn--bcher-kva.example"
    assert seen_requests[0].extensions["sni_hostname"] == "xn--bcher-kva.example"


def test_invalid_url_and_unicode_errors_raise_fetch_error() -> None:
    # Overlong IDNA label (> 63 chars) raises UnicodeError -> FetchError.
    with pytest.raises(FetchError):
        fetch_url(
            f"https://{'a' * 70}.example/page",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_unused_transport),
        )

    # Invalid port -> FetchError.
    with pytest.raises(FetchError):
        fetch_url(
            "https://example.com:notaport/page",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_unused_transport),
        )

    # httpx.InvalidURL from transport -> FetchError.
    async def _invalid_url_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.InvalidURL("bad url")

    with pytest.raises(FetchError):
        fetch_url(
            "https://example.com/page",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_invalid_url_handler),
        )


def test_detects_charset_from_header_then_html_meta_and_falls_back_to_utf8_replace() -> None:
    # 1) Header charset takes precedence.
    async def _header_latin1(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/html; charset=iso-8859-1"},
            body=b"<html><body><p>caf\xe9</p></body></html>",
        )

    res1 = fetch_url(
        "https://charset.example/header",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_header_latin1),
    )
    assert "café" in res1.text

    # 2) HTML <meta charset="..."> used when header omits charset.
    async def _meta_latin1(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/html"},
            body=(
                b'<html><head><meta charset="iso-8859-1"></head>'
                b"<body><p>caf\xe9</p></body></html>"
            ),
        )

    res2 = fetch_url(
        "https://charset.example/meta",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_meta_latin1),
    )
    assert "café" in res2.text

    # 3) HTML <meta http-equiv="Content-Type" content="...; charset=..."> also detected.
    async def _meta_http_equiv(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/html"},
            body=(
                b'<html><head><meta http-equiv="Content-Type" '
                b'content="text/html; charset=iso-8859-1"></head>'
                b"<body><p>na\xefve</p></body></html>"
            ),
        )

    res3 = fetch_url(
        "https://charset.example/meta-equiv",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_meta_http_equiv),
    )
    assert "naïve" in res3.text

    # 4) Unknown charset falls back to UTF-8 with errors="replace".
    async def _unknown_charset(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/plain; charset=no-such-charset-xyz"},
            body=b"ok-\xff-end",
        )

    res4 = fetch_url(
        "https://charset.example/unknown",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_unknown_charset),
    )
    assert res4.text == "ok-\ufffd-end"


def test_refuses_endless_empty_gzip_members_over_2mb_wire_cap() -> None:
    # 110,000 empty gzip members = ~2.2 MiB compressed on the wire, 0 bytes decompressed.
    empty_member = gzip.compress(b"")
    wire_bomb = empty_member * ((MAX_BODY_BYTES // len(empty_member)) + 100)
    assert len(wire_bomb) > MAX_BODY_BYTES

    async def _handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/plain", "Content-Encoding": "gzip"},
            body=wire_bomb,
        )

    with pytest.raises(FetchTooLargeError):
        fetch_url(
            "https://empty-gzip.example/bomb",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
        )


def test_per_attempt_connect_timeout_allows_fallback_within_total_deadline() -> None:
    observed_connect_timeouts: list[float] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        timeout_ext = request.extensions.get("timeout", {})
        if isinstance(timeout_ext, dict) and "connect" in timeout_ext:
            observed_connect_timeouts.append(float(timeout_ext["connect"]))
        if request.url.host == "93.184.216.34":
            raise httpx.ConnectTimeout("first IP blackholed")
        return _raw_response(200, headers={"Content-Type": "text/plain"}, body=b"second-ip-ok")

    res = fetch_url(
        "https://fallback-timeout.example/page",
        resolver=_const_resolver("93.184.216.34", "93.184.216.35"),
        transport=httpx.MockTransport(_handler),
    )
    assert res.text == "second-ip-ok"
    assert observed_connect_timeouts == [3.0, 3.0]


def test_tries_validated_addresses_ipv4_first_and_falls_back() -> None:
    attempted_hosts: list[str] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        attempted_hosts.append(request.url.host)
        if request.url.host == "93.184.216.34":
            raise httpx.ConnectError("Connection refused")
        return _raw_response(200, headers={"Content-Type": "text/plain"}, body=b"fallback-ok")

    res = fetch_url(
        "https://multi-ip.example/page",
        resolver=_const_resolver("2606:2800:220:1::1", "93.184.216.34", "93.184.216.35"),
        transport=httpx.MockTransport(_handler),
    )
    assert res.text == "fallback-ok"
    assert attempted_hosts == ["93.184.216.34", "93.184.216.35"]


def test_new_client_per_redirect_hop_prevents_cookie_and_connection_reuse() -> None:
    transport_creations = 0
    seen_requests: list[httpx.Request] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.headers["host"] == "host-a.example":
            return _raw_response(
                302,
                headers={
                    "Location": "https://host-b.example/final",
                    "Set-Cookie": "session=should-not-leak; Path=/",
                },
            )
        return _raw_response(200, headers={"Content-Type": "text/plain"}, body=b"isolated")

    def _factory() -> httpx.AsyncBaseTransport:
        nonlocal transport_creations
        transport_creations += 1
        return httpx.MockTransport(_handler)

    res = fetch_url(
        "https://host-a.example/start",
        resolver=_const_resolver("93.184.216.34"),
        transport_factory=_factory,
    )
    assert res.text == "isolated"
    assert transport_creations == 2
    assert len(seen_requests) == 2
    assert seen_requests[0].headers["host"] == "host-a.example"
    assert seen_requests[0].extensions["sni_hostname"] == "host-a.example"
    assert seen_requests[1].headers["host"] == "host-b.example"
    assert seen_requests[1].extensions["sni_hostname"] == "host-b.example"
    assert "cookie" not in {k.lower() for k in seen_requests[1].headers.keys()}


@pytest.mark.parametrize("status_code", [403, 404, 500, 502, 204])
def test_only_http_200_is_accepted(status_code: int) -> None:
    async def _handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            status_code,
            headers={"Content-Type": "text/html"},
            body=b"<html><body>Error page</body></html>",
        )

    with pytest.raises(FetchStatusError) as exc_info:
        fetch_url(
            "https://status.example/page",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
        )
    assert exc_info.value.status_code == status_code


def test_refuses_sensitive_tokens_on_initial_and_redirect_target() -> None:
    # Initial URL with token -> refused before any fetch.
    with pytest.raises(FetchSensitiveURLError):
        fetch_url(
            "https://public.example/doc?api_key=supersecret",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_unused_transport),
        )

    # Clean URL redirects to sensitive URL -> hop 2 must NEVER be fetched.
    request_count = 0

    async def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _raw_response(
            302,
            headers={"Location": "https://public.example/callback?access_token=secret123"},
        )

    with pytest.raises(FetchSensitiveURLError):
        fetch_url(
            "https://public.example/clean",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
        )
    assert request_count == 1


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "application/pdf",
        "application/json",
        "image/png",
        "application/octet-stream",
    ],
)
def test_refuses_non_html_and_non_text_content_types(content_type: str | None) -> None:
    headers = {"Content-Type": content_type} if content_type is not None else {}

    async def _handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(200, headers=headers, body=b"binary-data")

    with pytest.raises(FetchContentTypeError):
        fetch_url(
            "https://files.example/blob",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
        )


def test_ignores_environment_proxy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")

    async def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "93.184.216.34"
        return _raw_response(200, headers={"Content-Type": "text/plain"}, body=b"direct")

    res = fetch_url(
        "https://direct.example/page",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_handler),
    )
    assert res.text == "direct"
