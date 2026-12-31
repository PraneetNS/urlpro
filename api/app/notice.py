"""Change notice rules, net-diff calculation, 200-char excerpts, and safe HTML renderers."""

from __future__ import annotations

import difflib
import html
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

MAX_EXCERPT_CHARS = 200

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

_WHITESPACE_RE = re.compile(r"\s+")
_CURRENCY_RE = re.compile(
    r"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP|¥|JPY)\s*\d{1,3}(?:,\d{2,3})*(?:\.\d+)?"
    r"|\d{1,3}(?:,\d{2,3})*(?:\.\d+)?\s*(?:INR|USD|EUR|GBP|JPY)\b",
    re.IGNORECASE,
)
_PERCENTAGE_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent\b)", re.IGNORECASE)
_DURATION_LIMIT_RE = re.compile(
    r"\b(?:\d[\d,]*(?:\.\d+)?|zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand)\s+"
    r"(?:sec(?:ond)?s?|min(?:ute)?s?|hrs?|hours?|days?|weeks?|months?|years?|"
    r"gb|tb|mb|kb|seats?|users?|devices?|accounts?|projects?|requests?|calls?|"
    r"times?|tries|attempts?|km|miles?|gbps|mbps)\b",
    re.IGNORECASE,
)
_MONTHS = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_DATE_RE = re.compile(
    rf"\b\d{{4}}-\d{{2}}-\d{{2}}\b"
    rf"|\b\d{{1,2}}[/.]\d{{1,2}}[/.]\d{{2,4}}\b"
    rf"|\b(?:{_MONTHS})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})(?:,?\s+\d{{4}})?\b"
    rf"|\bQ[1-4]\s+\d{{4}}\b",
    re.IGNORECASE,
)
_AVAILABILITY_RE = re.compile(
    r"\b(?:in\s+stock|out\s+of\s+stock|sold\s+out|currently\s+unavailable|"
    r"temporarily\s+out\s+of\s+stock|back\s+in\s+stock|no\s+longer\s+available|"
    r"available\s+now|pre-?order|discontinued)\b",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"\b(?:not|no|never|none|neither|nor|cannot|can't|won't|don't|doesn't|didn't|"
    r"isn't|aren't|wasn't|weren't|without|except|unless|no\s+longer|prohibited|"
    r"forbidden|excluded|discontinued|non-refundable|nonrefundable)\b|नहीं",
    re.IGNORECASE,
)
_OBLIGATION_RE = re.compile(
    r"\b(?:must|shall|will|may|should|required|mandatory|optional|obligated|entitled)\b",
    re.IGNORECASE,
)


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


