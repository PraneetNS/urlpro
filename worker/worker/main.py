import logging
import os
import signal
import time
from datetime import UTC, datetime, timedelta
from types import FrameType

import redis
from sqlalchemy import text
from sqlalchemy.engine import Engine

from worker.alerts import AlertNotifier
from worker.backups import find_backup_problem
from worker.config import WorkerSettings, get_worker_settings
from worker.db import create_worker_engine
from worker.hot_cache import CachePurger
from worker.logging_utils import configure_structured_logging
from worker.monitor import check_queue_and_uptime_alerts
from worker.queue import (
    claim_next_job,
    next_job_wakeup_seconds,
    process_job,
    prune_finished_jobs,
    prune_snapshots,
)
from worker.schedule import next_batch_boundary
from worker.threats import parse_feeds_setting, update_due_feeds
from worker.watch_alerts import dispatch_watcher_alerts

configure_structured_logging("worker")
logger = logging.getLogger("receipts.worker")

BACKUP_CHECK_SECONDS = 3600
WAKE_LIST_KEY = "receipts:jobs:wake"
WEBHOOK_WAKE_KEY = "receipts:webhooks:wake"


def check_database(engine: Engine) -> bool:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return True


def _sleep_until_wake(
    seconds: float,
    *,
    redis_client: redis.Redis | None,
    is_running: callable,
) -> bool:
    """Sleep up to ``seconds`` without polling Postgres. Returns True if woken early via Redis."""
    if seconds <= 0:
        return False
    deadline = time.monotonic() + seconds
    while is_running():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        step = min(remaining, 10.0)
        if redis_client is not None:
            try:
                woke = redis_client.blpop(WAKE_LIST_KEY, timeout=max(1, int(step)))
                if woke is not None:
                    return True
                continue
            except Exception:
                # Fall back to plain sleep if Redis is temporarily unavailable.
                pass
        time.sleep(min(remaining, 1.0))
    return False


def _nudge_webhooks(redis_client: redis.Redis | None) -> None:
    if redis_client is None:
        return
    try:
        redis_client.rpush(WEBHOOK_WAKE_KEY, "1")
        redis_client.ltrim(WEBHOOK_WAKE_KEY, -16, -1)
    except Exception:
        pass


