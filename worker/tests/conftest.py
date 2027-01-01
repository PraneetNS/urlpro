"""Pytest fixtures and Neon guard: worker tests must NEVER touch a production Neon database."""

from __future__ import annotations

import os

import pytest


def pytest_configure(config: pytest.Config) -> None:
    for var in ("DATABASE_URL", "DIRECT_DATABASE_URL"):
        val = os.environ.get(var, "").lower()
        if "neon.tech" in val:
            raise pytest.UsageError(
                f"Refusing to run worker tests against Neon ({var} points to neon.tech). "
                "Keep local and CI databases separate from Neon."
            )


@pytest.fixture(autouse=True)
def _ignore_ambient_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never touch a Redis that happens to be configured on the developer's machine."""
    monkeypatch.setenv("REDIS_URL", "")
