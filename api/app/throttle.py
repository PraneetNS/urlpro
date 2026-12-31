"""Request and guessing limits stored in PostgreSQL, so every API process shares one count."""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
import time
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

_RETENTION_SECONDS = 24 * 60 * 60

_RESERVE_SQL = text(
    """
    INSERT INTO attempt_counters (key, window_start, attempts)
    VALUES (:key, :now, :cost)
    ON CONFLICT (key) DO UPDATE SET
        attempts = CASE WHEN attempt_counters.window_start <= :cutoff
                        THEN :cost ELSE attempt_counters.attempts + :cost END,
        window_start = CASE WHEN attempt_counters.window_start <= :cutoff
                            THEN :now ELSE attempt_counters.window_start END
    RETURNING attempts, window_start
    """
)


@dataclass(frozen=True)
class Limit:
    scope: str
    subject: str
    max_attempts: int
    window_seconds: int

    def __post_init__(self) -> None:
        # The key column holds 80 characters, 64 of them the hash. SQLite would not complain.
        if len(self.scope) > 15:
            raise ValueError(f"Limit scope {self.scope!r} is longer than 15 characters.")

    @property
    def key(self) -> str:
        digest = hashlib.sha256(self.subject.encode("utf-8")).hexdigest()
        return f"{self.scope}:{digest}"


def client_subject(client_ip: str) -> str:
    """Group IPv6 clients by /64, since one visitor usually controls a whole /64."""
    try:
        addr = ipaddress.ip_address(client_ip)
    except ValueError:
        return client_ip
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network((addr, 64), strict=False))
    return str(addr)


def reserve_attempt(db: Session, limits: list[Limit], *, cost: int = 1) -> int | None:
    """Count one attempt before it is checked, so parallel guesses cannot slip through.

    Commits immediately. Returns None when allowed, else the seconds to wait. Limits are
    tried in order and a refused attempt does not count against the later ones.
    """
    now = int(time.time())
    if secrets.randbelow(100) == 0:
        db.execute(
            text("DELETE FROM attempt_counters WHERE window_start < :cutoff"),
            {"cutoff": now - _RETENTION_SECONDS},
        )
        db.commit()
    for limit in limits:
        row = db.execute(
            _RESERVE_SQL,
            {
                "key": limit.key,
                "now": now,
                "cutoff": now - limit.window_seconds,
                "cost": cost,
            },
        ).one()
        db.commit()
        if row.attempts > limit.max_attempts:
            return max(1, int(row.window_start) + limit.window_seconds - now)
    return None


def refund_attempt(db: Session, limits: list[Limit]) -> None:
    """Give back an attempt that turned out to be correct, so normal use is never throttled."""
    for limit in limits:
        db.execute(
            text(
                "UPDATE attempt_counters SET attempts = attempts - 1 "
                "WHERE key = :key AND attempts > 0"
            ),
            {"key": limit.key},
        )
        db.commit()
