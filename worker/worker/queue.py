"""PostgreSQL job queue claiming (FOR UPDATE SKIP LOCKED), retries, snapshots, and change checks."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from worker.diff import DetectedChange, EmbedFn, change_fingerprint, detect_changes
from worker.embeddings import embed_texts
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
from worker.risk import RiskAssessment, assess_risk
from worker.robots import RobotsDecision, check_robots_txt
from worker.schedule import (
    CONFIRMATION_DELAY,
    align_to_batch_window,
    compute_confirmation_run_at,
    compute_next_check_at,
    should_mark_dead,
)
from worker.threats import ThreatBlockedError, block_link, check_fetched
from worker.watch_alerts import dispatch_watcher_alerts
from worker.webhooks import queue_event

logger = logging.getLogger("receipts.worker.queue")

DEFAULT_STALE_LOCK_SECONDS = 300
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BASE_BACKOFF_SECONDS = 30
EMPTY_PAGE_SKIP_REASON = "No readable paragraphs extracted from page (empty or script-only page)."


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
    link_created_at: datetime | None = None
    consecutive_failures: int = 0
    first_failure_at: datetime | None = None


def next_job_wakeup_seconds(
    engine: Engine,
    *,
    stale_lock_seconds: int = DEFAULT_STALE_LOCK_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    max_sleep_seconds: float = 3600.0,
    now: datetime | None = None,
) -> float:
    """Return how many seconds to sleep until the next job is due (bounded by max_sleep_seconds).

    Avoids constant polling so serverless databases (Neon) can auto-suspend while idle.
    """
    current_time = now or datetime.now(UTC)
    with engine.connect() as conn:
        next_pending = conn.execute(
            text(
                """
                SELECT MIN(run_at)
                FROM jobs
                WHERE status = 'pending' AND attempts < :max_attempts
                """
            ),
            {"max_attempts": max_attempts},
        ).scalar_one_or_none()
        oldest_running = conn.execute(
            text(
                """
                SELECT MIN(locked_at)
                FROM jobs
                WHERE status = 'running' AND locked_at IS NOT NULL AND attempts < :max_attempts
                """
            ),
            {"max_attempts": max_attempts},
        ).scalar_one_or_none()

    candidates: list[datetime] = []
    for raw_dt, extra in ((next_pending, 0), (oldest_running, stale_lock_seconds)):
        if raw_dt is None:
            continue
        if isinstance(raw_dt, str):
            dt = datetime.fromisoformat(raw_dt)
        else:
            dt = raw_dt
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        candidates.append(dt + timedelta(seconds=extra))

    if not candidates:
        return max(1.0, float(max_sleep_seconds))

    earliest = min(candidates)
    delta = (earliest - current_time).total_seconds()
    if delta <= 0:
        return 0.0
    return min(float(max_sleep_seconds), max(1.0, delta))


PRUNE_BATCH = 5000
COMPLETED_JOB_RETENTION = timedelta(days=7)
FAILED_JOB_RETENTION = timedelta(days=30)


def prune_snapshots_in_tx(conn: Connection, *, link_id: int | None = None) -> int:
    """Delete superseded snapshots, keeping:
    - the first accepted snapshot (per link_id, destination_rev)
    - the latest accepted snapshot (per link_id, destination_rev)
    - all pending candidates (is_candidate = TRUE)
    - any snapshot referenced by changes or net_changes
    """
    scope_clause = "WHERE link_id = :link_id" if link_id is not None else ""
    params: dict[str, object] = {"link_id": link_id} if link_id is not None else {}

    rows = (
        conn.execute(
            text(
                f"""
                SELECT id, link_id, destination_rev, is_candidate
                FROM snapshots
                {scope_clause}
                ORDER BY link_id ASC, destination_rev ASC, fetched_at ASC, id ASC
                """
            ),
            params,
        )
        .mappings()
        .all()
    )
    if not rows:
        return 0

    keep_ids: set[int] = set()
    accepted_by_group: dict[tuple[int, int], list[int]] = {}
    all_ids: set[int] = set()
    for row in rows:
        sid = int(row["id"])
        all_ids.add(sid)
        if row["is_candidate"]:
            keep_ids.add(sid)
        else:
            key = (int(row["link_id"]), int(row["destination_rev"] or 0))
            accepted_by_group.setdefault(key, []).append(sid)

    for group_ids in accepted_by_group.values():
        keep_ids.add(group_ids[0])  # first accepted snapshot
        keep_ids.add(group_ids[-1])  # latest accepted snapshot

    for table in ("changes", "net_changes"):
        ref_scope = "WHERE link_id = :link_id" if link_id is not None else ""
        ref_rows = conn.execute(
            text(f"SELECT from_snapshot, to_snapshot FROM {table} {ref_scope}"),
            params,
        ).all()
        for from_id, to_id in ref_rows:
            if from_id is not None:
                keep_ids.add(int(from_id))
            if to_id is not None:
                keep_ids.add(int(to_id))

    delete_ids = sorted(all_ids - keep_ids)
    if not delete_ids:
        return 0

    # PostgreSQL accepts at most 65,535 parameters in one statement.
    for start in range(0, len(delete_ids), PRUNE_BATCH):
        batch = delete_ids[start : start + PRUNE_BATCH]
        placeholders = ", ".join(f":id_{i}" for i in range(len(batch)))
        conn.execute(
            text(f"DELETE FROM snapshots WHERE id IN ({placeholders})"),
            {f"id_{i}": sid for i, sid in enumerate(batch)},
        )
    return len(delete_ids)


def prune_snapshots(engine: Engine, *, link_id: int | None = None) -> int:
    """Prune superseded snapshots across one link or the whole database."""
    with engine.begin() as conn:
        return prune_snapshots_in_tx(conn, link_id=link_id)


def prune_finished_jobs(engine: Engine, *, now: datetime | None = None) -> int:
    """Delete old finished jobs. Every check of every link leaves one behind."""
    current = now or datetime.now(UTC)
    with engine.begin() as conn:
        result = conn.execute(
            text(
                "DELETE FROM jobs WHERE (status = 'completed' AND run_at < :completed_before) "
                "OR (status = 'failed' AND run_at < :failed_before)"
            ),
            {
                "completed_before": current - COMPLETED_JOB_RETENTION,
                "failed_before": current - FAILED_JOB_RETENTION,
            },
        )
        return int(result.rowcount or 0)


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

        row = (
            conn.execute(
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
            )
            .mappings()
            .first()
        )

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

        link_row = (
            conn.execute(
                text(
                    """
                SELECT target_url, status, snapshot_skip_reason,
                       -- An edited destination starts its check schedule afresh.
                       COALESCE(destination_changed_at, created_at) AS created_at,
                       consecutive_failures, first_failure_at
                FROM links
                WHERE id = :link_id
                """
                ),
                {"link_id": row["link_id"]},
            )
            .mappings()
            .one()
        )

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
            link_created_at=link_row["created_at"],
            consecutive_failures=int(link_row["consecutive_failures"] or 0),
            first_failure_at=link_row["first_failure_at"],
        )


def _complete_claimed_job_in_tx(conn: Connection, job: ClaimedJob) -> bool:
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


def _still_holds_claim_in_tx(conn: Connection, job: ClaimedJob) -> bool:
    """Lock the job row and confirm the claim, for writes made before the job completes."""
    row = conn.execute(
        text(
            """
            SELECT 1 FROM jobs
            WHERE id = :job_id
              AND status = 'running'
              AND locked_at = :locked_at
              AND attempts = :attempts
            FOR UPDATE
            """
        ),
        {"job_id": job.id, "locked_at": job.locked_at, "attempts": job.attempts},
    ).first()
    return row is not None


def complete_job(engine: Engine, job: ClaimedJob) -> bool:
    """Mark job completed only if this worker still holds its claim."""
    with engine.begin() as conn:
        return _complete_claimed_job_in_tx(conn, job)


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


def _schedule_job_in_tx(
    conn: Connection,
    *,
    link_id: int,
    job_type: str,
    run_at: datetime,
    update_next_check: bool = True,
) -> None:
    if update_next_check:
        conn.execute(
            text("UPDATE links SET next_check_at = :run_at WHERE id = :link_id"),
            {"run_at": run_at, "link_id": link_id},
        )
    conn.execute(
        text(
            """
            INSERT INTO jobs (type, link_id, status, run_at, attempts)
            VALUES (:job_type, :link_id, 'pending', :run_at, 0)
            """
        ),
        {"job_type": job_type, "link_id": link_id, "run_at": run_at},
    )


def _insert_snapshot_in_tx(
    conn: Connection,
    *,
    link_id: int,
    fetched_at: datetime,
    http_status: int,
    final_url: str,
    title: str | None,
    paragraphs: list[str],
    content_hash: str,
    is_candidate: bool = False,
) -> int:
    snap_id = conn.execute(
        text(
            """
            INSERT INTO snapshots (
                link_id,
                fetched_at,
                http_status,
                final_url,
                title,
                paragraphs,
                content_hash,
                is_candidate,
                destination_rev
            )
            VALUES (
                :link_id,
                :fetched_at,
                :http_status,
                :final_url,
                :title,
                CAST(:paragraphs AS jsonb),
                :content_hash,
                :is_candidate,
                (SELECT destination_rev FROM links WHERE id = :link_id)
            )
            RETURNING id
            """
        ),
        {
            "link_id": link_id,
            "fetched_at": fetched_at,
            "http_status": http_status,
            "final_url": final_url,
            "title": title,
            "paragraphs": json.dumps(paragraphs),
            "content_hash": content_hash,
            "is_candidate": is_candidate,
        },
    ).scalar_one()
    return int(snap_id)


def _skip_link_and_complete(engine: Engine, job: ClaimedJob, reason: str) -> str:
    clean_reason = strip_nul(reason)[:2000]
    with engine.begin() as conn:
        if not _complete_claimed_job_in_tx(conn, job):
            return "lost_claim"

        conn.execute(
            text(
                """
                UPDATE links
                SET snapshot_skip_reason = :reason,
                    next_check_at = NULL
                WHERE id = :link_id
                """
            ),
            {"reason": clean_reason, "link_id": job.link_id},
        )
    return "skipped"


def _record_scheduled_failure(
    engine: Engine,
    job: ClaimedJob,
    *,
    now: datetime,
    error: str,
    retry_job_type: str = "recheck",
) -> str:
    """Record a scheduled check failure without creating any change; mark dead after 3 over 24h."""
    created_at = job.link_created_at or now
    new_failures = job.consecutive_failures + 1
    first_failure = job.first_failure_at or now
    mark_dead = should_mark_dead(new_failures, first_failure, now)

    with engine.begin() as conn:
        if not _complete_claimed_job_in_tx(conn, job):
            return "lost_claim"

        if mark_dead:
            conn.execute(
                text(
                    """
                    UPDATE links
                    SET status = 'dead',
                        consecutive_failures = :failures,
                        first_failure_at = :first_failure,
                        next_check_at = NULL
                    WHERE id = :link_id
                    """
                ),
                {
                    "failures": new_failures,
                    "first_failure": first_failure,
                    "link_id": job.link_id,
                },
            )
            queue_event(
                conn,
                link_id=job.link_id,
                event="link.broken",
                event_key=f"broken:{job.link_id}:{job.id}",
                data={"url": job.target_url, "failures": new_failures},
            )
            logger.info(
                "Marked link %s dead after %s failures: %s",
                job.link_id,
                new_failures,
                error,
            )
            return "marked_dead"

        next_run = (
            compute_confirmation_run_at(now)
            if retry_job_type == "confirm_change"
            else compute_next_check_at(created_at, now)
        )
        conn.execute(
            text(
                """
                UPDATE links
                SET consecutive_failures = :failures,
                    first_failure_at = :first_failure
                WHERE id = :link_id
                """
            ),
            {
                "failures": new_failures,
                "first_failure": first_failure,
                "link_id": job.link_id,
            },
        )
        _schedule_job_in_tx(conn, link_id=job.link_id, job_type=retry_job_type, run_at=next_run)
    return "confirm_retry_scheduled" if retry_job_type == "confirm_change" else "scheduled_retry"


def _fetch_and_extract(
    target_url: str,
    *,
    fetch_fn: Callable[[str], FetchResult],
    extract_fn: Callable[[str, str], ExtractedPage],
) -> tuple[FetchResult, ExtractedPage, list[str]]:
    fetch_result = fetch_fn(target_url)
    if fetch_result.http_status != 200:
        raise FetchStatusError(fetch_result.http_status)
    final_sensitive = detect_sensitive_url_reason(fetch_result.final_url)
    if final_sensitive is not None:
        raise FetchSensitiveURLError(final_sensitive)

    extracted = extract_fn(fetch_result.text, fetch_result.content_type)
    clean_paragraphs = [strip_nul(p) for p in extracted.paragraphs if strip_nul(p).strip()]
    return fetch_result, extracted, clean_paragraphs


def _recompute_net_changes_in_tx(
    conn: Connection,
    *,
    link_id: int,
    embed_fn: EmbedFn,
) -> None:
    """Compute net diff (first accepted -> latest accepted) with the single classifier."""
    first_snap = (
        conn.execute(
            text(
                """
                SELECT id, title, paragraphs
                FROM snapshots
                WHERE link_id = :link_id AND is_candidate = FALSE
                  AND destination_rev = (SELECT destination_rev FROM links WHERE id = :link_id)
                ORDER BY fetched_at ASC, id ASC
                LIMIT 1
                """
            ),
            {"link_id": link_id},
        )
        .mappings()
        .first()
    )
    latest_snap = (
        conn.execute(
            text(
                """
                SELECT id, title, paragraphs
                FROM snapshots
                WHERE link_id = :link_id AND is_candidate = FALSE
                  AND destination_rev = (SELECT destination_rev FROM links WHERE id = :link_id)
                ORDER BY fetched_at DESC, id DESC
                LIMIT 1
                """
            ),
            {"link_id": link_id},
        )
        .mappings()
        .first()
    )

    # Preserve all dismissed change fingerprints so dismissed changes never reappear.
    dismissed_rows = (
        conn.execute(
            text(
                """
                SELECT kind, before_excerpt, after_excerpt
                FROM changes
                WHERE link_id = :link_id AND dismissed = TRUE
                  AND destination_rev = (SELECT destination_rev FROM links WHERE id = :link_id)
                UNION
                SELECT kind, before_excerpt, after_excerpt
                FROM net_changes
                WHERE link_id = :link_id AND dismissed = TRUE
                """
            ),
            {"link_id": link_id},
        )
        .mappings()
        .all()
    )
    dismissed_exact: set[tuple[str, str, str]] = set()
    dismissed_after: set[tuple[str, str]] = set()
    dismissed_before_only: set[tuple[str, str]] = set()
    for row in dismissed_rows:
        kind = str(row["kind"])
        b_norm = " ".join(str(row["before_excerpt"] or "").split()).lower()
        a_norm = " ".join(str(row["after_excerpt"] or "").split()).lower()
        dismissed_exact.add((kind, b_norm, a_norm))
        if a_norm:
            dismissed_after.add((kind, a_norm))
        elif b_norm:
            dismissed_before_only.add((kind, b_norm))

    conn.execute(text("DELETE FROM net_changes WHERE link_id = :link_id"), {"link_id": link_id})

    if first_snap is None or latest_snap is None or first_snap["id"] == latest_snap["id"]:
        return

    net_detected = detect_changes(
        first_snap["title"],
        list(first_snap["paragraphs"] or []),
        latest_snap["title"],
        list(latest_snap["paragraphs"] or []),
        embed_fn=embed_fn,
    )
    for change in net_detected:
        b_norm = " ".join((change.before_excerpt or "").split()).lower()
        a_norm = " ".join((change.after_excerpt or "").split()).lower()
        was_dismissed = (
            (change.kind, b_norm, a_norm) in dismissed_exact
            or (bool(a_norm) and (change.kind, a_norm) in dismissed_after)
            or (not a_norm and bool(b_norm) and (change.kind, b_norm) in dismissed_before_only)
        )
        conn.execute(
            text(
                """
                INSERT INTO net_changes (
                    link_id,
                    from_snapshot,
                    to_snapshot,
                    kind,
                    before_excerpt,
                    after_excerpt,
                    importance,
                    notice_worthy,
                    dismissed
                )
                VALUES (
                    :link_id,
                    :from_snapshot,
                    :to_snapshot,
                    :kind,
                    :before_excerpt,
                    :after_excerpt,
                    :importance,
                    :notice_worthy,
                    :dismissed
                )
                """
            ),
            {
                "link_id": link_id,
                "from_snapshot": first_snap["id"],
                "to_snapshot": latest_snap["id"],
                "kind": change.kind,
                "before_excerpt": change.before_excerpt,
                "after_excerpt": change.after_excerpt,
                "importance": change.importance,
                "notice_worthy": change.notice_worthy,
                "dismissed": was_dismissed,
            },
        )


def _process_recheck_job(
    engine: Engine,
    job: ClaimedJob,
    *,
    fetch_fn: Callable[[str], FetchResult],
    extract_fn: Callable[[str, str], ExtractedPage],
    robots_fn: Callable[[str], RobotsDecision],
    embed_fn: EmbedFn,
    risk_assessor: Callable[..., RiskAssessment],
    now: datetime,
) -> str:
    created_at = job.link_created_at or now
    robots_decision = robots_fn(job.target_url)
    if robots_decision == "disallow":
        with engine.begin() as conn:
            if not _complete_claimed_job_in_tx(conn, job):
                return "lost_claim"
            conn.execute(
                text("UPDATE links SET next_check_at = NULL WHERE id = :link_id"),
                {"link_id": job.link_id},
            )
        return "robots_disallowed"
    if robots_decision == "skip_round":
        next_run = compute_next_check_at(created_at, now)
        with engine.begin() as conn:
            if not _complete_claimed_job_in_tx(conn, job):
                return "lost_claim"
            _schedule_job_in_tx(conn, link_id=job.link_id, job_type="recheck", run_at=next_run)
        return "robots_skipped_round"

    try:
        fetch_result, extracted, clean_paragraphs = _fetch_and_extract(
            job.target_url, fetch_fn=fetch_fn, extract_fn=extract_fn
        )
    except FetchSensitiveURLError as exc:
        return _skip_link_and_complete(engine, job, str(exc))
    except ThreatBlockedError:
        raise
    except Exception as exc:
        return _record_scheduled_failure(engine, job, now=now, error=str(exc))

    clean_final_url = strip_nul(fetch_result.final_url)
    clean_title = strip_nul(extracted.title) if extracted.title is not None else None
    risk_assessment = risk_assessor(
        target_url=job.target_url,
        final_url=clean_final_url,
        redirect_count=fetch_result.redirect_count,
        html_text=fetch_result.text if "html" in fetch_result.content_type else None,
        page_title=clean_title,
        now=now,
    )

    if not clean_paragraphs:
        with engine.begin() as conn:
            if not _still_holds_claim_in_tx(conn, job):
                return "lost_claim"
            _insert_risk_check_in_tx(
                conn,
                link_id=job.link_id,
                assessment=risk_assessment,
                checked_at=now,
            )
        return _record_scheduled_failure(engine, job, now=now, error=EMPTY_PAGE_SKIP_REASON)

    with engine.begin() as conn:
        baseline = (
            conn.execute(
                text(
                    """
                SELECT id, title, paragraphs, content_hash
                FROM snapshots
                WHERE link_id = :link_id AND is_candidate = FALSE
                  AND destination_rev = (SELECT destination_rev FROM links WHERE id = :link_id)
                ORDER BY fetched_at DESC, id DESC
                LIMIT 1
                """
                ),
                {"link_id": job.link_id},
            )
            .mappings()
            .first()
        )

        if not _complete_claimed_job_in_tx(conn, job):
            return "lost_claim"

        _insert_risk_check_in_tx(
            conn,
            link_id=job.link_id,
            assessment=risk_assessment,
            checked_at=now,
        )

        conn.execute(
            text(
                """
                UPDATE links
                SET consecutive_failures = 0,
                    first_failure_at = NULL
                WHERE id = :link_id
                """
            ),
            {"link_id": job.link_id},
        )

        if baseline is None:
            _insert_snapshot_in_tx(
                conn,
                link_id=job.link_id,
                fetched_at=now,
                http_status=fetch_result.http_status,
                final_url=clean_final_url,
                title=clean_title,
                paragraphs=clean_paragraphs,
                content_hash=extracted.content_hash,
            )
            _schedule_job_in_tx(
                conn,
                link_id=job.link_id,
                job_type="recheck",
                run_at=compute_next_check_at(created_at, now),
            )
            return "completed"

        changes = detect_changes(
            baseline["title"],
            list(baseline["paragraphs"] or []),
            clean_title,
            clean_paragraphs,
            embed_fn=embed_fn,
        )

        if not changes:
            _schedule_job_in_tx(
                conn,
                link_id=job.link_id,
                job_type="recheck",
                run_at=compute_next_check_at(created_at, now),
            )
            return "unchanged"

        new_snap_id = _insert_snapshot_in_tx(
            conn,
            link_id=job.link_id,
            fetched_at=now,
            http_status=fetch_result.http_status,
            final_url=clean_final_url,
            title=clean_title,
            paragraphs=clean_paragraphs,
            content_hash=extracted.content_hash,
            is_candidate=True,
        )

        for change in changes:
            conn.execute(
                text(
                    """
                    INSERT INTO changes (
                        link_id,
                        from_snapshot,
                        to_snapshot,
                        kind,
                        before_excerpt,
                        after_excerpt,
                        importance,
                        confirmed,
                        notice_worthy,
                        destination_rev
                    )
                    VALUES (
                        :link_id,
                        :from_snapshot,
                        :to_snapshot,
                        :kind,
                        :before_excerpt,
                        :after_excerpt,
                        :importance,
                        FALSE,
                        :notice_worthy,
                        (SELECT destination_rev FROM links WHERE id = :link_id)
                    )
                    """
                ),
                {
                    "link_id": job.link_id,
                    "from_snapshot": baseline["id"],
                    "to_snapshot": new_snap_id,
                    "kind": change.kind,
                    "before_excerpt": change.before_excerpt,
                    "after_excerpt": change.after_excerpt,
                    "importance": change.importance,
                    "notice_worthy": change.notice_worthy,
                },
            )

        _schedule_job_in_tx(
            conn,
            link_id=job.link_id,
            job_type="confirm_change",
            run_at=compute_confirmation_run_at(now),
        )
    return "change_pending_confirmation"


def _process_confirm_change_job(
    engine: Engine,
    job: ClaimedJob,
    *,
    fetch_fn: Callable[[str], FetchResult],
    extract_fn: Callable[[str, str], ExtractedPage],
    robots_fn: Callable[[str], RobotsDecision],
    embed_fn: EmbedFn,
    risk_assessor: Callable[..., RiskAssessment],
    now: datetime,
) -> str:
    created_at = job.link_created_at or now

    with engine.connect() as conn:
        pending_rows = (
            conn.execute(
                text(
                    """
                SELECT c.id, c.from_snapshot, c.to_snapshot, c.kind,
                       c.before_excerpt, c.after_excerpt, c.importance,
                       s_to.fetched_at AS candidate_fetched_at,
                       s_from.title AS base_title,
                       s_from.paragraphs AS base_paragraphs
                FROM changes c
                JOIN snapshots s_to ON s_to.id = c.to_snapshot
                JOIN snapshots s_from ON s_from.id = c.from_snapshot
                WHERE c.link_id = :link_id AND c.confirmed = FALSE
                ORDER BY c.id ASC
                """
                ),
                {"link_id": job.link_id},
            )
            .mappings()
            .all()
        )

    if not pending_rows:
        with engine.begin() as conn:
            if not _complete_claimed_job_in_tx(conn, job):
                return "lost_claim"
            _schedule_job_in_tx(
                conn,
                link_id=job.link_id,
                job_type="recheck",
                run_at=compute_next_check_at(created_at, now),
            )
        return "nothing_to_confirm"

    earliest_confirm_at = pending_rows[0]["candidate_fetched_at"] + CONFIRMATION_DELAY
    if now < earliest_confirm_at:
        with engine.begin() as conn:
            if not _complete_claimed_job_in_tx(conn, job):
                return "lost_claim"
            _schedule_job_in_tx(
                conn,
                link_id=job.link_id,
                job_type="confirm_change",
                run_at=align_to_batch_window(earliest_confirm_at),
            )
        return "rescheduled_for_confirmation_window"

    robots_decision = robots_fn(job.target_url)
    if robots_decision == "disallow":
        with engine.begin() as conn:
            if not _complete_claimed_job_in_tx(conn, job):
                return "lost_claim"
            conn.execute(
                text("UPDATE links SET next_check_at = NULL WHERE id = :link_id"),
                {"link_id": job.link_id},
            )
        return "robots_disallowed"
    if robots_decision == "skip_round":
        with engine.begin() as conn:
            if not _complete_claimed_job_in_tx(conn, job):
                return "lost_claim"
            _schedule_job_in_tx(
                conn,
                link_id=job.link_id,
                job_type="confirm_change",
                run_at=compute_confirmation_run_at(now),
            )
        return "robots_skipped_round"

    try:
        fetch_result, extracted, clean_paragraphs = _fetch_and_extract(
            job.target_url, fetch_fn=fetch_fn, extract_fn=extract_fn
        )
    except FetchSensitiveURLError as exc:
        return _skip_link_and_complete(engine, job, str(exc))
    except ThreatBlockedError:
        raise
    except Exception as exc:
        return _record_scheduled_failure(
            engine, job, now=now, error=str(exc), retry_job_type="confirm_change"
        )

    clean_final_url = strip_nul(fetch_result.final_url)
    clean_title = strip_nul(extracted.title) if extracted.title is not None else None
    risk_assessment = risk_assessor(
        target_url=job.target_url,
        final_url=clean_final_url,
        redirect_count=fetch_result.redirect_count,
        html_text=fetch_result.text if "html" in fetch_result.content_type else None,
        page_title=clean_title,
        now=now,
    )

    if not clean_paragraphs:
        with engine.begin() as conn:
            if not _still_holds_claim_in_tx(conn, job):
                return "lost_claim"
            _insert_risk_check_in_tx(
                conn,
                link_id=job.link_id,
                assessment=risk_assessment,
                checked_at=now,
            )
        return _record_scheduled_failure(
            engine,
            job,
            now=now,
            error=EMPTY_PAGE_SKIP_REASON,
            retry_job_type="confirm_change",
        )

    base_title = pending_rows[0]["base_title"]
    base_paragraphs = list(pending_rows[0]["base_paragraphs"] or [])
    candidate_snap_ids = {int(row["to_snapshot"]) for row in pending_rows}
    re_detected = detect_changes(
        base_title,
        base_paragraphs,
        clean_title,
        clean_paragraphs,
        embed_fn=embed_fn,
    )
    re_fingerprints = {change_fingerprint(c) for c in re_detected}

    confirmed_ids: list[int] = []
    transient_ids: list[int] = []
    for row in pending_rows:
        candidate_change = DetectedChange(
            kind=str(row["kind"]),
            before_excerpt=row["before_excerpt"],
            after_excerpt=row["after_excerpt"],
            importance=str(row["importance"]),
        )
        if change_fingerprint(candidate_change) in re_fingerprints:
            confirmed_ids.append(int(row["id"]))
        else:
            transient_ids.append(int(row["id"]))

    with engine.begin() as conn:
        if not _complete_claimed_job_in_tx(conn, job):
            return "lost_claim"

        _insert_risk_check_in_tx(
            conn,
            link_id=job.link_id,
            assessment=risk_assessment,
            checked_at=now,
        )

        conn.execute(
            text(
                """
                UPDATE links
                SET consecutive_failures = 0,
                    first_failure_at = NULL
                WHERE id = :link_id
                """
            ),
            {"link_id": job.link_id},
        )

        if confirmed_ids:
            confirmed_snap_id = _insert_snapshot_in_tx(
                conn,
                link_id=job.link_id,
                fetched_at=now,
                http_status=fetch_result.http_status,
                final_url=clean_final_url,
                title=clean_title,
                paragraphs=clean_paragraphs,
                content_hash=extracted.content_hash,
                is_candidate=False,
            )
            for cid in confirmed_ids:
                conn.execute(
                    text(
                        """
                        UPDATE changes
                        SET confirmed = TRUE,
                            to_snapshot = :snap_id
                        WHERE id = :cid
                        """
                    ),
                    {"snap_id": confirmed_snap_id, "cid": cid},
                )

        for tid in transient_ids:
            conn.execute(text("DELETE FROM changes WHERE id = :tid"), {"tid": tid})

        # Always discard temporary candidate snapshots once confirmation resolves.
        for cand_id in candidate_snap_ids:
            conn.execute(
                text("DELETE FROM snapshots WHERE id = :cand_id AND is_candidate = TRUE"),
                {"cand_id": cand_id},
            )

        if confirmed_ids:
            _recompute_net_changes_in_tx(conn, link_id=job.link_id, embed_fn=embed_fn)

        _schedule_job_in_tx(
            conn,
            link_id=job.link_id,
            job_type="recheck",
            run_at=compute_next_check_at(created_at, now),
        )

    if confirmed_ids:
        dispatch_watcher_alerts(
            engine,
            link_id=job.link_id,
            confirmed_change_ids=confirmed_ids,
            now=now,
        )

    return "confirmed" if confirmed_ids else "dismissed_transient"


def _insert_risk_check_in_tx(
    conn: Connection,
    *,
    link_id: int,
    assessment: RiskAssessment,
    checked_at: datetime,
) -> None:
    before = conn.execute(
        text(
            """
            SELECT level FROM risk_checks
            WHERE link_id = :link_id
              AND destination_rev = (SELECT destination_rev FROM links WHERE id = :link_id)
            ORDER BY checked_at DESC, id DESC
            LIMIT 1
            """
        ),
        {"link_id": link_id},
    ).scalar_one_or_none()
    risk_id = conn.execute(
        text(
            """
            INSERT INTO risk_checks (link_id, level, reasons, checked_at, destination_rev)
            VALUES (
                :link_id,
                :level,
                CAST(:reasons AS jsonb),
                :checked_at,
                (SELECT destination_rev FROM links WHERE id = :link_id)
            )
            RETURNING id
            """
        ),
        {
            "link_id": link_id,
            "level": assessment.level,
            "reasons": json.dumps(assessment.reasons),
            "checked_at": checked_at,
        },
    ).scalar_one()
    if assessment.level == "high" and before != "high":
        queue_event(
            conn,
            link_id=link_id,
            event="link.flagged",
            event_key=f"flagged:{link_id}:{risk_id}",
            data={"level": "high", "reasons": assessment.reasons},
        )


def process_job(
    engine: Engine,
    job: ClaimedJob,
    *,
    fetch_fn: Callable[[str], FetchResult] = fetch_url,
    extract_fn: Callable[[str, str], ExtractedPage] = extract_content_in_subprocess,
    robots_fn: Callable[[str], RobotsDecision] | None = None,
    embed_fn: EmbedFn = embed_texts,
    risk_fn: Callable[..., RiskAssessment] | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    base_backoff_seconds: int = DEFAULT_BASE_BACKOFF_SECONDS,
    now: datetime | None = None,
) -> str:
    """Execute one claimed job and persist snapshot, change check, or backoff retry."""
    current_time = now or datetime.now(UTC)
    effective_robots_fn = robots_fn or (lambda url: check_robots_txt(url, fetch_fn=fetch_fn))

    try:
        if job.snapshot_skip_reason is not None or job.link_status != "active":
            return "skipped" if complete_job(engine, job) else "lost_claim"

        target_sensitive = detect_sensitive_url_reason(job.target_url)
        if target_sensitive is not None:
            return _skip_link_and_complete(engine, job, target_sensitive)

        risk_assessor = risk_fn or assess_risk
        raw_fetch = fetch_fn

        def fetch_and_check(url: str) -> FetchResult:
            result = raw_fetch(url)
            check_fetched(engine, job.link_id, job.target_url, result)
            return result

        fetch_fn = fetch_and_check

        if job.type == "recheck":
            return _process_recheck_job(
                engine,
                job,
                fetch_fn=fetch_fn,
                extract_fn=extract_fn,
                robots_fn=effective_robots_fn,
                embed_fn=embed_fn,
                risk_assessor=risk_assessor,
                now=current_time,
            )

        if job.type == "confirm_change":
            return _process_confirm_change_job(
                engine,
                job,
                fetch_fn=fetch_fn,
                extract_fn=extract_fn,
                robots_fn=effective_robots_fn,
                embed_fn=embed_fn,
                risk_assessor=risk_assessor,
                now=current_time,
            )

        # Default: initial_snapshot
        fetch_result, extracted, clean_paragraphs = _fetch_and_extract(
            job.target_url, fetch_fn=fetch_fn, extract_fn=extract_fn
        )

        clean_final_url = strip_nul(fetch_result.final_url)
        clean_title = strip_nul(extracted.title) if extracted.title is not None else None
        created_at = job.link_created_at or current_time

        risk_assessment = risk_assessor(
            target_url=job.target_url,
            final_url=clean_final_url,
            redirect_count=fetch_result.redirect_count,
            html_text=fetch_result.text if "html" in fetch_result.content_type else None,
            page_title=clean_title,
            now=current_time,
        )

        if not clean_paragraphs:
            with engine.begin() as conn:
                if not _complete_claimed_job_in_tx(conn, job):
                    return "lost_claim"
                conn.execute(
                    text("UPDATE links SET snapshot_skip_reason = :reason WHERE id = :link_id"),
                    {"reason": EMPTY_PAGE_SKIP_REASON, "link_id": job.link_id},
                )
                _insert_risk_check_in_tx(
                    conn,
                    link_id=job.link_id,
                    assessment=risk_assessment,
                    checked_at=current_time,
                )
            return "skipped"

        with engine.begin() as conn:
            if not _complete_claimed_job_in_tx(conn, job):
                logger.warning("Worker lost claim for job %s; discarding snapshot.", job.id)
                return "lost_claim"

            _insert_snapshot_in_tx(
                conn,
                link_id=job.link_id,
                fetched_at=current_time,
                http_status=fetch_result.http_status,
                final_url=clean_final_url,
                title=clean_title,
                paragraphs=clean_paragraphs,
                content_hash=extracted.content_hash,
            )
            _insert_risk_check_in_tx(
                conn,
                link_id=job.link_id,
                assessment=risk_assessment,
                checked_at=current_time,
            )
            conn.execute(
                text(
                    """
                    UPDATE links
                    SET consecutive_failures = 0,
                        first_failure_at = NULL
                    WHERE id = :link_id
                    """
                ),
                {"link_id": job.link_id},
            )
            _schedule_job_in_tx(
                conn,
                link_id=job.link_id,
                job_type="recheck",
                run_at=compute_next_check_at(created_at, current_time),
            )
            prune_snapshots_in_tx(conn, link_id=job.link_id)
        return "completed"
    except ThreatBlockedError as exc:
        with engine.begin() as conn:
            if not _complete_claimed_job_in_tx(conn, job):
                return "lost_claim"
            block_link(conn, job.link_id, reason=str(exc), now=current_time)
        return "blocked"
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
