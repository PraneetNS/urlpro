"""Database engine builder for worker processes (Neon / PgBouncer transaction-pooler safe)."""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine


def create_worker_engine(url: str) -> Engine:
    """Create a small, transaction-pooler-safe SQLAlchemy engine for workers."""
    kwargs: dict[str, object] = {"pool_pre_ping": True}
    if url.startswith("postgresql"):
        kwargs.update(
            {
                "pool_size": 2,
                "max_overflow": 2,
                "pool_timeout": 10,
                "pool_recycle": 300,
                "connect_args": {
                    "connect_timeout": 5,
                    "prepare_threshold": None,
                },
            }
        )
    return create_engine(url, **kwargs)
