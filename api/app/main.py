import hmac
import io
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

import segno
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel
from shorttrace_fetch import (
    TOTAL_DEADLINE_SECONDS,
    FetchResult,
    Resolver,
    TransportFactory,
    default_resolver,
)
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.accounts import (
    as_utc,
    authorize_owner,
    build_origin_check,
    extract_bearer_token,
    optional_user,
    register_account_routes,
)
from app.alerts import AlertNotifier
from app.analytics import QR_SOURCE, describe_click, wants_preview_card
from app.bio_pages import register_bio_page_routes
from app.check_url import DEFAULT_MAX_CONCURRENT_CHECKS, mount_check_route
from app.config import Settings, get_settings
from app.db import check_db_connection, get_db
from app.developer import (
    TxtLookup,
    lookup_txt,
    queue_flagged,
    register_developer_routes,
)
from app.hot_cache import CachedRedirect, HotCache, Lookup
from app.idempotency import claim_key
from app.link_controls import (
    Availability,
    LinkEditItem,
    check_gate_secret,
    gate_limits,
    hides_destination,
    is_automated_visit,
    link_availability,
    load_link_edits,
    read_gate_secret,
    register_link_control_routes,
    take_click,
)
from app.links import RESERVED_CODES, custom_host, link_url, load_link_or_404, preview_url
from app.links import (
    create_link as create_new_link,
)
from app.logging_utils import configure_structured_logging
from app.mailer import Mailer
from app.models import (
    BioPage,
    Change,
    Job,
    Link,
    NetChange,
    Report,
    RiskCheck,
    Snapshot,
    ThreatFeed,
    User,
)
from app.notice import (
    KIND_LABELS,
    NoticeChangeItem,
    cap_excerpt_pair,
    format_utc_timestamp,
    render_change_notice_html,
    render_risk_warning_html,
)
from app.pages import gate_page, message_page, preview_card
from app.png_card import render_change_card_png
from app.rate_limit import get_client_ip
from app.receipt_theme import read_theme_cookie
from app.routing import (
    VARIANT_COOKIE,
    VARIANT_COOKIE_AGE,
    Route,
    choose_route,
    describe_rule,
    describe_visitor,
    get_geoip,
    load_children,
    load_rules,
    load_variants,
    set_children_status,
)
from app.security import (
    generate_code,
    hash_token,
)
from app.throttle import Limit, client_subject, refund_attempt, reserve_attempt
from app.watchers import mount_watch_routes

configure_structured_logging("api")
logger = logging.getLogger("receipts.api")

PERMANENT_REDIRECT_MAX_AGE = 24 * 60 * 60

_UNAVAILABLE_PAGES: dict[str, tuple[str, str, int]] = {
    "disabled": ("Link disabled", "The owner has disabled this link.", 410),
    "scheduled": ("Link not active yet", "This link has not started yet. Try again later.", 403),
    "expired": ("Link expired", "This link has expired.", 410),
    "exhausted": ("Link used up", "This link has reached its click limit.", 410),
}


class CreateLinkRequest(BaseModel):
    url: str
    slug: str | None = None
    domain: str | None = None
    short_code_length: Literal[4, 5] | None = None


class CreateLinkResponse(BaseModel):
    code: str
    short_url: str
    target_url: str
    # Shown once: repeating a request with the same Idempotency-Key does not return it again.
    owner_token: str | None
    claimed: bool = False
    replayed: bool = False
    snapshot_skipped: bool = False
    warnings: list[str] = []


class DeleteLinkResponse(BaseModel):
    code: str
    status: str


class ChangeItemResponse(BaseModel):
    id: int
    kind: str
    before_excerpt: str | None
    after_excerpt: str | None
    importance: str
    from_fetched_at: datetime | None
    to_fetched_at: datetime | None
    notice_worthy: bool
    earlier_destination: bool = False
    destination_url: str | None = None


class RiskSummaryResponse(BaseModel):
    level: str  # low | caution | high (never "safe")
    reasons: list[str]
    checked_at: datetime


class RouteItem(BaseModel):
    """A destination some visitors get, with its own check results."""

    when: str
    url: str
    risk_level: str | None
    risk_reasons: list[str]
    last_checked_at: datetime | None


class LinkPreviewResponse(BaseModel):
    code: str
    target_url: str | None
    status: str
    state: str  # pending | unchanged | changed | dead | blocked | snapshot_skipped
    created_at: datetime
    next_check_at: datetime | None
    snapshot_skip_reason: str | None
    title: str | None
    first_seen_at: datetime | None
    last_checked_at: datetime | None
    notice_worthy: bool
    risk: RiskSummaryResponse | None = None
    changes: list[ChangeItemResponse]
    availability: Availability
    gate_type: str | None
    destination_hidden: bool
    continue_url: str | None
    redirect_type: int
    starts_at: datetime | None
    expires_at: datetime | None
    max_clicks: int | None
    edits: list[LinkEditItem]
    has_routing: bool
    routes: list[RouteItem]


class CreateReportRequest(BaseModel):
    reason: str
    change_id: int | None = None


class CreateReportResponse(BaseModel):
    id: int
    link_code: str
    reason: str
    change_id: int | None


class AdminReportItem(BaseModel):
    id: int
    link_code: str
    target_url: str
    link_status: str
    change_id: int | None
    change_kind: str | None
    change_before_excerpt: str | None
    change_after_excerpt: str | None
    change_dismissed: bool | None
    reason: str
    created_at: datetime
    resolved: bool


class AdminMetricsResponse(BaseModel):
    jobs_pending: int
    jobs_running: int
    jobs_failed: int
    jobs_completed: int
    stale_running_jobs: int
    oldest_pending_age_seconds: float | None
    links_total: int
    links_active: int
    links_dead: int
    links_blocked: int
    open_reports: int


