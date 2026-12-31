"""PostgreSQL job queue claiming (FOR UPDATE SKIP LOCKED), retries, and snapshot persistence."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.engine import Engine

from worker.extractor import (
    ExtractedPage,
    extract_content_in_subprocess,
    strip_nul,
)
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
EMPTY_PAGE_SKIP_REASON = (
    "No readable paragraphs extracted from page (empty or script-only page)."
)


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    type: str
    link_id: int
    attempts: int
    locked_at: datetime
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
    """Atomically reap exhausted stale jobs and claim one job with FOR UPDATE SKIP LOCKED."""
    current_time = now or datetime.now(UTC)
    stale_before = current_time - timedelta(seconds=stale_lock_seconds)

    with engine.begin() as conn:
        # Mark stale running jobs that already exhausted max_attempts as failed
        # so they never remain stuck in 'running' forever.
        conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'failed',
                    locked_at = NULL,
                    last_error = COALESCE(
                        NULLIF(last_error, ''),
                        'Worker lock expired at max attempts.'
                    )
                WHERE status = 'running'
                  AND locked_at IS NOT NULL
                  AND locked_at <= :stale_before
                  AND attempts >= :max_attempts
                """
            ),
            {"stale_before": stale_before, "max_attempts": max_attempts},
        )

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
        updated_locked_at = conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'running',
                    locked_at = :now,
                    attempts = :attempts
                WHERE id = :job_id
                RETURNING locked_at
                """
            ),
            {
                "now": current_time,
                "attempts": new_attempts,
                "job_id": row["id"],
            },
        ).scalar_one()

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
            locked_at=updated_locked_at,
            target_url=str(link_row["target_url"]),
            link_status=str(link_row["status"]),
            snapshot_skip_reason=(
                str(link_row["snapshot_skip_reason"])
                if link_row["snapshot_skip_reason"] is not None
                else None
            ),
        )


def complete_job(engine: Engine, job: ClaimedJob) -> bool:
    """Mark job completed only if this worker still holds its claim."""
    with engine.begin() as conn:
        res = conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'completed',
                    locked_at = NULL,
                    last_error = NULL
                WHERE id = :job_id
                  AND status = 'running'
                  AND locked_at = :locked_at
                  AND attempts = :attempts
                """
            ),
            {
                "job_id": job.id,
                "locked_at": job.locked_at,
                "attempts": job.attempts,
            },
        )
        return res.rowcount == 1


def fail_job(
    engine: Engine,
    job: ClaimedJob,
    *,
    error: str,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    base_backoff_seconds: int = DEFAULT_BASE_BACKOFF_SECONDS,
    now: datetime | None = None,
) -> str:
    """Reschedule with backoff or mark failed, only if this worker still holds its claim."""
    current_time = now or datetime.now(UTC)
    truncated_error = strip_nul(error)[:2000]

    if job.attempts >= max_attempts:
        with engine.begin() as conn:
            res = conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        locked_at = NULL,
                        last_error = :error
                    WHERE id = :job_id
                      AND status = 'running'
                      AND locked_at = :locked_at
                      AND attempts = :attempts
                    """
                ),
                {
                    "error": truncated_error,
                    "job_id": job.id,
                    "locked_at": job.locked_at,
                    "attempts": job.attempts,
                },
            )
            return "failed" if res.rowcount == 1 else "lost_claim"

    backoff_seconds = base_backoff_seconds * (2 ** max(0, job.attempts - 1))
    next_run_at = current_time + timedelta(seconds=backoff_seconds)
    with engine.begin() as conn:
        res = conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'pending',
                    locked_at = NULL,
                    run_at = :run_at,
                    last_error = :error
                WHERE id = :job_id
                  AND status = 'running'
                  AND locked_at = :locked_at
                  AND attempts = :attempts
                """
            ),
            {
                "run_at": next_run_at,
                "error": truncated_error,
                "job_id": job.id,
                "locked_at": job.locked_at,
                "attempts": job.attempts,
            },
        )
        return "pending" if res.rowcount == 1 else "lost_claim"


