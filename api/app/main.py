import hmac
from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import check_db_connection, get_db
from app.models import Change, Job, Link, NetChange, Report, RiskCheck, Snapshot
from app.notice import (
    NoticeChangeItem,
    cap_excerpt_pair,
    render_change_notice_html,
    render_risk_warning_html,
)
from app.rate_limit import InMemoryRateLimiter, get_client_ip
from app.security import (
    generate_code,
    generate_owner_token,
    hash_owner_token,
    verify_owner_token,
)
from app.url_risk import assess_url_risk
from app.validation import URLValidationError, detect_sensitive_url_reason, validate_target_url

MAX_CODE_GENERATION_ATTEMPTS = 8


class CreateLinkRequest(BaseModel):
    url: str


class CreateLinkResponse(BaseModel):
    code: str
    short_url: str
    target_url: str
    owner_token: str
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


class RiskSummaryResponse(BaseModel):
    level: str  # low | caution | high (never "safe")
    reasons: list[str]
    checked_at: datetime


class LinkPreviewResponse(BaseModel):
    code: str
    target_url: str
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


def _extract_bearer_token(
    authorization: str | None,
    fallback_header: str | None = None,
) -> str | None:
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    if fallback_header and fallback_header.strip():
        return fallback_header.strip()
    return None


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


