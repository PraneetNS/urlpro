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
from app.models import Change, Job, Link, Report, Snapshot
from app.notice import (
    NOTICE_WORTHY_KINDS,
    NoticeChangeItem,
    is_notice_worthy,
    render_change_notice_html,
)
from app.rate_limit import InMemoryRateLimiter, get_client_ip
from app.security import (
    generate_code,
    generate_owner_token,
    hash_owner_token,
    verify_owner_token,
)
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
    changes: list[ChangeItemResponse]


class CreateReportRequest(BaseModel):
    reason: str
    change_id: int | None = None


class CreateReportResponse(BaseModel):
    id: int
    link_code: str
    reason: str
    change_id: int | None


def _extract_owner_token(
    authorization: str | None,
    x_owner_token: str | None,
) -> str | None:
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    if x_owner_token and x_owner_token.strip():
        return x_owner_token.strip()
    return None


def _load_confirmed_changes(db: Session, link_id: int) -> list[NoticeChangeItem]:
    rows = db.execute(
        select(Change)
        .where(Change.link_id == link_id, Change.confirmed.is_(True))
        .order_by(Change.id.desc())
    ).scalars().all()
    if not rows:
        return []

    snap_ids = {r.from_snapshot for r in rows} | {r.to_snapshot for r in rows}
    snaps = {
        s.id: s
        for s in db.execute(select(Snapshot).where(Snapshot.id.in_(snap_ids))).scalars().all()
    }
    return [
        NoticeChangeItem(
            id=r.id,
            kind=r.kind,
            before_excerpt=r.before_excerpt,
            after_excerpt=r.after_excerpt,
            importance=r.importance,
            from_fetched_at=snaps[r.from_snapshot].fetched_at if r.from_snapshot in snaps else None,
            to_fetched_at=snaps[r.to_snapshot].fetched_at if r.to_snapshot in snaps else None,
        )
        for r in rows
    ]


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
            warnings.append(
                f"{skip_reason} Receipts will not fetch or snapshot this link."
            )

        owner_token = generate_owner_token()
        owner_token_hash = hash_owner_token(owner_token)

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

        accepted_snaps = db.execute(
            select(Snapshot)
            .where(Snapshot.link_id == link.id, Snapshot.is_candidate.is_(False))
            .order_by(Snapshot.fetched_at.asc(), Snapshot.id.asc())
        ).scalars().all()

        first_seen_at = accepted_snaps[0].fetched_at if accepted_snaps else None
        last_checked_at = accepted_snaps[-1].fetched_at if accepted_snaps else None
        latest_title = accepted_snaps[-1].title if accepted_snaps else None

        confirmed_changes = _load_confirmed_changes(db, link.id)
        notice_worthy = any(is_notice_worthy(c.kind) for c in confirmed_changes)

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
            changes=[
                ChangeItemResponse(
                    id=c.id,
                    kind=c.kind,
                    before_excerpt=c.before_excerpt,
                    after_excerpt=c.after_excerpt,
                    importance=c.importance,
                    from_fetched_at=c.from_fetched_at,
                    to_fetched_at=c.to_fetched_at,
                    notice_worthy=is_notice_worthy(c.kind),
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
        token = _extract_owner_token(authorization, x_owner_token)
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

        confirmed_changes = _load_confirmed_changes(db, link.id)
        notice_changes = [c for c in confirmed_changes if c.kind in NOTICE_WORTHY_KINDS]
        if notice_changes:
            latest_snap = db.execute(
                select(Snapshot)
                .where(Snapshot.link_id == link.id, Snapshot.is_candidate.is_(False))
                .order_by(Snapshot.fetched_at.desc(), Snapshot.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            web_base = cfg.web_base_url.rstrip("/")
            html_body = render_change_notice_html(
                code=link.code,
                target_url=link.target_url,
                title=latest_snap.title if latest_snap else None,
                changes=notice_changes,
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
