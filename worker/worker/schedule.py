"""Check schedule, 15-minute batch alignment, and dead-link timing rules for ShortTrace."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

CONFIRMATION_DELAY = timedelta(minutes=10)
BATCH_WINDOW_SECONDS = 15 * 60  # 15-minute synchronized batch windows (:00, :15, :30, :45 UTC)
DEAD_FAILURE_COUNT = 3
DEAD_FAILURE_WINDOW = timedelta(hours=24)


def align_to_batch_window(
    dt: datetime,
    *,
    window_seconds: int = BATCH_WINDOW_SECONDS,
) -> datetime:
    """Round ``dt`` UP (ceiling) to the next synchronized UTC batch boundary.

    If ``dt`` is already on an exact boundary, returns it unchanged.
    Grouping scheduled checks into 15-minute windows lets serverless databases (Neon)
    auto-suspend between batches.
    """
    utc_dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    epoch = int(utc_dt.timestamp())
    has_subsecond = utc_dt.microsecond > 0
    rem = epoch % window_seconds
    if rem == 0 and not has_subsecond:
        return utc_dt.replace(microsecond=0)
    aligned_epoch = epoch - rem + window_seconds
    return datetime.fromtimestamp(aligned_epoch, tz=UTC)


def next_batch_boundary(
    now: datetime,
    *,
    interval_minutes: int = 15,
) -> datetime:
    """Return the next strict UTC batch boundary strictly after ``now``."""
    window_seconds = max(60, interval_minutes * 60)
    utc_now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    epoch = int(utc_now.timestamp())
    aligned_epoch = (epoch // window_seconds + 1) * window_seconds
    return datetime.fromtimestamp(aligned_epoch, tz=UTC)


def compute_confirmation_run_at(detected_at: datetime) -> datetime:
    """Schedule change confirmation at the next 15-minute batch boundary at least 10m later."""
    return align_to_batch_window(detected_at + CONFIRMATION_DELAY)


def compute_next_check_at(created_at: datetime, now: datetime) -> datetime:
    """Return the next scheduled check timestamp per the spec, aligned to 15-minute batches:
    1 hour, 6 hours, 24 hours, then daily for 30 days, then weekly.
    """
    elapsed = now - created_at
    if elapsed < timedelta(hours=1):
        raw = created_at + timedelta(hours=1)
    elif elapsed < timedelta(hours=6):
        raw = created_at + timedelta(hours=6)
    elif elapsed < timedelta(hours=24):
        raw = created_at + timedelta(hours=24)
    elif elapsed < timedelta(days=30):
        raw = now + timedelta(hours=24)
    else:
        raw = now + timedelta(days=7)
    return align_to_batch_window(raw)


def should_mark_dead(
    consecutive_failures: int,
    first_failure_at: datetime | None,
    now: datetime,
) -> bool:
    """Mark a link dead only after 3 failures spread over at least 24 hours."""
    if consecutive_failures < DEAD_FAILURE_COUNT or first_failure_at is None:
        return False
    return (now - first_failure_at) >= DEAD_FAILURE_WINDOW
