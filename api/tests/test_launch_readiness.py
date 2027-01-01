"""Tests for Phase 6 launch readiness: production guards, rate limits, logs, alerts, metrics."""

from __future__ import annotations

import json
import logging
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.alerts import AlertNotifier
from app.config import Settings
from app.db import get_db
from app.logging_utils import JsonLogFormatter, redact_sensitive_text
from app.main import create_app
from app.models import Base, Job, Link


def _make_client(
    *,
    settings: Settings | None = None,
    alert_notifier: AlertNotifier | None = None,
) -> tuple[TestClient, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    cfg = settings or Settings(
        base_url="https://rcpt.example",
        admin_token="prod-secret-token-123456",
        removal_contact_email="abuse@rcpt.example",
        bot_contact_url="https://rcpt.example/privacy",
    )
    app = create_app(
        settings=cfg,
        alert_notifier=alert_notifier,
    )

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app), sf


def test_production_config_refuses_default_db_password_and_weak_admin_token() -> None:
    bad_db = Settings(
        app_env="production",
        database_url="postgresql+psycopg://receipts:receipts@db:5432/receipts",
        admin_token="very-strong-admin-token-9999",
        trusted_proxies="10.0.0.0/8",
        removal_contact_email="abuse@example.com",
    )
    with pytest.raises(ValueError, match="DATABASE_URL"):
        bad_db.validate_production_config()

    bad_admin = Settings(
        app_env="production",
        database_url="postgresql+psycopg://u:super-strong-db-pass-99@db:5432/db",
        admin_token="",
        trusted_proxies="10.0.0.0/8",
        removal_contact_email="abuse@example.com",
    )
    with pytest.raises(ValueError, match="ADMIN_TOKEN"):
        bad_admin.validate_production_config()

    bad_contact = Settings(
        app_env="production",
        database_url="postgresql+psycopg://u:super-strong-db-pass-99@db:5432/db",
        admin_token="very-strong-admin-token-9999",
        trusted_proxies="10.0.0.0/8",
        removal_contact_email="abuse@receipts.invalid",
    )
    with pytest.raises(ValueError, match="REMOVAL_CONTACT_EMAIL"):
        bad_contact.validate_production_config()

    good = Settings(
        app_env="production",
        database_url="postgresql+psycopg://u:super-strong-db-pass-99@db:5432/db",
        admin_token="very-strong-admin-token-9999",
        trusted_proxies="172.16.0.0/12",
        removal_contact_email="abuse@example.com",
        bot_contact_url="https://links.example.com/privacy",
    )
    good.validate_production_config()