def run_worker(
    settings: WorkerSettings | None = None,
    *,
    once: bool = False,
    max_iterations: int | None = None,
) -> None:
    cfg = settings or get_worker_settings()
    cfg.validate_production_config()
    if cfg.bot_contact_url.strip():
        os.environ["BOT_CONTACT_URL"] = cfg.bot_contact_url.strip()

    alerts = AlertNotifier(cfg.alert_webhook_url, service="worker")
    engine = create_worker_engine(cfg.database_url)
    purger = CachePurger(cfg, alerts)
    wake_redis = (
        redis.Redis.from_url(cfg.redis_url, socket_timeout=15, decode_responses=True)
        if cfg.redis_url
        else None
    )
    feeds = parse_feeds_setting(cfg.threat_feeds)
    boot_utc = datetime.now(UTC)
    # Align all periodic maintenance (monitor, pruning, threat feeds) to the same 15m/60m
    # UTC batch boundaries so they never wake the database between batches.
    next_monitor_at = next_batch_boundary(boot_utc, interval_minutes=15)
    next_prune_at = next_batch_boundary(boot_utc, interval_minutes=60)
    next_feed_at = next_batch_boundary(
        boot_utc, interval_minutes=max(15, cfg.threat_feed_interval_minutes)
    )
    # Leaves a new server an hour to make its first backup (local filesystem check only).
    next_backup_check = time.monotonic() + BACKUP_CHECK_SECONDS
    running = True
    iterations = 0
    db_wakes = 0
    started_at = time.monotonic()

    def _stop(_signum: int, _frame: FrameType | None) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    logger.info(
        "ShortTrace worker started (idle sleep=%ss, redis_wake=%s)",
        cfg.worker_idle_sleep_seconds,
        bool(wake_redis),
    )

    try:
        while running:
            iterations += 1
            try:
                db_wakes += 1
                check_database(engine)
                if once:
                    break

                now_utc = datetime.now(UTC)
                now_mono = time.monotonic()

                if cfg.backup_dir and now_mono >= next_backup_check:
                    next_backup_check = now_mono + BACKUP_CHECK_SECONDS
                    problem = find_backup_problem(
                        cfg.backup_dir,
                        interval_hours=cfg.backup_interval_hours,
                        offsite=bool(cfg.backup_offsite_remote),
                    )
                    if problem is not None:
                        logger.error("Backup problem: %s", problem)
                        alerts.notify("backup_problem", problem)

                # Run periodic DB maintenance ONLY when its synchronized batch boundary has passed
                # (never on its own separate poll timer while idle).
                if now_utc >= next_monitor_at:
                    next_monitor_at = next_batch_boundary(now_utc, interval_minutes=15)
                    check_queue_and_uptime_alerts(
                        engine,
                        alerts,
                        stale_lock_seconds=cfg.worker_stale_lock_seconds,
                    )
                if feeds and now_utc >= next_feed_at:
                    next_feed_at = next_batch_boundary(
                        now_utc, interval_minutes=max(15, cfg.threat_feed_interval_minutes)
                    )
                    blocked, errors = update_due_feeds(
                        engine,
                        feeds,
                        interval=timedelta(minutes=cfg.threat_feed_interval_minutes),
                    )
                    for link_id in blocked:
                        purger.purge_link(engine, link_id)
                    if errors:
                        alerts.notify("threat_feed_failed", " ".join(errors))
                if now_utc >= next_prune_at:
                    next_prune_at = next_batch_boundary(now_utc, interval_minutes=60)
                    pruned = prune_snapshots(engine)
                    if pruned:
                        logger.info("Pruned %s superseded snapshots.", pruned)
                    old_jobs = prune_finished_jobs(engine)
                    if old_jobs:
                        logger.info("Pruned %s finished jobs.", old_jobs)

                job = claim_next_job(
                    engine,
                    stale_lock_seconds=cfg.worker_stale_lock_seconds,
                    max_attempts=cfg.worker_max_attempts,
                )
                if job is not None:
                    outcome = process_job(
                        engine,
                        job,
                        max_attempts=cfg.worker_max_attempts,
                        base_backoff_seconds=cfg.worker_base_backoff_seconds,
                    )
                    purger.purge_link(engine, job.link_id)
                    _nudge_webhooks(wake_redis)
                    # Sends whatever process_job could not, now or after an earlier check.
                    dispatch_watcher_alerts(
                        engine,
                        link_id=job.link_id,
                        confirmed_change_ids=[],
                        on_failure=lambda message: alerts.notify("email_failed", message),
                    )
                    logger.info(
                        "Processed job %s for link %s -> %s", job.id, job.link_id, outcome
                    )
                    if outcome == "error":
                        alerts.notify(
                            "worker_job_error",
                            f"Worker job {job.id} for link {job.link_id} returned error.",
                        )
                    if max_iterations is not None and iterations >= max_iterations:
                        break
                    continue

                sleep_for = next_job_wakeup_seconds(
                    engine,
                    stale_lock_seconds=cfg.worker_stale_lock_seconds,
                    max_attempts=cfg.worker_max_attempts,
                    max_sleep_seconds=cfg.worker_idle_sleep_seconds,
                )
                logger.info(
                    "Worker idle; sleeping %.1fs until next job (db_wakes=%s)",
                    sleep_for,
                    db_wakes,
                )
                if max_iterations is not None and iterations >= max_iterations:
                    break
                _sleep_until_wake(
                    sleep_for,
                    redis_client=wake_redis,
                    is_running=lambda: running,
                )
            except Exception as exc:
                logger.exception("Unexpected error in worker loop (DB or job); will retry.")
                alerts.notify("worker_loop_exception", f"Worker loop error: {exc}")
                if max_iterations is not None and iterations >= max_iterations:
                    break
                time.sleep(cfg.worker_poll_interval_seconds)
    finally:
        elapsed_h = max((time.monotonic() - started_at) / 3600.0, 1e-6)
        logger.info(
            "ShortTrace worker stopped (db_wakes=%s, rate=%.1f wakes/hr)",
            db_wakes,
            db_wakes / elapsed_h,
        )
        engine.dispose()


if __name__ == "__main__":
    run_worker()
