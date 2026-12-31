"""Check schedule and dead-link timing rules for ShortTrace."""

from __future__ import annotations

from datetime import datetime, timedelta

CONFIRMATION_DELAY = timedelta(minutes=10)
DEAD_FAILURE_COUNT = 3
DEAD_FAILURE_WINDOW = timedelta(hours=24)


def compute_next_check_at(created_at: datetime, now: datetime) -> datetime:
    """Return the next scheduled check timestamp per the spec:
    1 hour, 6 hours, 24 hours, then daily for 30 days, then weekly.
    """
    elapsed = now - created_at
    if elapsed < timedelta(hours=1):
        return created_at + timedelta(hours=1)
    if elapsed < timedelta(hours=6):
        return created_at + timedelta(hours=6)
    if elapsed < timedelta(hours=24):
        return created_at + timedelta(hours=24)
    if elapsed < timedelta(days=30):
        return now + timedelta(hours=24)
    return now + timedelta(days=7)


def should_mark_dead(
    consecutive_failures: int,
    first_failure_at: datetime | None,
    now: datetime,
) -> bool:
    """Mark a link dead only after 3 failures spread over at least 24 hours."""
    if consecutive_failures < DEAD_FAILURE_COUNT or first_failure_at is None:
        return False
    return (now - first_failure_at) >= DEAD_FAILURE_WINDOW
