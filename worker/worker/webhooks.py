"""Queue and deliver signed webhooks.

Run delivery as its own process, ``python -m worker.webhooks``, so a slow receiver never
delays page checks. Requests go through the hardened fetcher's address checks.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import signal
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import redis
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from worker.alerts import AlertNotifier
from worker.config import WorkerSettings, get_worker_settings
from worker.db import create_worker_engine
from worker.fetcher import FetchBlockedError, post_json
from worker.logging_utils import configure_structured_logging
from worker.schedule import align_to_batch_window, next_batch_boundary

logger = logging.getLogger("receipts.worker.webhooks")

RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=12),
)
# How long a claimed delivery is hidden from other senders, longer than any request takes.
_LEASE = timedelta(minutes=2)
_KEEP_DELIVERIES_DAYS = 30

PostFn = Callable[[str, bytes, dict[str, str]], int]


def queue_event(
    conn: Connection, *, link_id: int, event: str, event_key: str, data: dict[str, object]
) -> None:
    """Queue an event for every webhook of the link's owner that asked for it.

    Part of the caller's transaction. The same event_key is only ever queued once.
    Routed destinations report as their parent link.
    """
    conn.execute(
        text(
            """
            INSERT INTO deliveries (webhook_id, event, event_key, payload)
            SELECT w.id, CAST(:event AS text), CAST(:event_key AS text),
                   CAST(:data AS jsonb) || jsonb_build_object(
                       'event', CAST(:event AS text), 'code', l.code, 'domain', d.hostname)
            FROM links checked
            JOIN links l ON l.id = COALESCE(checked.parent_id, checked.id)
            LEFT JOIN domains d ON d.id = l.domain_id
            JOIN webhooks w ON w.user_id = l.owner_id
            WHERE checked.id = :link_id AND jsonb_exists(w.events, CAST(:event AS text))
            ON CONFLICT (webhook_id, event_key) DO NOTHING
            """
        ),
        {"link_id": link_id, "event": event, "event_key": event_key, "data": json.dumps(data)},
    )


def sign(secret: str, timestamp: int, body: bytes) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"t={timestamp},v1={digest.hexdigest()}"


def deliver_next(
    engine: Engine, *, post_fn: PostFn = post_json, now: datetime | None = None
) -> str | None:
    """Send one due delivery. Returns its new status, or None when nothing is due."""
    current = now or datetime.now(UTC)
    with engine.begin() as conn:
        row = conn.execute(
            text(
                """
                UPDATE deliveries SET attempts = attempts + 1, next_attempt_at = :lease
                FROM webhooks w
                WHERE w.id = deliveries.webhook_id AND deliveries.id = (
                    SELECT id FROM deliveries
                    WHERE status = 'pending' AND next_attempt_at <= :now
                    ORDER BY next_attempt_at, id
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING deliveries.id, deliveries.event, deliveries.payload,
                          deliveries.attempts, deliveries.created_at, w.url, w.secret
                """
            ),
            {"now": current, "lease": current + _LEASE},
        ).one_or_none()
    if row is None:
        return None

    body = json.dumps(
        {**row.payload, "id": row.id, "created_at": row.created_at.isoformat()},
        separators=(",", ":"),
    ).encode()
    headers = {
        "ShortTrace-Event": row.event,
        # The same for every retry, so receivers can ignore repeats.
        "ShortTrace-Delivery": str(row.id),
        "ShortTrace-Signature": sign(row.secret, int(current.timestamp()), body),
    }
    response_status: int | None = None
    error: str | None = None
    give_up = False
    try:
        response_status = post_fn(row.url, body, headers)
        if not 200 <= response_status < 300:
            error = f"The receiver answered with HTTP {response_status}."
    except FetchBlockedError as exc:
        # Retrying would only probe the forbidden address again.
        error, give_up = str(exc), True
    except Exception as exc:
        error = str(exc) or type(exc).__name__

    if error is None:
        status = "delivered"
    elif give_up or row.attempts > len(RETRY_DELAYS):
        status = "failed"
    else:
        status = "pending"
    retry_at = current
    if status == "pending":
        retry_at = align_to_batch_window(current + RETRY_DELAYS[row.attempts - 1])
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE deliveries
                SET status = :status, next_attempt_at = :retry_at,
                    response_status = :response_status, last_error = :error
                WHERE id = :id AND attempts = :attempts
                """
            ),
            {
                "status": status,
                "retry_at": retry_at,
                "response_status": response_status,
                "error": error[:500] if error else None,
                "id": row.id,
                "attempts": row.attempts,
            },
        )
    return status


WEBHOOK_WAKE_KEY = "receipts:webhooks:wake"


def next_delivery_wakeup_seconds(
    engine: Engine,
    *,
    max_sleep_seconds: float = 3600.0,
    now: datetime | None = None,
) -> float:
    """Sleep until the next pending webhook delivery is due (bounded by max_sleep_seconds)."""
    current = now or datetime.now(UTC)
    with engine.connect() as conn:
        next_due = conn.execute(
            text("SELECT MIN(next_attempt_at) FROM deliveries WHERE status = 'pending'")
        ).scalar_one_or_none()
    if next_due is None:
        return max(1.0, float(max_sleep_seconds))
    dt = datetime.fromisoformat(next_due) if isinstance(next_due, str) else next_due
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    delta = (dt - current).total_seconds()
    return 0.0 if delta <= 0 else min(float(max_sleep_seconds), max(1.0, delta))


def prune_deliveries(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM deliveries WHERE status <> 'pending' "
                "AND created_at < now() - make_interval(days => :days)"
            ),
            {"days": _KEEP_DELIVERIES_DAYS},
        )


def run(settings: WorkerSettings | None = None) -> None:
    configure_structured_logging("webhooks")
    cfg = settings or get_worker_settings()
    cfg.validate_production_config()
    alerts = AlertNotifier(cfg.alert_webhook_url, service="webhooks")
    engine = create_worker_engine(cfg.database_url)
    wake_redis = (
        redis.Redis.from_url(cfg.redis_url, socket_timeout=15, decode_responses=True)
        if cfg.redis_url
        else None
    )
    running = True

    def _stop(_signum: int, _frame: object) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    # Align pruning to synchronized hourly UTC batch boundaries instead of polling independently.
    next_prune_at = next_batch_boundary(datetime.now(UTC), interval_minutes=60)
    logger.info("Webhook sender started (idle sleep=%ss).", cfg.worker_idle_sleep_seconds)
    while running:
        try:
            now_utc = datetime.now(UTC)
            if now_utc >= next_prune_at:
                prune_deliveries(engine)
                next_prune_at = next_batch_boundary(now_utc, interval_minutes=60)
            if deliver_next(engine) is None:
                sleep_for = next_delivery_wakeup_seconds(
                    engine, max_sleep_seconds=cfg.worker_idle_sleep_seconds
                )
                deadline = time.monotonic() + sleep_for
                while running:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    if wake_redis is not None:
                        try:
                            woke = wake_redis.blpop(
                                WEBHOOK_WAKE_KEY, timeout=max(1, int(min(remaining, 10.0)))
                            )
                            if woke is not None:
                                break
                            continue
                        except Exception:
                            pass
                    time.sleep(min(1.0, remaining))
        except Exception as exc:
            logger.exception("Webhook loop failed; will retry.")
            alerts.notify("webhook_loop_exception", f"Webhook loop error: {exc}")
            time.sleep(cfg.worker_poll_interval_seconds)
    engine.dispose()
    logger.info("Webhook sender stopped.")


if __name__ == "__main__":
    run()
