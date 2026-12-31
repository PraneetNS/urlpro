import logging
import signal
import time
from types import FrameType

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker.config import WorkerSettings, get_worker_settings
from worker.queue import claim_next_job, process_job

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("receipts.worker")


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
    engine = create_engine(cfg.database_url, pool_pre_ping=True)
    running = True
    iterations = 0

    def _stop(_signum: int, _frame: FrameType | None) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    logger.info("Receipts worker started (poll interval=%ss)", cfg.worker_poll_interval_seconds)

    try:
        while running:
            iterations += 1
            try:
                check_database(engine)
                if once:
                    break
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
                    logger.info(
                        "Processed job %s for link %s -> %s", job.id, job.link_id, outcome
                    )
                    if max_iterations is not None and iterations >= max_iterations:
                        break
                    continue
            except Exception:
                logger.exception("Unexpected error in worker loop (DB or job); will retry.")
            if max_iterations is not None and iterations >= max_iterations:
                break
            time.sleep(cfg.worker_poll_interval_seconds)
    finally:
        engine.dispose()
        logger.info("Receipts worker stopped")


if __name__ == "__main__":
    run_worker()
