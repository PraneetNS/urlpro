"""Create links, and name them: a code is unique within its domain."""

import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Domain, Job, Link, RiskCheck, User
from app.security import (
    CODE_LENGTH,
    OPT_IN_SHORT_CODE_LENGTH,
    TOKEN_URL_CODE_LENGTH,
    generate_code,
    generate_owner_token,
    hash_owner_token,
)
from app.threats import find_threat, open_redirect_target
from app.url_risk import assess_url_risk
from app.validation import URLValidationError, detect_sensitive_url_reason, validate_target_url

MAX_CODE_GENERATION_ATTEMPTS = 8

# First path segments used by the web app, the API or the web server.
RESERVED_CODES = frozenset(
    {
        "account",
        "admin",
        "api",
        "assets",
        "card",
        "check",
        "developer",
        "docs",
        "favicon",
        "feed",
        "health",
        "icon",
        "index",
        "internal",
        "live",
        "login",
        "manage",
        "manifest",
        "openapi",
        "p",
        "pages",
        "privacy",
        "ready",
        "redoc",
        "removal",
        "reset",
        "robots",
        "sitemap",
        "static",
        "stats",
        "sw",
        "terms",
        "tools",
        "watch",
    }
)
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,31}$")


def link_url(cfg: Settings, link: Link) -> str:
    base = f"https://{link.host}" if link.host else cfg.base_url.rstrip("/")
    return f"{base}/{link.code}"


def preview_url(cfg: Settings, link: Link) -> str:
    suffix = f"?domain={link.host}" if link.host else ""
    return f"{cfg.web_base_url.rstrip('/')}/{link.code}+{suffix}"


def load_link_or_404(db: Session, code: str, host: str | None = None) -> Link:
    stmt = select(Link).where(Link.code == code, Link.parent_id.is_(None))
    if host is None:
        stmt = stmt.where(Link.domain_id.is_(None))
    else:
        stmt = stmt.join(Domain, Domain.id == Link.domain_id).where(
            Domain.hostname == host.lower(), Domain.verified_at.is_not(None)
        )
    link = db.execute(stmt).scalar_one_or_none()
    if link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Link not found.")
    return link


def custom_host(cfg: Settings, hostname: str | None) -> str | None:
    """The custom domain a request is for, or None for our own name.

    Names without a dot and IP addresses are how we are reached inside the network. They
    can never be custom domains.
    """
    host = (hostname or "").lower().rstrip(".")
    if "." not in host or host in cfg.own_domain_set:
        return None
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return host
    return None


def check_target(cfg: Settings, db: Session, url: str) -> str:
    """Validate a destination. Links to our custom domains could loop, like links to us."""
    try:
        target = validate_target_url(
            url,
            own_domains=cfg.own_domain_set,
            blocked_shorteners=cfg.blocked_shortener_set,
        )
        host = custom_host(cfg, urlsplit(target).hostname)
        if (
            host
            and db.execute(
                select(Domain.id).where(Domain.hostname == host, Domain.verified_at.is_not(None))
            ).first()
        ):
            raise URLValidationError("Links to our own domain are not allowed.")
        redirect_to = open_redirect_target(target)
        if redirect_to is not None:
            raise URLValidationError(
                f"This address only redirects to {redirect_to}. Shorten the final address instead."
            )
        if find_threat(db, target) is not None:
            raise URLValidationError("This address is on a threat list and cannot be shortened.")
    except URLValidationError as exc:
        raise _unprocessable(str(exc)) from exc
    return target


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def check_slug(slug: str) -> None:
    if not _SLUG_RE.match(slug):
        raise _unprocessable("A name needs 3 to 32 letters, digits, hyphens or underscores.")
    if slug.lower() in RESERVED_CODES:
        raise _unprocessable("This name is reserved.")


@dataclass(frozen=True)
class NewLink:
    link: Link
    owner_token: str
    warnings: list[str] = field(default_factory=list)


def create_link(
    db: Session,
    cfg: Settings,
    *,
    url: str,
    user: User | None,
    code_generator: Callable[[], str],
    slug: str | None = None,
    domain: str | None = None,
    short_code_length: int | None = None,
) -> NewLink:
    """Create a link with its first risk check and snapshot job. The caller commits."""
    target_url = check_target(cfg, db, url)
    domain_row = _owned_domain(db, user, domain) if domain else None
    if slug is not None:
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Sign in to choose your own link name.",
            )
        check_slug(slug)

    skip_reason = detect_sensitive_url_reason(target_url)
    risk = assess_url_risk(target_url)
    owner_token = generate_owner_token()
    if skip_reason is not None:
        target_length = TOKEN_URL_CODE_LENGTH
    elif short_code_length == OPT_IN_SHORT_CODE_LENGTH:
        target_length = OPT_IN_SHORT_CODE_LENGTH
    else:
        target_length = CODE_LENGTH

    for _ in range(1 if slug else MAX_CODE_GENERATION_ATTEMPTS):
        if slug:
            code = slug
        elif code_generator is generate_code:
            code = generate_code(target_length)
        else:
            code = code_generator()
        if code.lower() in RESERVED_CODES:
            continue
        link = Link(
            code=code,
            target_url=target_url,
            status="active",
            owner_token_hash=hash_owner_token(owner_token),
            snapshot_skip_reason=skip_reason,
            owner_id=user.id if user is not None else None,
            domain_id=domain_row.id if domain_row is not None else None,
        )
        try:
            with db.begin_nested():
                db.add(link)
                db.flush()
        except IntegrityError:
            continue
        db.add(RiskCheck(link_id=link.id, level=risk.level, reasons=risk.reasons))
        if skip_reason is None:
            db.add(Job(type="initial_snapshot", link_id=link.id, status="pending", attempts=0))
        db.flush()
        warnings: list[str] = []
        if skip_reason:
            warnings.append(f"{skip_reason} ShortTrace will not fetch or snapshot this link.")
        elif not slug and target_length == OPT_IN_SHORT_CODE_LENGTH:
            warnings.append(
                "4-character links are guessable. Do not use them for private pages."
            )
        return NewLink(link, owner_token, warnings)

    if slug:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This link name is already taken."
        )
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Could not allocate a unique short code. Please retry.",
    )


def _owned_domain(db: Session, user: User | None, hostname: str) -> Domain:
    row = None
    if user is not None:
        row = db.execute(
            select(Domain).where(
                Domain.user_id == user.id,
                Domain.hostname == hostname.strip().lower(),
                Domain.verified_at.is_not(None),
            )
        ).scalar_one_or_none()
    if row is None:
        raise _unprocessable("This is not one of your verified domains.")
    return row
