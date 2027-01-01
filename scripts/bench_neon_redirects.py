#!/usr/bin/env python3
"""Measure redirect latency (GET /{code}) for cached vs uncached requests.

Usage:
  python3 scripts/bench_neon_redirects.py https://st.example/Ab3xZ --requests 200 --label cached
"""

from __future__ import annotations

import argparse
import statistics
import time
import urllib.error
import urllib.request


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def measure(url: str, count: int) -> tuple[list[float], int]:
    opener = urllib.request.build_opener(_NoRedirect)
    latencies_ms: list[float] = []
    errors = 0
    for _ in range(count):
        t0 = time.perf_counter()
        try:
            req = urllib.request.Request(url, method="GET")
            with opener.open(req, timeout=10.0) as resp:
                status = resp.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        except Exception:
            errors += 1
            continue
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if status in (301, 302):
            latencies_ms.append(elapsed_ms)
        else:
            errors += 1
    return latencies_ms, errors


def percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(round((pct / 100.0) * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark ShortTrace redirect latency.")
    parser.add_argument("url", help="Short link URL to benchmark (e.g. http://127.0.0.1/Ab3xZ)")
    parser.add_argument("--requests", type=int, default=100, help="Number of sequential requests")
    parser.add_argument("--label", default="redirects", help="Label for output line")
    args = parser.parse_args()

    latencies, errors = measure(args.url, args.requests)
    latencies.sort()
    p50 = percentile(latencies, 50)
    p95 = percentile(latencies, 95)
    p99 = percentile(latencies, 99)
    mean = statistics.fmean(latencies) if latencies else 0.0
    print(
        f"[{args.label}] ok={len(latencies)}/{args.requests} errors={errors} "
        f"p50={p50:.2f}ms p95={p95:.2f}ms p99={p99:.2f}ms mean={mean:.2f}ms"
    )
    return 0 if errors == 0 and latencies else 1


if __name__ == "__main__":
    raise SystemExit(main())
