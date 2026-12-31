from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import check_db_connection, get_db
from app.models import Job, Link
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
    ) -> RedirectResponse:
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

        return RedirectResponse(
            url=link.target_url,
            status_code=status.HTTP_302_FOUND,
            headers={"Cache-Control": "no-store"},
        )

    return app


app = create_app()
