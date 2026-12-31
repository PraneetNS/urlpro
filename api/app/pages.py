"""Small server-rendered pages for link states and access gates. All input is escaped."""

from __future__ import annotations

import html

from fastapi.responses import HTMLResponse

PRIVATE_PAGE_HEADERS = {
    "X-Robots-Tag": "noindex, nofollow",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}

_STYLE = """
    * { box-sizing: border-box; }
    body { margin: 0; font-family: system-ui, -apple-system, sans-serif;
      background: #f8fafc; color: #0f172a; line-height: 1.5; }
    main { max-width: 600px; margin: 0 auto; padding: 16px; }
    .card { background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 16px; }
    h1 { font-size: 1.2rem; margin: 0 0 8px; }
    p { margin: 0 0 12px; overflow-wrap: anywhere; }
    label { display: block; font-weight: 600; margin-bottom: 6px; }
    input { width: 100%; padding: 10px 12px; font-size: 1rem; border: 1px solid #94a3b8;
      border-radius: 8px; margin-bottom: 12px; }
    button { width: 100%; padding: 12px 16px; border: 0; border-radius: 8px;
      background: #0f172a; color: #fff; font-size: 1rem; font-weight: 600; cursor: pointer; }
    .error { color: #991b1b; }
    a { color: #0f172a; }
"""


def _page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="robots" content="noindex, nofollow" />
  <title>{html.escape(title)} — ShortTrace</title>
  <style>{_STYLE}</style>
</head>
<body>
  <main><div class="card">
    <h1>{html.escape(title)}</h1>
    {body}
  </div></main>
</body>
</html>"""


def message_page(
    title: str,
    message: str,
    *,
    status_code: int,
    preview_url: str | None = None,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    body = f"<p>{html.escape(message)}</p>"
    if preview_url is not None:
        body += f'<p><a href="{html.escape(preview_url, quote=True)}">View receipt</a></p>'
    return HTMLResponse(
        _page(title, body),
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
      <button type="submit">Continue</button>
    </form>"""
    return HTMLResponse(
        _page(title, body),
        status_code=status_code,
        headers={**PRIVATE_PAGE_HEADERS, **(headers or {})},
    )


def preview_card(*, url: str, title: str, description: str | None, host: str) -> HTMLResponse:
    """What chat apps read to draw a card. The real site is always named next to the text."""
    text = f"{description} (opens {host})" if description else f"Opens {host}"
    tags = {"og:type": "website", "og:url": url, "og:title": title, "og:description": text}
    metas = "\n  ".join(
        f'<meta property="{name}" content="{html.escape(value, quote=True)}" />'
        for name, value in tags.items()
    )
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="robots" content="noindex, nofollow" />
  <title>{html.escape(title)}</title>
  {metas}
  <meta name="twitter:card" content="summary" />
</head>
<body><p>{html.escape(title)}</p><p>{html.escape(text)}</p></body>
</html>""",
        headers=PRIVATE_PAGE_HEADERS,
    )
