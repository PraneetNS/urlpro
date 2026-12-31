"""Owner controls for a link, and the access rules applied to each visit."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, StringConstraints
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.accounts import (
    Scope,
    as_utc,
    authorize_owner,
    build_origin_check,
    extract_bearer_token,
    optional_user,
    too_many_attempts,
)
from app.analytics import Days, StatsResponse, build_stats, classify_visit
from app.config import Settings
from app.db import get_db
from app.hot_cache import HotCache
from app.links import check_target, link_url, load_link_or_404
from app.models import Change, GateCode, Job, Link, LinkEdit, NetChange, RiskCheck, Snapshot, User
from app.routing import (
    RoutingRequest,
    get_geoip,
    load_children,
    load_rules,
    load_variants,
    replace_routing,
)
from app.security import (
    generate_gate_code,
    hash_password,
    hash_token,
    normalize_gate_code,
    verify_password,
)
from app.throttle import Limit, client_subject, reserve_attempt
from app.url_risk import assess_url_risk
from app.validation import detect_sensitive_url_reason

Availability = Literal["open", "disabled", "scheduled", "expired", "exhausted"]

MIN_GATE_PASSWORD_LENGTH = 8
MAX_GATE_SECRET_LENGTH = 256
MAX_GATE_FORM_BYTES = 4096
MAX_UNUSED_GATE_CODES = 200
# Namespace for the per-link advisory lock.
_OWNER_CHANGE_LOCK = 7001


class GateSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["password", "code"]
    password: str | None = None


CardTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
CardDescription = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]


class UpdateLinkRequest(BaseModel):
    """Only the fields that are sent change. Sending null clears a control."""

    model_config = ConfigDict(extra="forbid")

    target_url: str | None = None
    redirect_type: Literal[301, 302] | None = None
    starts_at: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None
    max_clicks: Annotated[StrictInt, Field(ge=1, le=1_000_000_000)] | None = None
    gate: GateSettings | None = None
    card_title: CardTitle | None = None
    card_description: CardDescription | None = None


class LinkEditItem(BaseModel):
    old_url: str | None
    new_url: str | None
    edited_at: datetime


class RuleItem(BaseModel):
    url: str
    device: str | None
    os: str | None
    country: str | None
    region: str | None
    language: str | None


class VariantItem(BaseModel):
    url: str
    weight: int


class ManagedLinkResponse(BaseModel):
    code: str
    domain: str | None
    short_url: str
    target_url: str
    status: str
    availability: Availability
    redirect_type: int
    starts_at: datetime | None
    expires_at: datetime | None
    max_clicks: int | None
    click_count: int
    gate_type: str | None
    unused_gate_codes: int
    claimed: bool
    card_title: str | None
    card_description: str | None
    edits: list[LinkEditItem]
    rules: list[RuleItem]
    variants: list[VariantItem]
    warnings: list[str] = []


class CreateGateCodesRequest(BaseModel):
    count: Annotated[StrictInt, Field(ge=1, le=50)] = 1


class GateCodesResponse(BaseModel):
    codes: list[str]


# --- Rules for one visit ---


def link_availability(link: Link, now: datetime) -> Availability:
    starts_at, expires_at = as_utc(link.starts_at), as_utc(link.expires_at)
    if link.disabled_at is not None:
        return "disabled"
    if starts_at is not None and now < starts_at:
        return "scheduled"
    if expires_at is not None and now >= expires_at:
        return "expired"
    if link.max_clicks is not None and link.click_count >= link.max_clicks:
        return "exhausted"
    return "open"


def hides_destination(link: Link, now: datetime) -> bool:
    """A public preview must not hand out what a gate or a future start time protects."""
    return link.gate_type is not None or link_availability(link, now) == "scheduled"


def is_automated_visit(request: Request) -> bool:
    """Known unfurlers, crawlers and browser prefetches, which must not use up clicks."""
    return classify_visit(request) != "human"


def take_click(db: Session, link: Link) -> bool:
    """Use one click if any is left. The caller commits.

    One conditional UPDATE both checks and counts, so parallel visits cannot pass the cap.
    """
    if link.max_clicks is None:
        return True
    result = db.execute(
        update(Link)
        .where(
            Link.id == link.id,
            Link.status.in_(("active", "dead")),
            Link.disabled_at.is_(None),
            or_(Link.max_clicks.is_(None), Link.click_count < Link.max_clicks),
        )
        .values(click_count=Link.click_count + 1)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def read_gate_secret(request: Request) -> str:
    """Read the gate form without buffering more than a few KB."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_GATE_FORM_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Form is too large."
            )
    values = parse_qs(body.decode("utf-8", errors="replace")).get("secret", [])
    return values[0] if values else ""


