"""Tests for /live (zero DB touches) vs /ready (deploy check) and healthcheck config."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import get_db
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_live_endpoint_never_touches_database_and_respects_draining() -> None:
    db_calls = 0

    def _forbid_db():
        nonlocal db_calls
        db_calls += 1
        raise AssertionError("/live must never open a database session")

    cfg = Settings(base_url="https://st.example", web_base_url="https://st.example")
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = _forbid_db
    client = TestClient(app)

    for _ in range(5):
        resp = client.get("/live")
        assert resp.status_code == 200
        assert resp.json() == {"status": "live", "service": "api"}

    assert db_calls == 0

    app.state.draining = True
    draining_resp = client.get("/live")
    assert draining_resp.status_code == 503
    assert draining_resp.json()["status"] == "draining"
    assert db_calls == 0


def test_prod_compose_and_caddy_use_live_for_healthchecks() -> None:
    prod_compose = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "http://127.0.0.1:8000/live" in prod_compose
    assert "http://127.0.0.1:8000/ready" not in prod_compose

    caddyfile = (REPO_ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "health_uri /live" in caddyfile
    assert "health_uri /ready" not in caddyfile