def _skip_link_and_complete(engine: Engine, job: ClaimedJob, reason: str) -> str:
    clean_reason = strip_nul(reason)[:2000]
    with engine.begin() as conn:
        res = conn.execute(
            text(
                """
                UPDATE jobs
                SET status = 'completed',
                    locked_at = NULL,
                    last_error = NULL
                WHERE id = :job_id
                  AND status = 'running'
                  AND locked_at = :locked_at
                  AND attempts = :attempts
                """
            ),
            {
                "job_id": job.id,
                "locked_at": job.locked_at,
                "attempts": job.attempts,
            },
        )
        if res.rowcount != 1:
            return "lost_claim"

        conn.execute(
            text(
                """
                UPDATE links
                SET snapshot_skip_reason = :reason
                WHERE id = :link_id
                """
            ),
            {"reason": clean_reason, "link_id": job.link_id},
        )
    return "skipped"


def process_job(
    engine: Engine,
    job: ClaimedJob,
    *,
    fetch_fn: Callable[[str], FetchResult] = fetch_url,
    extract_fn: Callable[[str, str], ExtractedPage] = extract_content_in_subprocess,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    base_backoff_seconds: int = DEFAULT_BASE_BACKOFF_SECONDS,
    now: datetime | None = None,
) -> str:
    """Execute one claimed job and persist snapshot or schedule backoff retry.

    All fetch, extraction, and persistence steps are wrapped in error handling so no
    single job can crash the worker loop.
    """
    current_time = now or datetime.now(UTC)

    try:
        if job.snapshot_skip_reason is not None or job.link_status != "active":
            return "skipped" if complete_job(engine, job) else "lost_claim"

        fetch_result = fetch_fn(job.target_url)
        if fetch_result.http_status != 200:
            raise FetchStatusError(fetch_result.http_status)
        final_sensitive = detect_sensitive_url_reason(fetch_result.final_url)
        if final_sensitive is not None:
            raise FetchSensitiveURLError(final_sensitive)

        extracted = extract_fn(fetch_result.text, fetch_result.content_type)
        clean_paragraphs = [strip_nul(p) for p in extracted.paragraphs if strip_nul(p).strip()]
        if not clean_paragraphs:
            return _skip_link_and_complete(engine, job, EMPTY_PAGE_SKIP_REASON)

        clean_final_url = strip_nul(fetch_result.final_url)
        clean_title = strip_nul(extracted.title) if extracted.title is not None else None

        with engine.begin() as conn:
            # Verify claim ownership BEFORE writing the snapshot.
            claim_res = conn.execute(
                text(
                    """
                    UPDATE jobs
                    SET status = 'completed',
                        locked_at = NULL,
                        last_error = NULL
                    WHERE id = :job_id
                      AND status = 'running'
                      AND locked_at = :locked_at
                      AND attempts = :attempts
                    """
                ),
                {
                    "job_id": job.id,
                    "locked_at": job.locked_at,
                    "attempts": job.attempts,
                },
            )
            if claim_res.rowcount != 1:
                logger.warning("Worker lost claim for job %s; discarding snapshot.", job.id)
                return "lost_claim"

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
                    "final_url": clean_final_url,
                    "title": clean_title,
                    "paragraphs": json.dumps(clean_paragraphs),
                    "content_hash": extracted.content_hash,
                },
            )
        return "completed"
    except FetchSensitiveURLError as exc:
        logger.info("Skipping snapshot for link %s: %s", job.link_id, exc)
        try:
            return _skip_link_and_complete(engine, job, str(exc))
        except Exception as persist_exc:
            logger.exception("Failed recording skip for job %s: %s", job.id, persist_exc)
            return "error"
    except Exception as exc:
        logger.warning("Job %s (link %s) failed: %s", job.id, job.link_id, exc)
        try:
            return fail_job(
                engine,
                job,
                error=str(exc),
                max_attempts=max_attempts,
                base_backoff_seconds=base_backoff_seconds,
                now=current_time,
            )
        except Exception as fail_exc:
            logger.exception("Failed updating job %s after error: %s", job.id, fail_exc)
            return "error"
