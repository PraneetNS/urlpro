"""Worker-side email alert dispatch for confirmed link watchers.

Deduplicated via PostgreSQL UNIQUE(watcher_id, change_id) on watcher_deliveries so
running multiple worker replicas never sends duplicate emails. A failed email gives its claim
back, and the next check of the link sends it, for up to a week.
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import smtplib
import ssl
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from sqlalchemy import text
from sqlalchemy.engine import Engine, RowMapping

logger = logging.getLogger("receipts.worker.watch_alerts")

RETRY_WINDOW = timedelta(days=7)
# Python scrambles headers that do not fit on a line, and mail apps then ignore a long
# List-Unsubscribe address. 998 is the limit in the standard.
MAIL_POLICY = policy.default.clone(max_line_length=998)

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

    msg = EmailMessage(policy=MAIL_POLICY)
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


def _claim_changes(
    engine: Engine, *, watcher_id: int, link_id: int, change_ids: list[int], now: datetime
) -> tuple[list[RowMapping], str]:
    """Claim the changes this watcher has not been told about, and get their unsubscribe token."""
    with engine.begin() as conn:
        watcher = (
            conn.execute(
                text(
                    """
                    SELECT unsubscribe_token FROM link_watchers
                    WHERE id = :wid AND confirmed = TRUE AND unsubscribed_at IS NULL
                    FOR UPDATE
                    """
                ),
                {"wid": watcher_id},
            )
            .mappings()
            .first()
        )
        if watcher is None:
            return [], ""
        token = watcher["unsubscribe_token"]
        if not token:
            token = secrets.token_urlsafe(32)
            conn.execute(
                text(
                    "UPDATE link_watchers SET unsubscribe_token = :token, "
                    "unsubscribe_token_hash = :hash WHERE id = :wid"
                ),
                {
                    "token": token,
                    "hash": hashlib.sha256(token.encode()).hexdigest(),
                    "wid": watcher_id,
                },
            )
        claimed = (
            conn.execute(
                text(
                    """
                    WITH claimed AS (
                        INSERT INTO watcher_deliveries (watcher_id, change_id, sent_at)
                        SELECT w.id, c.id, :now
                        FROM link_watchers w
                        JOIN changes c ON c.link_id = w.link_id
                        JOIN snapshots s ON s.id = c.to_snapshot
                        WHERE w.id = :wid AND c.confirmed = TRUE AND c.dismissed = FALSE
                          AND c.link_id = :link_id
                          AND (c.id = ANY(:ids) OR (
                              s.fetched_at >= w.created_at AND s.fetched_at >= :since))
                        ON CONFLICT (watcher_id, change_id) DO NOTHING
                        RETURNING change_id
                    )
                    SELECT c.id, c.kind, c.before_excerpt, c.after_excerpt
                    FROM changes c JOIN claimed ON claimed.change_id = c.id
                    ORDER BY c.id
                    """
                ),
                {
                    "wid": watcher_id,
                    "link_id": link_id,
                    "ids": change_ids,
                    "now": now,
                    "since": now - RETRY_WINDOW,
                },
            )
            .mappings()
            .all()
        )
        return list(claimed), str(token)


def _release_claims(engine: Engine, *, watcher_id: int, change_ids: list[int]) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM watcher_deliveries WHERE watcher_id = :wid AND change_id = ANY(:ids)"
            ),
            {"wid": watcher_id, "ids": change_ids},
        )


def _alert_body(code: str, changes: list[RowMapping], receipt_url: str, unsub_url: str) -> str:
    lines = [
        f"ShortTrace confirmed {len(changes)} change(s) on /{code}.",
        f"View the full receipt: {receipt_url}",
        "",
    ]
    for change in changes[:5]:
        lines.append(f"- [{str(change['kind']).upper()}]")
        if change["before_excerpt"]:
            lines.append(f"  Before: {change['before_excerpt']}")
        if change["after_excerpt"]:
            lines.append(f"  After:  {change['after_excerpt']}")
    lines += ["", f"Stop these emails: {unsub_url}"]
    return "\n".join(lines)


def dispatch_watcher_alerts(
    engine: Engine,
    *,
    link_id: int,
    confirmed_change_ids: list[int],
    send_fn: EmailSendFn | None = None,
    on_failure: Callable[[str], None] | None = None,
    now: datetime | None = None,
) -> int:
    """Email watchers about confirmed changes they have not been told about yet.

    Includes recent changes whose email failed earlier, so calling this again is the retry.
    Returns the number of emails sent. Safe across concurrent worker replicas.
    """
    if send_fn is None and not os.environ.get("SMTP_HOST", "").strip():
        return 0

    current = now or datetime.now(UTC)
    sender = send_fn or _default_smtp_send
    web_base = os.environ.get("WEB_BASE_URL", "http://localhost:5173").rstrip("/")
    api_base = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT w.id, w.email, l.code, d.hostname
                FROM link_watchers w JOIN links l ON l.id = w.link_id
                LEFT JOIN domains d ON d.id = l.domain_id
                WHERE w.link_id = :id AND w.confirmed = TRUE AND w.unsubscribed_at IS NULL
                  AND l.status = 'active' AND l.gate_type IS NULL AND l.disabled_at IS NULL
                ORDER BY w.id
                """
            ),
            {"id": link_id},
        ).all()

    sent_count = 0
    for watcher_id, email, code, hostname in rows:
        changes, token = _claim_changes(
            engine,
            watcher_id=watcher_id,
            link_id=link_id,
            change_ids=confirmed_change_ids,
            now=current,
        )
        if not changes:
            continue
        receipt_url = f"{web_base}/{code}+" + (f"?domain={hostname}" if hostname else "")
        unsub_url = f"{api_base}/api/watch/unsubscribe?token={token}"
        try:
            sender(
                email,
                f"ShortTrace: page changed on /{code}",
                _alert_body(code, changes, receipt_url, unsub_url),
                {
                    "List-Unsubscribe": f"<{unsub_url}>",
                    "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                },
            )
            sent_count += 1
        except (smtplib.SMTPRecipientsRefused, ValueError) as exc:
            # A bad address stays bad, so the claim is kept and nothing is retried.
            logger.warning("A watch alert was refused: %s", type(exc).__name__)
        except Exception as exc:
            _release_claims(
                engine, watcher_id=watcher_id, change_ids=[int(c["id"]) for c in changes]
            )
            logger.error("Watch alert for link %s failed: %s", link_id, type(exc).__name__)
            if on_failure is not None:
                on_failure(
                    f"Change alerts cannot be emailed ({type(exc).__name__}). Check SMTP settings."
                )
            # The mail server is the problem, not this address. The rest wait for the next try.
            break
    return sent_count