def _load_latest_risk(db: Session, link_id: int) -> RiskCheck | None:
    return db.execute(
        select(RiskCheck)
        .where(RiskCheck.link_id == link_id)
        .order_by(RiskCheck.checked_at.desc(), RiskCheck.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def create_app(
    *,
    settings: Settings | None = None,
    code_generator: Callable[[], str] = generate_code,
    rate_limiter: InMemoryRateLimiter | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    limiter = rate_limiter or InMemoryRateLimiter(
        max_requests=cfg.rate_limit_create_requests,
        window_seconds=cfg.rate_limit_create_window_seconds,
    )

    app = FastAPI(title="Receipts API", version="0.1.0")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def require_admin(authorization: Annotated[str | None, Header()] = None) -> None:
        if not cfg.admin_token:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Admin access is not configured.",
            )
        token = _extract_bearer_token(authorization)
        if not token or not hmac.compare_digest(token, cfg.admin_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid admin credentials required.",
            )

    @app.get("/health", tags=["system"])
    def health(db: Annotated[Session, Depends(get_db)]) -> JSONResponse:
        try:
            check_db_connection(db)
        except SQLAlchemyError:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "degraded", "service": "api", "database": "error"},
            )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ok", "service": "api", "database": "ok"},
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
    ) -> CreateLinkResponse:
        client_ip = get_client_ip(request, cfg.trusted_proxy_list)
        allowed, retry_after = limiter.check(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )

        try:
            target_url = validate_target_url(
                payload.url,
                own_domains=cfg.own_domain_set,
                blocked_shorteners=cfg.blocked_shortener_set,
            )
        except URLValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

        skip_reason = detect_sensitive_url_reason(target_url)
        warnings: list[str] = []
        if skip_reason is not None:
            warnings.append(f"{skip_reason} Receipts will not fetch or snapshot this link.")

        owner_token = generate_owner_token()
        owner_token_hash = hash_owner_token(owner_token)
        url_risk = assess_url_risk(target_url)

        created_link: Link | None = None
        for _ in range(MAX_CODE_GENERATION_ATTEMPTS):
            code = code_generator()
            candidate = Link(
                code=code,
                target_url=target_url,
                status="active",
                owner_token_hash=owner_token_hash,
                snapshot_skip_reason=skip_reason,
            )
            try:
                with db.begin_nested():
                    db.add(candidate)
                    db.flush()
                    db.add(
                        RiskCheck(
                            link_id=candidate.id,
                            level=url_risk.level,
                            reasons=url_risk.reasons,
                        )
                    )
                    if skip_reason is None:
                        db.add(
                            Job(
                                type="initial_snapshot",
                                link_id=candidate.id,
                                status="pending",
                                attempts=0,
                            )
                        )
                    db.flush()
                db.commit()
                created_link = candidate
                break
            except IntegrityError:
                continue

        if created_link is None:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not allocate a unique short code. Please retry.",
            )

        base = cfg.base_url.rstrip("/")
        return CreateLinkResponse(
            code=created_link.code,
            short_url=f"{base}/{created_link.code}",
            target_url=created_link.target_url,
            owner_token=owner_token,
            snapshot_skipped=skip_reason is not None,
            warnings=warnings,
        )

    @app.get(
        "/api/links/{code}",
        response_model=LinkPreviewResponse,
        tags=["links"],
    )
    def get_link_preview(
        code: str,
        db: Annotated[Session, Depends(get_db)],
    ) -> LinkPreviewResponse:
        link = db.execute(select(Link).where(Link.code == code)).scalar_one_or_none()
        if link is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Link not found.",
            )
        if link.status == "deleted":
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This link has been deleted.",
            )

        accepted_snaps = (
            db.execute(
                select(Snapshot)
                .where(Snapshot.link_id == link.id, Snapshot.is_candidate.is_(False))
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
        notice_worthy = bool(net_notice_changes) or any(c.notice_worthy for c in confirmed_changes)
        latest_risk = _load_latest_risk(db, link.id)

        if link.status == "blocked":
            state = "blocked"
        elif link.status == "dead":
            state = "dead"
        elif link.snapshot_skip_reason is not None:
            state = "snapshot_skipped"
        elif confirmed_changes:
            state = "changed"
        elif accepted_snaps:
            state = "unchanged"
        else:
            state = "pending"

        return LinkPreviewResponse(
            code=link.code,
            target_url=link.target_url,
            status=link.status,
            state=state,
            created_at=link.created_at,
            next_check_at=link.next_check_at,
            snapshot_skip_reason=link.snapshot_skip_reason,
            title=latest_title,
            first_seen_at=first_seen_at,
            last_checked_at=last_checked_at,
            notice_worthy=notice_worthy,
            risk=(
                RiskSummaryResponse(
                    level=latest_risk.level,
                    reasons=[str(r) for r in (latest_risk.reasons or [])],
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
                )
                for c in confirmed_changes
            ],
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
    ) -> CreateReportResponse:
        client_ip = get_client_ip(request, cfg.trusted_proxy_list)
        allowed, retry_after = limiter.check(f"report:{client_ip}")
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )

        reason = payload.reason.strip()
        if not reason or len(reason) > 500:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Reason must be between 1 and 500 characters.",
            )

        link = db.execute(select(Link).where(Link.code == code)).scalar_one_or_none()
        if link is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Link not found.",
            )

        if payload.change_id is not None:
            change = db.execute(
                select(Change).where(Change.id == payload.change_id, Change.link_id == link.id)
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
        tags=["links"],
    )
    def delete_link(
        code: str,
        db: Annotated[Session, Depends(get_db)],
        authorization: Annotated[str | None, Header()] = None,
        x_owner_token: Annotated[str | None, Header()] = None,
    ) -> DeleteLinkResponse:
        token = _extract_bearer_token(authorization, x_owner_token)
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Owner token required.",
            )

        link = db.execute(select(Link).where(Link.code == code)).scalar_one_or_none()
        if link is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Link not found.",
            )

        if not verify_owner_token(token, link.owner_token_hash):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid owner token.",
            )

        if link.status != "deleted":
            link.status = "deleted"
            db.commit()

        return DeleteLinkResponse(code=link.code, status=link.status)

    # --- Protected Admin API (no default password) ---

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
    ) -> dict[str, str]:
        link = db.execute(select(Link).where(Link.code == code)).scalar_one_or_none()
        if link is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Link not found.")

        link.status = "blocked"
        link.next_check_at = None
        for rep in db.execute(select(Report).where(Report.link_id == link.id)).scalars().all():
            rep.resolved = True
        db.commit()
        return {"code": link.code, "status": link.status}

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

    @app.get("/{code}", tags=["redirects"])
    def redirect_link(
        code: str,
        db: Annotated[Session, Depends(get_db)],
    ) -> Response:
        if code.endswith("+") and len(code) > 1:
            web_base = cfg.web_base_url.rstrip("/")
            return RedirectResponse(
                url=f"{web_base}/{code}",
                status_code=status.HTTP_302_FOUND,
                headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"},
            )

        link = db.execute(select(Link).where(Link.code == code)).scalar_one_or_none()
        if link is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Link not found.",
            )

        if link.status in {"deleted", "blocked"}:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="This link is no longer available.",
            )

        web_base = cfg.web_base_url.rstrip("/")

        # Priority 1: High-risk warning page takes priority over the change notice.
        latest_risk = _load_latest_risk(db, link.id)
        if latest_risk is not None and latest_risk.level == "high":
            html_body = render_risk_warning_html(
                code=link.code,
                target_url=link.target_url,
                level=latest_risk.level,
                reasons=[str(r) for r in (latest_risk.reasons or [])],
                checked_at=latest_risk.checked_at,
                preview_url=f"{web_base}/{link.code}+",
            )
            return HTMLResponse(
                content=html_body,
                status_code=status.HTTP_200_OK,
                headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"},
            )

        # Priority 2: Stored worker-computed net changes (API only reads them, never classifies).
        net_notice_changes = _load_net_notice_changes(db, link.id)
        if net_notice_changes:
            latest_snap = db.execute(
                select(Snapshot)
                .where(Snapshot.link_id == link.id, Snapshot.is_candidate.is_(False))
                .order_by(Snapshot.fetched_at.desc(), Snapshot.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            html_body = render_change_notice_html(
                code=link.code,
                target_url=link.target_url,
                title=latest_snap.title if latest_snap is not None else None,
                changes=net_notice_changes,
                preview_url=f"{web_base}/{link.code}+",
            )
            return HTMLResponse(
                content=html_body,
                status_code=status.HTTP_200_OK,
                headers={"X-Robots-Tag": "noindex, nofollow", "Cache-Control": "no-store"},
            )

        return RedirectResponse(
            url=link.target_url,
            status_code=status.HTTP_302_FOUND,
            headers={"Cache-Control": "no-store"},
        )

    return app


app = create_app()
