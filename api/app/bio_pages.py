"""Link-in-bio pages. Every entry is a short link, so clicks pass the usual checks."""

import html
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Response, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.accounts import build_origin_check, require_user
from app.config import Settings
from app.db import get_db
from app.links import check_slug, link_url, load_link_or_404
from app.models import BioPage, Link, User

MAX_PAGES_PER_USER = 10
MAX_ITEMS = 50

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class PageItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    code: str
    domain: str | None = None


class PageContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    bio: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    items: Annotated[list[PageItem], Field(max_length=MAX_ITEMS)] = []


class NewPage(PageContent):
    slug: str


class PageResponse(BaseModel):
    slug: str
    url: str
    title: str
    bio: str
    items: list[PageItem]
    blocked: bool


_PAGE_HEADERS = {
    "X-Robots-Tag": "noindex, nofollow",
    # Nothing on this page may load or run anything, even if escaping ever failed.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'",
    "Cache-Control": "no-store",
}


def register_bio_page_routes(app: FastAPI, cfg: Settings) -> None:
    check_origin = Depends(build_origin_check(cfg))
    DbSession = Annotated[Session, Depends(get_db)]
    Reader = Annotated[User, Depends(require_user("links:read"))]
    Writer = Annotated[User, Depends(require_user("links:write"))]

    def load_items(db: Session, page: BioPage) -> list[tuple[str, Link]]:
        ids = [item["link_id"] for item in page.items]
        links = {
            link.id: link for link in db.execute(select(Link).where(Link.id.in_(ids))).scalars()
        }
        return [
            (item["title"], links[item["link_id"]])
            for item in page.items
            if item["link_id"] in links and links[item["link_id"]].status != "deleted"
        ]

    def describe(db: Session, page: BioPage) -> PageResponse:
        return PageResponse(
            slug=page.slug,
            url=f"{cfg.base_url.rstrip('/')}/p/{page.slug}",
            title=page.title,
            bio=page.bio,
            items=[
                PageItem(title=title, code=link.code, domain=link.host)
                for title, link in load_items(db, page)
            ],
            blocked=page.blocked,
        )

    def resolve_items(db: Session, user: User, items: list[PageItem]) -> list[dict]:
        stored = []
        for item in items:
            link = load_link_or_404(db, item.code, item.domain)
            if link.owner_id != user.id or link.status == "deleted":
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"/{item.code} is not one of your links.",
                )
            stored.append({"title": item.title, "link_id": link.id})
        return stored

    def own_page(db: Session, user: User, slug: str) -> BioPage:
        page = db.execute(
            select(BioPage).where(BioPage.slug == slug, BioPage.user_id == user.id)
        ).scalar_one_or_none()
        if page is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found.")
        return page

    @app.get("/api/pages", response_model=list[PageResponse], tags=["pages"])
    def list_pages(user: Reader, db: DbSession) -> list[PageResponse]:
        pages = db.execute(
            select(BioPage).where(BioPage.user_id == user.id).order_by(BioPage.id)
        ).scalars()
        return [describe(db, page) for page in pages]

    @app.post(
        "/api/pages",
        response_model=PageResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[check_origin],
        tags=["pages"],
    )
    def create_page(payload: NewPage, user: Writer, db: DbSession) -> PageResponse:
        check_slug(payload.slug)
        count = db.execute(
            select(func.count()).select_from(BioPage).where(BioPage.user_id == user.id)
        ).scalar_one()
        if count >= MAX_PAGES_PER_USER:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"You can have at most {MAX_PAGES_PER_USER} pages.",
            )
        page = BioPage(
            user_id=user.id,
            slug=payload.slug,
            title=payload.title,
            bio=payload.bio,
            items=resolve_items(db, user, payload.items),
        )
        db.add(page)
        try:
            db.commit()
        except IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="This page name is already taken."
            ) from exc
        return describe(db, page)

    @app.put(
        "/api/pages/{slug}",
        response_model=PageResponse,
        dependencies=[check_origin],
        tags=["pages"],
    )
    def update_page(slug: str, payload: PageContent, user: Writer, db: DbSession) -> PageResponse:
        page = own_page(db, user, slug)
        page.title, page.bio = payload.title, payload.bio
        page.items = resolve_items(db, user, payload.items)
        db.commit()
        return describe(db, page)

    @app.delete(
        "/api/pages/{slug}",
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[check_origin],
        tags=["pages"],
    )
    def delete_page(slug: str, user: Writer, db: DbSession) -> Response:
        db.delete(own_page(db, user, slug))
        db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/p/{slug}", tags=["pages"])
    def show_page(slug: str, db: DbSession) -> Response:
        page = db.execute(select(BioPage).where(BioPage.slug == slug)).scalar_one_or_none()
        if page is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not found.")
        if page.blocked:
            raise HTTPException(
                status_code=status.HTTP_410_GONE, detail="This page is no longer available."
            )
        links = [
            (title, link_url(cfg, link))
            for title, link in load_items(db, page)
            if link.status in ("active", "dead") and link.disabled_at is None
        ]
        return HTMLResponse(render_page(cfg, page.title, page.bio, links), headers=_PAGE_HEADERS)


def render_page(cfg: Settings, title: str, bio: str, links: list[tuple[str, str]]) -> str:
    """All text is escaped, and links only ever point at our own short links."""
    safe_title = html.escape(title, quote=True)
    safe_bio = html.escape(bio, quote=True).replace("\n", "<br />")
    entries = "\n".join(
        f'<li><a href="{html.escape(url, quote=True)}" rel="noopener nofollow">'
        f"{html.escape(label, quote=True)}</a></li>"
        for label, url in links
    )
    report = html.escape(f"{cfg.web_base_url.rstrip('/')}/removal", quote=True)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="robots" content="noindex, nofollow" />
  <title>{safe_title}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; background: #f8fafc; color: #0f172a; line-height: 1.5;
      font-family: system-ui, -apple-system, sans-serif; text-align: center; }}
    main {{ max-width: 480px; margin: 0 auto; padding: 40px 16px; }}
    h1 {{ font-size: 1.5rem; margin: 0 0 8px; }}
    h1, p, a {{ overflow-wrap: anywhere; }}
    p {{ margin: 0 0 24px; color: #475569; }}
    ul {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 12px; }}
    li a {{ display: block; padding: 14px 16px; border: 1px solid #cbd5e1; border-radius: 10px;
      background: #fff; color: #0f172a; font-weight: 600; text-decoration: none; }}
    li a:hover, li a:focus {{ border-color: #0f172a; }}
    footer {{ margin-top: 32px; font-size: 0.8rem; }}
    footer a {{ color: #475569; }}
  </style>
</head>
<body>
  <main>
    <h1>{safe_title}</h1>
    <p>{safe_bio}</p>
    <ul>{entries}</ul>
    <footer><a href="{report}">Report this page</a></footer>
  </main>
</body>
</html>"""
