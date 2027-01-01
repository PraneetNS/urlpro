"""Real PostgreSQL integration tests for FOR UPDATE SKIP LOCKED job claiming and snapshots."""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from worker.fetcher import FetchBlockedError, FetchError, FetchResult, FetchSensitiveURLError
from worker.queue import ClaimedJob, claim_next_job, process_job
from worker.risk import RiskAssessment, assess_risk
from worker.schedule import align_to_batch_window, compute_confirmation_run_at


def _offline_rdap(_url: str) -> FetchResult:
    raise FetchError("offline test")


def _offline_risk(**kwargs) -> RiskAssessment:
    return assess_risk(**kwargs, rdap_fetch_fn=_offline_rdap)


@pytest.fixture(autouse=True)
def _force_offline_rdap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("worker.queue.assess_risk", _offline_risk)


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
    outcome = process_job(
        pg_engine, job, fetch_fn=_ok_fetch, risk_fn=_offline_risk, now=now
    )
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
        risk_row = conn.execute(
            text("SELECT level, reasons FROM risk_checks WHERE link_id = :id"),
            {"id": link_id},
        ).mappings().one()

    assert job_status == "completed"
    assert snap["http_status"] == 200
    assert snap["final_url"] == "https://example.com/page"
    assert snap["title"] == "Receipt Test"
    assert isinstance(snap["paragraphs"], list)
    assert len(snap["paragraphs"]) >= 1
    assert len(snap["content_hash"]) == 64
    assert risk_row["level"] == "low"
    assert isinstance(risk_row["reasons"], list)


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
    outcome = process_job(
        pg_engine, job, fetch_fn=_nul_fetch, risk_fn=_offline_risk, now=now
    )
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

    outcome_a = process_job(
        pg_engine, worker_a_job, fetch_fn=_ok_fetch, risk_fn=_offline_risk, now=t1
    )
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


def _offline_embed(texts: list[str]) -> list[list[float]]:
    return [[float(len(t)), 1.0] for t in texts]


def test_change_confirmation_requires_10_minutes_and_dismisses_transient_changes(
    pg_engine: Engine,
) -> None:
    t0 = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
    link_id, _ = _insert_link_and_job(pg_engine, code="conf001", run_at=t0)
    with pg_engine.begin() as conn:
        conn.execute(
            text("UPDATE links SET created_at = :t0 WHERE id = :id"),
            {"t0": t0, "id": link_id},
        )

    v1_html = (
        "<html><head><title>Plan</title></head>"
        "<body><article><p>Pro plan costs ₹1,000 per month.</p></article></body></html>"
    )
    v2_html = (
        "<html><head><title>Plan</title></head>"
        "<body><article><p>Pro plan costs ₹1,500 per month.</p></article></body></html>"
    )

    def _make_fetch(html_body: str):
        def _fetch(url: str) -> FetchResult:
            return FetchResult(
                final_url=url,
                http_status=200,
                content_type="text/html",
                text=html_body,
                byte_length=len(html_body),
            )

        return _fetch

    # 1) Initial snapshot at t0 -> schedules 1-hour recheck.
    init_job = claim_next_job(pg_engine, now=t0)
    assert init_job is not None
    assert (
        process_job(
            pg_engine,
            init_job,
            fetch_fn=_make_fetch(v1_html),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            risk_fn=_offline_risk,
            now=t0,
        )
        == "completed"
    )

    # 2) Recheck at t0 + 1h sees v2 -> inserts unconfirmed change & schedules confirm at +10m.
    t1 = t0 + timedelta(hours=1)
    recheck_job = claim_next_job(pg_engine, now=t1)
    assert recheck_job is not None
    assert recheck_job.type == "recheck"
    assert (
        process_job(
            pg_engine,
            recheck_job,
            fetch_fn=_make_fetch(v2_html),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t1,
        )
        == "change_pending_confirmation"
    )

    with pg_engine.connect() as conn:
        pending_changes = conn.execute(
            text("SELECT kind, confirmed FROM changes WHERE link_id = :id"), {"id": link_id}
        ).mappings().all()
    assert len(pending_changes) == 1
    assert pending_changes[0]["kind"] == "price"
    assert pending_changes[0]["confirmed"] is False

    # Not claimable at +5 minutes.
    assert claim_next_job(pg_engine, now=t1 + timedelta(minutes=5)) is None

    # 3) At next 15-min batch (>= 10 minutes), v2 still present -> change is confirmed!
    t2 = compute_confirmation_run_at(t1)
    confirm_job = claim_next_job(pg_engine, now=t2)
    assert confirm_job is not None
    assert confirm_job.type == "confirm_change"
    assert (
        process_job(
            pg_engine,
            confirm_job,
            fetch_fn=_make_fetch(v2_html),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t2,
        )
        == "confirmed"
    )

    with pg_engine.connect() as conn:
        confirmed_changes = conn.execute(
            text("SELECT kind, confirmed FROM changes WHERE link_id = :id"), {"id": link_id}
        ).mappings().all()
    assert len(confirmed_changes) == 1
    assert confirmed_changes[0]["confirmed"] is True

    # 4) Transient rotating change at t0 + 6h reverts 10 minutes later -> dismissed!
    t3 = t0 + timedelta(hours=6)
    recheck2 = claim_next_job(pg_engine, now=t3)
    assert recheck2 is not None
    transient_html = (
        "<html><head><title>Plan</title></head>"
        "<body><article><p>Pro plan costs ₹9,999 per month.</p></article></body></html>"
    )
    assert (
        process_job(
            pg_engine,
            recheck2,
            fetch_fn=_make_fetch(transient_html),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t3,
        )
        == "change_pending_confirmation"
    )

    t4 = compute_confirmation_run_at(t3)
    confirm2 = claim_next_job(pg_engine, now=t4)
    assert confirm2 is not None
    assert (
        process_job(
            pg_engine,
            confirm2,
            fetch_fn=_make_fetch(v2_html),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t4,
        )
        == "dismissed_transient"
    )

    with pg_engine.connect() as conn:
        all_changes = conn.execute(
            text("SELECT confirmed FROM changes WHERE link_id = :id"), {"id": link_id}
        ).scalars().all()
    # Only the earlier confirmed change remains.
    assert all_changes == [True]


