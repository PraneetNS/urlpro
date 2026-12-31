from collections.abc import Generator

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.db import get_db
from app.main import create_app


class _HealthySession:
    def execute(self, _stmt: object) -> int:
        return 1


class _BrokenSession:
    def execute(self, _stmt: object) -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))


def test_health_ok() -> None:
    app = create_app()

    def _override_db() -> Generator[_HealthySession, None, None]:
        yield _HealthySession()

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)

    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "api", "database": "ok"}


def test_health_degraded_when_db_unavailable() -> None:
    app = create_app()

    def _override_db() -> Generator[_BrokenSession, None, None]:
        yield _BrokenSession()

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app)

    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "service": "api", "database": "error"}
