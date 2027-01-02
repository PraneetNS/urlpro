"""Tests for Phase 6 worker launch readiness: prod config, real bot UA, JSON logs, alerts."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest

from worker.alerts import AlertNotifier
from worker.config import WorkerSettings
from worker.fetcher import get_user_agent
from worker.logging_utils import JsonLogFormatter


def test_worker_production_config_refuses_default_db_password_and_invalid_bot_url() -> None:
    bad_db = WorkerSettings(
        app_env="production",
        database_url="postgresql+psycopg://receipts:receipts@db:5432/receipts",
        bot_contact_url="https://links.example.com/privacy",
    )
    with pytest.raises(ValueError, match="DATABASE_URL"):
        bad_db.validate_production_config()

    bad_bot = WorkerSettings(
        app_env="production",
        database_url="postgresql+psycopg://u:super-strong-db-pass-99@db:5432/db",
        bot_contact_url="https://receipts.invalid/bot",
    )
    with pytest.raises(ValueError, match="BOT_CONTACT_URL"):
        bad_bot.validate_production_config()

    good = WorkerSettings(
        app_env="production",
        database_url="postgresql+psycopg://u:super-strong-db-pass-99@db:5432/db",
        bot_contact_url="https://links.example.com/privacy",
    )
    good.validate_production_config()


def test_bot_user_agent_is_configurable_and_never_uses_receipts_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BOT_CONTACT_URL", raising=False)
    default_ua = get_user_agent()
    assert "receipts.invalid" not in default_ua.lower()
    assert default_ua.startswith("ShortTraceBot/")

    monkeypatch.setenv("BOT_CONTACT_URL", "https://links.example.com/privacy")
    configured_ua = get_user_agent()
    assert "https://links.example.com/privacy" in configured_ua
    assert "receipts.invalid" not in configured_ua.lower()


def test_worker_json_logs_redact_tokens_and_alert_notifier_throttles() -> None:
    formatter = JsonLogFormatter(service="worker")
    rec = logging.LogRecord(
        name="receipts.worker",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Error fetching https://example.com?api_key=sec_123 with Bearer tok_456",
        args=(),
        exc_info=None,
    )
    out = formatter.format(rec)
    parsed = json.loads(out)
    assert parsed["service"] == "worker"
    assert "sec_123" not in out
    assert "tok_456" not in out

    sent: list[dict[str, object]] = []
    clock = [10.0]
    notifier = AlertNotifier(
        "https://hooks.example.com/worker",
        service="worker",
        cooldown_seconds=30.0,
        post_fn=lambda _u, body: sent.append(json.loads(body.decode("utf-8"))),
        clock=lambda: clock[0],
    )
    assert notifier.notify("worker_err", "Crash token=hidden99") is True
    assert notifier.notify("worker_err", "Crash again") is False
    clock[0] += 35.0
    assert notifier.notify("worker_err", "Crash later") is True
    assert len(sent) == 2
    assert "hidden99" not in str(sent[0]["message"])


def test_queue_monitor_fires_alerts_on_stale_backlog_and_failed_jobs() -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import create_engine, text

    from worker.monitor import check_queue_and_uptime_alerts

    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT, "
                "run_at TIMESTAMP, locked_at TIMESTAMP)"
            )
        )
        old = datetime.now(UTC) - timedelta(minutes=15)
        conn.execute(
            text("INSERT INTO jobs (status, run_at, locked_at) VALUES ('running', :t, :t)"),
            {"t": old},
        )
        conn.execute(
            text("INSERT INTO jobs (status, run_at, locked_at) VALUES ('pending', :t, NULL)"),
            {"t": old},
        )
        for _ in range(3):
            conn.execute(
                text("INSERT INTO jobs (status, run_at, locked_at) VALUES ('failed', :t, NULL)"),
                {"t": old},
            )

    fired: list[str] = []
    notifier = AlertNotifier(
        "https://hooks.example.com/q",
        post_fn=lambda _u, body: fired.append(json.loads(body.decode("utf-8"))["event"]),
    )
    events = check_queue_and_uptime_alerts(
        engine,
        notifier,
        stale_lock_seconds=300,
        max_pending_age_seconds=300,
        max_failed_jobs=3,
        uptime_url="",
    )
    engine.dispose()
    assert set(events) == {"queue_stale_locks", "queue_backlog", "queue_failed_spike"}
    assert set(fired) == set(events)


def test_old_failed_jobs_stop_raising_alerts() -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import create_engine, text

    from worker.monitor import check_queue_and_uptime_alerts

    engine = create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE jobs (status TEXT, run_at TIMESTAMP, locked_at TIMESTAMP)"))
        conn.execute(
            text("INSERT INTO jobs (status, run_at) VALUES ('failed', :t)"),
            [{"t": datetime.now(UTC) - timedelta(hours=30)}] * 20,
        )
    events = check_queue_and_uptime_alerts(engine, AlertNotifier(""), uptime_url="")
    engine.dispose()
    assert events == []


@pytest.mark.parametrize("compose_file", ["docker-compose.yml", "docker-compose.prod.yml"])
def test_compose_gives_the_worker_every_mail_setting(compose_file: str) -> None:
    """Without these, the worker silently never emails the people who watch a link."""
    root = Path(__file__).resolve().parents[2]
    source = (root / "worker/worker/watch_alerts.py").read_text("utf-8")
    needed = set(re.findall(r'environ\.get\("([A-Z_]+)"', source))
    assert "SMTP_HOST" in needed
    compose = (root / compose_file).read_text("utf-8")
    worker = re.search(r"^  worker:\n(.*?)^  \w+:\n", compose, re.MULTILINE | re.DOTALL)
    assert worker is not None
    assert needed <= set(re.findall(r"^      ([A-Z_]+):", worker.group(1), re.MULTILINE))
