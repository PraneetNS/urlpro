"""Notice when database backups stop, or stop leaving the server."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

GRACE = timedelta(hours=2)
OFFSITE_MARKER = ".offsite-ok"


def _age(path: Path, now: datetime) -> timedelta:
    return now - datetime.fromtimestamp(path.stat().st_mtime, UTC)


def find_backup_problem(
    folder: str, *, interval_hours: int, offsite: bool, now: datetime | None = None
) -> str | None:
    """Describe what is wrong with the backups, or return None if they are current."""
    current = now or datetime.now(UTC)
    allowed = timedelta(hours=interval_hours) + GRACE
    root = Path(folder)
    try:
        ages = [_age(path, current) for path in root.glob("receipts_*.dump*")]
        if not ages:
            return "There is no database backup."
        if min(ages) > allowed:
            return f"The newest database backup is {min(ages) // timedelta(hours=1)} hours old."
        if offsite:
            marker = root / OFFSITE_MARKER
            if not marker.exists():
                return "Backups have never been copied off the server."
            if _age(marker, current) > GRACE:
                hours = _age(marker, current) // timedelta(hours=1)
                return f"Backups were last copied off the server {hours} hours ago."
    except OSError as exc:
        return f"The backup folder cannot be read: {exc}"
    return None
