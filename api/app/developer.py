"""Custom domains, API tokens, webhooks and bulk creation."""

import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import dns.exception
import dns.resolver
from fastapi import Depends, FastAPI, Header, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.accounts import (
    TOKEN_PREFIX,
    Scope,
    as_utc,
    build_origin_check,
    require_session_user,
    require_user,
    too_many_attempts,
)
from app.config import Settings
from app.db import get_db
from app.idempotency import claim_key
from app.links import create_link, custom_host, link_url
from app.models import ApiToken, Delivery, Domain, Link, User, Webhook
from app.security import hash_token
from app.throttle import Limit, reserve_attempt
from app.validation import URLValidationError, validate_target_url

WebhookEvent = Literal["link.click_milestone", "link.broken", "link.flagged"]
TxtLookup = Callable[[str], list[str]]

MAX_PER_USER = 20
MAX_BULK_LINKS = 100
BULK_LINKS_PER_HOUR = 1000
_HOSTNAME_RE = re.compile(
    r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$"
)


def lookup_txt(name: str) -> list[str]:
    try:
        answer = dns.resolver.resolve(name, "TXT", lifetime=5.0)
    except dns.exception.DNSException:
        return []
    return [b"".join(record.strings).decode("utf-8", "replace") for record in answer]


class DomainRequest(BaseModel):
    hostname: str


class DomainItem(BaseModel):
    hostname: str
    verified: bool
    txt_name: str
    txt_value: str


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=80)]
    scopes: Annotated[list[Scope], Field(min_length=1)]
    expires_in_days: Annotated[StrictInt, Field(ge=1, le=3650)] | None = None


class TokenItem(BaseModel):
    id: int
    name: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime | None


class CreatedToken(TokenItem):
    token: str


class WebhookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    events: Annotated[list[WebhookEvent], Field(min_length=1)]


class WebhookItem(BaseModel):
    id: int
    url: str
    events: list[str]


class CreatedWebhook(WebhookItem):
    secret: str


class DeliveryItem(BaseModel):
    event: str
    status: str
    attempts: int
    response_status: int | None
    last_error: str | None
    created_at: datetime


class BulkItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    slug: str | None = None


class BulkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    links: Annotated[list[BulkItem], Field(min_length=1, max_length=MAX_BULK_LINKS)]
    domain: str | None = None


class BulkResult(BaseModel):
    url: str
    code: str | None = None
    short_url: str | None = None
    error: str | None = None


class BulkResponse(BaseModel):
    results: list[BulkResult]


