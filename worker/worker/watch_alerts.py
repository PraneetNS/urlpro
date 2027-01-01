"""Worker-side email alert dispatch for confirmed link watchers.

Deduplicated via PostgreSQL UNIQUE(watcher_id, change_id) on watcher_deliveries so
running multiple worker replicas never sends duplicate emails.
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from sqlalchemy import text
from sqlalchemy.engine import Engine

logger = logging.getLogger("receipts.worker.watch_alerts")

EmailSendFn = Callable[[str, str, str, dict[str, str]], None]


def _default_smtp_send(to: str, subject: str, body: str, headers: dict[str, str]) -> None:
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        return
    port = int(os.environ.get("SMTP_PORT", "587"))
    security = os.environ.get("SMTP_SECURITY", "starttls").strip().lower()
    username = os.environ.get("SMTP_USERNAME", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "")
    sender = os.environ.get("SMTP_FROM", "ShortTrace <noreply@example.com>").strip()

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate()
    msg["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2].strip("> ") or "shorttrace")
    msg["Auto-Submitted"] = "auto-generated"
    for k, v in headers.items():
        msg[k] = v
    msg.set_content(body)

    if security == "tls":
        conn: smtplib.SMTP = smtplib.SMTP_SSL(
            host, port, timeout=15, context=ssl.create_default_context()
        )
    else:
        conn = smtplib.SMTP(host, port, timeout=15)
    with conn:
        if security == "starttls":
            conn.starttls(context=ssl.create_default_context())
        if username:
            conn.login(username, password)
        conn.send_message(msg, to_addrs=[to])


def dispatch_watcher_alerts(
    engine: Engine,
    *,
    link_id: int,
    confirmed_change_ids: list[int],
    send_fn: EmailSendFn | None = None,
    now: datetime | None = None,
) -> int:
    """Atomically claim and deliver watch emails for newly confirmed changes.

    Returns the number of emails sent. Safe across concurrent worker replicas.
    """
    if not confirmed_change_ids:
        return 0
    if send_fn is None and not os.environ.get("SMTP_HOST", "").strip():
        return 0

    current = now or datetime.now(UTC)
    sender = send_fn or _default_smtp_send
    web_base = os.environ.get("WEB_BASE_URL", "http://localhost:5173").rstrip("/")
    sent_count = 0

    with engine.connect() as conn:
        link_row = (
            conn.execute(
                text(
                    "SELECT code, status, gate_type, disabled_at FROM links WHERE id = :id"
                ),
                {"id": link_id},
            )
            .mappings()
            .first()
        )
        if (
            link_row is None
            or link_row["status"] != "active"
            or link_row["gate_type"] is not None
            or link_row["disabled_at"] is not None
        ):
            return 0

        watchers = (
            conn.execute(
                text(
                    """
                    SELECT id, email
                    FROM link_watchers
                    WHERE link_id = :id
                      AND confirmed = TRUE
                      AND unsubscribed_at IS NULL
                    ORDER BY id ASC
                    """
                ),
                {"id": link_id},
            )
            .mappings()
            .all()
        )
        if not watchers:
            return 0

        changes = (
            conn.execute(
                text(
                    """
                    SELECT id, kind, before_excerpt, after_excerpt
                    FROM changes
                    WHERE id = ANY(:ids) AND confirmed = TRUE AND dismissed = FALSE
                    ORDER BY id ASC
                    """
                ),
                {"ids": confirmed_change_ids},
            )
            .mappings()
            .all()
        )
        if not changes:
            return 0

    code = str(link_row["code"])
    receipt_url = f"{web_base}/{code}+"

    for watcher in watchers:
        watcher_id = int(watcher["id"])
        email = str(watcher["email"])
        claimed_changes = []

        with engine.begin() as conn:
            for ch in changes:
                inserted = conn.execute(
                    text(
                        """
                        INSERT INTO watcher_deliveries (watcher_id, change_id, sent_at)
                        VALUES (:wid, :cid, :ts)
                        ON CONFLICT (watcher_id, change_id) DO NOTHING
                        RETURNING id
                        """
                    ),
                    {"wid": watcher_id, "cid": int(ch["id"]), "ts": current},
                ).scalar_one_or_none()
                if inserted is not None:
                    claimed_changes.append(ch)

        if not claimed_changes:
            continue

        lines = [
            f"ShortTrace confirmed {len(claimed_changes)} change(s) on /{code}.",
            f"View the full receipt: {receipt_url}",
            "",
        ]
        for ch in claimed_changes[:5]:
            lines.append(f"- [{str(ch['kind']).upper()}]")
            if ch["before_excerpt"]:
                lines.append(f"  Before: {ch['before_excerpt']}")
            if ch["after_excerpt"]:
                lines.append(f"  After:  {ch['after_excerpt']}")
        lines.append("")
        lines.append(
            "To stop receiving alerts, use the unsubscribe link from your confirmation email."
        )

        try:
            sender(
                email,
                f"ShortTrace: page changed on /{code}",
                "\n".join(lines),
                {},
            )
            sent_count += 1
        except Exception as exc:
            logger.warning(
                "Failed sending watch alert for link %s: %s", link_id, type(exc).__name__
            )

    return sent_count
