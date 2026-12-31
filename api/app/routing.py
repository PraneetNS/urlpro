"""Choose a destination for a visit: geo and language, then device, then A/B, then default."""

import logging
import re
import secrets
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Literal

import maxminddb
from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.models import Job, Link, LinkEdit, RiskCheck, Rule, Variant
from app.url_risk import assess_url_risk
from app.validation import detect_sensitive_url_reason

logger = logging.getLogger("receipts.api.routing")

MAX_RULES = 20
MAX_VARIANTS = 10
VARIANT_COOKIE = "rcpt_variant"
VARIANT_COOKIE_AGE = 90 * 24 * 60 * 60

Device = Literal["mobile", "tablet", "desktop"]
Os = Literal["ios", "android", "windows", "macos", "linux"]
_OS_NAMES = {
    "ios": "iOS",
    "android": "Android",
    "windows": "Windows",
    "macos": "macOS",
    "linux": "Linux",
}


class RuleInput(BaseModel):
    """One rule looks at the device, or at place and language. All its conditions must match."""

    model_config = ConfigDict(extra="forbid")

    url: str
    device: Device | None = None
    os: Os | None = None
    country: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")] | None = None
    region: Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{1,3}$")] | None = None
    language: (
        Annotated[
            str,
            StringConstraints(pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}$", to_lower=True),
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def _one_kind(self) -> "RuleInput":
        by_device = bool(self.device or self.os)
        by_geo = bool(self.country or self.region or self.language)
        if by_device == by_geo:
            raise ValueError("A rule needs a device or OS, or a place or language, but not both.")
        if self.region and not self.country:
            raise ValueError("A region needs a country.")
        return self

    @property
    def kind(self) -> str:
        return "device" if self.device or self.os else "geo"


class VariantInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    weight: Annotated[StrictInt, Field(ge=1, le=100)]


class RoutingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: Annotated[list[RuleInput], Field(max_length=MAX_RULES)] = []
    variants: Annotated[list[VariantInput], Field(max_length=MAX_VARIANTS)] = []

    @model_validator(mode="after")
    def _weights(self) -> "RoutingRequest":
        if self.variants and sum(v.weight for v in self.variants) != 100:
            raise ValueError("A/B weights must total 100.")
        if len({v.url.strip() for v in self.variants}) != len(self.variants):
            raise ValueError("Each A/B variant needs a different URL.")
        return self


@dataclass(frozen=True)
class Visitor:
    country: str | None = None
    region: str | None = None
    language: str | None = None
    device: Device = "desktop"
    os: Os | None = None


class GeoIp:
    """Country and region from a local MaxMind-format file. Addresses never leave the server."""

    def __init__(self, path: str) -> None:
        self._reader = maxminddb.open_database(path) if path else None

    @property
    def available(self) -> bool:
        return self._reader is not None

    def lookup(self, ip: str) -> tuple[str | None, str | None]:
        if self._reader is None:
            return None, None
        try:
            record = self._reader.get(ip)
        except ValueError:
            return None, None
        if not isinstance(record, dict):
            return None, None
        country = (record.get("country") or {}).get("iso_code")
        subdivisions = record.get("subdivisions") or [{}]
        return country, subdivisions[0].get("iso_code")


@lru_cache
def get_geoip(path: str) -> GeoIp:
    try:
        return GeoIp(path)
    except (OSError, maxminddb.InvalidDatabaseError):
        logger.exception("GeoIP database could not be opened; place rules will not match.")
        return GeoIp("")


def detect_platform(headers) -> tuple[Device, Os | None]:
    agent = headers.get("user-agent", "")
    hinted = headers.get("sec-ch-ua-platform", "").strip('"').lower()
    os: Os | None = None
    if re.search(r"iPhone|iPad|iPod", agent):
        os = "ios"
    elif hinted == "android" or "Android" in agent:
        os = "android"
    elif hinted == "windows" or "Windows NT" in agent:
        os = "windows"
    elif hinted == "macos" or "Macintosh" in agent:
        os = "macos"
    elif hinted == "linux" or "Linux" in agent:
        os = "linux"

    if "iPad" in agent or (os == "android" and "Mobile" not in agent):
        return "tablet", os
    if os in ("ios", "android") or headers.get("sec-ch-ua-mobile") == "?1":
        return "mobile", os
    return "desktop", os


def preferred_language(header: str) -> str | None:
    """The language the visitor ranks first."""
    best: tuple[float, str] | None = None
    for part in header.split(",")[:20]:
        tag, _, params = part.strip().partition(";")
        quality = 1.0
        if params.strip().startswith("q="):
            try:
                quality = float(params.strip()[2:])
            except ValueError:
                continue
        tag = tag.strip().lower()
        if tag and tag != "*" and quality > 0 and (best is None or quality > best[0]):
            best = (quality, tag)
    return best[1] if best else None


def describe_visitor(request: Request, ip: str, geoip: GeoIp) -> Visitor:
    country, region = geoip.lookup(ip)
    device, os = detect_platform(request.headers)
    return Visitor(
        country=country,
        region=region,
        language=preferred_language(request.headers.get("accept-language", "")),
        device=device,
        os=os,
    )


def rule_matches(rule: Rule | RuleInput, visitor: Visitor) -> bool:
    if rule.language is not None:
        spoken = visitor.language or ""
        if spoken != rule.language and not spoken.startswith(f"{rule.language}-"):
            return False
    return all(
        wanted is None or wanted == actual
        for wanted, actual in (
            (rule.country, visitor.country),
            (rule.region, visitor.region),
            (rule.device, visitor.device),
            (rule.os, visitor.os),
        )
    )


def pick_variant(variants: list[Variant], remembered: str | None) -> Variant:
    """Keep a returning visitor on their variant while it still exists."""
    for variant in variants:
        if str(variant.destination_id) == remembered:
            return variant
    point = secrets.randbelow(sum(v.weight for v in variants))
    for variant in variants:
        point -= variant.weight
        if point < 0:
            return variant
    return variants[-1]


@dataclass(frozen=True)
class Route:
    destination: Link
    variant: Variant | None = None


def choose_route(
    db: Session, link: Link, visitor: Visitor, *, remembered: str | None, automated: bool
) -> Route:
    if not link.has_routing:
        return Route(link)
    rules = load_rules(db, link.id)
    for kind in ("geo", "device"):
        for rule in rules:
            if rule.kind == kind and rule_matches(rule, visitor):
                return Route(_destination(db, link, rule.destination_id))
    variants = load_variants(db, link.id)
    # Bots keep no cookies, so they always see the default destination.
    if variants and not automated:
        variant = pick_variant(variants, remembered)
        return Route(_destination(db, link, variant.destination_id), variant)
    return Route(link)


def _destination(db: Session, link: Link, destination_id: int) -> Link:
    return link if destination_id == link.id else db.get_one(Link, destination_id)


def load_rules(db: Session, link_id: int) -> list[Rule]:
    stmt = select(Rule).where(Rule.link_id == link_id).order_by(Rule.position)
    return list(db.execute(stmt).scalars())


def load_variants(db: Session, link_id: int) -> list[Variant]:
    stmt = select(Variant).where(Variant.link_id == link_id).order_by(Variant.id)
    return list(db.execute(stmt).scalars())


def load_children(db: Session, link_id: int) -> list[Link]:
    """Every routed destination this link ever had, including removed ones."""
    stmt = select(Link).where(Link.parent_id == link_id).order_by(Link.id)
    return list(db.execute(stmt).scalars())


def describe_rule(rule: Rule) -> str:
    parts = []
    if rule.country:
        parts.append(f"{rule.country}-{rule.region}" if rule.region else rule.country)
    if rule.language:
        parts.append(f"language {rule.language}")
    if rule.os:
        parts.append(_OS_NAMES[rule.os])
    if rule.device:
        parts.append(rule.device)
    return ", ".join(parts)


def set_children_status(db: Session, link: Link, status: str) -> None:
    """Blocked and deleted links take their routed destinations with them."""
    db.execute(
        update(Link)
        .where(Link.parent_id == link.id, Link.status != "deleted")
        .values(status=status, next_check_at=None)
        .execution_options(synchronize_session=False)
    )


def replace_routing(db: Session, link: Link, request: RoutingRequest, now) -> None:
    """Swap all rules and variants. URLs must be validated already; the caller commits.

    Destinations that stay keep their history and their visitors.
    """
    current = {c.target_url: c for c in load_children(db, link.id) if c.status != "deleted"}
    kept: dict[str, Link] = {link.target_url: link}
    for item in (*request.rules, *request.variants):
        if item.url not in kept:
            kept[item.url] = current.get(item.url) or _add_child(db, link, item.url, now)

    db.execute(delete(Rule).where(Rule.link_id == link.id))
    db.execute(delete(Variant).where(Variant.link_id == link.id))
    for position, rule in enumerate(request.rules):
        db.add(
            Rule(
                link_id=link.id,
                position=position,
                kind=rule.kind,
                device=rule.device,
                os=rule.os,
                country=rule.country,
                region=rule.region,
                language=rule.language,
                destination_id=kept[rule.url].id,
            )
        )
    for variant in request.variants:
        db.add(Variant(link_id=link.id, weight=variant.weight, destination_id=kept[variant.url].id))
    for url, child in current.items():
        if url not in kept:
            _remove_child(db, link, child, now)
    link.has_routing = bool(request.rules or request.variants)


def _add_child(db: Session, link: Link, url: str, now) -> Link:
    skip_reason = detect_sensitive_url_reason(url)
    child = Link(
        # "~" is never part of a public code, so this can only be reached through its parent.
        code=f"~{secrets.token_urlsafe(16)}",
        target_url=url,
        status="active",
        owner_token_hash="",
        parent_id=link.id,
        snapshot_skip_reason=skip_reason,
    )
    db.add(child)
    db.flush()
    risk = assess_url_risk(url)
    db.add(RiskCheck(link_id=child.id, level=risk.level, reasons=risk.reasons))
    if skip_reason is None:
        db.add(Job(type="initial_snapshot", link_id=child.id, status="pending", attempts=0))
    db.add(LinkEdit(link_id=link.id, old_url=None, new_url=url, edited_at=now))
    return child


def _remove_child(db: Session, link: Link, child: Link, now) -> None:
    child.status = "deleted"
    child.next_check_at = None
    db.add(LinkEdit(link_id=link.id, old_url=child.target_url, new_url=None, edited_at=now))
