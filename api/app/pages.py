"""Small server-rendered pages for link states and access gates. All input is escaped."""

from __future__ import annotations

import html

from fastapi.responses import HTMLResponse

from app.receipt_theme import SHARED_RECEIPT_CSS, html_open_tag

PRIVATE_PAGE_HEADERS = {
    "X-Robots-Tag": "noindex, nofollow",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}


def _page(title: str, body: str, *, theme: str | None = None) -> str:
    return f"""<!doctype html>
{html_open_tag(theme)}
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="robots" content="noindex, nofollow" />
  <title>{html.escape(title)} — ShortTrace</title>
  <style>{SHARED_RECEIPT_CSS}</style>
</head>
<body>
  <main>
    <header class="topbar">
      <span class="brand">ShortTrace</span>
    </header>
    <div class="card">
      <h1>{html.escape(title)}</h1>
      {body}
    </div>
  </main>
</body>
</html>"""


def message_page(
    title: str,
    message: str,
    *,
    status_code: int,
    preview_url: str | None = None,
    headers: dict[str, str] | None = None,
    theme: str | None = None,
) -> HTMLResponse:
    body = f"<p>{html.escape(message)}</p>"
    if preview_url is not None:
        body += f'<p><a href="{html.escape(preview_url, quote=True)}">View receipt</a></p>'
    return HTMLResponse(
        _page(title, body, theme=theme),
        status_code=status_code,
        headers={**PRIVATE_PAGE_HEADERS, **(headers or {})},
    )


def gate_page(
    *,
    code: str,
    gate_type: str,
    query: str = "",
    error: str | None = None,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    theme: str | None = None,
) -> HTMLResponse:
    if gate_type == "password":
        title, label, field = "This link needs a password", "Password", 'type="password"'
        autocomplete = "current-password"
    else:
        title, label, field = "This link needs a one-time code", "One-time code", 'type="text"'
        autocomplete = "one-time-code"
    error_html = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    body = f"""{error_html}
    <form method="post" action="/{html.escape(code + query, quote=True)}">
      <label for="secret">{label}</label>
      <input id="secret" name="secret" {field} autocomplete="{autocomplete}"
        maxlength="256" required autofocus />
      <button type="submit" class="btn-primary">Continue</button>
    </form>"""
    return HTMLResponse(
        _page(title, body, theme=theme),
        status_code=status_code,
        headers={**PRIVATE_PAGE_HEADERS, **(headers or {})},
    )


def preview_card(
    *,
    url: str,
    title: str,
    description: str | None,
    host: str,
    image_url: str | None = None,
) -> HTMLResponse:
    """What chat apps read to draw a card. The real site is always named next to the text."""
    text = f"{description} (opens {host})" if description else f"Opens {host}"
    tags: dict[str, str] = {
        "og:type": "website",
        "og:url": url,
        "og:title": title,
        "og:description": text,
    }
    if image_url:
        tags["og:image"] = image_url
    metas = "\n  ".join(
        f'<meta property="{name}" content="{html.escape(value, quote=True)}" />'
        for name, value in tags.items()
    )
    twitter_card = "summary_large_image" if image_url else "summary"
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="robots" content="noindex, nofollow" />
  <title>{html.escape(title)}</title>
  {metas}
  <meta name="twitter:card" content="{twitter_card}" />
</head>
<body><p>{html.escape(title)}</p><p>{html.escape(text)}</p></body>
</html>""",
        headers=PRIVATE_PAGE_HEADERS,
    )