def gate_limits(link: Link, client_ip: str) -> list[Limit]:
    """Limit guesses per visitor, plus a ceiling per link for guessable passwords.

    One-time codes are random and long, so they skip the ceiling: it would only let a
    stranger lock everyone else out.
    """
    limits = [Limit("gate_ip", f"{link.id}|{client_subject(client_ip)}", 5, 900)]
    if link.gate_type == "password":
        limits.append(Limit("gate_link", str(link.id), 100, 900))
    return limits


def check_gate_secret(db: Session, link: Link, secret: str) -> bool:
    """Check a password, or use up a one-time code. The caller commits."""
    if not secret or len(secret) > MAX_GATE_SECRET_LENGTH:
        return False
    if link.gate_type == "password":
        return link.gate_hash is not None and verify_password(secret, link.gate_hash)
    result = db.execute(
        update(GateCode)
        .where(
            GateCode.link_id == link.id,
            GateCode.code_hash == hash_token(normalize_gate_code(secret)),
            GateCode.used_at.is_(None),
        )
        .values(used_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


# --- Owner API ---


def _change_destination(db: Session, link: Link, new_url: str, now: datetime) -> None:
    """Point the link elsewhere and treat the new page as unseen.

    destination_rev separates observations of the new page from those of the old one, so two
    different pages are never compared. Confirmed changes seen earlier stay on the receipt.
    """
    db.add(LinkEdit(link_id=link.id, old_url=link.target_url, new_url=new_url, edited_at=now))
    # A worker still busy with the old page loses its claim and cannot store its result.
    db.execute(
        update(Job)
        .where(Job.link_id == link.id, Job.status.in_(("pending", "running")))
        .values(status="completed", locked_at=None, last_error="Superseded by a destination edit.")
        .execution_options(synchronize_session=False)
    )
    db.execute(delete(NetChange).where(NetChange.link_id == link.id))
    db.execute(delete(Change).where(Change.link_id == link.id, Change.confirmed.is_(False)))
    db.execute(delete(Snapshot).where(Snapshot.link_id == link.id, Snapshot.is_candidate.is_(True)))

    link.target_url = new_url
    link.destination_rev += 1
    link.destination_changed_at = now
    link.status = "active"
    link.consecutive_failures = 0
    link.first_failure_at = None
    link.next_check_at = None
    link.snapshot_skip_reason = detect_sensitive_url_reason(new_url)
    # An administrator cleared the old address, not this one.
    link.threat_exempt = False

    risk = assess_url_risk(new_url)
    db.add(
        RiskCheck(
            link_id=link.id,
            level=risk.level,
            reasons=risk.reasons,
            destination_rev=link.destination_rev,
        )
    )
    if link.snapshot_skip_reason is None:
        db.add(Job(type="initial_snapshot", link_id=link.id, status="pending", attempts=0))


def _apply_gate(db: Session, link: Link, gate: GateSettings | None) -> None:
    if gate is not None and gate.type == "code":
        if gate.password is not None:
            raise _unprocessable("A one-time-code gate does not take a password.")
        link.gate_type, link.gate_hash = "code", None
        return
    if gate is not None:
        password = gate.password or ""
        if not MIN_GATE_PASSWORD_LENGTH <= len(password) <= MAX_GATE_SECRET_LENGTH:
            raise _unprocessable(
                f"Gate password must be {MIN_GATE_PASSWORD_LENGTH} to "
                f"{MAX_GATE_SECRET_LENGTH} characters."
            )
        link.gate_type, link.gate_hash = "password", hash_password(password)
    else:
        link.gate_type, link.gate_hash = None, None
    db.execute(delete(GateCode).where(GateCode.link_id == link.id))


def _check_permanent_allowed(db: Session, link: Link) -> None:
    if link.redirect_type != 301:
        return
    blockers = [
        name
        for name, present in (
            ("a start time", link.starts_at is not None),
            ("an expiry", link.expires_at is not None),
            ("a click cap", link.max_clicks is not None),
            ("an access gate", link.gate_type is not None),
            ("routing rules", link.has_routing),
            ("an edited destination", link.destination_rev > 0 or _was_edited(db, link)),
        )
        if present
    ]
    if blockers:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"A permanent (301) redirect cannot be used with {', '.join(blockers)}. "
                "Use 302 instead."
            ),
        )


