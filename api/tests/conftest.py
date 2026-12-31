import pytest

from tests.support import Env


@pytest.fixture(autouse=True)
def _cheap_password_hashing(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    """Password hashing is slow by design. Tests keep the real algorithm at a low cost."""
    if "real_password_cost" not in request.keywords:
        monkeypatch.setattr("app.security._SCRYPT_N", 2)
        monkeypatch.setattr("app.security._SCRYPT_P", 1)


@pytest.fixture
def env() -> Env:
    return Env()