def test_structured_json_logs_omit_tokens_and_credentials() -> None:
    formatter = JsonLogFormatter(service="api")
    raw_msg = (
        "Failed auth Authorization: Bearer topsecret123 "
        "owner_token=own_abc999 admin_token=adm_xyz777 "
        "url=https://example.com/cb?access_token=tok_555 "
        "db=postgresql+psycopg://user:dbpass99@db:5432/receipts"
    )
    record = logging.LogRecord(
        name="receipts.api",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg=raw_msg,
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    parsed = json.loads(formatted)
    assert parsed["service"] == "api"
    assert parsed["level"] == "WARNING"
    for secret in ("topsecret123", "own_abc999", "adm_xyz777", "tok_555", "dbpass99"):
        assert secret not in formatted
    assert "[REDACTED]" in redact_sensitive_text(raw_msg)


def test_alert_notifier_sends_redacted_payload_and_respects_cooldown() -> None:
    sent: list[tuple[str, dict[str, object]]] = []
    now = [100.0]

    def _fake_post(url: str, body: bytes) -> None:
        sent.append((url, json.loads(body.decode("utf-8"))))

    notifier = AlertNotifier(
        "https://hooks.example.com/alert",
        service="api",
        cooldown_seconds=60.0,
        post_fn=_fake_post,
        clock=lambda: now[0],
    )
    assert notifier.notify("db_down", "Connection failed with password=mysecret") is True
    # Within cooldown -> suppressed
    assert notifier.notify("db_down", "Still down") is False
    # After cooldown -> fires again
    now[0] += 61.0
    assert notifier.notify("db_down", "Still down") is True

    assert len(sent) == 2
    assert "mysecret" not in str(sent[0][1]["message"])


def test_rate_limiting_on_reports_and_admin_login_attempts() -> None:
    client, _sf = _make_client(
        settings=Settings(
            base_url="https://rcpt.example",
            admin_token="prod-secret-token-123456",
            rate_limit_report_requests=2,
            rate_limit_admin_requests=2,
        )
    )
    created = client.post("/api/links", json={"url": "https://example.com/item"}).json()
    code = created["code"]

    # Reports rate-limited after 2 requests.
    assert client.post(f"/api/links/{code}/report", json={"reason": "spam"}).status_code == 201
    assert client.post(f"/api/links/{code}/report", json={"reason": "scam"}).status_code == 201
    r3 = client.post(f"/api/links/{code}/report", json={"reason": "again"})
    assert r3.status_code == 429
    assert int(r3.headers["retry-after"]) >= 1

    # Admin login attempts rate-limited after 2 attempts.
    assert (
        client.get("/api/admin/reports", headers={"Authorization": "Bearer wrong1"}).status_code
        == 401
    )
    assert (
        client.get("/api/admin/reports", headers={"Authorization": "Bearer wrong2"}).status_code
        == 401
    )
    adm3 = client.get("/api/admin/reports", headers={"Authorization": "Bearer wrong3"})
    assert adm3.status_code == 429
    assert int(adm3.headers["retry-after"]) >= 1


def test_working_admin_is_not_limited_but_guessing_is() -> None:
    client, _sf = _make_client(
        settings=Settings(admin_token="prod-secret-token-123456", rate_limit_admin_requests=2)
    )
    good = {"Authorization": "Bearer prod-secret-token-123456"}
    for _ in range(10):
        assert client.get("/api/admin/reports", headers=good).status_code == 200
    for _ in range(2):
        assert client.get("/api/admin/reports", headers={}).status_code == 401
    # Once the limit is used up, even the right token waits, so guessing cannot be told apart.
    assert client.get("/api/admin/reports", headers=good).status_code == 429


def test_admin_metrics_and_public_info_endpoints() -> None:
    client, sf = _make_client()

    # Public info exposes configured removal contact & bot URL
    info = client.get("/api/info")
    assert info.status_code == 200
    assert info.json()["removal_contact_email"] == "abuse@rcpt.example"
    assert info.json()["bot_contact_url"] == "https://rcpt.example/privacy"

    # Metrics requires admin auth
    assert client.get("/api/admin/metrics").status_code == 401

    created = client.post("/api/links", json={"url": "https://example.com/m"}).json()
    code = created["code"]
    client.post(f"/api/links/{code}/report", json={"reason": "test report"})

    with sf() as db:
        link = db.query(Link).filter(Link.code == code).one()
        db.add(
            Job(
                type="recheck",
                link_id=link.id,
                status="running",
                locked_at=datetime.now(UTC) - timedelta(minutes=10),
            )
        )
        db.add(Job(type="recheck", link_id=link.id, status="failed"))
        db.commit()

    metrics_resp = client.get(
        "/api/admin/metrics",
        headers={"Authorization": "Bearer prod-secret-token-123456"},
    )
    assert metrics_resp.status_code == 200
    data = metrics_resp.json()
    assert data["jobs_pending"] == 1
    assert data["jobs_running"] == 1
    assert data["stale_running_jobs"] == 1
    assert data["jobs_failed"] == 1
    assert data["links_total"] == 1
    assert data["open_reports"] == 1


@pytest.mark.parametrize(
    ("url", "expected_level"),
    [
        ("https://paypal.com.evil.example/login", "high"),
        ("https://apple-verify-security.example/check", "high"),
        ("https://hdfcbank-kyc-update.example/form", "high"),
        ("https://pineapple.com/store", "low"),
        ("https://amazon.de/dp/B001", "low"),
        ("https://google.fr/search", "low"),
    ],
)
def test_create_url_risk_brand_subdomain_and_lure_words(url: str, expected_level: str) -> None:
    client, _ = _make_client()
    code = client.post("/api/links", json={"url": url}).json()["code"]
    preview = client.get(f"/api/links/{code}").json()
    assert preview["risk"]["level"] == expected_level


def test_ready_endpoint_returns_200_and_503_when_draining() -> None:
    client, _ = _make_client()
    assert client.get("/ready").status_code == 200
    assert client.get("/ready").json()["status"] == "ready"
    client.app.state.draining = True  # type: ignore[union-attr]
    draining = client.get("/ready")
    assert draining.status_code == 503
    assert draining.json()["status"] == "draining"