def _was_edited(db: Session, link: Link) -> bool:
    return db.execute(select(LinkEdit.id).where(LinkEdit.link_id == link.id)).first() is not None


def _unprocessable(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def load_link_edits(db: Session, link_id: int) -> list[LinkEdit]:
    return list(
        db.execute(select(LinkEdit).where(LinkEdit.link_id == link_id).order_by(LinkEdit.id.desc()))
        .scalars()
        .all()
    )


def register_link_control_routes(app: FastAPI, cfg: Settings, cache: HotCache) -> None:
    check_origin = Depends(build_origin_check(cfg))

    def owned_by(scope: Scope) -> Callable[..., Link]:
        def owned_link(
            code: str,
            db: Annotated[Session, Depends(get_db)],
            user: Annotated[User | None, Depends(optional_user(scope))],
            domain: str | None = None,
            authorization: Annotated[str | None, Header()] = None,
            x_owner_token: Annotated[str | None, Header()] = None,
        ) -> Link:
            link = load_link_or_404(db, code, domain)
            token = extract_bearer_token(authorization, x_owner_token)
            authorize_owner(link, token=token, user=user)
            if link.status == "deleted":
                raise HTTPException(
                    status_code=status.HTTP_410_GONE, detail="This link has been deleted."
                )
            return link

        return owned_link

    OwnedLink = Annotated[Link, Depends(owned_by("links:write"))]
    ReadableLink = Annotated[Link, Depends(owned_by("links:read"))]
    LinkWithStats = Annotated[Link, Depends(owned_by("stats:read"))]

    def lock(db: Session, link: Link) -> Link:
        """Take this link for one owner change at a time.

        Jobs are locked before the link because the worker takes them in that order. Each
        edit also adds a job, so that order alone would let two edits deadlock; the advisory
        lock queues them first. SQLite, used in unit tests, has no such lock.
        """
        if db.get_bind().dialect.name == "postgresql":
            db.execute(select(func.pg_advisory_xact_lock(_OWNER_CHANGE_LOCK, link.id % 2**31)))
        db.execute(
            select(Job.id)
            .where(Job.link_id == link.id, Job.status.in_(("pending", "running")))
            .order_by(Job.id)
            .with_for_update()
        ).all()
        locked = db.execute(
            select(Link)
            .where(Link.id == link.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        ).scalar_one()
        if locked.status == "deleted":
            raise HTTPException(
                status_code=status.HTTP_410_GONE, detail="This link has been deleted."
            )
        return locked

    def count_new_destination(db: Session, link: Link) -> None:
        """Every new destination makes the worker fetch a page, so they are limited per link."""
        retry_after = reserve_attempt(db, [Limit("edit_link", str(link.id), 30, 3600)])
        if retry_after is not None:
            raise too_many_attempts(retry_after)

    def refuse_if_blocked(link: Link) -> None:
        if link.status == "blocked":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This link was blocked by an administrator and cannot be changed.",
            )

    def unused_codes(db: Session, link: Link) -> int:
        return int(
            db.execute(
                select(func.count())
                .select_from(GateCode)
                .where(GateCode.link_id == link.id, GateCode.used_at.is_(None))
            ).scalar_one()
        )

    def describe(db: Session, link: Link, warnings: list[str] | None = None) -> ManagedLinkResponse:
        urls = {c.id: c.target_url for c in (link, *load_children(db, link.id))}
        return ManagedLinkResponse(
            code=link.code,
            domain=link.host,
            short_url=link_url(cfg, link),
            target_url=link.target_url,
            status=link.status,
            availability=link_availability(link, datetime.now(UTC)),
            redirect_type=link.redirect_type,
            starts_at=as_utc(link.starts_at),
            expires_at=as_utc(link.expires_at),
            max_clicks=link.max_clicks,
            click_count=link.click_count,
            gate_type=link.gate_type,
            unused_gate_codes=unused_codes(db, link),
            claimed=link.owner_id is not None,
            card_title=link.card_title,
            card_description=link.card_description,
            edits=[
                LinkEditItem(old_url=e.old_url, new_url=e.new_url, edited_at=as_utc(e.edited_at))
                for e in load_link_edits(db, link.id)
            ],
            rules=[
                RuleItem(
                    url=urls[r.destination_id],
                    device=r.device,
                    os=r.os,
                    country=r.country,
                    region=r.region,
                    language=r.language,
                )
                for r in load_rules(db, link.id)
            ],
            variants=[
                VariantItem(url=urls[v.destination_id], weight=v.weight)
                for v in load_variants(db, link.id)
            ],
            warnings=warnings or [],
        )

    @app.get("/api/links/{code}/manage", response_model=ManagedLinkResponse, tags=["owner"])
    def manage_link(
        link: ReadableLink, db: Annotated[Session, Depends(get_db)]
    ) -> ManagedLinkResponse:
        return describe(db, link)

    @app.get("/api/links/{code}/stats", response_model=StatsResponse, tags=["owner"])
    def link_stats(
        link: LinkWithStats, db: Annotated[Session, Depends(get_db)], days: Days = 30
    ) -> StatsResponse:
        return build_stats(db, link, days, enabled=cache.enabled)

    @app.patch(
        "/api/links/{code}",
        response_model=ManagedLinkResponse,
        dependencies=[check_origin],
        tags=["owner"],
    )
    def update_link(
        payload: UpdateLinkRequest,
        link: OwnedLink,
        db: Annotated[Session, Depends(get_db)],
    ) -> ManagedLinkResponse:
        sent = payload.model_fields_set
        now = datetime.now(UTC)
        warnings: list[str] = []

        new_url: str | None = None
        if "target_url" in sent:
            new_url = check_target(cfg, db, payload.target_url or "")
            if new_url != link.target_url:
                count_new_destination(db, link)
        if "redirect_type" in sent and payload.redirect_type is None:
            raise _unprocessable("redirect_type must be 301 or 302.")
        if payload.expires_at is not None and payload.expires_at <= now:
            raise _unprocessable("Expiry must be in the future. To stop a link now, disable it.")

        link = lock(db, link)
        refuse_if_blocked(link)

        if "starts_at" in sent:
            link.starts_at = payload.starts_at
        if "expires_at" in sent:
            link.expires_at = payload.expires_at
        starts_at, expires_at = as_utc(link.starts_at), as_utc(link.expires_at)
        if starts_at is not None and expires_at is not None and starts_at >= expires_at:
            raise _unprocessable("The start time must be before the expiry.")
        if "max_clicks" in sent:
            link.max_clicks = payload.max_clicks
        if "card_title" in sent:
            link.card_title = payload.card_title
        if "card_description" in sent:
            link.card_description = payload.card_description or None
        if "gate" in sent:
            _apply_gate(db, link, payload.gate)
        if payload.redirect_type is not None:
            link.redirect_type = payload.redirect_type
        if new_url is not None and new_url != link.target_url:
            _change_destination(db, link, new_url, now)
            if link.snapshot_skip_reason is not None:
                warnings.append(
                    f"{link.snapshot_skip_reason} ShortTrace will not fetch or snapshot this link."
                )
        _check_permanent_allowed(db, link)
        if payload.redirect_type == 301:
            warnings.append(
                "Browsers may remember a 301 and skip later warnings, edits and disabling."
            )
        db.commit()
        cache.purge(link.key)
        return describe(db, link, warnings)

    @app.put(
        "/api/links/{code}/rules",
        response_model=ManagedLinkResponse,
        dependencies=[check_origin],
        tags=["owner"],
    )
    def set_routing(
        payload: RoutingRequest,
        link: OwnedLink,
        db: Annotated[Session, Depends(get_db)],
    ) -> ManagedLinkResponse:
        for item in (*payload.rules, *payload.variants):
            item.url = check_target(cfg, db, item.url)
        active = [c for c in load_children(db, link.id) if c.status != "deleted"]
        known = {c.target_url for c in (link, *active)}
        for _url in {i.url for i in (*payload.rules, *payload.variants)} - known:
            count_new_destination(db, link)

        link = lock(db, link)
        refuse_if_blocked(link)
        replace_routing(db, link, payload, datetime.now(UTC))
        _check_permanent_allowed(db, link)
        db.commit()
        cache.purge(link.key)
        warnings = []
        if any(r.country for r in payload.rules) and not get_geoip(cfg.geoip_db_path).available:
            warnings.append(
                "This server has no GeoIP database, so country and region rules do not match yet."
            )
        return describe(db, link, warnings)

    @app.post(
        "/api/links/{code}/disable",
        response_model=ManagedLinkResponse,
        dependencies=[check_origin],
        tags=["owner"],
    )
    def disable_link(
        link: OwnedLink, db: Annotated[Session, Depends(get_db)]
    ) -> ManagedLinkResponse:
        if link.disabled_at is None:
            link.disabled_at = datetime.now(UTC)
            db.commit()
        cache.purge(link.key)
        return describe(db, link)

    @app.post(
        "/api/links/{code}/enable",
        response_model=ManagedLinkResponse,
        dependencies=[check_origin],
        tags=["owner"],
    )
    def enable_link(
        link: OwnedLink, db: Annotated[Session, Depends(get_db)]
    ) -> ManagedLinkResponse:
        link.disabled_at = None
        db.commit()
        cache.purge(link.key)
        return describe(db, link)

    @app.post(
        "/api/links/{code}/gate-codes",
        response_model=GateCodesResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[check_origin],
        tags=["owner"],
    )
    def create_gate_codes(
        payload: CreateGateCodesRequest,
        link: OwnedLink,
        db: Annotated[Session, Depends(get_db)],
    ) -> GateCodesResponse:
        link = lock(db, link)
        if link.gate_type != "code":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Turn on the one-time-code gate first.",
            )
        if unused_codes(db, link) + payload.count > MAX_UNUSED_GATE_CODES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A link can have at most {MAX_UNUSED_GATE_CODES} unused codes.",
            )
        codes = [generate_gate_code() for _ in range(payload.count)]
        db.add_all(
            GateCode(link_id=link.id, code_hash=hash_token(normalize_gate_code(c))) for c in codes
        )
        db.commit()
        return GateCodesResponse(codes=codes)
