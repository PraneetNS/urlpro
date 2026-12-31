"""Real PostgreSQL integration tests for FOR UPDATE SKIP LOCKED job claiming and snapshots."""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker.fetcher import FetchBlockedError, FetchResult, FetchSensitiveURLError
from worker.queue import ClaimedJob, claim_next_job, process_job


@pytest.fixture
def pg_engine() -> Engine:
    db_url = os.environ.get("DATABASE_URL")
    assert db_url, "DATABASE_URL must be set for PostgreSQL queue integration tests"
    engine = create_engine(db_url, pool_size=6, max_overflow=4, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE jobs, snapshots, links RESTART IDENTITY CASCADE"))
    yield engine
    engine.dispose()


def _insert_link_and_job(
    engine: Engine,
    *,
    code: str,
    target_url: str = "https://example.com/page",
    status: str = "active",
    job_status: str = "pending",
    attempts: int = 0,
    locked_at: datetime | None = None,
    run_at: datetime | None = None,
) -> tuple[int, int]:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        link_id = conn.execute(
            text(
                """
                INSERT INTO links (code, target_url, status, owner_token_hash)
                VALUES (:code, :url, :status, 'hash')
                RETURNING id
                """
            ),
            {"code": code, "url": target_url, "status": status},
        ).scalar_one()
        job_id = conn.execute(
            text(
                """
                INSERT INTO jobs (type, link_id, status, run_at, attempts, locked_at)
                VALUES ('initial_snapshot', :link_id, :job_status, :run_at, :attempts, :locked_at)
                RETURNING id
                """
            ),
            {
                "link_id": link_id,
                "job_status": job_status,
                "run_at": run_at or now,
                "attempts": attempts,
                "locked_at": locked_at,
            },
        ).scalar_one()
    return int(link_id), int(job_id)


def test_two_concurrent_workers_never_claim_the_same_job(pg_engine: Engine) -> None:
    _insert_link_and_job(pg_engine, code="conc001")

    barrier = threading.Barrier(2)
    claimed: list[ClaimedJob | None] = [None, None]

    def _worker(idx: int) -> None:
        barrier.wait()
        claimed[idx] = claim_next_job(pg_engine)

    t1 = threading.Thread(target=_worker, args=(0,))
    t2 = threading.Thread(target=_worker, args=(1,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    non_none = [c for c in claimed if c is not None]
    assert len(non_none) == 1

    # Also verify draining multiple jobs across two concurrent workers has zero duplicates.
    job_ids_created = {
        _insert_link_and_job(pg_engine, code=f"batch0{i}")[1] for i in range(6)
    }
    worker_claims: list[list[int]] = [[], []]
    barrier2 = threading.Barrier(2)

    def _drain(idx: int) -> None:
        barrier2.wait()
        while True:
            job = claim_next_job(pg_engine)
            if job is None:
                break
            worker_claims[idx].append(job.id)

    t3 = threading.Thread(target=_drain, args=(0,))
    t4 = threading.Thread(target=_drain, args=(1,))
    t3.start()
    t4.start()
    t3.join()
    t4.join()

    all_claimed = worker_claims[0] + worker_claims[1]
    assert len(all_claimed) == len(set(all_claimed)) == 6
    assert set(all_claimed) == job_ids_created


def test_recovers_stale_lock(pg_engine: Engine) -> None:
    now = datetime.now(UTC)
    _link_id, job_id = _insert_link_and_job(
        pg_engine,
        code="stale01",
        job_status="running",
        attempts=1,
        locked_at=now - timedelta(minutes=10),
    )

    claimed = claim_next_job(pg_engine, stale_lock_seconds=300, max_attempts=5, now=now)
    assert claimed is not None
    assert claimed.id == job_id
    assert claimed.attempts == 2


def test_retry_backoff_cap_and_failed_fetch_does_not_change_link_status(pg_engine: Engine) -> None:
    now = datetime.now(UTC)
    link_id, job_id = _insert_link_and_job(pg_engine, code="fail001", run_at=now)

    def _failing_fetch(_url: str) -> FetchResult:
        raise FetchBlockedError("Simulated blocked host")

    # Attempt 1 -> rescheduled with 30s backoff.
    job1 = claim_next_job(pg_engine, max_attempts=2, now=now)
    assert job1 is not None
    outcome1 = process_job(
        pg_engine,
        job1,
        fetch_fn=_failing_fetch,
        max_attempts=2,
        base_backoff_seconds=30,
        now=now,
    )
    assert outcome1 == "pending"

    # Not claimable yet before backoff elapses.
    assert claim_next_job(pg_engine, max_attempts=2, now=now + timedelta(seconds=10)) is None

    # Attempt 2 after backoff -> reaches max_attempts=2 and transitions to 'failed'.
    later = now + timedelta(seconds=35)
    job2 = claim_next_job(pg_engine, max_attempts=2, now=later)
    assert job2 is not None
    outcome2 = process_job(
        pg_engine,
        job2,
        fetch_fn=_failing_fetch,
        max_attempts=2,
        base_backoff_seconds=30,
        now=later,
    )
    assert outcome2 == "failed"

    # No longer claimable once capped.
    assert claim_next_job(pg_engine, max_attempts=2, now=later + timedelta(hours=1)) is None

    with pg_engine.connect() as conn:
        link_status = conn.execute(
            text("SELECT status FROM links WHERE id = :id"), {"id": link_id}
        ).scalar_one()
        job_row = conn.execute(
            text("SELECT status, attempts, last_error FROM jobs WHERE id = :id"), {"id": job_id}
        ).mappings().one()
        snapshot_count = conn.execute(
            text("SELECT count(*) FROM snapshots WHERE link_id = :id"), {"id": link_id}
        ).scalar_one()

    assert link_status == "active"
    assert job_row["status"] == "failed"
    assert job_row["attempts"] == 2
    assert "Simulated blocked host" in job_row["last_error"]
    assert snapshot_count == 0


def test_successful_job_persists_snapshot_and_completes(pg_engine: Engine) -> None:
    now = datetime.now(UTC)
    link_id, job_id = _insert_link_and_job(pg_engine, code="snap001", run_at=now)

    def _ok_fetch(url: str) -> FetchResult:
        return FetchResult(
            final_url=url,
            http_status=200,
            content_type="text/html",
            text=(
                "<html><head><title>Receipt Test</title></head>"
                "<body><article><p>First paragraph of content.</p>"
                "<p>Second paragraph of content.</p></article></body></html>"
            ),
            byte_length=140,
        )

    job = claim_next_job(pg_engine, now=now)
    assert job is not None
    outcome = process_job(pg_engine, job, fetch_fn=_ok_fetch, now=now)
    assert outcome == "completed"

    with pg_engine.connect() as conn:
        snap = conn.execute(
            text(
                """
                SELECT http_status, final_url, title, paragraphs, content_hash
                FROM snapshots
                WHERE link_id = :id
                """
            ),
            {"id": link_id},
        ).mappings().one()
        job_status = conn.execute(
            text("SELECT status FROM jobs WHERE id = :id"), {"id": job_id}
        ).scalar_one()

    assert job_status == "completed"
    assert snap["http_status"] == 200
    assert snap["final_url"] == "https://example.com/page"
    assert snap["title"] == "Receipt Test"
    assert isinstance(snap["paragraphs"], list)
    assert len(snap["paragraphs"]) >= 1
    assert len(snap["content_hash"]) == 64


@pytest.mark.parametrize("status_code", [403, 404, 500])
def test_non_200_responses_are_not_stored_as_snapshots(
    pg_engine: Engine, status_code: int
) -> None:
    now = datetime.now(UTC)
    link_id, _job_id = _insert_link_and_job(pg_engine, code=f"err{status_code}1", run_at=now)

    def _error_page_fetch(url: str) -> FetchResult:
        return FetchResult(
            final_url=url,
            http_status=status_code,
            content_type="text/html",
            text=f"<html><body>Error {status_code}</body></html>",
            byte_length=40,
        )

    job = claim_next_job(pg_engine, now=now)
    assert job is not None
    outcome = process_job(pg_engine, job, fetch_fn=_error_page_fetch, max_attempts=1, now=now)
    assert outcome == "failed"

    with pg_engine.connect() as conn:
        snap_count = conn.execute(
            text("SELECT count(*) FROM snapshots WHERE link_id = :id"), {"id": link_id}
        ).scalar_one()
        link_status = conn.execute(
            text("SELECT status FROM links WHERE id = :id"), {"id": link_id}
        ).scalar_one()

    assert snap_count == 0
    assert link_status == "active"


def test_sensitive_redirect_records_skip_reason_and_stores_no_snapshot(pg_engine: Engine) -> None:
    now = datetime.now(UTC)
    link_id, job_id = _insert_link_and_job(pg_engine, code="tokr001", run_at=now)

    def _sensitive_fetch(_url: str) -> FetchResult:
        raise FetchSensitiveURLError("URL contains sensitive query parameter 'access_token'.")

    job = claim_next_job(pg_engine, now=now)
    assert job is not None
    outcome = process_job(pg_engine, job, fetch_fn=_sensitive_fetch, now=now)
    assert outcome == "skipped"

    with pg_engine.connect() as conn:
        snap_count = conn.execute(
            text("SELECT count(*) FROM snapshots WHERE link_id = :id"), {"id": link_id}
        ).scalar_one()
        skip_reason = conn.execute(
            text("SELECT snapshot_skip_reason FROM links WHERE id = :id"), {"id": link_id}
        ).scalar_one()
        job_status = conn.execute(
            text("SELECT status FROM jobs WHERE id = :id"), {"id": job_id}
        ).scalar_one()

    assert snap_count == 0
    assert "access_token" in skip_reason
    assert job_status == "completed"


def test_js_only_page_with_no_paragraphs_is_not_stored_and_records_reason(
    pg_engine: Engine,
) -> None:
    now = datetime.now(UTC)
    link_id, job_id = _insert_link_and_job(pg_engine, code="spa0001", run_at=now)

    def _js_only_fetch(url: str) -> FetchResult:
        return FetchResult(
            final_url=url,
            http_status=200,
            content_type="text/html",
            text=(
                "<!doctype html><html><head><title>React SPA</title></head>"
                '<body><div id="root"></div><script src="/app.js"></script></body></html>'
            ),
            byte_length=120,
        )

    job = claim_next_job(pg_engine, now=now)
    assert job is not None
    outcome = process_job(pg_engine, job, fetch_fn=_js_only_fetch, now=now)
    assert outcome == "skipped"

    with pg_engine.connect() as conn:
        snap_count = conn.execute(
            text("SELECT count(*) FROM snapshots WHERE link_id = :id"), {"id": link_id}
        ).scalar_one()
        skip_reason = conn.execute(
            text("SELECT snapshot_skip_reason FROM links WHERE id = :id"), {"id": link_id}
        ).scalar_one()
        job_status = conn.execute(
            text("SELECT status FROM jobs WHERE id = :id"), {"id": job_id}
        ).scalar_one()

    assert snap_count == 0
    assert "No readable paragraphs" in skip_reason
    assert job_status == "completed"


def test_nul_characters_are_stripped_before_postgres_persistence(pg_engine: Engine) -> None:
    now = datetime.now(UTC)
    link_id, job_id = _insert_link_and_job(pg_engine, code="nul0001", run_at=now)

    def _nul_fetch(url: str) -> FetchResult:
        return FetchResult(
            final_url=f"{url}?x=\x00y",
            http_status=200,
            content_type="text/plain",
            text="First\x00Paragraph\n\nSecond\x00Paragraph",
            byte_length=40,
        )

    job = claim_next_job(pg_engine, now=now)
    assert job is not None
    outcome = process_job(pg_engine, job, fetch_fn=_nul_fetch, now=now)
    assert outcome == "completed"

    with pg_engine.connect() as conn:
        snap = conn.execute(
            text("SELECT final_url, paragraphs FROM snapshots WHERE link_id = :id"),
            {"id": link_id},
        ).mappings().one()
        job_status = conn.execute(
            text("SELECT status FROM jobs WHERE id = :id"), {"id": job_id}
        ).scalar_one()

    assert job_status == "completed"
    assert "\x00" not in snap["final_url"]
    assert snap["paragraphs"] == ["FirstParagraph", "SecondParagraph"]


def test_stale_job_already_at_max_attempts_is_marked_failed(pg_engine: Engine) -> None:
    now = datetime.now(UTC)
    _link_id, job_id = _insert_link_and_job(
        pg_engine,
        code="maxst01",
        job_status="running",
        attempts=5,
        locked_at=now - timedelta(minutes=10),
    )

    claimed = claim_next_job(pg_engine, stale_lock_seconds=300, max_attempts=5, now=now)
    assert claimed is None

    with pg_engine.connect() as conn:
        row = conn.execute(
            text("SELECT status, locked_at, last_error FROM jobs WHERE id = :id"),
            {"id": job_id},
        ).mappings().one()

    assert row["status"] == "failed"
    assert row["locked_at"] is None
    assert row["last_error"] is not None


def test_worker_that_lost_claim_cannot_write_snapshot_or_complete_job(pg_engine: Engine) -> None:
    t0 = datetime.now(UTC)
    link_id, job_id = _insert_link_and_job(pg_engine, code="lost001", run_at=t0)

    # Worker A claims the job at t0.
    worker_a_job = claim_next_job(pg_engine, stale_lock_seconds=300, max_attempts=5, now=t0)
    assert worker_a_job is not None

    # Lock expires and Worker B reclaims the same job at t0 + 10 minutes.
    t1 = t0 + timedelta(minutes=10)
    worker_b_job = claim_next_job(pg_engine, stale_lock_seconds=300, max_attempts=5, now=t1)
    assert worker_b_job is not None
    assert worker_b_job.id == job_id
    assert worker_b_job.attempts == 2

    # Worker A wakes up and tries to finish and persist its snapshot.
    def _ok_fetch(url: str) -> FetchResult:
        return FetchResult(
            final_url=url,
            http_status=200,
            content_type="text/plain",
            text="Stale worker snapshot content.",
            byte_length=30,
        )

    outcome_a = process_job(pg_engine, worker_a_job, fetch_fn=_ok_fetch, now=t1)
    assert outcome_a == "lost_claim"

    with pg_engine.connect() as conn:
        snap_count = conn.execute(
            text("SELECT count(*) FROM snapshots WHERE link_id = :id"), {"id": link_id}
        ).scalar_one()
        job_row = conn.execute(
            text("SELECT status, attempts, locked_at FROM jobs WHERE id = :id"),
            {"id": job_id},
        ).mappings().one()

    assert snap_count == 0
    assert job_row["status"] == "running"
    assert job_row["attempts"] == 2
    assert job_row["locked_at"] == worker_b_job.locked_at