def test_dead_link_marked_after_three_failures_spread_over_24_hours(pg_engine: Engine) -> None:
    t0 = datetime(2026, 2, 1, 0, 0, tzinfo=UTC)
    link_id, _ = _insert_link_and_job(pg_engine, code="dead001", run_at=t0)
    with pg_engine.begin() as conn:
        conn.execute(
            text("UPDATE links SET created_at = :t0 WHERE id = :id"),
            {"t0": t0, "id": link_id},
        )

    ok_html = (
        "<html><head><title>Doc</title></head>"
        "<body><article><p>Stable article text.</p></article></body></html>"
    )
    init_job = claim_next_job(pg_engine, now=t0)
    assert init_job is not None
    assert (
        process_job(
            pg_engine,
            init_job,
            fetch_fn=lambda u: FetchResult(u, 200, "text/html", ok_html, len(ok_html)),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            risk_fn=_offline_risk,
            now=t0,
        )
        == "completed"
    )

    def _fail(_u: str) -> FetchResult:
        raise FetchBlockedError("unreachable")

    # Failure 1 at t0 + 1h
    t1 = t0 + timedelta(hours=1)
    j1 = claim_next_job(pg_engine, now=t1)
    assert j1 is not None
    assert (
        process_job(pg_engine, j1, fetch_fn=_fail, robots_fn=lambda _u: "allow", now=t1)
        == "scheduled_retry"
    )

    # Failure 2 at t0 + 6h
    t2 = t0 + timedelta(hours=6)
    j2 = claim_next_job(pg_engine, now=t2)
    assert j2 is not None
    assert (
        process_job(pg_engine, j2, fetch_fn=_fail, robots_fn=lambda _u: "allow", now=t2)
        == "scheduled_retry"
    )

    # Failure 3 at t0 + 24h (only 23h since first failure at t0+1h -> NOT dead yet!)
    t3 = t0 + timedelta(hours=24)
    j3 = claim_next_job(pg_engine, now=t3)
    assert j3 is not None
    assert (
        process_job(pg_engine, j3, fetch_fn=_fail, robots_fn=lambda _u: "allow", now=t3)
        == "scheduled_retry"
    )

    # Failure 4 at t0 + 48h (>= 24h since first failure -> marked dead!)
    t4 = t0 + timedelta(hours=48)
    j4 = claim_next_job(pg_engine, now=t4)
    assert j4 is not None
    assert (
        process_job(pg_engine, j4, fetch_fn=_fail, robots_fn=lambda _u: "allow", now=t4)
        == "marked_dead"
    )

    with pg_engine.connect() as conn:
        status = conn.execute(
            text("SELECT status FROM links WHERE id = :id"), {"id": link_id}
        ).scalar_one()
        change_count = conn.execute(
            text("SELECT count(*) FROM changes WHERE link_id = :id"), {"id": link_id}
        ).scalar_one()

    assert status == "dead"
    assert change_count == 0


