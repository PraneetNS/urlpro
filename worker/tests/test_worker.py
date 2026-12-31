from datetime import UTC, datetime

from sqlalchemy import create_engine

from worker.config import WorkerSettings
from worker.fetcher import FetchError, FetchResult
from worker.main import check_database, run_worker
from worker.queue import ClaimedJob, process_job
from worker.risk import assess_risk


def test_worker_settings_defaults() -> None:
    settings = WorkerSettings()
    assert settings.worker_poll_interval_seconds > 0
    assert "postgresql" in settings.database_url


def test_check_database_executes_select_one() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        assert check_database(engine) is True
    finally:
        engine.dispose()


def test_run_worker_once_exits_cleanly() -> None:
    settings = WorkerSettings(
        database_url="sqlite+pysqlite:///:memory:",
        worker_poll_interval_seconds=0.01,
    )
    run_worker(settings, once=True)


def test_process_job_catches_persistence_errors_without_crashing() -> None:
    # SQLite in-memory has no snapshots/jobs tables, so persistence raises OperationalError.
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        job = ClaimedJob(
            id=1,
            type="initial_snapshot",
            link_id=1,
            attempts=1,
            locked_at=datetime.now(UTC),
            target_url="https://example.com/page",
            link_status="active",
            snapshot_skip_reason=None,
        )

        def _ok_fetch(url: str) -> FetchResult:
            return FetchResult(
                final_url=url,
                http_status=200,
                content_type="text/plain",
                text="Some valid paragraph.",
                byte_length=21,
            )

        def _offline_rdap(_u: str) -> FetchResult:
            raise FetchError("offline test")

        outcome = process_job(
            engine,
            job,
            fetch_fn=_ok_fetch,
            risk_fn=lambda **kw: assess_risk(**kw, rdap_fetch_fn=_offline_rdap),
        )
        assert outcome == "error"
    finally:
        engine.dispose()


def test_worker_loop_survives_database_outage(monkeypatch) -> None:
    calls = 0

    def _flaky_check(_engine) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient database outage")
        return True

    monkeypatch.setattr("worker.main.check_database", _flaky_check)
    monkeypatch.setattr("worker.main.claim_next_job", lambda *_a, **_kw: None)

    settings = WorkerSettings(
        database_url="sqlite+pysqlite:///:memory:",
        worker_poll_interval_seconds=0.001,
    )
    run_worker(settings, max_iterations=2)
    assert calls == 2
