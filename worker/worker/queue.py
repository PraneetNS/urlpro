"""PostgreSQL job queue claiming (FOR UPDATE SKIP LOCKED), retries, and snapshot persistence."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.engine import Engine

from worker.extractor import extract_content
from worker.fetcher import (
    FetchResult,
    FetchSensitiveURLError,
    FetchStatusError,
    detect_sensitive_url_reason,
    fetch_url,
)

logger = logging.getLogger("receipts.worker.queue")

DEFAULT_STALE_LOCK_SECONDS = 300
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BASE_BACKOFF_SECONDS = 30


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    type: str
    link_id: int
    attempts: int
    target_url: str
    link_status: str
    snapshot_skip_reason: str | None


def claim_next_job(
    engine: Engine,
    *,
    stale_lock_seconds: int = DEFAULT_STALE_LOCK_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    now: datetime | None = None,
) -> ClaimedJob | None:
    """Atomically claim one due or stale-locked job using FOR UPDATE SKIP LOCKED."""
    current_time = now or datetime.now(UTC)
    stale_before = current_time - timedelta(seconds=stale_lock_seconds)

    with engine.begin() as conn:
        row = conn.execute(
            text(
                """
                SELECT j.id, j.type, j.link_id, j.attempts
                FROM jobs j
                WHERE (
                    (j.status = 'pending' AND j.run_at <= :now)
                    OR (
                        j.status = 'running'
                        AND j.locked_at IS NOT NULL
                        AND j.locked_at <= :stale_before
                    )
                )
                AND j.attempts < :max_attempts
                ORDER BY j.run_at ASC, j.id ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """
            ),
            {
                "now": current_time,
                "stale_before": stale_before,
                "max_attempts": max_attempts,
            },
        ).mappings().first()

        if row is None:
            return None

        new_attempts = int(row["attempts"]) + 1
        conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'running',
                    locked_at = :now,
                    attempts = :attempts
                WHERE id = :job_id
                """
            ),
            {
                "now": current_time,
                "attempts": new_attempts,
                "job_id": row["id"],
            },
        )

        link_row = conn.execute(
            text(
                """
                SELECT target_url, status, snapshot_skip_reason
                FROM links
                WHERE id = :link_id
                """
            ),
            {"link_id": row["link_id"]},
        ).mappings().one()

        return ClaimedJob(
            id=int(row["id"]),
            type=str(row["type"]),
            link_id=int(row["link_id"]),
            attempts=new_attempts,
            target_url=str(link_row["target_url"]),
            link_status=str(link_row["status"]),
            snapshot_skip_reason=(
                str(link_row["snapshot_skip_reason"])
                if link_row["snapshot_skip_reason"] is not None
                else None
            ),
        )


def complete_job(engine: Engine, job_id: int) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'completed',
                    locked_at = NULL,
                    last_error = NULL
                WHERE id = :job_id
                """
            ),
            {"job_id": job_id},
        )


def fail_job(
    engine: Engine,
    job_id: int,
    *,
    attempts: int,
    error: str,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    base_backoff_seconds: int = DEFAULT_BASE_BACKOFF_SECONDS,
    now: datetime | None = None,
) -> str:
    current_time = now or datetime.now(UTC)
    truncated_error = error[:2000]

    if attempts >= max_attempts:
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        locked_at = NULL,
                        last_error = :error
                    WHERE id = :job_id
                    """
                ),
                {"error": truncated_error, "job_id": job_id},
            )
        return "failed"

    backoff_seconds = base_backoff_seconds * (2 ** max(0, attempts - 1))
    next_run_at = current_time + timedelta(seconds=backoff_seconds)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'pending',
                    locked_at = NULL,
                    run_at = :run_at,
                    last_error = :error
                WHERE id = :job_id
                """
            ),
            {"run_at": next_run_at, "error": truncated_error, "job_id": job_id},
        )
    return "pending"


def process_job(
    engine: Engine,
    job: ClaimedJob,
    *,
    fetch_fn: Callable[[str], FetchResult] = fetch_url,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    base_backoff_seconds: int = DEFAULT_BASE_BACKOFF_SECONDS,
    now: datetime | None = None,
) -> str:
    """Execute one claimed job and persist snapshot or schedule backoff retry."""
    current_time = now or datetime.now(UTC)

    if job.snapshot_skip_reason is not None or job.link_status != "active":
        complete_job(engine, job.id)
        return "skipped"

    try:
        fetch_result = fetch_fn(job.target_url)
        if fetch_result.http_status != 200:
            raise FetchStatusError(fetch_result.http_status)
        final_sensitive = detect_sensitive_url_reason(fetch_result.final_url)
        if final_sensitive is not None:
            raise FetchSensitiveURLError(final_sensitive)
        extracted = extract_content(fetch_result.text, fetch_result.content_type)
    except FetchSensitiveURLError as exc:
        logger.info("Skipping snapshot for link %s: %s", job.link_id, exc)
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE links
                    SET snapshot_skip_reason = :reason
                    WHERE id = :link_id
                    """
                ),
                {"reason": str(exc)[:2000], "link_id": job.link_id},
            )
            conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'completed',
                        locked_at = NULL,
                        last_error = NULL
                    WHERE id = :job_id
                    """
                ),
                {"job_id": job.id},
            )
        return "skipped"
    except Exception as exc:
        logger.warning("Job %s (link %s) failed: %s", job.id, job.link_id, exc)
        return fail_job(
            engine,
            job.id,
            attempts=job.attempts,
            error=str(exc),
            max_attempts=max_attempts,
            base_backoff_seconds=base_backoff_seconds,
            now=current_time,
        )

    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO snapshots (
                    link_id,
                    fetched_at,
                    http_status,
                    final_url,
                    title,
                    paragraphs,
                    content_hash
                )
                VALUES (
                    :link_id,
                    :fetched_at,
                    :http_status,
                    :final_url,
                    :title,
                    CAST(:paragraphs AS jsonb),
                    :content_hash
                )
                """
            ),
            {
                "link_id": job.link_id,
                "fetched_at": current_time,
                "http_status": fetch_result.http_status,
                "final_url": fetch_result.final_url,
                "title": extracted.title,
                "paragraphs": json.dumps(extracted.paragraphs),
                "content_hash": extracted.content_hash,
            },
        )
        conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'completed',
                    locked_at = NULL,
                    last_error = NULL
                WHERE id = :job_id
                """
            ),
            {"job_id": job.id},
        )

    return "completed"