def test_transient_a_b_a_discards_candidate_and_failed_confirm_retries_then_confirms_once(
    pg_engine: Engine,
) -> None:
    t0 = datetime(2026, 3, 1, 0, 0, tzinfo=UTC)
    link_id, _ = _insert_link_and_job(pg_engine, code="cand001", run_at=t0)
    with pg_engine.begin() as conn:
        conn.execute(
            text("UPDATE links SET created_at = :t0 WHERE id = :id"),
            {"t0": t0, "id": link_id},
        )

    html_a = (
        "<html><head><title>Store</title></head>"
        "<body><article><p>Standard plan costs ₹1,000 per month.</p></article></body></html>"
    )
    html_b = (
        "<html><head><title>Store</title></head>"
        "<body><article><p>Standard plan costs ₹1,500 per month.</p></article></body></html>"
    )

    def _fetch(html_body: str):
        return lambda u: FetchResult(u, 200, "text/html", html_body, len(html_body))

    # 1) Initial accepted baseline A at t0.
    j0 = claim_next_job(pg_engine, now=t0)
    assert j0 is not None
    assert (
        process_job(
            pg_engine,
            j0,
            fetch_fn=_fetch(html_a),
            robots_fn=lambda _u: "allow",
            risk_fn=_offline_risk,
            now=t0,
        )
        == "completed"
    )

    # 2) A -> B at t0+1h creates candidate snapshot B (is_candidate=True) and unconfirmed change.
    t1 = t0 + timedelta(hours=1)
    j1 = claim_next_job(pg_engine, now=t1)
    assert j1 is not None
    assert (
        process_job(
            pg_engine,
            j1,
            fetch_fn=_fetch(html_b),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t1,
        )
        == "change_pending_confirmation"
    )

    # 3) B -> A at t1+10m dismisses transient change AND discards candidate snapshot B.
    t2 = compute_confirmation_run_at(t1)
    j2 = claim_next_job(pg_engine, now=t2)
    assert j2 is not None and j2.type == "confirm_change"
    assert (
        process_job(
            pg_engine,
            j2,
            fetch_fn=_fetch(html_a),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t2,
        )
        == "dismissed_transient"
    )

    with pg_engine.connect() as conn:
        snaps_after_aba = conn.execute(
            text("SELECT is_candidate FROM snapshots WHERE link_id = :id ORDER BY id"),
            {"id": link_id},
        ).scalars().all()
        changes_after_aba = conn.execute(
            text("SELECT count(*) FROM changes WHERE link_id = :id"), {"id": link_id}
        ).scalar_one()
    # Only accepted baseline A remains; no candidate and no changes.
    assert snaps_after_aba == [False]
    assert changes_after_aba == 0

    # 4) Next recheck at t0+6h sees B again -> creates pending candidate B.
    t3 = t0 + timedelta(hours=6)
    j3 = claim_next_job(pg_engine, now=t3)
    assert j3 is not None and j3.type == "recheck"
    assert (
        process_job(
            pg_engine,
            j3,
            fetch_fn=_fetch(html_b),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t3,
        )
        == "change_pending_confirmation"
    )

    # 5) First confirmation at t3+10m FAILS -> keeps candidate pending & retries confirm_change!
    t4 = compute_confirmation_run_at(t3)
    j4 = claim_next_job(pg_engine, now=t4)
    assert j4 is not None and j4.type == "confirm_change"

    def _fail(_u: str) -> FetchResult:
        raise FetchBlockedError("temporary outage")

    assert (
        process_job(
            pg_engine,
            j4,
            fetch_fn=_fail,
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t4,
        )
        == "confirm_retry_scheduled"
    )

    # 6) Retry confirmation at t4+10m sees B -> confirms EXACTLY ONCE!
    t5 = compute_confirmation_run_at(t4)
    j5 = claim_next_job(pg_engine, now=t5)
    assert j5 is not None and j5.type == "confirm_change"
    assert (
        process_job(
            pg_engine,
            j5,
            fetch_fn=_fetch(html_b),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            now=t5,
        )
        == "confirmed"
    )

    with pg_engine.connect() as conn:
        final_changes = conn.execute(
            text("SELECT kind, confirmed FROM changes WHERE link_id = :id"), {"id": link_id}
        ).mappings().all()
        final_snaps = conn.execute(
            text("SELECT is_candidate FROM snapshots WHERE link_id = :id ORDER BY id"),
            {"id": link_id},
        ).scalars().all()

    assert len(final_changes) == 1
    assert final_changes[0]["kind"] == "price"
    assert final_changes[0]["confirmed"] is True
    # Only accepted snapshots (A and confirmed B) remain; no leftover candidate snapshots.
    assert final_snaps == [False, False]


