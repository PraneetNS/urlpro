import logging
import os
import signal
import time
from datetime import timedelta
from types import FrameType

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker.alerts import AlertNotifier
from worker.backups import find_backup_problem
from worker.config import WorkerSettings, get_worker_settings
from worker.hot_cache import CachePurger
from worker.logging_utils import configure_structured_logging
from worker.monitor import check_queue_and_uptime_alerts
from worker.queue import claim_next_job, process_job
from worker.threats import parse_feeds_setting, update_due_feeds

configure_structured_logging("worker")
logger = logging.getLogger("receipts.worker")

BACKUP_CHECK_SECONDS = 3600


def check_database(engine: Engine) -> bool:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return True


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
    engine = create_engine(cfg.database_url, pool_pre_ping=True)
    purger = CachePurger(cfg, alerts)
    feeds = parse_feeds_setting(cfg.threat_feeds)
    next_feed_check = 0.0
    # Leaves a new server an hour to make its first backup.
    next_backup_check = time.monotonic() + BACKUP_CHECK_SECONDS
    running = True
    iterations = 0

    def _stop(_signum: int, _frame: FrameType | None) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    logger.info("ShortTrace worker started (poll interval=%ss)", cfg.worker_poll_interval_seconds)

    try:
        while running:
            iterations += 1
            try:
                check_database(engine)
                if once:
                    break
                if iterations % 12 == 1:
                    check_queue_and_uptime_alerts(
                        engine,
                        alerts,
                        stale_lock_seconds=cfg.worker_stale_lock_seconds,
                    )
                if cfg.backup_dir and time.monotonic() >= next_backup_check:
                    next_backup_check = time.monotonic() + BACKUP_CHECK_SECONDS
                    problem = find_backup_problem(
                        cfg.backup_dir,
                        interval_hours=cfg.backup_interval_hours,
                        offsite=bool(cfg.backup_offsite_remote),
                    )
                    if problem is not None:
                        logger.error("Backup problem: %s", problem)
                        alerts.notify("backup_problem", problem)
                if time.monotonic() >= next_feed_check:
                    next_feed_check = time.monotonic() + 60
                    blocked, errors = update_due_feeds(
                        engine,
                        feeds,
                        interval=timedelta(minutes=cfg.threat_feed_interval_minutes),
                    )
                    for link_id in blocked:
                        purger.purge_link(engine, link_id)
                    if errors:
                        alerts.notify("threat_feed_failed", " ".join(errors))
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
            except Exception as exc:
                logger.exception("Unexpected error in worker loop (DB or job); will retry.")
                alerts.notify("worker_loop_exception", f"Worker loop error: {exc}")
            if max_iterations is not None and iterations >= max_iterations:
                break
            time.sleep(cfg.worker_poll_interval_seconds)
    finally:
        engine.dispose()
        logger.info("ShortTrace worker stopped")


if __name__ == "__main__":
    run_worker()
