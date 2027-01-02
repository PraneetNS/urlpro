import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from worker.alerts import AlertNotifier
from worker.backups import OFFSITE_MARKER, find_backup_problem

NOW = datetime(2027, 1, 10, tzinfo=UTC)


def _file(folder: Path, name: str, hours_old: float) -> None:
    path = folder / name
    path.write_bytes(b"x")
    stamp = (NOW - timedelta(hours=hours_old)).timestamp()
    os.utime(path, (stamp, stamp))


def _problem(folder: Path, *, offsite: bool = False) -> str | None:
    return find_backup_problem(str(folder), interval_hours=24, offsite=offsite, now=NOW)


def test_current_backups_are_fine(tmp_path: Path) -> None:
    _file(tmp_path, "receipts_old.dump", 200)
    _file(tmp_path, "receipts_new.dump", 25)
    _file(tmp_path, OFFSITE_MARKER, 1)
    assert _problem(tmp_path) is None
    assert _problem(tmp_path, offsite=True) is None


def test_encrypted_backups_count(tmp_path: Path) -> None:
    _file(tmp_path, "receipts_new.dump.enc", 2)
    assert _problem(tmp_path) is None


def test_missing_and_stale_backups_are_reported(tmp_path: Path) -> None:
    # An unfinished dump is not a backup.
    _file(tmp_path, ".partial", 0)
    assert "no database backup" in _problem(tmp_path)
    _file(tmp_path, "receipts_a.dump", 30)
    assert "30 hours old" in _problem(tmp_path)
    assert "no database backup" in _problem(tmp_path / "missing")


def test_off_server_copies_are_checked_only_when_turned_on(tmp_path: Path) -> None:
    _file(tmp_path, "receipts_a.dump", 1)
    assert _problem(tmp_path) is None
    assert "never been copied" in _problem(tmp_path, offsite=True)
    _file(tmp_path, OFFSITE_MARKER, 5)
    assert "5 hours ago" in _problem(tmp_path, offsite=True)


@pytest.mark.parametrize(
    ("url", "field"),
    [
        ("https://hooks.slack.com/services/T/B/x", "text"),
        ("https://discord.com/api/webhooks/1/x", "content"),
        ("https://ntfy.example/topic", "message"),
    ],
)
def test_alerts_use_the_field_each_service_reads(url: str, field: str) -> None:
    sent: list[bytes] = []
    notifier = AlertNotifier(url, post_fn=lambda _url, body: sent.append(body))
    assert notifier.notify("backup_problem", "There is no database backup.")
    payload = json.loads(sent[0])
    assert "There is no database backup." in payload[field]
    if field != "message":
        assert list(payload) == [field]
