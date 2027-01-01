#!/usr/bin/env python3
"""Async redirect load tester sustaining target RPS (default 100 RPS) and reporting latency."""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
import urllib.request


async def _hit_once(
    reader_url: str,
    latencies_ms: list[float],
    errors: list[str],
    sem: asyncio.Semaphore,
    loop: asyncio.AbstractEventLoop,
) -> None:
    async with sem:
        t0 = time.perf_counter()
        try:
            status = await loop.run_in_executor(None, _sync_head_or_get, reader_url)
            elapsed = (time.perf_counter() - t0) * 1000.0
            if status == 302:
                latencies_ms.append(elapsed)
            else:
                errors.append(f"HTTP {status}")
        except Exception as exc:
            errors.append(str(exc))


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _sync_head_or_get(url: str) -> int:
    req = urllib.request.Request(url, method="GET")
    try:
        with _OPENER.open(req, timeout=5.0) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


async def run_load_test(
    url: str,
    rps: int,
    duration_seconds: int,
    concurrency: int,
    *,
    allow_errors: bool = False,
) -> int:
    total_requests = rps * duration_seconds
    latencies_ms: list[float] = []
    errors: list[str] = []
    sem = asyncio.Semaphore(concurrency)
    loop = asyncio.get_running_loop()

    start_wall = time.perf_counter()
    tasks: list[asyncio.Task[None]] = []
    interval = 1.0 / float(rps)

    for i in range(total_requests):
        target_time = start_wall + (i * interval)
        delay = target_time - time.perf_counter()
        if delay > 0:
            await asyncio.sleep(delay)
        tasks.append(asyncio.create_task(_hit_once(url, latencies_ms, errors, sem, loop)))

    await asyncio.gather(*tasks)
    total_elapsed = time.perf_counter() - start_wall
    achieved_rps = len(latencies_ms) / max(0.001, total_elapsed)

    sorted_lat = sorted(latencies_ms)
    p50 = _percentile(sorted_lat, 50)
    p95 = _percentile(sorted_lat, 95)
    p99 = _percentile(sorted_lat, 99)
    avg = statistics.mean(sorted_lat) if sorted_lat else 0.0
    mx = sorted_lat[-1] if sorted_lat else 0.0

    print("=== Redirect Load Test Results ===")
    print(f"Target URL:      {url}")
    print(f"Target RPS:      {rps} req/s for {duration_seconds}s ({total_requests} requests)")
    print(f"Completed 302s:  {len(latencies_ms)} / {total_requests}")
    print(f"Errors:          {len(errors)}")
    print(f"Achieved RPS:    {achieved_rps:.1f} req/s (wall={total_elapsed:.2f}s)")
    print(f"Latency avg:     {avg:.2f} ms")
    print(f"Latency p50:     {p50:.2f} ms")
    print(f"Latency p95:     {p95:.2f} ms")
    print(f"Latency p99:     {p99:.2f} ms")
    print(f"Latency max:     {mx:.2f} ms")

    if errors:
        print(f"Sample errors: {errors[:5]}", file=sys.stderr)
        if not allow_errors:
            return 1
    if not allow_errors and achieved_rps < rps * 0.9:
        print(f"Achieved RPS {achieved_rps:.1f} below 90% of target {rps}", file=sys.stderr)
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Load test ShortTrace GET /{code} redirects.")
    parser.add_argument("url", help="Full redirect URL to test, e.g. http://localhost/abc1234")
    parser.add_argument("--rps", type=int, default=100, help="Target requests per second")
    parser.add_argument("--duration", type=int, default=10, help="Test duration in seconds")
    parser.add_argument("--concurrency", type=int, default=64, help="Max in-flight requests")
    parser.add_argument(
        "--allow-errors",
        action="store_true",
        help="Report errors without failing exit code (used for replica-restart failover tests)",
    )
    args = parser.parse_args()
    raise SystemExit(
        asyncio.run(
            run_load_test(
                args.url,
                args.rps,
                args.duration,
                args.concurrency,
                allow_errors=args.allow_errors,
            )
        )
    )


if __name__ == "__main__":
    main()