def register_developer_routes(
    app: FastAPI,
    cfg: Settings,
    *,
    code_generator: Callable[[], str],
    txt_lookup: TxtLookup = lookup_txt,
) -> None:
    check_origin = Depends(build_origin_check(cfg))
    DbSession = Annotated[Session, Depends(get_db)]
    DomainUser = Annotated[User, Depends(require_user("domains"))]
    WebhookUser = Annotated[User, Depends(require_user("webhooks"))]
    # A leaked token must not be able to make more tokens.
    SessionUser = Annotated[User, Depends(require_session_user)]

    def refuse_too_many(db: Session, model: type, user: User) -> None:
        count = db.execute(
            select(func.count()).select_from(model).where(model.user_id == user.id)
        ).scalar_one()
        if count >= MAX_PER_USER:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"You can have at most {MAX_PER_USER} of these.",
            )

    # --- Domains ---

    def describe_domain(domain: Domain) -> DomainItem:
        return DomainItem(
            hostname=domain.hostname,
            verified=domain.verified_at is not None,
            txt_name=f"_shorttrace.{domain.hostname}",
            txt_value=f"shorttrace-verify={domain.verify_token}",
        )

    def own_domain(db: Session, user: User, hostname: str) -> Domain:
        domain = db.execute(
            select(Domain).where(Domain.user_id == user.id, Domain.hostname == hostname.lower())
        ).scalar_one_or_none()
        if domain is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Domain not found.")
        return domain

    @app.get("/api/domains", response_model=list[DomainItem], tags=["developer"])
    def list_domains(user: DomainUser, db: DbSession) -> list[DomainItem]:
        rows = db.execute(
            select(Domain).where(Domain.user_id == user.id).order_by(Domain.hostname)
        ).scalars()
        return [describe_domain(d) for d in rows]

    @app.post(
        "/api/domains",
        response_model=DomainItem,
        status_code=status.HTTP_201_CREATED,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def add_domain(payload: DomainRequest, user: DomainUser, db: DbSession) -> DomainItem:
        hostname = payload.hostname.strip().lower().rstrip(".")
        try:
            hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError:
            hostname = ""
        taken_names = cfg.own_domain_set | cfg.blocked_shortener_set
        if (
            not _HOSTNAME_RE.match(hostname)
            or custom_host(cfg, hostname) is None
            or any(hostname == name or hostname.endswith(f".{name}") for name in taken_names)
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Enter a domain name you own, such as go.example.com.",
            )
        refuse_too_many(db, Domain, user)
        domain = Domain(user_id=user.id, hostname=hostname, verify_token=secrets.token_urlsafe(24))
        db.add(domain)
        try:
            db.commit()
        except IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="You already added this domain."
            ) from exc
        return describe_domain(domain)

    @app.post(
        "/api/domains/{hostname}/verify",
        response_model=DomainItem,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def verify_domain(hostname: str, user: DomainUser, db: DbSession) -> DomainItem:
        domain = own_domain(db, user, hostname)
        if domain.verified_at is not None:
            return describe_domain(domain)
        retry_after = reserve_attempt(db, [Limit("verify_domain", str(user.id), 30, 3600)])
        if retry_after is not None:
            raise too_many_attempts(retry_after)
        expected = describe_domain(domain)
        if expected.txt_value not in txt_lookup(expected.txt_name):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"We did not find the TXT record at {expected.txt_name} yet. "
                    "DNS changes can take a while."
                ),
            )
        domain.verified_at = datetime.now(UTC)
        try:
            db.commit()
        except IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Another account has already verified this domain.",
            ) from exc
        return describe_domain(domain)

    @app.delete(
        "/api/domains/{hostname}",
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def remove_domain(hostname: str, user: DomainUser, db: DbSession) -> Response:
        domain = own_domain(db, user, hostname)
        in_use = db.execute(
            select(Link.id).where(Link.domain_id == domain.id, Link.status != "deleted")
        ).first()
        if in_use is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Delete the links on this domain first.",
            )
        db.delete(domain)
        db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/internal/tls-check", include_in_schema=False)
    def tls_check(domain: str, db: DbSession) -> Response:
        """Asked by the web server before it requests a certificate for a name."""
        known = db.execute(
            select(Domain.id).where(
                Domain.hostname == domain.lower().rstrip("."), Domain.verified_at.is_not(None)
            )
        ).first()
        return Response(status_code=200 if known else 404)

    # --- Tokens ---

    def describe_token(token: ApiToken) -> dict:
        return {
            "id": token.id,
            "name": token.name,
            "scopes": token.scopes,
            "created_at": as_utc(token.created_at),
            "expires_at": as_utc(token.expires_at),
        }

    @app.get("/api/tokens", response_model=list[TokenItem], tags=["developer"])
    def list_tokens(user: SessionUser, db: DbSession) -> list[dict]:
        rows = db.execute(
            select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.id)
        ).scalars()
        return [describe_token(t) for t in rows]

    @app.post(
        "/api/tokens",
        response_model=CreatedToken,
        status_code=status.HTTP_201_CREATED,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def create_token(payload: TokenRequest, user: SessionUser, db: DbSession) -> dict:
        refuse_too_many(db, ApiToken, user)
        raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        days = payload.expires_in_days
        token = ApiToken(
            user_id=user.id,
            name=payload.name.strip() or "Token",
            token_hash=hash_token(raw),
            scopes=sorted(set(payload.scopes)),
            created_at=now,
            expires_at=now + timedelta(days=days) if days else None,
        )
        db.add(token)
        db.commit()
        return {**describe_token(token), "token": raw}

    @app.delete(
        "/api/tokens/{token_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def revoke_token(token_id: int, user: SessionUser, db: DbSession) -> Response:
        found = db.execute(
            delete(ApiToken).where(ApiToken.id == token_id, ApiToken.user_id == user.id)
        )
        db.commit()
        if not found.rowcount:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found.")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    # --- Webhooks ---

    def own_webhook(db: Session, user: User, webhook_id: int) -> Webhook:
        webhook = db.execute(
            select(Webhook).where(Webhook.id == webhook_id, Webhook.user_id == user.id)
        ).scalar_one_or_none()
        if webhook is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook not found.")
        return webhook

    @app.get("/api/webhooks", response_model=list[WebhookItem], tags=["developer"])
    def list_webhooks(user: WebhookUser, db: DbSession) -> list[WebhookItem]:
        rows = db.execute(
            select(Webhook).where(Webhook.user_id == user.id).order_by(Webhook.id)
        ).scalars()
        return [WebhookItem(id=w.id, url=w.url, events=w.events) for w in rows]

    @app.post(
        "/api/webhooks",
        response_model=CreatedWebhook,
        status_code=status.HTTP_201_CREATED,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def create_webhook(payload: WebhookRequest, user: WebhookUser, db: DbSession) -> CreatedWebhook:
        try:
            url = validate_target_url(
                payload.url, own_domains=cfg.own_domain_set, blocked_shorteners=set()
            )
            if not url.lower().startswith("https://"):
                raise URLValidationError("Webhook addresses must use https.")
        except URLValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        refuse_too_many(db, Webhook, user)
        webhook = Webhook(
            user_id=user.id,
            url=url,
            secret=f"whsec_{secrets.token_urlsafe(32)}",
            events=sorted(set(payload.events)),
        )
        db.add(webhook)
        db.commit()
        return CreatedWebhook(
            id=webhook.id, url=webhook.url, events=webhook.events, secret=webhook.secret
        )

    @app.delete(
        "/api/webhooks/{webhook_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def delete_webhook(webhook_id: int, user: WebhookUser, db: DbSession) -> Response:
        db.delete(own_webhook(db, user, webhook_id))
        db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post(
        "/api/webhooks/{webhook_id}/test",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def test_webhook(webhook_id: int, user: WebhookUser, db: DbSession) -> dict[str, bool]:
        webhook = own_webhook(db, user, webhook_id)
        retry_after = reserve_attempt(db, [Limit("webhook_test", str(user.id), 20, 3600)])
        if retry_after is not None:
            raise too_many_attempts(retry_after)
        db.add(
            Delivery(
                webhook_id=webhook.id,
                event="ping",
                event_key=f"ping:{secrets.token_hex(8)}",
                payload={"event": "ping"},
            )
        )
        db.commit()
        return {"queued": True}

    @app.get(
        "/api/webhooks/{webhook_id}/deliveries",
        response_model=list[DeliveryItem],
        tags=["developer"],
    )
    def list_deliveries(webhook_id: int, user: WebhookUser, db: DbSession) -> list[DeliveryItem]:
        webhook = own_webhook(db, user, webhook_id)
        rows = db.execute(
            select(Delivery)
            .where(Delivery.webhook_id == webhook.id)
            .order_by(Delivery.id.desc())
            .limit(50)
        ).scalars()
        return [
            DeliveryItem(
                event=d.event,
                status=d.status,
                attempts=d.attempts,
                response_status=d.response_status,
                last_error=d.last_error,
                created_at=as_utc(d.created_at),
            )
            for d in rows
        ]

    # --- Bulk creation ---

    @app.post(
        "/api/links/bulk",
        response_model=BulkResponse,
        dependencies=[check_origin],
        tags=["developer"],
    )
    def bulk_create(
        payload: BulkRequest,
        user: Annotated[User, Depends(require_user("links:write"))],
        db: DbSession,
        idempotency_key: Annotated[str | None, Header()] = None,
    ) -> BulkResponse:
        """Create many links. One bad URL does not stop the others."""
        limit = Limit("bulk_links", str(user.id), BULK_LINKS_PER_HOUR, 3600)
        retry_after = reserve_attempt(db, [limit], cost=len(payload.links))
        if retry_after is not None:
            raise too_many_attempts(retry_after)
        record = None
        if idempotency_key is not None:
            record, earlier = claim_key(
                db,
                scope=f"user:{user.id}",
                key=idempotency_key,
                endpoint="bulk",
                payload=payload,
            )
            if record is None:
                db.rollback()
                return BulkResponse.model_validate(earlier)

        results = []
        for item in payload.links:
            try:
                new = create_link(
                    db,
                    cfg,
                    url=item.url,
                    user=user,
                    code_generator=code_generator,
                    slug=item.slug,
                    domain=payload.domain,
                )
            except HTTPException as exc:
                results.append(BulkResult(url=item.url, error=str(exc.detail)))
            else:
                results.append(
                    BulkResult(url=item.url, code=new.link.code, short_url=link_url(cfg, new.link))
                )
        response = BulkResponse(results=results)
        if record is not None:
            record.response = response.model_dump(mode="json")
        db.commit()
        return response


def queue_flagged(db: Session, link: Link, *, reason: str) -> None:
    """Tell the owner's webhooks that a link was blocked. The caller commits."""
    if link.owner_id is None:
        return
    webhooks = db.execute(select(Webhook).where(Webhook.user_id == link.owner_id)).scalars().all()
    for webhook in webhooks:
        if "link.flagged" in webhook.events:
            db.add(
                Delivery(
                    webhook_id=webhook.id,
                    event="link.flagged",
                    event_key=f"flagged:{link.id}:blocked:{secrets.token_hex(4)}",
                    payload={
                        "event": "link.flagged",
                        "code": link.code,
                        "domain": link.host,
                        "level": "blocked",
                        "reasons": [reason],
                    },
                )
            )
