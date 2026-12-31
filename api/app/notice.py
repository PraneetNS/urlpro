"""Change notice rules and safe HTML interstitial renderer for GET /{code}."""

from __future__ import annotations

import difflib
import html
from dataclasses import dataclass
from datetime import UTC, datetime

NOTICE_WORTHY_KINDS: frozenset[str] = frozenset(
    {
        "price",
        "percentage",
        "duration",
        "date",
        "negation",
        "obligation",
        "availability",
        "removed",
    }
)

KIND_LABELS: dict[str, str] = {
    "price": "Price change",
    "percentage": "Percentage change",
    "duration": "Duration / limit change",
    "date": "Date change",
    "negation": "Meaning reversed",
    "obligation": "Obligation change",
    "availability": "Availability change",
    "removed": "Removed clause",
    "number": "Number change",
    "title": "Title edit",
    "edited": "Text edit",
    "added": "Added text",
}


@dataclass(frozen=True)
class NoticeChangeItem:
    id: int
    kind: str
    before_excerpt: str | None
    after_excerpt: str | None
    importance: str
    from_fetched_at: datetime | None
    to_fetched_at: datetime | None


def is_notice_worthy(kind: str) -> bool:
    return kind in NOTICE_WORTHY_KINDS


def format_utc_timestamp(dt: datetime | None) -> str:
    if dt is None:
        return "an earlier check"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    utc_dt = dt.astimezone(UTC)
    return utc_dt.strftime("%d %b %Y, %H:%M UTC")


def _highlight_diff_html(before: str | None, after: str | None) -> tuple[str, str]:
    """Return strictly HTML-escaped before/after strings with inline word highlighting."""
    if before is None and after is None:
        return "", ""
    if before is None:
        return "", f"<mark class='ins'>{html.escape(after or '', quote=True)}</mark>"
    if after is None:
        return f"<mark class='del'>{html.escape(before, quote=True)}</mark>", ""

    before_tokens = before.split(" ")
    after_tokens = after.split(" ")
    matcher = difflib.SequenceMatcher(None, before_tokens, after_tokens, autojunk=False)
    before_parts: list[str] = []
    after_parts: list[str] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        b_seg = html.escape(" ".join(before_tokens[i1:i2]), quote=True)
        a_seg = html.escape(" ".join(after_tokens[j1:j2]), quote=True)
        if tag == "equal":
            if b_seg:
                before_parts.append(b_seg)
                after_parts.append(a_seg)
        elif tag == "delete":
            if b_seg:
                before_parts.append(f"<mark class='del'>{b_seg}</mark>")
        elif tag == "insert":
            if a_seg:
                after_parts.append(f"<mark class='ins'>{a_seg}</mark>")
        elif tag == "replace":
            if b_seg:
                before_parts.append(f"<mark class='del'>{b_seg}</mark>")
            if a_seg:
                after_parts.append(f"<mark class='ins'>{a_seg}</mark>")

    return " ".join(before_parts), " ".join(after_parts)


def render_change_notice_html(
    *,
    code: str,
    target_url: str,
    title: str | None,
    changes: list[NoticeChangeItem],
    preview_url: str,
) -> str:
    safe_title = html.escape(title or target_url, quote=True)
    safe_target = html.escape(target_url, quote=True)
    safe_preview = html.escape(preview_url, quote=True)
    safe_code = html.escape(code, quote=True)

    cards_html: list[str] = []
    for item in changes[:5]:
        label = html.escape(KIND_LABELS.get(item.kind, item.kind.title()), quote=True)
        from_ts = html.escape(format_utc_timestamp(item.from_fetched_at), quote=True)
        to_ts = html.escape(format_utc_timestamp(item.to_fetched_at), quote=True)
        before_hl, after_hl = _highlight_diff_html(item.before_excerpt, item.after_excerpt)

        before_block = (
            f"<div class='excerpt before'><div class='meta'>We saw on {from_ts}</div>"
            f"<p>{before_hl}</p></div>"
            if before_hl
            else ""
        )
        after_block = (
            f"<div class='excerpt after'><div class='meta'>We saw on {to_ts}</div>"
            f"<p>{after_hl}</p></div>"
            if after_hl
            else f"<div class='excerpt after'><div class='meta'>Removed by {to_ts}</div>"
            "<p><em>Clause no longer present on page.</em></p></div>"
        )
        cards_html.append(
            f"<article class='card'>"
            f"<span class='badge'>{label}</span>"
            f"{before_block}{after_block}"
            f"</article>"
        )

    joined_cards = "\n".join(cards_html)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="robots" content="noindex, nofollow" />
  <title>Receipts notice — {safe_code}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, sans-serif;
      background: #f8fafc;
      color: #0f172a;
      line-height: 1.5;
    }}
    main {{
      max-width: 600px;
      margin: 0 auto;
      padding: 16px;
    }}
    .banner {{
      background: #fffbeb;
      border: 1px solid #f59e0b;
      border-radius: 10px;
      padding: 14px;
      margin-bottom: 16px;
    }}
    h1 {{ font-size: 1.2rem; margin: 0 0 6px; }}
    .dest {{
      font-size: 0.85rem;
      color: #475569;
      word-break: break-all;
      margin: 0;
    }}
    .card {{
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 10px;
      padding: 12px;
      margin-bottom: 12px;
    }}
    .badge {{
      display: inline-block;
      font-size: 0.75rem;
      font-weight: 600;
      padding: 2px 8px;
      border-radius: 999px;
      background: #fef3c7;
      color: #92400e;
      margin-bottom: 8px;
    }}
    .meta {{ font-size: 0.75rem; color: #64748b; margin-bottom: 4px; }}
    .excerpt p {{ margin: 0 0 8px; font-size: 0.92rem; word-break: break-word; }}
    mark.del {{ background: #fee2e2; color: #991b1b; padding: 0 2px; border-radius: 3px; }}
    mark.ins {{ background: #dcfce7; color: #166534; padding: 0 2px; border-radius: 3px; }}
    .actions {{
      display: grid;
      gap: 10px;
      margin-top: 16px;
    }}
    .btn-primary {{
      display: block;
      text-align: center;
      padding: 12px 16px;
      border-radius: 8px;
      background: #0f172a;
      color: #ffffff;
      font-weight: 600;
      text-decoration: none;
    }}
    .btn-secondary {{
      display: block;
      text-align: center;
      padding: 10px 16px;
      border-radius: 8px;
      background: #ffffff;
      color: #0f172a;
      border: 1px solid #cbd5e1;
      font-weight: 600;
      text-decoration: none;
    }}
    footer {{
      margin-top: 16px;
      font-size: 0.8rem;
      color: #64748b;
    }}
  </style>
</head>
<body>
  <main>
    <div class="banner">
      <h1>This page changed since this link was shared</h1>
      <p class="dest"><strong>{safe_title}</strong><br />{safe_target}</p>
    </div>
    {joined_cards}
    <div class="actions">
      <a class="btn-primary" href="{safe_target}" rel="noopener noreferrer">Continue to page</a>
      <a class="btn-secondary" href="{safe_preview}">View full receipt &amp; change card</a>
    </div>
    <footer>
      Receipts records what our server saw at the times shown above.
      Pages can differ by place, device, or visitor.
    </footer>
  </main>
</body>
</html>"""
