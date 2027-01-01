"""Watch a link: per-link Atom feed and confirm-by-email / one-click unsubscribe alerts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import re
import secrets
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import parse_qs
from xml.sax.saxutils import escape as xml_escape

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_db
from app.links import load_link_or_404
from app.mailer import Mailer
from app.models import Change, Link, LinkWatcher, Snapshot
from app.notice import KIND_LABELS, cap_excerpt_pair
from app.pages import PRIVATE_PAGE_HEADERS, _page, message_page
from app.rate_limit import get_client_ip
from app.receipt_theme import read_theme_cookie
from app.throttle import Limit, client_subject, reserve_attempt

_EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")
_WATCH_ACCEPTED_MESSAGE = (
    "If this address is not already watching this link, we sent a confirmation email."
)


class WatchRequest(BaseModel):
    email: str


class WatchResponse(BaseModel):
    status: str
    message: str


def hash_watch_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _stable_unsubscribe_token(cfg: Settings, link_id: int, email: str) -> str:
    """Deterministic unguessable unsubscribe token per (link, email) so old links never break."""
    key = (cfg.admin_token or cfg.database_url).encode("utf-8")
    digest = hmac.new(key, f"watch-unsub:{link_id}:{email}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if not email or len(email) > 254 or not _EMAIL_RE.match(email):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Please enter a valid email address.",
        )
    return email


def _require_public_watchable_link(db: Session, code: str) -> Link:
    link = load_link_or_404(db, code)
    if link.status in {"deleted", "blocked"} or link.disabled_at is not None:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This link is no longer available.",
        )
    if link.gate_type is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Feeds and watches are unavailable for gated links.",
        )
    return link


def _iso_utc(dt: datetime | None) -> str:
    val = dt or datetime.now(UTC)
    if val.tzinfo is None:
        val = val.replace(tzinfo=UTC)
    return val.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _extract_post_token(request: Request, query_token: str | None) -> str:
    """Read token from query string (RFC 8058 one-click POST) or form body."""
    if query_token and 16 <= len(query_token.strip()) <= 128:
        return query_token.strip()
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    parsed = parse_qs(raw_body, keep_blank_values=False)
    form_tok = (parsed.get("token") or [""])[0].strip()
    if 16 <= len(form_tok) <= 128:
        return form_tok
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail="Missing or invalid token.",
    )


def _action_confirm_page(
    *,
    title: str,
    description: str,
    action_url: str,
    token: str,
    button_label: str,
    theme: str | None,
) -> HTMLResponse:
    safe_token = html.escape(token, quote=True)
    safe_action = html.escape(action_url, quote=True)
    safe_desc = html.escape(description, quote=True)
    safe_btn = html.escape(button_label, quote=True)
    body = (
        f"<p>{safe_desc}</p>"
        f'<form method="post" action="{safe_action}">'
        f'<input type="hidden" name="token" value="{safe_token}" />'
        f'<button type="submit" class="btn-primary">{safe_btn}</button>'
        "</form>"
    )
    return HTMLResponse(
        _page(title, body, theme=theme),
        status_code=status.HTTP_200_OK,
        headers=PRIVATE_PAGE_HEADERS,
    )


def render_atom_feed(
    *,
    base_url: str,
    web_base_url: str,
    link: Link,
    changes: list[tuple[Change, Snapshot | None, Snapshot | None]],
) -> str:
    base = base_url.rstrip("/")
    web_base = web_base_url.rstrip("/")
    feed_url = f"{base}/api/links/{link.code}/feed.atom"
    receipt_url = f"{web_base}/{link.code}+"
    updated = _iso_utc(
        changes[0][2].fetched_at if changes and changes[0][2] else link.created_at
    )

    entries: list[str] = []
    for ch, s_from, s_to in changes[:50]:
        label = KIND_LABELS.get(ch.kind, ch.kind.title())
        b_ex, a_ex = cap_excerpt_pair(ch.before_excerpt, ch.after_excerpt)
        from_ts = _iso_utc(s_from.fetched_at if s_from else link.created_at)
        to_ts = _iso_utc(s_to.fetched_at if s_to else link.created_at)
        parts: list[str] = [f"{label} (importance: {ch.importance})"]
        if b_ex:
            parts.append(f"We saw on {from_ts}: {b_ex}")
        if a_ex:
            parts.append(f"We saw on {to_ts}: {a_ex}")
        else:
            parts.append(f"Removed by {to_ts}.")
        summary = "\n".join(parts)
        entries.append(
            "  <entry>\n"
            f"    <id>{xml_escape(f'{receipt_url}#change-{ch.id}')}</id>\n"
            f"    <title>{xml_escape(f'{label} on /{link.code}')}</title>\n"
            f'    <link href="{xml_escape(receipt_url)}" />\n'
            f"    <updated>{to_ts}</updated>\n"
            f'    <summary type="text">{xml_escape(summary)}</summary>\n'
            "  </entry>"
        )

    entries_xml = "\n".join(entries)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom">\n'
        f"  <id>{xml_escape(feed_url)}</id>\n"
        f"  <title>{xml_escape(f'ShortTrace changes for /{link.code}')}</title>\n"
        f'  <link href="{xml_escape(feed_url)}" rel="self" type="application/atom+xml" />\n'
        f'  <link href="{xml_escape(receipt_url)}" rel="alternate" type="text/html" />\n'
        f"  <updated>{updated}</updated>\n"
        "  <author><name>ShortTrace</name></author>\n"
        f"{entries_xml}\n"
        "</feed>\n"
    )


def mount_watch_routes(app: FastAPI, cfg: Settings, mailer: Mailer) -> None:
    @app.get("/api/links/{code}/feed.atom", tags=["watch"])
    def link_atom_feed(code: str, db: Annotated[Session, Depends(get_db)]) -> Response:
        link = _require_public_watchable_link(db, code)
        rows = (
            db.execute(
                select(Change)
                .where(
                    Change.link_id == link.id,
                    Change.confirmed.is_(True),
                    Change.dismissed.is_(False),
                )
                .order_by(Change.id.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        snap_ids = {r.from_snapshot for r in rows} | {r.to_snapshot for r in rows}
        snaps = (
            {
                s.id: s
                for s in db.execute(select(Snapshot).where(Snapshot.id.in_(snap_ids)))
                .scalars()
                .all()
            }
            if snap_ids
            else {}
        )
        pairs = [(r, snaps.get(r.from_snapshot), snaps.get(r.to_snapshot)) for r in rows]
        xml_body = render_atom_feed(
            base_url=cfg.base_url,
            web_base_url=cfg.web_base_url,
            link=link,
            changes=pairs,
        )
        return Response(
            content=xml_body,
            media_type="application/atom+xml; charset=utf-8",
            headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"},
        )

    @app.post(
        "/api/links/{code}/watch",
        response_model=WatchResponse,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["watch"],
    )
    def watch_link(
        code: str,
        payload: WatchRequest,
        request: Request,
        background_tasks: BackgroundTasks,
        db: Annotated[Session, Depends(get_db)],
    ) -> WatchResponse:
        email = _normalize_email(payload.email)
        client_ip = get_client_ip(request, cfg.trusted_proxy_list)
        wait = reserve_attempt(
            db,
            [
                Limit("watch", client_subject(client_ip), max_attempts=10, window_seconds=300),
                Limit(
                    "watch_rcpt",
                    hash_watch_token(email),
                    max_attempts=3,
                    window_seconds=3600,
                ),
            ],
        )
        if wait is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many watch requests. Try again later.",
                headers={"Retry-After": str(wait)},
            )

        link = _require_public_watchable_link(db, code)

        if not mailer.enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Email alerts are not configured on this server. Use the Atom feed instead.",
            )

        existing = db.execute(
            select(LinkWatcher).where(
                LinkWatcher.link_id == link.id,
                LinkWatcher.email == email,
            )
        ).scalar_one_or_none()

        # Already confirmed: never unconfirm, never rotate unsubscribe token, never re-email,
        # and return the exact same response as a new subscription.
        if existing is not None and existing.confirmed and existing.unsubscribed_at is None:
            return WatchResponse(status="accepted", message=_WATCH_ACCEPTED_MESSAGE)

        confirm_token = secrets.token_urlsafe(32)
        confirm_hash = hash_watch_token(confirm_token)
        unsub_token = _stable_unsubscribe_token(cfg, link.id, email)
        unsub_hash = hash_watch_token(unsub_token)

        if existing is None:
            db.add(
                LinkWatcher(
                    link_id=link.id,
                    email=email,
                    confirm_token_hash=confirm_hash,
                    unsubscribe_token_hash=unsub_hash,
                    confirmed=False,
                    unsubscribed_at=None,
                )
            )
        else:
            existing.confirm_token_hash = confirm_hash
            # Preserve existing unsubscribe_token_hash so earlier unsubscribe links never break.
            if not existing.unsubscribe_token_hash:
                existing.unsubscribe_token_hash = unsub_hash
            existing.confirmed = False
            existing.unsubscribed_at = None
        db.commit()

        base = cfg.base_url.rstrip("/")
        web_base = cfg.web_base_url.rstrip("/")
        confirm_url = f"{base}/api/watch/confirm?token={confirm_token}"
        unsub_url = f"{base}/api/watch/unsubscribe?token={unsub_token}"
        subject = f"Confirm alerts for ShortTrace /{link.code}"
        body = (
            f"Someone asked to watch ShortTrace link /{link.code} ({web_base}/{link.code}+) "
            "for confirmed page changes.\n\n"
            f"Confirm your subscription:\n{confirm_url}\n\n"
            f"One-click unsubscribe at any time:\n{unsub_url}\n\n"
            "If you did not ask for this, ignore this email.\n"
        )
        headers = {
            "List-Unsubscribe": f"<{unsub_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        }
        background_tasks.add_task(mailer.send, email, subject, body, headers=headers)
        return WatchResponse(status="accepted", message=_WATCH_ACCEPTED_MESSAGE)

    @app.get("/api/watch/confirm", tags=["watch"])
    def confirm_watch_page(
        request: Request,
        token: Annotated[str, Query(min_length=16, max_length=128)],
    ) -> HTMLResponse:
        return _action_confirm_page(
            title="Confirm email alerts",
            description="Press the button below to confirm email alerts for this ShortTrace link.",
            action_url="/api/watch/confirm",
            token=token.strip(),
            button_label="Confirm alerts",
            theme=read_theme_cookie(request),
        )

    @app.post("/api/watch/confirm", tags=["watch"])
    async def confirm_watch(
        request: Request,
        db: Annotated[Session, Depends(get_db)],
        token: Annotated[str | None, Query(min_length=16, max_length=128)] = None,
    ) -> HTMLResponse:
        theme = read_theme_cookie(request)
        raw_token = await _extract_post_token(request, token)
        digest = hash_watch_token(raw_token)
        watcher = db.execute(
            select(LinkWatcher).where(LinkWatcher.confirm_token_hash == digest)
        ).scalar_one_or_none()
        if watcher is None:
            return message_page(
                "Confirmation link invalid",
                "This confirmation link has already been used or is invalid.",
                status_code=status.HTTP_404_NOT_FOUND,
                theme=theme,
            )

        watcher.confirmed = True
        watcher.confirm_token_hash = None
        watcher.unsubscribed_at = None
        link = db.execute(select(Link).where(Link.id == watcher.link_id)).scalar_one_or_none()
        db.commit()
        preview_url = (
            f"{cfg.web_base_url.rstrip('/')}/{link.code}+" if link is not None else None
        )
        return message_page(
            "Alerts confirmed",
            "You will receive an email when ShortTrace confirms a meaningful change on this link.",
            status_code=status.HTTP_200_OK,
            preview_url=preview_url,
            theme=theme,
        )

    @app.get("/api/watch/unsubscribe", tags=["watch"])
    def unsubscribe_watch_page(
        request: Request,
        token: Annotated[str, Query(min_length=16, max_length=128)],
    ) -> HTMLResponse:
        return _action_confirm_page(
            title="Unsubscribe from alerts",
            description="Press the button below to stop receiving email alerts for this link.",
            action_url="/api/watch/unsubscribe",
            token=token.strip(),
            button_label="Unsubscribe",
            theme=read_theme_cookie(request),
        )

    @app.post("/api/watch/unsubscribe", tags=["watch"])
    async def unsubscribe_watch(
        request: Request,
        db: Annotated[Session, Depends(get_db)],
        token: Annotated[str | None, Query(min_length=16, max_length=128)] = None,
    ) -> HTMLResponse:
        theme = read_theme_cookie(request)
        raw_token = await _extract_post_token(request, token)
        digest = hash_watch_token(raw_token)
        watcher = db.execute(
            select(LinkWatcher).where(LinkWatcher.unsubscribe_token_hash == digest)
        ).scalar_one_or_none()
        if watcher is None:
            return message_page(
                "Unsubscribe link invalid",
                "This unsubscribe link is not valid.",
                status_code=status.HTTP_404_NOT_FOUND,
                theme=theme,
            )

        watcher.unsubscribed_at = datetime.now(UTC)
        watcher.confirmed = False
        watcher.confirm_token_hash = None
        db.commit()
        return message_page(
            "Unsubscribed",
            "You have been unsubscribed and will receive no more alerts for this link.",
            status_code=status.HTTP_200_OK,
            theme=theme,
        )