class PublicInfoResponse(BaseModel):
    removal_contact_email: str
    bot_contact_url: str
    password_reset: bool


def _load_confirmed_changes(db: Session, link_id: int) -> list[NoticeChangeItem]:
    rows = (
        db.execute(
            select(Change)
            .where(
                Change.link_id == link_id,
                Change.confirmed.is_(True),
                Change.dismissed.is_(False),
            )
            .order_by(Change.id.desc())
        )
        .scalars()
        .all()
    )
    if not rows:
        return []

    snap_ids = {r.from_snapshot for r in rows} | {r.to_snapshot for r in rows}
    snaps = {
        s.id: s
        for s in db.execute(select(Snapshot).where(Snapshot.id.in_(snap_ids))).scalars().all()
    }
    items: list[NoticeChangeItem] = []
    for r in rows:
        b_ex, a_ex = cap_excerpt_pair(r.before_excerpt, r.after_excerpt)
        items.append(
            NoticeChangeItem(
                id=r.id,
                kind=r.kind,
                before_excerpt=b_ex,
                after_excerpt=a_ex,
                importance=r.importance,
                from_fetched_at=(
                    snaps[r.from_snapshot].fetched_at if r.from_snapshot in snaps else None
                ),
                to_fetched_at=snaps[r.to_snapshot].fetched_at if r.to_snapshot in snaps else None,
                notice_worthy=bool(r.notice_worthy),
                destination_rev=r.destination_rev,
            )
        )
    return items


def _load_net_notice_changes(db: Session, link_id: int) -> list[NoticeChangeItem]:
    rows = (
        db.execute(
            select(NetChange)
            .where(
                NetChange.link_id == link_id,
                NetChange.notice_worthy.is_(True),
                NetChange.dismissed.is_(False),
            )
            .order_by(NetChange.id.asc())
        )
        .scalars()
        .all()
    )
    if not rows:
        return []

    snap_ids = {r.from_snapshot for r in rows} | {r.to_snapshot for r in rows}
    snaps = {
        s.id: s
        for s in db.execute(select(Snapshot).where(Snapshot.id.in_(snap_ids))).scalars().all()
    }
    items: list[NoticeChangeItem] = []
    for r in rows:
        b_ex, a_ex = cap_excerpt_pair(r.before_excerpt, r.after_excerpt)
        items.append(
            NoticeChangeItem(
                id=r.id,
                kind=r.kind,
                before_excerpt=b_ex,
                after_excerpt=a_ex,
                importance=r.importance,
                from_fetched_at=(
                    snaps[r.from_snapshot].fetched_at if r.from_snapshot in snaps else None
                ),
                to_fetched_at=snaps[r.to_snapshot].fetched_at if r.to_snapshot in snaps else None,
                notice_worthy=True,
            )
        )
    return items


