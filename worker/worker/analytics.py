"""Store click events from the Redis stream, each exactly once.

Run as its own process: ``python -m worker.analytics``. An event is acknowledged only after
its transaction commits. If the process dies in between, the event is delivered again and the
unique event_id keeps it from being counted twice.
"""

from __future__ import annotations

import json
import logging
import signal
import time
import uuid
from datetime import UTC, datetime, timedelta

import redis
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from worker.alerts import AlertNotifier
from worker.config import WorkerSettings, get_worker_settings
from worker.db import create_worker_engine
from worker.logging_utils import configure_structured_logging
from worker.schedule import next_batch_boundary
from worker.webhooks import queue_event

logger = logging.getLogger("receipts.worker.analytics")

STREAM = "receipts:clicks"
GROUP = "analytics"
# One fixed name, so a restarted process finds what the previous one left unacknowledged.
CONSUMER = "analytics-1"
BATCH_SIZE = 500
PRUNE_EVERY_SECONDS = 3600
MILESTONES = (100, 1_000, 10_000, 100_000, 1_000_000)

# Totals are built from the rows that were really inserted, in the same statement.
_STORE_SQL = text(
    """
    WITH incoming AS (
        SELECT e.* FROM jsonb_to_recordset(CAST(:events AS jsonb)) AS e(
            event_id uuid, link_id bigint, destination_id bigint, occurred_at timestamptz,
            kind text, country text, device text, referrer text, source text
        )
        JOIN links l ON l.id = e.link_id
        JOIN links d ON d.id = e.destination_id
    ), inserted AS (
        INSERT INTO click_events (event_id, link_id, destination_id, occurred_at, kind,
                                  country, device, referrer, source)
        SELECT event_id, link_id, destination_id, occurred_at, kind,
               NULLIF(country, ''), device, NULLIF(referrer, ''), source
        FROM incoming
        ON CONFLICT (event_id) DO NOTHING
        RETURNING *
    ), stored AS (
        INSERT INTO daily_stats (link_id, day, kind, dimension, value, clicks)
        SELECT i.link_id, (i.occurred_at AT TIME ZONE 'UTC')::date, i.kind,
               v.dimension, v.value, count(*)
        FROM inserted i
        CROSS JOIN LATERAL (VALUES
            ('total', ''),
            ('country', COALESCE(i.country, '')),
            ('device', i.device),
            ('referrer', COALESCE(i.referrer, '')),
            ('source', i.source),
            ('destination', i.destination_id::text)
        ) AS v(dimension, value)
        GROUP BY 1, 2, 3, 4, 5
        ORDER BY 1, 2, 3, 4, 5
        ON CONFLICT (link_id, day, kind, dimension, value)
        DO UPDATE SET clicks = daily_stats.clicks + EXCLUDED.clicks
    )
    SELECT link_id, count(*) AS stored, count(*) FILTER (WHERE kind = 'human') AS people
    FROM inserted GROUP BY link_id ORDER BY link_id
    """
)


def _clean(fields: dict[str, str]) -> dict[str, object] | None:
    """Check one event. A malformed one is dropped instead of blocking the stream."""
    try:
        event = {
            "event_id": str(uuid.UUID(fields["event_id"])),
            "link_id": int(fields["link_id"]),
            "destination_id": int(fields["destination_id"]),
            "occurred_at": datetime.fromisoformat(fields["occurred_at"]).isoformat(),
            "kind": fields["kind"],
            "country": fields["country"][:2],
            "device": fields["device"][:8],
            "referrer": fields["referrer"][:253],
            "source": fields["source"][:8],
        }
    except (KeyError, ValueError):
        return None
    return event if event["kind"] in ("human", "preview", "crawler") else None


def store_events(engine: Engine, batch: list[dict[str, str]]) -> int:
    """Insert new events and add them to the daily totals. Returns how many were new."""
    events = [event for event in map(_clean, batch) if event is not None]
    if len(events) < len(batch):
        logger.warning("Dropped %s malformed click events.", len(batch) - len(events))
    if not events:
        return 0
    with engine.begin() as conn:
        links = conn.execute(_STORE_SQL, {"events": json.dumps(events)}).all()
        for link in links:
            if link.people:
                _announce_milestones(conn, link.link_id, link.people)
    return sum(link.stored for link in links)


def _announce_milestones(conn: Connection, link_id: int, new_clicks: int) -> None:
    """Queue a webhook for each round number that this batch has just passed."""
    total = int(
        conn.execute(
            text(
                "SELECT sum(clicks) FROM daily_stats "
                "WHERE link_id = :id AND kind = 'human' AND dimension = 'total'"
            ),
            {"id": link_id},
        ).scalar_one()
    )
    for milestone in MILESTONES:
        if total - new_clicks < milestone <= total:
            queue_event(
                conn,
                link_id=link_id,
                event="link.click_milestone",
                event_key=f"clicks:{link_id}:{milestone}",
                data={"clicks": milestone},
            )


def ensure_group(client: redis.Redis) -> None:
    try:
        client.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def consume_once(engine: Engine, client: redis.Redis, *, block_ms: int = 1000) -> int:
    """Handle one batch, unacknowledged events first. Returns how many events were read."""
    messages: list[tuple[str, dict[str, str]]] = []
    for start in ("0", ">"):
        reply = client.xreadgroup(
            GROUP,
            CONSUMER,
            {STREAM: start},
            count=BATCH_SIZE,
            block=block_ms if start == ">" else None,
        )
        messages = reply[0][1] if reply else []
        if messages:
            break
    if not messages:
        return 0
    # A trimmed event that was never acknowledged comes back without fields.
    store_events(engine, [fields or {} for _id, fields in messages])
    ids = [message_id for message_id, _fields in messages]
    pipe = client.pipeline(transaction=True)
    pipe.xack(STREAM, GROUP, *ids)
    pipe.xdel(STREAM, *ids)
    pipe.execute()
    return len(messages)


def prune_events(engine: Engine, days: int) -> None:
    """Single visits are kept for a limited time; daily totals stay."""
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM click_events WHERE occurred_at < now() - make_interval(days => :d)"),
            {"d": days},
        )


def run(settings: WorkerSettings | None = None) -> None:
    configure_structured_logging("analytics")
    cfg = settings or get_worker_settings()
    cfg.validate_production_config()
    if not cfg.redis_url:
        raise ValueError("REDIS_URL must be set for the analytics worker.")
    alerts = AlertNotifier(cfg.alert_webhook_url, service="analytics")
    engine = create_worker_engine(cfg.database_url)
    client = redis.Redis.from_url(cfg.redis_url, socket_timeout=10, decode_responses=True)
    running = True

    def _stop(_signum: int, _frame: object) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    # Align raw click pruning to synchronized hourly UTC batch boundaries (:00 UTC)
    # so analytics never wakes Postgres independently while idle.
    next_prune_at = next_batch_boundary(
        datetime.now(UTC) + timedelta(minutes=5), interval_minutes=60
    )
    logger.info("Analytics worker started.")
    while running:
        try:
            ensure_group(client)
            while running:
                now_utc = datetime.now(UTC)
                if now_utc >= next_prune_at:
                    prune_events(engine, cfg.click_event_retention_days)
                    next_prune_at = next_batch_boundary(now_utc, interval_minutes=60)
                consume_once(engine, client)
        except Exception as exc:
            logger.exception("Analytics loop failed; will retry.")
            alerts.notify("analytics_loop_exception", f"Analytics loop error: {exc}")
            time.sleep(2)
    engine.dispose()
    logger.info("Analytics worker stopped.")


if __name__ == "__main__":
    run()
