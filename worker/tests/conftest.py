import pytest


@pytest.fixture(autouse=True)
def _ignore_ambient_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never touch a Redis that happens to be configured on the developer's machine."""
    monkeypatch.setenv("REDIS_URL", "")
