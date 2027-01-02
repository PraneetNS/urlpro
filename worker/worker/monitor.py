"""Uptime and job-queue health monitor emitting cooldown-throttled alerts."""

from __future__ import annotations

import os
import urllib.request
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.engine import Engine

from worker.alerts import AlertNotifier

FAILED_JOB_WINDOW = timedelta(hours=24)


def check_queue_and_uptime_alerts(
    engine: Engine,
    alerts: AlertNotifier,
    *,
    stale_lock_seconds: int = 300,
    max_pending_age_seconds: int = 300,
    max_failed_jobs: int = 10,
    uptime_url: str | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Inspect job queue health and optional uptime URL; send alerts when degraded."""
    triggered: list[str] = []
    current = now or datetime.now(UTC)
    stale_cutoff = current - timedelta(seconds=stale_lock_seconds)

    with engine.connect() as conn:
        stale_count = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM jobs "
                    "WHERE status = 'running' AND locked_at IS NOT NULL AND locked_at < :cutoff"
                ),
                {"cutoff": stale_cutoff},
            ).scalar_one()
        )
        failed_count = int(
            conn.execute(
                # Recent ones only. A total would keep alerting about problems long gone.
                text("SELECT count(*) FROM jobs WHERE status = 'failed' AND run_at >= :since"),
                {"since": current - FAILED_JOB_WINDOW},
            ).scalar_one()
        )
        oldest_pending = conn.execute(
            text("SELECT min(run_at) FROM jobs WHERE status = 'pending' AND run_at <= :now"),
            {"now": current},
        ).scalar_one()

    if stale_count > 0:
        triggered.append("queue_stale_locks")
        alerts.notify(
            "queue_stale_locks",
            f"Job queue has {stale_count} stale running job(s) older than {stale_lock_seconds}s.",
        )

    if oldest_pending is not None:
        if isinstance(oldest_pending, str):
            oldest_pending = datetime.fromisoformat(oldest_pending)
        if oldest_pending.tzinfo is None:
            oldest_pending = oldest_pending.replace(tzinfo=UTC)
        age = (current - oldest_pending).total_seconds()
        if age > max_pending_age_seconds:
            triggered.append("queue_backlog")
            alerts.notify(
                "queue_backlog",
                f"Oldest pending job waited {int(age)}s (limit {max_pending_age_seconds}s).",
            )

    if failed_count >= max_failed_jobs:
        triggered.append("queue_failed_spike")
        alerts.notify(
            "queue_failed_spike",
            f"{failed_count} jobs failed in the last 24 hours (threshold {max_failed_jobs}).",
        )

    target_url = (
        uptime_url if uptime_url is not None else os.environ.get("UPTIME_HEALTH_URL", "")
    ).strip()
    if target_url:
        try:
            with urllib.request.urlopen(target_url, timeout=5.0) as resp:
                if resp.status >= 400:
                    raise OSError(f"HTTP {resp.status}")
        except Exception as exc:
            triggered.append("uptime_check_failed")
            alerts.notify(
                "uptime_check_failed",
                f"Uptime probe failed for {target_url}: {type(exc).__name__}",
            )

    return triggered