def test_worker_computes_net_changes_with_titles_noise_filters_and_never_reopens_dismissed(
    pg_engine: Engine,
) -> None:
    t0 = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    link_id, _ = _insert_link_and_job(pg_engine, code="netwk01", run_at=t0)
    with pg_engine.begin() as conn:
        conn.execute(
            text("UPDATE links SET created_at = :t0 WHERE id = :id"),
            {"t0": t0, "id": link_id},
        )

    html_a = (
        "<html><head><title>Plan ₹1,000</title></head>"
        "<body><article><p>Updated 2 minutes ago</p>"
        "<p>Base plan costs ₹1,000 per month.</p></article></body></html>"
    )
    html_b = (
        "<html><head><title>Plan ₹1,500</title></head>"
        "<body><article><p>Updated 5 minutes ago</p>"
        "<p>Base plan costs ₹1,500 per month.</p></article></body></html>"
    )
    html_c = (
        "<html><head><title>Plan ₹1,500</title></head>"
        "<body><article><p>Updated 9 minutes ago</p>"
        "<p>Base plan costs ₹1,500 per month.</p>"
        "<p>A late cancellation fee applies to all bookings.</p></article></body></html>"
    )

    def _fetch(body: str):
        return lambda u: FetchResult(u, 200, "text/html", body, len(body))

    # 1) Initial snapshot A
    j0 = claim_next_job(pg_engine, now=t0)
    assert j0 is not None
    assert (
        process_job(
            pg_engine,
            j0,
            fetch_fn=_fetch(html_a),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            risk_fn=_offline_risk,
            now=t0,
        )
        == "completed"
    )

    # 2) Recheck -> B, confirm -> B (net_changes should have title + price, zero noise)
    t1 = t0 + timedelta(hours=1)
    j1 = claim_next_job(pg_engine, now=t1)
    assert j1 is not None
    assert (
        process_job(
            pg_engine,
            j1,
            fetch_fn=_fetch(html_b),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            risk_fn=_offline_risk,
            now=t1,
        )
        == "change_pending_confirmation"
    )
    t2 = compute_confirmation_run_at(t1)
    j2 = claim_next_job(pg_engine, now=t2)
    assert j2 is not None
    assert (
        process_job(
            pg_engine,
            j2,
            fetch_fn=_fetch(html_b),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            risk_fn=_offline_risk,
            now=t2,
        )
        == "confirmed"
    )

    with pg_engine.connect() as conn:
        net_b = (
            conn.execute(
                text(
                    "SELECT kind, notice_worthy, dismissed FROM net_changes "
                    "WHERE link_id = :id ORDER BY id"
                ),
                {"id": link_id},
            )
            .mappings()
            .all()
        )
    assert any(r["kind"] == "price" and r["notice_worthy"] for r in net_b)
    assert any(r["kind"] == "title" and r["notice_worthy"] for r in net_b)

    # 3) Admin dismisses the price change in DB!
    with pg_engine.begin() as conn:
        conn.execute(
            text("UPDATE changes SET dismissed = TRUE WHERE link_id = :id AND kind = 'price'"),
            {"id": link_id},
        )
        conn.execute(
            text("UPDATE net_changes SET dismissed = TRUE WHERE link_id = :id AND kind = 'price'"),
            {"id": link_id},
        )

    # 4) Later recheck -> C (adds a fee clause), confirm -> C.
    #    Worker recomputes net_changes (A -> C):
    #    - The added fee clause MUST be notice_worthy=True & dismissed=False.
    #    - The previously dismissed price change MUST STAY dismissed=True (never reappears)!
    t3 = t0 + timedelta(hours=6)
    j3 = claim_next_job(pg_engine, now=t3)
    assert j3 is not None
    assert (
        process_job(
            pg_engine,
            j3,
            fetch_fn=_fetch(html_c),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            risk_fn=_offline_risk,
            now=t3,
        )
        == "change_pending_confirmation"
    )
    t4 = compute_confirmation_run_at(t3)
    j4 = claim_next_job(pg_engine, now=t4)
    assert j4 is not None
    assert (
        process_job(
            pg_engine,
            j4,
            fetch_fn=_fetch(html_c),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            risk_fn=_offline_risk,
            now=t4,
        )
        == "confirmed"
    )

    with pg_engine.connect() as conn:
        net_c = (
            conn.execute(
                text(
                    "SELECT kind, notice_worthy, dismissed FROM net_changes "
                    "WHERE link_id = :id ORDER BY id"
                ),
                {"id": link_id},
            )
            .mappings()
            .all()
        )
    price_rows = [r for r in net_c if r["kind"] == "price"]
    added_rows = [r for r in net_c if r["kind"] == "added"]
    assert price_rows and all(r["dismissed"] is True for r in price_rows)
    assert added_rows and any(
        r["notice_worthy"] is True and r["dismissed"] is False for r in added_rows
    )


