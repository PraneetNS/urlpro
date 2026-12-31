from sqlalchemy import create_engine

from worker.config import WorkerSettings
from worker.main import check_database, run_worker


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
