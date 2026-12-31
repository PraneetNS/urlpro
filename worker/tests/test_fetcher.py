import gzip
from collections.abc import Iterator

import httpx
import pytest

from worker.fetcher import (
    MAX_BODY_BYTES,
    FetchBlockedError,
    FetchContentTypeError,
    FetchRedirectError,
    FetchTimeoutError,
    FetchTooLargeError,
    fetch_url,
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


def _unused_transport(_request: httpx.Request) -> httpx.Response:
    raise AssertionError("Transport must not be called when host/URL is blocked")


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
        "169.254.169.254",
        "169.254.170.2",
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

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.path == "/first":
            return _raw_response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                body=b"<html><body><p>Hello</p></body></html>",
            )
        return _raw_response(302, headers={"Location": "https://rebind.example/step2"})

    # Single request resolves ONCE and connects directly to 93.184.216.34 with Host + SNI.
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

    # Now test DNS rebinding across a redirect hop: hop 1 is public, hop 2 rebinds to 127.0.0.1.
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

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "93.184.216.34"
        return httpx.Response(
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
    def _handler(request: httpx.Request) -> httpx.Response:
        hop = int(request.url.path.strip("/") or "0")
        if hop < 5:
            return _raw_response(302, headers={"Location": f"/{hop + 1}"})
        return _raw_response(
            200,
            headers={"Content-Type": "text/plain"},
            body=b"reached",
        )

    # 5 redirects succeed.
    res = fetch_url(
        "https://public.example/0",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_handler),
    )
    assert res.final_url == "https://public.example/5"
    assert res.text == "reached"

    # 6 redirects fail.
    def _infinite_redirect(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/next"})

    with pytest.raises(FetchRedirectError):
        fetch_url(
            "https://public.example/start",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_infinite_redirect),
        )


def test_enforces_total_10_second_deadline_across_slow_chunks() -> None:
    now = [0.0]

    def _clock() -> float:
        return now[0]

    class _SlowStream(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for _ in range(4):
                now[0] += 3.5  # Each read is 3.5s (< 10s), but 3 reads = 10.5s (> 10s total).
                yield b"chunk"

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain"},
            stream=_SlowStream(),
        )

    with pytest.raises(FetchTimeoutError):
        fetch_url(
            "https://slow.example/page",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
            clock=_clock,
        )


def test_refuses_oversized_plain_body() -> None:
    oversized = b"a" * (MAX_BODY_BYTES + 1)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/plain"},
            body=oversized,
        )

    with pytest.raises(FetchTooLargeError):
        fetch_url(
            "https://big.example/page",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
        )


def test_refuses_compressed_gzip_bomb() -> None:
    # 5 MiB of zeros compresses to ~5 KiB, well under 2 MiB on the wire,
    # but exceeds 2 MiB once decompressed.
    raw_bomb = gzip.compress(b"\x00" * (5 * 1024 * 1024))
    assert len(raw_bomb) < 20_000

    def _handler(_request: httpx.Request) -> httpx.Response:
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


def test_allows_valid_gzip_html_within_limit() -> None:
    payload = b"<html><head><title>Hi</title></head><body><p>Valid gzipped page.</p></body></html>"
    compressed = gzip.compress(payload)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return _raw_response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "gzip"},
            body=compressed,
        )

    res = fetch_url(
        "https://ok.example/page",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_handler),
    )
    assert res.http_status == 200
    assert res.content_type == "text/html"
    assert "Valid gzipped page." in res.text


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

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=headers, content=b"binary-data")

    with pytest.raises(FetchContentTypeError):
        fetch_url(
            "https://files.example/blob",
            resolver=_const_resolver("93.184.216.34"),
            transport=httpx.MockTransport(_handler),
        )


def test_ignores_environment_proxy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "93.184.216.34"
        return _raw_response(200, headers={"Content-Type": "text/plain"}, body=b"direct")

    res = fetch_url(
        "https://direct.example/page",
        resolver=_const_resolver("93.184.216.34"),
        transport=httpx.MockTransport(_handler),
    )
    assert res.text == "direct"