def test_risk_empty_text_keeps_url_risk_on_failure_reruns_recheck_skips_token(
    pg_engine: Engine,
) -> None:
    t0 = datetime(2026, 5, 1, 0, 0, tzinfo=UTC)

    # 1) Empty-text page with password form referencing PayPal -> snapshot skipped,
    #    BUT page-based risk check still runs and persists HIGH risk!
    lid_empty, _ = _insert_link_and_job(
        pg_engine, code="emprsk1", target_url="https://unrelated.example/login", run_at=t0
    )
    empty_phish_html = (
        "<html><head><title>PayPal Sign In</title></head>"
        '<body><form action="/steal"><input type="password" name="pw"></form></body></html>'
    )
    j_empty = claim_next_job(pg_engine, now=t0)
    assert j_empty is not None
    assert (
        process_job(
            pg_engine,
            j_empty,
            fetch_fn=lambda u: FetchResult(
                u, 200, "text/html", empty_phish_html, len(empty_phish_html)
            ),
            risk_fn=_offline_risk,
            now=t0,
        )
        == "skipped"
    )
    with pg_engine.connect() as conn:
        risk_empty = (
            conn.execute(
                text(
                    "SELECT level FROM risk_checks WHERE link_id = :id "
                    "ORDER BY checked_at DESC, id DESC LIMIT 1"
                ),
                {"id": lid_empty},
            )
            .scalar_one()
        )
    assert risk_empty == "high"

    # 2) Failed fetch keeps the synchronous URL-based risk check untouched.
    lid_fail, _ = _insert_link_and_job(
        pg_engine, code="flrsk01", target_url="http://93.184.216.34/login", run_at=t0
    )
    with pg_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO risk_checks (link_id, level, reasons, checked_at) "
                "VALUES (:id, 'high', CAST('[\"Raw IP\"]' AS jsonb), :ts)"
            ),
            {"id": lid_fail, "ts": t0},
        )
    j_fail = claim_next_job(pg_engine, now=t0)
    assert j_fail is not None
    assert (
        process_job(
            pg_engine,
            j_fail,
            fetch_fn=lambda _u: (_ for _ in ()).throw(FetchBlockedError("down")),
            max_attempts=1,
            risk_fn=_offline_risk,
            now=t0,
        )
        == "failed"
    )
    with pg_engine.connect() as conn:
        risk_fail = conn.execute(
            text("SELECT level FROM risk_checks WHERE link_id = :id"),
            {"id": lid_fail},
        ).scalars().all()
    assert risk_fail == ["high"]

    # 3) Scheduled recheck re-runs risk checks (benign page later turns into PayPal phishing).
    lid_re, _ = _insert_link_and_job(
        pg_engine, code="rersk01", target_url="https://unrelated-blog.example/post", run_at=t0
    )
    with pg_engine.begin() as conn:
        conn.execute(
            text("UPDATE links SET created_at = :t0 WHERE id = :id"),
            {"t0": t0, "id": lid_re},
        )
    clean_html = (
        "<html><head><title>Blog</title></head>"
        "<body><p>Hello world article.</p></body></html>"
    )
    phish_html = (
        "<html><head><title>Blog</title></head>"
        "<body><p>Hello world article.</p>"
        '<form action="/steal" aria-label="PayPal"><input type="password" name="pw"></form>'
        "</body></html>"
    )
    j_re0 = claim_next_job(pg_engine, now=t0)
    assert j_re0 is not None
    assert (
        process_job(
            pg_engine,
            j_re0,
            fetch_fn=lambda u: FetchResult(u, 200, "text/html", clean_html, len(clean_html)),
            robots_fn=lambda _u: "allow",
            risk_fn=_offline_risk,
            now=t0,
        )
        == "completed"
    )
    t1 = t0 + timedelta(hours=1)
    j_re1 = claim_next_job(pg_engine, now=t1)
    assert j_re1 is not None and j_re1.type == "recheck"
    assert (
        process_job(
            pg_engine,
            j_re1,
            fetch_fn=lambda u: FetchResult(u, 200, "text/html", phish_html, len(phish_html)),
            robots_fn=lambda _u: "allow",
            embed_fn=_offline_embed,
            risk_fn=_offline_risk,
            now=t1,
        )
        == "unchanged"
    )
    with pg_engine.connect() as conn:
        risks_re = conn.execute(
            text("SELECT level FROM risk_checks WHERE link_id = :id ORDER BY id ASC"),
            {"id": lid_re},
        ).scalars().all()
    assert risks_re == ["low", "high"]

    # 4) Token URL is NEVER fetched by the worker.
    _lid_tok, _ = _insert_link_and_job(
        pg_engine,
        code="toknf01",
        target_url="https://example.com/reset?access_token=secret123",
        run_at=t0,
    )
    fetch_called = False

    def _forbid_fetch(_u: str) -> FetchResult:
        nonlocal fetch_called
        fetch_called = True
        raise AssertionError("Token URL must never be fetched")

    j_tok = claim_next_job(pg_engine, now=t0)
    assert j_tok is not None
    assert (
        process_job(
            pg_engine, j_tok, fetch_fn=_forbid_fetch, risk_fn=_offline_risk, now=t0
        )
        == "skipped"
    )
    assert fetch_called is False


