"""Describe visits for the event stream, and serve owner statistics."""

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import DailyStat, Link
from app.routing import GeoIp, detect_platform, load_children

VisitKind = Literal["human", "preview", "crawler"]
QR_SOURCE = "qr"

# Chat and social apps that fetch a link to draw a card. iMessage names itself after
# Facebook's and Twitter's fetchers.
_PREVIEW_AGENT_RE = re.compile(
    r"slackbot|slack-imgproxy|whatsapp|facebookexternalhit|facebookcatalog|facebot|twitterbot|"
    r"telegrambot|discordbot|linkedinbot|skypeuripreview|microsoftpreview|teams|viber|"
    r"redditbot|pinterest|mastodon|bluesky|embedly|iframely|quora link preview|vkshare|preview",
    re.IGNORECASE,
)
_CRAWLER_AGENT_RE = re.compile(
    r"(?<!cu)bot(?:\b|_)|crawl|spider|slurp|curl/|wget/|python-|go-http-client|okhttp|"
    r"headlesschrome|monitor|uptime",
    re.IGNORECASE,
)
_HOST_RE = re.compile(r"^[a-z0-9.-]{1,253}$")


def classify_visit(request: Request) -> VisitKind:
    purpose = " ".join(
        request.headers.get(name, "") for name in ("sec-purpose", "purpose", "x-purpose", "x-moz")
    ).lower()
    if "prefetch" in purpose or "preview" in purpose:
        return "preview"
    agent = request.headers.get("user-agent", "")
    if _PREVIEW_AGENT_RE.search(agent):
        return "preview"
    return "crawler" if _CRAWLER_AGENT_RE.search(agent) else "human"


def wants_preview_card(request: Request) -> bool:
    """True for apps that fetch a link to draw a card, not for browser prefetches."""
    return _PREVIEW_AGENT_RE.search(request.headers.get("user-agent", "")) is not None


def referrer_host(header: str | None) -> str | None:
    """Keep only the site name: full referrer URLs can carry private paths."""
    try:
        host = (urlsplit(header or "").hostname or "").lower()
    except ValueError:
        return None
    return host if _HOST_RE.match(host) else None


def describe_click(
    request: Request, *, link_id: int, destination_id: int, ip: str, geoip: GeoIp
) -> dict[str, str]:
    """Everything stored about a visit. The IP address is used for the country, then dropped."""
    country, _region = geoip.lookup(ip)
    device, _os = detect_platform(request.headers)
    return {
        "event_id": str(uuid.uuid4()),
        "link_id": str(link_id),
        "destination_id": str(destination_id),
        "occurred_at": datetime.now(UTC).isoformat(),
        "kind": classify_visit(request),
        "country": country or "",
        "device": device,
        "referrer": referrer_host(request.headers.get("referer")) or "",
        "source": QR_SOURCE if request.query_params.get("s") == QR_SOURCE else "link",
    }


class DayItem(BaseModel):
    day: date
    human: int = 0
    preview: int = 0
    crawler: int = 0


class ValueItem(BaseModel):
    value: str
    clicks: int


class StatsResponse(BaseModel):
    code: str
    enabled: bool
    first_day: date
    last_day: date
    human: int
    preview: int
    crawler: int
    days: list[DayItem]
    # These count people only.
    countries: list[ValueItem]
    devices: list[ValueItem]
    referrers: list[ValueItem]
    sources: list[ValueItem]
    destinations: list[ValueItem]


def build_stats(db: Session, link: Link, days: int, *, enabled: bool) -> StatsResponse:
    last_day = datetime.now(UTC).date()
    first_day = last_day - timedelta(days=days - 1)
    in_range = (DailyStat.link_id == link.id, DailyStat.day.between(first_day, last_day))

    by_day = {
        first_day + timedelta(days=i): DayItem(day=first_day + timedelta(days=i))
        for i in range(days)
    }
    for day, kind, clicks in db.execute(
        select(DailyStat.day, DailyStat.kind, DailyStat.clicks).where(
            *in_range, DailyStat.dimension == "total"
        )
    ):
        setattr(by_day[day], kind, clicks)

    top: dict[str, list[ValueItem]] = {}
    clicks_sum = func.sum(DailyStat.clicks)
    for dimension in ("country", "device", "referrer", "source", "destination"):
        rows = db.execute(
            select(DailyStat.value, clicks_sum)
            .where(*in_range, DailyStat.kind == "human", DailyStat.dimension == dimension)
            .group_by(DailyStat.value)
            .order_by(clicks_sum.desc(), DailyStat.value)
            .limit(20)
        )
        top[dimension] = [ValueItem(value=value, clicks=clicks) for value, clicks in rows]
    urls = {str(c.id): c.target_url for c in (link, *load_children(db, link.id))}
    for item in top["destination"]:
        item.value = urls.get(item.value, item.value)

    listed = list(by_day.values())
    return StatsResponse(
        code=link.code,
        enabled=enabled,
        first_day=first_day,
        last_day=last_day,
        human=sum(d.human for d in listed),
        preview=sum(d.preview for d in listed),
        crawler=sum(d.crawler for d in listed),
        days=listed,
        countries=top["country"],
        devices=top["device"],
        referrers=top["referrer"],
        sources=top["source"],
        destinations=top["destination"],
    )


Days = Annotated[int, Query(ge=1, le=365)]