def _load_latest_risk(db: Session, link: Link) -> RiskCheck | None:
    return db.execute(
        select(RiskCheck)
        .where(RiskCheck.link_id == link.id, RiskCheck.destination_rev == link.destination_rev)
        .order_by(RiskCheck.checked_at.desc(), RiskCheck.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def qr_query(request: Request) -> str:
    """Keep the QR marker when a visit continues through a form."""
    return f"?s={QR_SOURCE}" if request.query_params.get("s") == QR_SOURCE else ""


def describe_routes(db: Session, link: Link, children: list[Link]) -> list[RouteItem]:
    by_id = {c.id: c for c in (link, *children)}
    shown = [
        *((describe_rule(r), r.destination_id) for r in load_rules(db, link.id)),
        *((f"{v.weight}% of other visitors", v.destination_id) for v in load_variants(db, link.id)),
    ]
    routes = []
    for when, destination_id in shown:
        destination = by_id[destination_id]
        risk = _load_latest_risk(db, destination)
        routes.append(
            RouteItem(
                when=when,
                url=destination.target_url,
                risk_level=risk.level if risk is not None else None,
                risk_reasons=[str(r) for r in risk.reasons or []] if risk is not None else [],
                last_checked_at=risk.checked_at if risk is not None else None,
            )
        )
    return routes


def create_app(
    *,
    settings: Settings | None = None,
    code_generator: Callable[[], str] = generate_code,
    alert_notifier: AlertNotifier | None = None,
    hot_cache: HotCache | None = None,
    mailer: Mailer | None = None,
    txt_lookup: TxtLookup = lookup_txt,
    check_fetch_fn: Callable[[str], FetchResult] | None = None,
    check_rdap_fetch_fn: Callable[[str], FetchResult] | None = None,
    check_resolver: Resolver = default_resolver,
    check_transport_factory: TransportFactory | None = None,
    check_deadline_seconds: float = TOTAL_DEADLINE_SECONDS,
    check_max_concurrent: int = DEFAULT_MAX_CONCURRENT_CHECKS,
    check_session_factory: Callable[[], Session] | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    cfg.validate_production_config()

    alerts = alert_notifier or AlertNotifier(cfg.alert_webhook_url, service="api")

    cache = hot_cache or HotCache(cfg, alerts)
    mail = mailer or Mailer(cfg, alerts)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.draining = False
        try:
            yield
        finally:
            application.state.draining = True

    app = FastAPI(title="ShortTrace API", version="0.1.0", lifespan=lifespan)
    app.state.draining = False

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        # Needed for the sign-in cookie; never combined with a wildcard origin.
        allow_credentials="*" not in cfg.cors_origin_list,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def serve_only_links_on_custom_domains(request: Request, call_next):
        """A custom domain answers for its short links and nothing else."""
        host = custom_host(cfg, request.url.hostname)
        request.state.link_host = host
        if host is not None:
            code = request.url.path.removeprefix("/")
            if not code or "/" in code or code.partition(".")[0].lower() in RESERVED_CODES:
                return JSONResponse({"detail": "Not found."}, status_code=404)
        return await call_next(request)

    @app.middleware("http")
    async def structured_request_logging(request: Request, call_next):
        start = time.monotonic()
        client_ip = get_client_ip(request, cfg.trusted_proxy_list)
        try:
            response = await call_next(request)
        except Exception as exc:
            duration_ms = round((time.monotonic() - start) * 1000.0, 2)
            logger.exception(
                "Unhandled request error",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": 500,
                    "duration_ms": duration_ms,
                    "client_ip": client_ip,
                },
            )
            alerts.notify(
                "api_unhandled_500",
                f"{request.method} {request.url.path} raised {type(exc).__name__}",
            )
            raise
        duration_ms = round((time.monotonic() - start) * 1000.0, 2)
        logger.info(
            "Request completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
                "client_ip": client_ip,
            },
        )
        return response

    def client_limit(request: Request, scope: str, max_requests: int, window: int) -> Limit:
        ip = client_subject(get_client_ip(request, cfg.trusted_proxy_list))
        return Limit(scope, ip, max_requests, window)

    def refuse_over_limit(db: Session, limit: Limit, detail: str) -> None:
        retry_after = reserve_attempt(db, [limit])
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=detail,
                headers={"Retry-After": str(retry_after)},
            )

    def require_admin(
        request: Request,
        db: Annotated[Session, Depends(get_db)],
        authorization: Annotated[str | None, Header()] = None,
    ) -> None:
        if not cfg.admin_token:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Admin access is not configured.",
            )
        limit = client_limit(
            request, "admin_ip", cfg.rate_limit_admin_requests, cfg.rate_limit_admin_window_seconds
        )
        refuse_over_limit(db, limit, "Too many admin requests. Try again later.")
        token = extract_bearer_token(authorization)
        if not token or not hmac.compare_digest(token, cfg.admin_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid admin credentials required.",
            )
        # Only wrong tokens use up the limit, so an admin can keep working.
        refund_attempt(db, [limit])

    @app.get("/live", tags=["system"])
    def live() -> JSONResponse:
        """Liveness probe for Docker health checks and external uptime monitors.

        Never touches the database so serverless databases (Neon) can auto-suspend while idle.
        """
        if getattr(app.state, "draining", False):
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "draining", "service": "api"},
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "live", "service": "api"},
        )

    @app.get("/health", tags=["system"])
    def health(db: Annotated[Session, Depends(get_db)]) -> JSONResponse:
        try:
            check_db_connection(db)
        except SQLAlchemyError:
            alerts.notify("api_db_health_error", "Database health check failed.")
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "degraded", "service": "api", "database": "error"},
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ok", "service": "api", "database": "ok"},
        )

    @app.get("/ready", tags=["system"])
    def ready(db: Annotated[Session, Depends(get_db)]) -> JSONResponse:
        if getattr(app.state, "draining", False):
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "draining", "service": "api"},
            )
        try:
            check_db_connection(db)
        except SQLAlchemyError:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "not_ready", "service": "api", "database": "error"},
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ready", "service": "api", "database": "ok"},
        )

    register_account_routes(app, cfg, cache, mail)
    register_link_control_routes(app, cfg, cache)
    register_bio_page_routes(app, cfg)
    register_developer_routes(app, cfg, code_generator=code_generator, txt_lookup=txt_lookup)

    @app.get("/api/info", response_model=PublicInfoResponse, tags=["system"])
    def public_info() -> PublicInfoResponse:
        return PublicInfoResponse(
            removal_contact_email=cfg.removal_contact_email,
            bot_contact_url=cfg.bot_contact_url,
            password_reset=mail.enabled,
        )

    @app.post(
        "/api/links",
        response_model=CreateLinkResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["links"],
    )
    def create_link(
        payload: CreateLinkRequest,
        request: Request,
        db: Annotated[Session, Depends(get_db)],
        user: Annotated[User | None, Depends(optional_user("links:write"))],
        idempotency_key: Annotated[str | None, Header()] = None,
    ) -> CreateLinkResponse:
        client_ip = get_client_ip(request, cfg.trusted_proxy_list)
        limit = client_limit(
            request,
            "create_ip",
            cfg.rate_limit_create_requests,
            cfg.rate_limit_create_window_seconds,
        )
        refuse_over_limit(db, limit, "Rate limit exceeded. Try again later.")

        record = None
        if idempotency_key is not None:
            owner = f"user:{user.id}" if user is not None else f"ip:{hash_token(client_ip)}"
            record, earlier = claim_key(
                db, scope=owner, key=idempotency_key, endpoint="create", payload=payload
            )
            if record is None:
                db.rollback()
                return CreateLinkResponse.model_validate(earlier)

        new = create_new_link(
            db,
            cfg,
            url=payload.url,
            user=user,
            code_generator=code_generator,
            slug=payload.slug,
            domain=payload.domain,
            short_code_length=payload.short_code_length,
        )
        response = CreateLinkResponse(
            code=new.link.code,
            short_url=link_url(cfg, new.link),
            target_url=new.link.target_url,
            owner_token=new.owner_token,
            claimed=user is not None,
            snapshot_skipped=new.link.snapshot_skip_reason is not None,
            warnings=new.warnings,
        )
        if record is not None:
            record.response = response.model_copy(
                update={"owner_token": None, "replayed": True}
            ).model_dump(mode="json")
        db.commit()
        if new.link.snapshot_skip_reason is None:
            cache.wake_worker()
        return response

    @app.get("/api/links/{code}/card.png", tags=["links"])
    def get_link_change_card_png(
        code: str,
        db: Annotated[Session, Depends(get_db)],
        domain: str | None = None,
    ) -> Response:
        link = load_link_or_404(db, code, domain)
        if link.status in {"deleted", "blocked"} or link.disabled_at is not None:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This link is no longer available.",
            )
        if link.gate_type is not None or link.card_title is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Change preview card is unavailable for this link.",
            )
        net_notice_changes = _load_net_notice_changes(db, link.id)
        if not net_notice_changes:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No confirmed changes to render.",
            )
        top = net_notice_changes[0]
        png_bytes = render_change_card_png(
            code=link.code,
            host=urlsplit(link.target_url).hostname or link.target_url,
            kind_label=KIND_LABELS.get(top.kind, top.kind.title()),
            before_excerpt=top.before_excerpt,
            after_excerpt=top.after_excerpt,
            from_timestamp=format_utc_timestamp(top.from_fetched_at),
            to_timestamp=format_utc_timestamp(top.to_fetched_at),
        )
        return Response(
            content=png_bytes,
            media_type="image/png",
            headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"},
        )

    mount_watch_routes(app, cfg, mail)
    mount_check_route(
        app,
        cfg,
        fetch_fn=check_fetch_fn,
        rdap_fetch_fn=check_rdap_fetch_fn,
        resolver=check_resolver,
        transport_factory=check_transport_factory,
        deadline_seconds=check_deadline_seconds,
        max_concurrent=check_max_concurrent,
        session_factory=check_session_factory,
    )

    @app.get(
        "/api/links/{code}",
        response_model=LinkPreviewResponse,
        tags=["links"],
    )
    def get_link_preview(
        code: str,
        db: Annotated[Session, Depends(get_db)],
        domain: str | None = None,
    ) -> LinkPreviewResponse:
        link = load_link_or_404(db, code, domain)
        if link.status == "deleted":
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This link has been deleted.",
            )

        accepted_snaps = (
            db.execute(
                select(Snapshot)
                .where(
                    Snapshot.link_id == link.id,
                    Snapshot.is_candidate.is_(False),
                    Snapshot.destination_rev == link.destination_rev,
                )
                .order_by(Snapshot.fetched_at.asc(), Snapshot.id.asc())
            )
            .scalars()
            .all()
        )

        first_seen_at = accepted_snaps[0].fetched_at if accepted_snaps else None
        last_checked_at = accepted_snaps[-1].fetched_at if accepted_snaps else None
        latest_title = accepted_snaps[-1].title if accepted_snaps else None

        confirmed_changes = _load_confirmed_changes(db, link.id)
        net_notice_changes = _load_net_notice_changes(db, link.id)
        current_changes = [
            c for c in confirmed_changes if c.destination_rev == link.destination_rev
        ]
        notice_worthy = bool(net_notice_changes) or any(c.notice_worthy for c in current_changes)
        latest_risk = _load_latest_risk(db, link)

        if link.status == "blocked":
            state = "blocked"
        elif link.status == "dead":
            state = "dead"
        elif link.snapshot_skip_reason is not None:
            state = "snapshot_skipped"
        elif current_changes:
            state = "changed"
        elif accepted_snaps:
            state = "unchanged"
        else:
            state = "pending"

        children = load_children(db, link.id)
        changes_by_destination = [
            (link, confirmed_changes),
            *((child, _load_confirmed_changes(db, child.id)) for child in children),
        ]
        now = datetime.now(UTC)
        hidden = hides_destination(link, now)
        availability = link_availability(link, now)
        continue_url: str | None = None
        if availability == "open" and link.status != "blocked":
            has_rules = (
                link.gate_type
                or link.starts_at
                or link.expires_at
                or link.max_clicks
                or link.has_routing
            )
            # Visits to a link with rules must go through them, so they are checked and counted.
            continue_url = link_url(cfg, link) if has_rules else link.target_url

        return LinkPreviewResponse(
            code=link.code,
            target_url=None if hidden else link.target_url,
            status=link.status,
            state=state,
            created_at=link.created_at,
            next_check_at=link.next_check_at,
            snapshot_skip_reason=link.snapshot_skip_reason,
            title=None if hidden else latest_title,
            first_seen_at=first_seen_at,
            last_checked_at=last_checked_at,
            notice_worthy=notice_worthy,
            risk=(
                RiskSummaryResponse(
                    level=latest_risk.level,
                    reasons=(
                        ["Reasons name the destination, so they are shown once the link opens."]
                        if hidden
                        else [str(r) for r in (latest_risk.reasons or [])]
                    ),
                    checked_at=latest_risk.checked_at,
                )
                if latest_risk is not None
                else None
            ),
            changes=[
                ChangeItemResponse(
                    id=c.id,
                    kind=c.kind,
                    before_excerpt=c.before_excerpt,
                    after_excerpt=c.after_excerpt,
                    importance=c.importance,
                    from_fetched_at=c.from_fetched_at,
                    to_fetched_at=c.to_fetched_at,
                    notice_worthy=c.notice_worthy,
                    earlier_destination=(
                        c.destination_rev != destination.destination_rev
                        or destination.status == "deleted"
                    ),
                    destination_url=(destination.target_url if destination.id != link.id else None),
                )
                for destination, found in ([] if hidden else changes_by_destination)
                for c in found
            ],
            has_routing=link.has_routing,
            routes=[] if hidden else describe_routes(db, link, children),
            availability=availability,
            gate_type=link.gate_type,
            destination_hidden=hidden,
            continue_url=continue_url,
            redirect_type=link.redirect_type,
            starts_at=as_utc(link.starts_at),
            expires_at=as_utc(link.expires_at),
            max_clicks=link.max_clicks,
            edits=[
                LinkEditItem(
                    old_url=None if hidden else e.old_url,
                    new_url=None if hidden else e.new_url,
                    edited_at=as_utc(e.edited_at),
                )
                for e in load_link_edits(db, link.id)
            ],
        )

    @app.get("/api/links/{code}/qr.svg", tags=["links"])
    def link_qr_code(
        code: str, db: Annotated[Session, Depends(get_db)], domain: str | None = None
    ) -> Response:
        link = load_link_or_404(db, code, domain)
        if link.status in {"deleted", "blocked"}:
            raise HTTPException(
                status_code=status.HTTP_410_GONE, detail="This link is no longer available."
            )
        if link.redirect_type == status.HTTP_301_MOVED_PERMANENTLY:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A printed code should stay editable. Switch this link to 302 first.",
            )
        image = io.BytesIO()
        segno.make(f"{link_url(cfg, link)}?s={QR_SOURCE}", error="m").save(
            image, kind="svg", scale=8, border=4, light="#ffffff", xmldecl=False
        )
        return Response(
            image.getvalue(),
            media_type="image/svg+xml",
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
                "X-Robots-Tag": "noindex",
            },
        )

    @app.post(
        "/api/links/{code}/report",
        response_model=CreateReportResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["links"],
    )
    def report_link(
        code: str,
        payload: CreateReportRequest,
        request: Request,
        db: Annotated[Session, Depends(get_db)],
        domain: str | None = None,
    ) -> CreateReportResponse:
        limit = client_limit(
            request,
            "report_ip",
            cfg.rate_limit_report_requests,
            cfg.rate_limit_report_window_seconds,
        )
        refuse_over_limit(db, limit, "Rate limit exceeded. Try again later.")

        reason = payload.reason.strip()
        if not reason or len(reason) > 500:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Reason must be between 1 and 500 characters.",
            )

        link = load_link_or_404(db, code, domain)

        if payload.change_id is not None:
            family = [link.id, *(c.id for c in load_children(db, link.id))]
            change = db.execute(
                select(Change).where(Change.id == payload.change_id, Change.link_id.in_(family))
            ).scalar_one_or_none()
            if change is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Change not found for this link.",
                )

        report = Report(
            link_id=link.id,
            change_id=payload.change_id,
            reason=reason,
            resolved=False,
        )
        db.add(report)
        db.commit()
        db.refresh(report)

        return CreateReportResponse(
            id=report.id,
            link_code=link.code,
            reason=report.reason,
            change_id=report.change_id,
        )

    @app.delete(
        "/api/links/{code}",
        response_model=DeleteLinkResponse,
        dependencies=[Depends(build_origin_check(cfg))],
        tags=["links"],
    )
    def delete_link(
        code: str,
        db: Annotated[Session, Depends(get_db)],
        user: Annotated[User | None, Depends(optional_user("links:write"))],
        domain: str | None = None,
        authorization: Annotated[str | None, Header()] = None,
        x_owner_token: Annotated[str | None, Header()] = None,
    ) -> DeleteLinkResponse:
        token = extract_bearer_token(authorization, x_owner_token)
        if not token and user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Owner token or sign-in required.",
            )

        link = load_link_or_404(db, code, domain)
        authorize_owner(link, token=token, user=user)

        if link.status != "deleted":
            link.status = "deleted"
            set_children_status(db, link, "deleted")
            db.commit()
        cache.purge(link.key)

        return DeleteLinkResponse(code=link.code, status=link.status)

    # --- Protected Admin API (no default password) ---

    @app.get(
        "/api/admin/metrics",
        response_model=AdminMetricsResponse,
        dependencies=[Depends(require_admin)],
        tags=["admin"],
    )
    def admin_metrics(db: Annotated[Session, Depends(get_db)]) -> AdminMetricsResponse:
        now = datetime.now(UTC)
        stale_cutoff = now - timedelta(minutes=5)

        def _count_jobs(job_status: str) -> int:
            return int(
                db.execute(
                    select(func.count()).select_from(Job).where(Job.status == job_status)
                ).scalar_one()
            )

        stale_running = int(
            db.execute(
                select(func.count())
                .select_from(Job)
                .where(
                    Job.status == "running",
                    Job.locked_at.is_not(None),
                    Job.locked_at < stale_cutoff,
                )
            ).scalar_one()
        )
        oldest_pending = db.execute(
            select(func.min(Job.run_at)).where(Job.status == "pending", Job.run_at <= now)
        ).scalar_one()
        oldest_age: float | None = None
        if oldest_pending is not None:
            if oldest_pending.tzinfo is None:
                oldest_pending = oldest_pending.replace(tzinfo=UTC)
            oldest_age = round(max(0.0, (now - oldest_pending).total_seconds()), 1)

        def _count_links(link_status: str | None = None) -> int:
            stmt = select(func.count()).select_from(Link).where(Link.parent_id.is_(None))
            if link_status is not None:
                stmt = stmt.where(Link.status == link_status)
            return int(db.execute(stmt).scalar_one())

        open_reports = int(
            db.execute(
                select(func.count()).select_from(Report).where(Report.resolved.is_(False))
            ).scalar_one()
        )
        return AdminMetricsResponse(
            jobs_pending=_count_jobs("pending"),
            jobs_running=_count_jobs("running"),
            jobs_failed=_count_jobs("failed"),
            jobs_completed=_count_jobs("completed"),
            stale_running_jobs=stale_running,
            oldest_pending_age_seconds=oldest_age,
            links_total=_count_links(),
            links_active=_count_links("active"),
            links_dead=_count_links("dead"),
            links_blocked=_count_links("blocked"),
            open_reports=open_reports,
        )

    @app.get(
        "/api/admin/reports",
        response_model=list[AdminReportItem],
        dependencies=[Depends(require_admin)],
        tags=["admin"],
    )
    def admin_list_reports(
        db: Annotated[Session, Depends(get_db)],
        include_resolved: bool = False,
    ) -> list[AdminReportItem]:
        stmt = select(Report).order_by(Report.created_at.desc(), Report.id.desc())
        if not include_resolved:
            stmt = stmt.where(Report.resolved.is_(False))
        reports = db.execute(stmt).scalars().all()
        if not reports:
            return []

        link_ids = {r.link_id for r in reports}
        links = {
            lnk.id: lnk
            for lnk in db.execute(select(Link).where(Link.id.in_(link_ids))).scalars().all()
        }
        change_ids = {r.change_id for r in reports if r.change_id is not None}
        changes = (
            {
                ch.id: ch
                for ch in db.execute(select(Change).where(Change.id.in_(change_ids)))
                .scalars()
                .all()
            }
            if change_ids
            else {}
        )

        items: list[AdminReportItem] = []
        for rep in reports:
            lnk = links.get(rep.link_id)
            if lnk is None:
                continue
            ch = changes.get(rep.change_id) if rep.change_id is not None else None
            b_ex, a_ex = (
                cap_excerpt_pair(ch.before_excerpt, ch.after_excerpt) if ch else (None, None)
            )
            items.append(
                AdminReportItem(
                    id=rep.id,
                    link_code=lnk.code,
                    target_url=lnk.target_url,
                    link_status=lnk.status,
                    change_id=rep.change_id,
                    change_kind=ch.kind if ch else None,
                    change_before_excerpt=b_ex,
                    change_after_excerpt=a_ex,
                    change_dismissed=ch.dismissed if ch else None,
                    reason=rep.reason,
                    created_at=rep.created_at,
                    resolved=rep.resolved,
                )
            )
        return items

    @app.post(
        "/api/admin/links/{code}/block",
        dependencies=[Depends(require_admin)],
        tags=["admin"],
    )
    def admin_block_link(
        code: str,
        db: Annotated[Session, Depends(get_db)],
        domain: str | None = None,
    ) -> dict[str, str]:
        link = load_link_or_404(db, code, domain)

        link.status = "blocked"
        set_children_status(db, link, "blocked")
        queue_flagged(db, link, reason="An administrator blocked this link.")
        link.next_check_at = None
        for rep in db.execute(select(Report).where(Report.link_id == link.id)).scalars().all():
            rep.resolved = True
        db.commit()
        cache.purge(link.key)
        return {"code": link.code, "status": link.status}

    @app.post(
        "/api/admin/links/{code}/unblock",
        dependencies=[Depends(require_admin)],
        tags=["admin"],
    )
    def admin_unblock_link(
        code: str,
        db: Annotated[Session, Depends(get_db)],
        domain: str | None = None,
    ) -> dict[str, str]:
        """Overrule a mistaken block. Threat feeds skip the link until its address changes."""
        link = load_link_or_404(db, code, domain)
        for item in (link, *load_children(db, link.id)):
            if item.status == "blocked":
                item.status = "active"
                item.threat_exempt = True
                if item.snapshot_skip_reason is None:
                    db.add(Job(type="recheck", link_id=item.id, status="pending", attempts=0))
        db.commit()
        cache.purge(link.key)
        return {"code": link.code, "status": link.status}

    @app.post(
        "/api/admin/pages/{slug}/block",
        dependencies=[Depends(require_admin)],
        tags=["admin"],
    )
    def admin_block_page(slug: str, db: Annotated[Session, Depends(get_db)]) -> dict[str, object]:
        page = db.execute(select(BioPage).where(BioPage.slug == slug)).scalar_one_or_none()
        if page is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found.")
        page.blocked = True
        db.commit()
        return {"slug": page.slug, "blocked": True}

    @app.get(
        "/api/admin/threat-feeds",
        dependencies=[Depends(require_admin)],
        tags=["admin"],
    )
    def admin_threat_feeds(db: Annotated[Session, Depends(get_db)]) -> list[dict[str, object]]:
        feeds = db.execute(select(ThreatFeed).order_by(ThreatFeed.name)).scalars()
        return [
            {
                "name": feed.name,
                "entries": feed.entry_count,
                "last_success_at": as_utc(feed.last_success_at),
                "last_error": feed.last_error,
            }
            for feed in feeds
        ]

    @app.post(
        "/api/admin/changes/{change_id}/dismiss",
        dependencies=[Depends(require_admin)],
        tags=["admin"],
    )
    def admin_dismiss_change(
        change_id: int,
        db: Annotated[Session, Depends(get_db)],
    ) -> dict[str, object]:
        change = db.execute(select(Change).where(Change.id == change_id)).scalar_one_or_none()
        if change is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Change not found.")

        change.dismissed = True
        b_norm = " ".join((change.before_excerpt or "").split()).lower()
        a_norm = " ".join((change.after_excerpt or "").split()).lower()
        for nc in (
            db.execute(select(NetChange).where(NetChange.link_id == change.link_id)).scalars().all()
        ):
            nc_b = " ".join((nc.before_excerpt or "").split()).lower()
            nc_a = " ".join((nc.after_excerpt or "").split()).lower()
            if nc.kind == change.kind and (
                (nc_b == b_norm and nc_a == a_norm)
                or (bool(a_norm) and nc_a == a_norm)
                or (not a_norm and bool(b_norm) and nc_b == b_norm)
            ):
                nc.dismissed = True
        for rep in db.execute(select(Report).where(Report.change_id == change_id)).scalars().all():
            rep.resolved = True
        db.commit()
        cache.purge(db.get_one(Link, change.link_id).key)
        return {"id": change.id, "dismissed": True}

    @app.post(
        "/api/admin/reports/{report_id}/resolve",
        dependencies=[Depends(require_admin)],
        tags=["admin"],
    )
    def admin_resolve_report(
        report_id: int,
        db: Annotated[Session, Depends(get_db)],
    ) -> dict[str, object]:
        report = db.execute(select(Report).where(Report.id == report_id)).scalar_one_or_none()
        if report is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found.")

        report.resolved = True
        db.commit()
        return {"id": report.id, "resolved": True}

    def _load_redirect_link(db: Session, code: str, request: Request) -> Link:
        try:
            return load_link_or_404(db, code, request.state.link_host)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_404_NOT_FOUND:
                limit = client_limit(
                    request,
                    "not_found_ip",
                    cfg.rate_limit_not_found_requests,
                    cfg.rate_limit_not_found_window_seconds,
                )
                refuse_over_limit(db, limit, "Too many missing link requests. Try again later.")
            raise

    @app.get("/{code}", tags=["redirects"])
    def redirect_link(
        code: str,
        request: Request,
        db: Annotated[Session, Depends(get_db)],
    ) -> Response:
        if code.endswith("+") and len(code) > 1:
            host = request.state.link_host
            suffix = f"?domain={host}" if host else ""
            return RedirectResponse(
                url=f"{cfg.web_base_url.rstrip('/')}/{code}{suffix}",
                status_code=status.HTTP_302_FOUND,
                headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"},
            )

        # A cache hit answers without touching the database.
        host = request.state.link_host
        cached = cache.lookup(f"{host}/{code}" if host else code)
        if cached.entry is not None:
            entry = cached.entry
            return count_click(
                redirect(entry.url, entry.redirect_type, plain=True),
                request,
                link_id=entry.link_id,
                destination_id=entry.link_id,
            )

        link = _load_redirect_link(db, code, request)
        theme = read_theme_cookie(request)
        refused = refuse_visit(link, theme=theme)
        if refused is not None:
            return refused
        if link.gate_type is not None:
            return gate_page(
                code=link.code,
                gate_type=link.gate_type,
                query=qr_query(request),
                theme=theme,
            )
        if wants_preview_card(request):
            risk = _load_latest_risk(db, link)
            if risk is None or risk.level != "high":
                host_name = urlsplit(link.target_url).hostname or "another site"
                if link.card_title is not None:
                    return count_click(
                        preview_card(
                            url=link_url(cfg, link),
                            title=link.card_title,
                            description=link.card_description,
                            host=host_name,
                        ),
                        request,
                        link_id=link.id,
                        destination_id=link.id,
                    )
                net_notice_changes = _load_net_notice_changes(db, link.id)
                if net_notice_changes:
                    top = net_notice_changes[0]
                    label = KIND_LABELS.get(top.kind, top.kind.title())
                    return count_click(
                        preview_card(
                            url=link_url(cfg, link),
                            title=f"Page changed ({label}) — ShortTrace",
                            description=(
                                f"We saw a {label.lower()} on this link. "
                                "View the receipt for before and after excerpts."
                            ),
                            host=host_name,
                            image_url=f"{cfg.base_url.rstrip('/')}/api/links/{link.code}/card.png"
                            + (f"?domain={link.host}" if link.host else ""),
                        ),
                        request,
                        link_id=link.id,
                        destination_id=link.id,
                    )
        if link.max_clicks is not None and is_automated_visit(request):
            # Shown instead of a redirect: a bot name must not be a way around the click cap.
            return count_click(
                message_page(
                    "Shared link",
                    "Open this link in a browser to continue.",
                    status_code=status.HTTP_200_OK,
                    preview_url=preview_url(cfg, link),
                    theme=theme,
                ),
                request,
                link_id=link.id,
                destination_id=link.id,
            )
        route = route_visit(db, link, request)
        if not take_click(db, link):
            db.rollback()
            return unavailable_page(link, "exhausted", theme=theme)
        if link.max_clicks is not None:
            db.commit()
        return deliver(db, link, route, request, cached=cached)

    @app.post("/{code}", tags=["redirects"])
    def open_gated_link(
        code: str,
        request: Request,
        secret: Annotated[str, Depends(read_gate_secret)],
        db: Annotated[Session, Depends(get_db)],
    ) -> Response:
        link = _load_redirect_link(db, code, request)
        theme = read_theme_cookie(request)
        refused = refuse_visit(link, theme=theme)
        if refused is not None:
            return refused
        if link.gate_type is None:
            return RedirectResponse(f"/{link.code}", status_code=status.HTTP_303_SEE_OTHER)

        limits = gate_limits(link, get_client_ip(request, cfg.trusted_proxy_list))
        retry_after = reserve_attempt(db, limits)
        if retry_after is not None:
            return gate_page(
                code=link.code,
                gate_type=link.gate_type,
                query=qr_query(request),
                error="Too many attempts. Try again later.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(retry_after)},
                theme=theme,
            )
        if not check_gate_secret(db, link, secret):
            db.rollback()
            return gate_page(
                code=link.code,
                gate_type=link.gate_type,
                query=qr_query(request),
                error="That did not match. Please try again.",
                status_code=status.HTTP_403_FORBIDDEN,
                theme=theme,
            )
        # The code and the click are used together: a full link does not burn a one-time code.
        route = route_visit(db, link, request)
        opened = take_click(db, link)
        if opened:
            db.commit()
        else:
            db.rollback()
        refund_attempt(db, limits)
        if not opened:
            return unavailable_page(link, "exhausted", theme=theme)
        return deliver(db, link, route, request, redirect_status=status.HTTP_303_SEE_OTHER)

    def unavailable_page(
        link: Link, availability: str, *, theme: str | None = None
    ) -> Response:
        title, message, status_code = _UNAVAILABLE_PAGES[availability]
        return message_page(
            title,
            message,
            status_code=status_code,
            preview_url=preview_url(cfg, link),
            theme=theme,
        )

    def refuse_visit(link: Link, *, theme: str | None = None) -> Response | None:
        """Blocked first, then not yet active or expired. Gate and click cap come later."""
        if link.status in {"deleted", "blocked"}:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This link is no longer available.",
            )
        availability = link_availability(link, datetime.now(UTC))
        if availability in {"open", "exhausted"}:
            return None
        return unavailable_page(link, availability, theme=theme)

    def route_visit(db: Session, link: Link, request: Request) -> Route:
        """Pick the destination before a click is used, so a blocked one costs nothing."""
        if not link.has_routing:
            return Route(link)
        visitor = describe_visitor(
            request,
            get_client_ip(request, cfg.trusted_proxy_list),
            get_geoip(cfg.geoip_db_path),
        )
        route = choose_route(
            db,
            link,
            visitor,
            remembered=request.cookies.get(VARIANT_COOKIE),
            automated=is_automated_visit(request),
        )
        if route.destination.status == "blocked":
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This link is no longer available.",
            )
        return route

    def redirect(url: str, status_code: int, *, plain: bool) -> Response:
        """Only plain links, whose answer is the same for everyone, may be kept at the edge."""
        permanent = status_code == status.HTTP_301_MOVED_PERMANENTLY
        return RedirectResponse(
            url=url,
            status_code=status_code,
            headers={
                "Cache-Control": (
                    f"private, max-age={PERMANENT_REDIRECT_MAX_AGE}" if permanent else "no-store"
                ),
                **(cache.edge_headers() if plain else {}),
            },
        )

    def count_click(
        response: Response, request: Request, *, link_id: int, destination_id: int
    ) -> Response:
        """Queue the visit for analytics after the response has been sent."""
        if cache.enabled:
            event = describe_click(
                request,
                link_id=link_id,
                destination_id=destination_id,
                ip=get_client_ip(request, cfg.trusted_proxy_list),
                geoip=get_geoip(cfg.geoip_db_path),
            )
            response.background = BackgroundTask(cache.record_click, event)
        return response

    def deliver(
        db: Session,
        link: Link,
        route: Route,
        request: Request,
        *,
        redirect_status: int | None = None,
        cached: Lookup | None = None,
    ) -> Response:
        response = answer(
            db,
            link,
            route.destination,
            redirect_status=redirect_status,
            cached=cached,
            theme=read_theme_cookie(request),
        )
        count_click(response, request, link_id=link.id, destination_id=route.destination.id)
        if route.variant is not None:
            response.set_cookie(
                VARIANT_COOKIE,
                str(route.variant.destination_id),
                max_age=VARIANT_COOKIE_AGE,
                path=f"/{link.code}",
                secure=cfg.base_url.lower().startswith("https://"),
                httponly=True,
                samesite="lax",
            )
        return response

    def answer(
        db: Session,
        link: Link,
        destination: Link,
        *,
        redirect_status: int | None,
        cached: Lookup | None,
        theme: str | None = None,
    ) -> Response:
        """Answer an allowed visit: risk warning, then change notice, then the redirect."""
        # Priority 1: High-risk warning page takes priority over the change notice.
        latest_risk = _load_latest_risk(db, destination)
        if latest_risk is not None and latest_risk.level == "high":
            html_body = render_risk_warning_html(
                code=link.code,
                target_url=destination.target_url,
                level=latest_risk.level,
                reasons=[str(r) for r in (latest_risk.reasons or [])],
                checked_at=latest_risk.checked_at,
                preview_url=preview_url(cfg, link),
                theme=theme,
            )
            return HTMLResponse(
                content=html_body,
                status_code=status.HTTP_200_OK,
                headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"},
            )

        # Priority 2: Stored worker-computed net changes (API only reads them, never classifies).
        net_notice_changes = _load_net_notice_changes(db, destination.id)
        if net_notice_changes:
            latest_snap = db.execute(
                select(Snapshot)
                .where(
                    Snapshot.link_id == destination.id,
                    Snapshot.is_candidate.is_(False),
                    Snapshot.destination_rev == destination.destination_rev,
                )
                .order_by(Snapshot.fetched_at.desc(), Snapshot.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            html_body = render_change_notice_html(
                code=link.code,
                target_url=destination.target_url,
                title=latest_snap.title if latest_snap is not None else None,
                changes=net_notice_changes,
                preview_url=preview_url(cfg, link),
                theme=theme,
            )
            return HTMLResponse(
                content=html_body,
                status_code=status.HTTP_200_OK,
                headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"},
            )

        has_rules = (
            link.gate_type is not None
            or link.starts_at is not None
            or link.expires_at is not None
            or link.max_clicks is not None
            or link.has_routing
            # Chat apps get a card where people get a redirect.
            or link.card_title is not None
        )
        if not has_rules and cached is not None:
            cache.store(
                link.key,
                CachedRedirect(link.id, link.target_url, link.redirect_type),
                cached.generation,
            )
        return redirect(
            destination.target_url, redirect_status or link.redirect_type, plain=not has_rules
        )

    return app


app = create_app()