def _page_fetch(body: str, *, on_fetch=lambda: None):
    def _fetch(url: str) -> FetchResult:
        on_fetch()
        html = f"<html><head><title>Plan</title></head><body><p>{body}</p></body></html>"
        return FetchResult(
            final_url=url,
            http_status=200,
            content_type="text/html",
            text=html,
            byte_length=len(html),
        )

    return _fetch


def _edit_destination(engine: Engine, link_id: int, url: str, now: datetime) -> None:
    """The same writes the API makes when an owner repoints a link."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE jobs SET status = 'completed', locked_at = NULL "
                "WHERE link_id = :id AND status IN ('pending', 'running')"
            ),
            {"id": link_id},
        )
        conn.execute(
            text(
                "UPDATE links SET target_url = :url, destination_rev = destination_rev + 1, "
                "destination_changed_at = :now WHERE id = :id"
            ),
            {"id": link_id, "url": url, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO jobs (type, link_id, status, run_at) "
                "VALUES ('initial_snapshot', :id, 'pending', :now)"
            ),
            {"id": link_id, "now": now},
        )


def test_edited_destination_is_rechecked_and_never_compared_with_the_old_page(
    pg_engine: Engine,
) -> None:
    t0 = datetime.now(UTC) - timedelta(days=60)
    link_id, _job_id = _insert_link_and_job(pg_engine, code="edit001", run_at=t0)

    def _run(body: str, now: datetime) -> str:
        job = claim_next_job(pg_engine, now=now)
        assert job is not None
        return process_job(
            pg_engine,
            job,
            fetch_fn=_page_fetch(body),
            robots_fn=lambda _u: "allow",
            embed_fn=lambda texts: [[1.0, 0.0] for _ in texts],
            now=now,
        )

    assert _run("The Pro plan costs $10 per month.", t0) == "completed"

    edited_at = t0 + timedelta(days=50)
    _edit_destination(pg_engine, link_id, "https://example.org/other", edited_at)
    assert _run("The Basic plan costs $99 per month.", edited_at) == "completed"

    # The check schedule starts again: one hour after the edit (aligned to 15m batch), not weekly.
    first_recheck = align_to_batch_window(edited_at + timedelta(hours=1))
    with pg_engine.connect() as conn:
        next_check = conn.execute(
            text("SELECT next_check_at FROM links WHERE id = :id"), {"id": link_id}
        ).scalar_one()
    assert next_check == first_recheck

    # Unchanged since the edit, although very different from the old destination.
    assert _run("The Basic plan costs $99 per month.", first_recheck) == "unchanged"

    # A real change on the new page is compared with the new page's first snapshot only.
    t1 = align_to_batch_window(edited_at + timedelta(hours=6))
    assert _run("The Basic plan costs $120 per month.", t1) == "change_pending_confirmation"
    t2 = compute_confirmation_run_at(t1)
    assert _run("The Basic plan costs $120 per month.", t2) == "confirmed"
    with pg_engine.connect() as conn:
        net = conn.execute(
            text("SELECT before_excerpt, after_excerpt FROM net_changes WHERE link_id = :id"),
            {"id": link_id},
        ).all()
        revs = conn.execute(
            text(
                "SELECT (SELECT array_agg(DISTINCT destination_rev) FROM changes), "
                "(SELECT array_agg(DISTINCT destination_rev ORDER BY destination_rev) "
                " FROM snapshots), "
                "(SELECT array_agg(DISTINCT destination_rev ORDER BY destination_rev) "
                " FROM risk_checks)"
            )
        ).one()
    assert len(net) == 1
    assert "$99" in net[0][0] and "$120" in net[0][1]
    assert tuple(revs) == ([1], [0, 1], [0, 1])


@pytest.mark.parametrize("body", ["The old page has some text.", ""])
@pytest.mark.parametrize("job_type", ["initial_snapshot", "recheck"])
def test_edit_during_a_fetch_discards_everything_learned_from_the_old_page(
    pg_engine: Engine, job_type: str, body: str
) -> None:
    now = datetime.now(UTC)
    link_id, job_id = _insert_link_and_job(pg_engine, code="edit002", run_at=now)
    with pg_engine.begin() as conn:
        conn.execute(
            text("UPDATE jobs SET type = :type WHERE id = :id"), {"type": job_type, "id": job_id}
        )
    job = claim_next_job(pg_engine, now=now)
    assert job is not None

    outcome = process_job(
        pg_engine,
        job,
        fetch_fn=_page_fetch(
            body,
            on_fetch=lambda: _edit_destination(
                pg_engine, link_id, "https://example.org/other", now
            ),
        ),
        robots_fn=lambda _u: "allow",
        now=now,
    )
    assert outcome == "lost_claim"
    with pg_engine.connect() as conn:
        for table in ("snapshots", "risk_checks", "changes"):
            count = conn.execute(
                text(f"SELECT count(*) FROM {table} WHERE link_id = :id"), {"id": link_id}
            ).scalar_one()
            assert count == 0, table
        row = conn.execute(
            text("SELECT status, snapshot_skip_reason FROM links WHERE id = :id"), {"id": link_id}
        ).one()
    assert tuple(row) == ("active", None)