def _clean(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _slice_around_span(text: str, start: int, end: int, max_chars: int) -> str:
    cleaned = _clean(text)
    if len(cleaned) <= max_chars:
        return cleaned

    span_len = max(1, end - start)
    if span_len >= max_chars - 2:
        prefix = "…" if start > 0 else ""
        avail = max_chars - len(prefix) - 1
        return f"{prefix}{cleaned[start : start + avail].rstrip()}…"

    pad = (max_chars - span_len) // 2
    win_start = max(0, start - pad)
    win_end = min(len(cleaned), win_start + max_chars)
    win_start = max(0, win_end - max_chars)

    need_left = win_start > 0
    need_right = win_end < len(cleaned)
    budget = max_chars - (1 if need_left else 0) - (1 if need_right else 0)

    pad = max(0, (budget - span_len) // 2)
    win_start = max(0, start - pad)
    win_end = min(len(cleaned), win_start + budget)
    win_start = max(0, win_end - budget)

    if win_start > 0:
        space_pos = cleaned.find(" ", win_start, start)
        if space_pos != -1 and space_pos + 1 <= start:
            win_start = space_pos + 1

    if win_end < len(cleaned):
        rspace_pos = cleaned.rfind(" ", end, win_end)
        if rspace_pos != -1 and rspace_pos >= end:
            win_end = rspace_pos

    snippet = cleaned[win_start:win_end].strip()
    left_el = "…" if win_start > 0 else ""
    right_el = "…" if win_end < len(cleaned) else ""
    result = f"{left_el}{snippet}{right_el}"
    if len(result) > max_chars:
        result = result[: max_chars - 1].rstrip() + "…"
    return result


def cap_excerpt_pair(
    before: str | None,
    after: str | None,
    *,
    max_chars: int = MAX_EXCERPT_CHARS,
) -> tuple[str | None, str | None]:
    """Cap before/after excerpts to <= max_chars while keeping changed words visible."""
    if before is None and after is None:
        return None, None
    if before is None:
        clean_a = _clean(after or "")
        return None, clean_a if len(clean_a) <= max_chars else clean_a[
            : max_chars - 1
        ].rstrip() + "…"
    if after is None:
        clean_b = _clean(before)
        return clean_b if len(clean_b) <= max_chars else clean_b[
            : max_chars - 1
        ].rstrip() + "…", None

    clean_b = _clean(before)
    clean_a = _clean(after)
    if len(clean_b) <= max_chars and len(clean_a) <= max_chars:
        return clean_b, clean_a

    matcher = difflib.SequenceMatcher(None, clean_b, clean_a, autojunk=False)
    diff_ops = [op for op in matcher.get_opcodes() if op[0] != "equal"]
    if diff_ops:
        b_start, b_end = diff_ops[0][1], diff_ops[-1][2]
        a_start, a_end = diff_ops[0][3], diff_ops[-1][4]
    else:
        b_start, b_end = 0, min(len(clean_b), max_chars)
        a_start, a_end = 0, min(len(clean_a), max_chars)

    return (
        _slice_around_span(clean_b, b_start, max(b_start + 1, b_end), max_chars),
        _slice_around_span(clean_a, a_start, max(a_start + 1, a_end), max_chars),
    )


def _classify_net_pair(before: str, after: str) -> str | None:
    def _matches(pattern: re.Pattern[str], txt: str) -> Counter[str]:
        return Counter(_clean(m.group(0)).lower() for m in pattern.finditer(txt))

    if _matches(_CURRENCY_RE, before) != _matches(_CURRENCY_RE, after):
        return "price"
    if _matches(_PERCENTAGE_RE, before) != _matches(_PERCENTAGE_RE, after):
        return "percentage"
    if _matches(_DURATION_LIMIT_RE, before) != _matches(_DURATION_LIMIT_RE, after):
        return "duration"
    if _matches(_DATE_RE, before) != _matches(_DATE_RE, after):
        return "date"
    if _matches(_AVAILABILITY_RE, before) != _matches(_AVAILABILITY_RE, after):
        return "availability"
    if _matches(_NEGATION_RE, before) != _matches(_NEGATION_RE, after):
        return "negation"
    if _matches(_OBLIGATION_RE, before) != _matches(_OBLIGATION_RE, after):
        return "obligation"
    return None


def compute_net_notice_changes(
    *,
    first_paragraphs: list[str],
    latest_paragraphs: list[str],
    first_fetched_at: datetime | None,
    latest_fetched_at: datetime | None,
) -> list[NoticeChangeItem]:
    """Compute net notice-worthy differences between first accepted and latest accepted snapshot."""
    norm_first = [_clean(p) for p in first_paragraphs if _clean(p)]
    norm_latest = [_clean(p) for p in latest_paragraphs if _clean(p)]
    if norm_first == norm_latest:
        return []

    matcher = difflib.SequenceMatcher(None, norm_first, norm_latest, autojunk=False)
    items: list[NoticeChangeItem] = []
    synthetic_id = 1

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            for removed in norm_first[i1:i2]:
                b_ex, _ = cap_excerpt_pair(removed, None)
                items.append(
                    NoticeChangeItem(
                        id=synthetic_id,
                        kind="removed",
                        before_excerpt=b_ex,
                        after_excerpt=None,
                        importance="high",
                        from_fetched_at=first_fetched_at,
                        to_fetched_at=latest_fetched_at,
                    )
                )
                synthetic_id += 1
        elif tag == "replace":
            old_block = norm_first[i1:i2]
            new_block = norm_latest[j1:j2]
            paired_new: set[int] = set()
            for old_p in old_block:
                best_idx = -1
                best_ratio = 0.0
                for idx, new_p in enumerate(new_block):
                    if idx in paired_new:
                        continue
                    ratio = difflib.SequenceMatcher(None, old_p, new_p).ratio()
                    if ratio > best_ratio:
                        best_ratio = ratio
                        best_idx = idx
                if best_idx != -1 and best_ratio >= 0.45:
                    paired_new.add(best_idx)
                    new_p = new_block[best_idx]
                    kind = _classify_net_pair(old_p, new_p)
                    if kind is not None:
                        b_ex, a_ex = cap_excerpt_pair(old_p, new_p)
                        items.append(
                            NoticeChangeItem(
                                id=synthetic_id,
                                kind=kind,
                                before_excerpt=b_ex,
                                after_excerpt=a_ex,
                                importance="high",
                                from_fetched_at=first_fetched_at,
                                to_fetched_at=latest_fetched_at,
                            )
                        )
                        synthetic_id += 1
                else:
                    b_ex, _ = cap_excerpt_pair(old_p, None)
                    items.append(
                        NoticeChangeItem(
                            id=synthetic_id,
                            kind="removed",
                            before_excerpt=b_ex,
                            after_excerpt=None,
                            importance="high",
                            from_fetched_at=first_fetched_at,
                            to_fetched_at=latest_fetched_at,
                        )
                    )
                    synthetic_id += 1

    return items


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
        capped_b, capped_a = cap_excerpt_pair(item.before_excerpt, item.after_excerpt)
        before_hl, after_hl = _highlight_diff_html(capped_b, capped_a)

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
    main {{ max-width: 600px; margin: 0 auto; padding: 16px; }}
    .banner {{
      background: #fffbeb;
      border: 1px solid #f59e0b;
      border-radius: 10px;
      padding: 14px;
      margin-bottom: 16px;
    }}
    h1 {{ font-size: 1.2rem; margin: 0 0 6px; }}
    .dest {{ font-size: 0.85rem; color: #475569; word-break: break-all; margin: 0; }}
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
    .actions {{ display: grid; gap: 10px; margin-top: 16px; }}
    .btn-primary {{
      display: block; text-align: center; padding: 12px 16px; border-radius: 8px;
      background: #0f172a; color: #ffffff; font-weight: 600; text-decoration: none;
    }}
    .btn-secondary {{
      display: block; text-align: center; padding: 10px 16px; border-radius: 8px;
      background: #ffffff; color: #0f172a; border: 1px solid #cbd5e1;
      font-weight: 600; text-decoration: none;
    }}
    footer {{ margin-top: 16px; font-size: 0.8rem; color: #64748b; }}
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


def render_risk_warning_html(
    *,
    code: str,
    target_url: str,
    level: str,
    reasons: list[str],
    checked_at: datetime | None,
    preview_url: str,
) -> str:
    safe_target = html.escape(target_url, quote=True)
    safe_preview = html.escape(preview_url, quote=True)
    safe_code = html.escape(code, quote=True)
    safe_level = html.escape(level.upper(), quote=True)
    ts = html.escape(format_utc_timestamp(checked_at), quote=True)

    reason_items = "\n".join(f"<li>{html.escape(reason, quote=True)}</li>" for reason in reasons)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="robots" content="noindex, nofollow" />
  <title>Receipts risk warning — {safe_code}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, sans-serif;
      background: #fef2f2;
      color: #0f172a;
      line-height: 1.5;
    }}
    main {{ max-width: 600px; margin: 0 auto; padding: 16px; }}
    .alert {{
      background: #ffffff;
      border: 2px solid #dc2626;
      border-radius: 10px;
      padding: 16px;
      margin-bottom: 16px;
    }}
    .pill {{
      display: inline-block;
      background: #fee2e2;
      color: #991b1b;
      font-weight: 700;
      font-size: 0.75rem;
      padding: 3px 10px;
      border-radius: 999px;
      margin-bottom: 8px;
    }}
    h1 {{ font-size: 1.25rem; margin: 0 0 8px; color: #991b1b; }}
    .dest {{ font-size: 0.85rem; color: #475569; word-break: break-all; margin: 0 0 12px; }}
    ul {{ margin: 8px 0 0; padding-left: 20px; }}
    li {{ margin-bottom: 6px; font-size: 0.92rem; }}
    .actions {{ display: grid; gap: 10px; margin-top: 16px; }}
    .btn-primary {{
      display: block; text-align: center; padding: 12px 16px; border-radius: 8px;
      background: #0f172a; color: #ffffff; font-weight: 600; text-decoration: none;
    }}
    .btn-danger {{
      display: block; text-align: center; padding: 10px 16px; border-radius: 8px;
      background: #ffffff; color: #991b1b; border: 1px solid #fca5a5;
      font-weight: 600; text-decoration: none;
    }}
    footer {{ margin-top: 16px; font-size: 0.8rem; color: #64748b; }}
  </style>
</head>
<body>
  <main>
    <div class="alert">
      <span class="pill">RISK LEVEL: {safe_level}</span>
      <h1>Warning: suspicious destination detected</h1>
      <p class="dest">Destination: <strong>{safe_target}</strong></p>
      <p>Automated checks on {ts} flagged the following reasons:</p>
      <ul>
        {reason_items}
      </ul>
    </div>
    <div class="actions">
      <a class="btn-primary" href="{safe_preview}">View full receipt &amp; report</a>
      <a class="btn-danger" href="{safe_target}" rel="noopener noreferrer">Continue anyway</a>
    </div>
    <footer>
      Receipts automated risk signals reflect what our server saw at check time.
    </footer>
  </main>
</body>
</html>"""
