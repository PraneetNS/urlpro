"""Six-step change detection engine for ShortTrace.

1. Normalize and drop volatile noise (ads, view counters, relative timestamps).
2. Short-circuit if normalized title + content hash match.
3. Compare titles and align paragraphs as added, removed, or edited (difflib + rapidfuzz).
4. Compare numbers, currency amounts (including ₹ and Indian digit grouping), and dates separately.
5. Detect negations and use a small multilingual CPU embedding model ONLY to rank rewrites
   (never to dismiss an edit).
"""

from __future__ import annotations

import difflib
import hashlib
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from rapidfuzz import fuzz

from worker.embeddings import cosine_similarity, embed_texts

EmbedFn = Callable[[list[str]], list[list[float]]]

MAX_EXCERPT_CHARS = 200
PAIR_SIMILARITY_THRESHOLD = 45.0

# Volatile noise patterns (entire line or inline trailing metadata).
_NOISE_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(?:last\s+)?(?:updated|modified|published|posted|edited)\s+"
        r"(?:just\s+now|\d+\s+(?:sec(?:ond)?s?|min(?:ute)?s?|hr|hrs|hour|hours|"
        r"day|days|week|weeks|month|months)\s+ago)\.?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\d[\d,.]*\s*[kKmM]?\s+(?:views?|reads?|visitors?|likes?|shares?|comments?|"
        r"people\s+(?:reading|viewing)(?:\s+now)?|active\s+readers?)\.?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:advertisement|sponsored(?:\s+content|\s+post|\s+ad)?|promoted(?:\s+content)?|"
        r"ad\s+choices|recommended\s+for\s+you)\.?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:trending\s+now|most\s+popular|related\s+articles?):?$",
        re.IGNORECASE,
    ),
    # Rating & review counts (e.g. "4.6 out of 5 stars (1,284 ratings)", "342 customer reviews")
    re.compile(
        r"^(?:\d+(?:\.\d+)?\s*(?:out\s+of\s+5|/\s*5)\s*(?:stars?)?\s*"
        r"(?:\([\d,]+\s*(?:ratings?|reviews?)\))?"
        r"|[\d,.]+\s*[kKmM]?\s+(?:customer\s+)?(?:ratings?|reviews?))\.?$",
        re.IGNORECASE,
    ),
    # Stock counters (e.g. "Only 3 left in stock", "14 units remaining")
    # Note: plain "In stock" / "Out of stock" is an availability change, NOT noise.
    re.compile(
        r"^(?:only\s+)?\d[\d,]*\s+(?:left\s+in\s+stock|units?\s+(?:left|remaining)|"
        r"items?\s+(?:left|remaining)|available\s+now)\.?$",
        re.IGNORECASE,
    ),
    # Delivery countdowns (e.g. "Order within 4 hrs 15 mins for delivery tomorrow")
    re.compile(
        r"^(?:order\s+within\s+\d+\s*(?:hrs?|hours?|mins?|minutes?)(?:\s+\d+\s*(?:mins?|minutes?))?"
        r".*?(?:delivery|dispatch|ship|arrive).*|"
        r"(?:arrives?|delivers?|get\s+it)\s+(?:in\s+\d+\s+(?:days?|hours?)|by\s+tomorrow).*)\.?$",
        re.IGNORECASE,
    ),
)

_INLINE_NOISE_RE = re.compile(
    r"(?:\s*[|\-—·•]\s*|\s+)"
    r"(?:(?:last\s+)?(?:updated|modified|published|posted)\s+"
    r"(?:just\s+now|\d+\s+(?:sec(?:ond)?s?|min(?:ute)?s?|hrs?|hours?|days?)\s+ago)"
    r"|\d[\d,.]*\s*[kKmM]?\s+(?:views?|reads?|people\s+reading(?:\s+now)?|comments?|shares?))",
    re.IGNORECASE,
)

# Currency and numbers (supports ₹, Rs., INR, $, €, £, ¥, Indian 1,25,000 grouping, lakh/crore).
_CURRENCY_RE = re.compile(
    r"(?P<sym>₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP|¥|JPY)\s*"
    r"(?P<num>\d{1,3}(?:,\d{2,3})*(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s*(?P<scale>lakhs?|lacs?|crores?|cr|million|billion|k|m|b)\b)?"
    r"|(?P<num2>\d{1,3}(?:,\d{2,3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
    r"(?P<sym2>INR|USD|EUR|GBP|JPY)\b",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(
    r"\b\d{1,3}(?:,\d{2,3})+(?:\.\d+)?%?"
    r"|\b\d+(?:\.\d+)?%"
    r"|\b\d+(?:\.\d+)?\b"
)
_PERCENTAGE_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent\b)", re.IGNORECASE)
_DURATION_LIMIT_RE = re.compile(
    r"\b(?:\d[\d,]*(?:\.\d+)?|zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand)\s+"
    r"(?:sec(?:ond)?s?|min(?:ute)?s?|hrs?|hours?|days?|weeks?|months?|years?|"
    r"gb|tb|mb|kb|seats?|users?|devices?|accounts?|projects?|requests?|calls?|"
    r"times?|tries|attempts?|km|miles?|gbps|mbps)\b"
    r"|\b(?:up\s+to|max(?:imum)?|min(?:imum)?|limit(?:ed)?\s+to|at\s+most|at\s+least)\s+"
    r"(?:\d[\d,]*(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"twenty|thirty|fifty|hundred)\b",
    re.IGNORECASE,
)
_AVAILABILITY_RE = re.compile(
    r"\b(?:in\s+stock|out\s+of\s+stock|sold\s+out|currently\s+unavailable|"
    r"temporarily\s+out\s+of\s+stock|back\s+in\s+stock|no\s+longer\s+available|"
    r"available\s+now|pre-?order|discontinued)\b",
    re.IGNORECASE,
)
_NUMBER_WORD_RE = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand|million|billion|lakh|lakhs|crore|crores|once|twice)\b",
    re.IGNORECASE,
)
_OBLIGATION_RE = re.compile(
    r"\b(?:must|shall|will|may|should|required|mandatory|optional|obligated|entitled)\b",
    re.IGNORECASE,
)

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

# Dates: ISO, DD/MM/YYYY, Month DD, YYYY, DD Month YYYY, Q1 2026, FY 2026-27.
_MONTHS = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_DATE_RE = re.compile(
    rf"\b\d{{4}}-\d{{2}}-\d{{2}}\b"
    rf"|\b\d{{1,2}}[/.]\d{{1,2}}[/.]\d{{2,4}}\b"
    rf"|\b(?:{_MONTHS})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})(?:,?\s+\d{{4}})?\b"
    rf"|\b(?:{_MONTHS})\s+\d{{4}}\b"
    rf"|\bQ[1-4]\s+\d{{4}}\b"
    rf"|\bFY\s*\d{{4}}(?:-\d{{2,4}})?\b",
    re.IGNORECASE,
)

# Negation markers (English + common multilingual forms).
_NEGATION_RE = re.compile(
    r"\b(?:"
    r"not|no|never|none|neither|nor|cannot|can't|won't|don't|doesn't|didn't|"
    r"isn't|aren't|wasn't|weren't|shouldn't|wouldn't|couldn't|hasn't|haven't|hadn't|"
    r"without|except|unless|no\s+longer|prohibited|forbidden|excluded|discontinued|"
    r"non-refundable|nonrefundable|unrefundable|ineligible|invalid|void|"
    r"nicht|kein|keine|pas|jamais|nunca|ningún|ninguno"
    r")\b|नहीं",
    re.IGNORECASE,
)

_FEE_RE = re.compile(
    r"\b(?:fee|fees|surcharge|surcharges|charge|charges|tariff|tariffs|levy|levies|"
    r"penalty|penalties)\b",
    re.IGNORECASE,
)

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

_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class DetectedChange:
    kind: str  # title, added, removed, edited, price, percentage, duration, etc.
    before_excerpt: str | None
    after_excerpt: str | None
    importance: str  # low | medium | high
    notice_worthy: bool = False


def _clean_text(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _truncate_excerpt(text: str | None, *, max_chars: int = MAX_EXCERPT_CHARS) -> str | None:
    if text is None:
        return None
    cleaned = _clean_text(text)
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 1].rstrip() + "…"


def _slice_around_span(text: str, start: int, end: int, max_chars: int) -> str:
    """Return a <= max_chars excerpt centered on [start:end], keeping changed words visible."""
    cleaned = _clean_text(text)
    if len(cleaned) <= max_chars:
        return cleaned

    span_len = max(1, end - start)
    if span_len >= max_chars - 2:
        # Changed span itself is very long; anchor at its start.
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

    # Re-center with ellipsis budget accounted for.
    pad = max(0, (budget - span_len) // 2)
    win_start = max(0, start - pad)
    win_end = min(len(cleaned), win_start + budget)
    win_start = max(0, win_end - budget)

    # Snap left edge forward to a word boundary if it stays before the changed span.
    if win_start > 0:
        space_pos = cleaned.find(" ", win_start, start)
        if space_pos != -1 and space_pos + 1 <= start:
            win_start = space_pos + 1

    # Snap right edge backward to a word boundary if it stays after the changed span.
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


def excerpt_pair_around_change(
    before: str,
    after: str,
    *,
    max_chars: int = MAX_EXCERPT_CHARS,
) -> tuple[str, str]:
    """Produce <= max_chars before/after excerpts keeping the changed words visible."""
    clean_b = _clean_text(before)
    clean_a = _clean_text(after)
    if len(clean_b) <= max_chars and len(clean_a) <= max_chars:
        return clean_b, clean_a

    matcher = difflib.SequenceMatcher(None, clean_b, clean_a, autojunk=False)
    b_start, b_end = 0, min(len(clean_b), max_chars)
    a_start, a_end = 0, min(len(clean_a), max_chars)
    diff_ops = [op for op in matcher.get_opcodes() if op[0] != "equal"]
    if diff_ops:
        b_start = diff_ops[0][1]
        b_end = diff_ops[-1][2]
        a_start = diff_ops[0][3]
        a_end = diff_ops[-1][4]

    return (
        _slice_around_span(clean_b, b_start, max(b_start + 1, b_end), max_chars),
        _slice_around_span(clean_a, a_start, max(a_start + 1, a_end), max_chars),
    )


def is_noise_paragraph(paragraph: str) -> bool:
    cleaned = _clean_text(paragraph)
    if not cleaned:
        return True
    return any(pattern.match(cleaned) for pattern in _NOISE_LINE_PATTERNS)


def strip_inline_noise(paragraph: str) -> str:
    cleaned = _INLINE_NOISE_RE.sub("", paragraph)
    return _clean_text(cleaned)


def normalize_paragraphs_for_diff(paragraphs: list[str]) -> list[str]:
    result: list[str] = []
    for p in paragraphs:
        if is_noise_paragraph(p):
            continue
        cleaned = strip_inline_noise(p)
        if cleaned and not is_noise_paragraph(cleaned):
            result.append(cleaned)
    return result


def compute_normalized_hash(title: str | None, paragraphs: list[str]) -> str:
    norm_title = _clean_text(title or "")
    norm_paragraphs = normalize_paragraphs_for_diff(paragraphs)
    payload = "\n".join([norm_title, *norm_paragraphs]).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _normalize_currency_symbol(sym: str) -> str:
    s = sym.strip().lower().rstrip(".")
    if s in {"₹", "rs", "inr"}:
        return "INR"
    if s in {"$", "usd"}:
        return "USD"
    if s in {"€", "eur"}:
        return "EUR"
    if s in {"£", "gbp"}:
        return "GBP"
    if s in {"¥", "jpy"}:
        return "JPY"
    return s.upper()


def _normalize_number_str(num_str: str) -> str:
    cleaned = num_str.replace(",", "").strip()
    if "." in cleaned:
        cleaned = cleaned.rstrip("0").rstrip(".")
    return cleaned or "0"


def extract_currency_amounts(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in _CURRENCY_RE.finditer(text):
        sym = match.group("sym") or match.group("sym2") or ""
        num = match.group("num") or match.group("num2") or ""
        scale = (match.group("scale") or "").strip().lower()
        norm = f"{_normalize_currency_symbol(sym)}:{_normalize_number_str(num)}"
        if scale:
            norm = f"{norm}:{scale}"
        counts[norm] += 1
    return counts


def extract_numbers(text: str) -> Counter[str]:
    # Remove dates first so day/year numbers don't double-count as plain numbers.
    without_dates = _DATE_RE.sub(" ", text)
    counts: Counter[str] = Counter()
    for match in _NUMBER_RE.finditer(without_dates):
        raw = match.group(0)
        suffix = "%" if raw.endswith("%") else ""
        counts[_normalize_number_str(raw.rstrip("%")) + suffix] += 1
    for match in _NUMBER_WORD_RE.finditer(without_dates):
        counts[f"word:{match.group(0).lower()}"] += 1
    return counts


def extract_percentages(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in _PERCENTAGE_RE.finditer(text):
        counts[_clean_text(match.group(0)).lower()] += 1
    return counts


def extract_durations_and_limits(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in _DURATION_LIMIT_RE.finditer(text):
        counts[_clean_text(match.group(0)).lower()] += 1
    return counts


def extract_availability(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in _AVAILABILITY_RE.finditer(text):
        counts[_clean_text(match.group(0)).lower()] += 1
    return counts


def extract_obligations(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in _OBLIGATION_RE.finditer(text):
        counts[match.group(0).lower()] += 1
    return counts


def extract_dates(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in _DATE_RE.finditer(text):
        counts[_clean_text(match.group(0)).lower()] += 1
    return counts


def extract_negations(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in _NEGATION_RE.finditer(text):
        counts[_clean_text(match.group(0)).lower()] += 1
    return counts


def extract_fees(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for match in _FEE_RE.finditer(text):
        counts[match.group(0).lower()] += 1
    return counts


def _is_added_clause_notice_worthy(text: str) -> bool:
    return bool(
        extract_currency_amounts(text)
        or extract_fees(text)
        or extract_percentages(text)
        or extract_durations_and_limits(text)
        or extract_dates(text)
        or extract_negations(text)
        or extract_obligations(text)
        or extract_availability(text)
    )


def _classify_edit(
    before: str,
    after: str,
    *,
    embed_fn: EmbedFn,
) -> DetectedChange:
    currency_changed = extract_currency_amounts(before) != extract_currency_amounts(after)
    percentage_changed = extract_percentages(before) != extract_percentages(after)
    duration_changed = extract_durations_and_limits(before) != extract_durations_and_limits(after)
    dates_changed = extract_dates(before) != extract_dates(after)
    availability_changed = extract_availability(before) != extract_availability(after)
    negation_changed = extract_negations(before) != extract_negations(after)
    obligation_changed = extract_obligations(before) != extract_obligations(after)
    numbers_changed = extract_numbers(before) != extract_numbers(after)

    if currency_changed:
        kind = "price"
        importance = "high"
    elif percentage_changed:
        kind = "percentage"
        importance = "high"
    elif duration_changed:
        kind = "duration"
        importance = "high"
    elif dates_changed:
        kind = "date"
        importance = "high"
    elif availability_changed:
        kind = "availability"
        importance = "high"
    elif negation_changed:
        kind = "negation"
        importance = "high"
    elif obligation_changed:
        kind = "obligation"
        importance = "high"
    elif numbers_changed:
        kind = "number"
        importance = "medium"
    else:
        kind = "edited"
        # Use multilingual CPU embeddings ONLY to rank rewrite importance — never to dismiss.
        try:
            vectors = embed_fn([before, after])
            sim = cosine_similarity(vectors[0], vectors[1])
        except Exception:
            sim = fuzz.ratio(before, after) / 100.0

        if sim < 0.75:
            importance = "high"
        elif sim < 0.90:
            importance = "medium"
        else:
            importance = "low"

    before_ex, after_ex = excerpt_pair_around_change(before, after)
    return DetectedChange(
        kind=kind,
        before_excerpt=before_ex,
        after_excerpt=after_ex,
        importance=importance,
        notice_worthy=kind in NOTICE_WORTHY_KINDS,
    )


def _importance_for_added_or_removed(text: str) -> str:
    if _is_added_clause_notice_worthy(text) or len(text) >= 40:
        return "high"
    return "medium"


def _pair_replace_block(
    old_block: list[str],
    new_block: list[str],
) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    """Greedily pair similar paragraphs inside a replace block using rapidfuzz."""
    candidates: list[tuple[float, int, int]] = []
    for i, old_p in enumerate(old_block):
        for j, new_p in enumerate(new_block):
            score = max(
                fuzz.ratio(old_p, new_p),
                fuzz.token_set_ratio(old_p, new_p) * 0.9,
            )
            if score >= PAIR_SIMILARITY_THRESHOLD:
                candidates.append((score, i, j))

    candidates.sort(key=lambda item: item[0], reverse=True)
    matched_old: set[int] = set()
    matched_new: set[int] = set()
    pairs: list[tuple[str, str]] = []

    for _score, i, j in candidates:
        if i in matched_old or j in matched_new:
            continue
        matched_old.add(i)
        matched_new.add(j)
        pairs.append((old_block[i], new_block[j]))

    unmatched_old = [old_block[i] for i in range(len(old_block)) if i not in matched_old]
    unmatched_new = [new_block[j] for j in range(len(new_block)) if j not in matched_new]
    return pairs, unmatched_old, unmatched_new


def detect_changes(
    old_title: str | None,
    old_paragraphs: list[str],
    new_title: str | None,
    new_paragraphs: list[str],
    *,
    embed_fn: EmbedFn = embed_texts,
) -> list[DetectedChange]:
    """Compare two snapshots and return ordered meaningful changes."""
    norm_old_title = _clean_text(old_title or "")
    norm_new_title = _clean_text(new_title or "")
    norm_old = normalize_paragraphs_for_diff(old_paragraphs)
    norm_new = normalize_paragraphs_for_diff(new_paragraphs)

    # Step 2: fast content-hash short-circuit.
    if (
        norm_old_title == norm_new_title
        and compute_normalized_hash(norm_old_title, norm_old)
        == compute_normalized_hash(norm_new_title, norm_new)
    ):
        return []

    changes: list[DetectedChange] = []

    # Step 3a: compare titles.
    if norm_old_title != norm_new_title:
        title_notice = (
            extract_currency_amounts(norm_old_title) != extract_currency_amounts(norm_new_title)
            or extract_fees(norm_old_title) != extract_fees(norm_new_title)
            or extract_percentages(norm_old_title) != extract_percentages(norm_new_title)
            or extract_durations_and_limits(norm_old_title)
            != extract_durations_and_limits(norm_new_title)
            or extract_dates(norm_old_title) != extract_dates(norm_new_title)
            or extract_negations(norm_old_title) != extract_negations(norm_new_title)
            or extract_obligations(norm_old_title) != extract_obligations(norm_new_title)
            or extract_availability(norm_old_title) != extract_availability(norm_new_title)
        )
        title_critical = title_notice or (
            extract_numbers(norm_old_title) != extract_numbers(norm_new_title)
        )
        changes.append(
            DetectedChange(
                kind="title",
                before_excerpt=_truncate_excerpt(norm_old_title or None),
                after_excerpt=_truncate_excerpt(norm_new_title or None),
                importance="high" if title_critical else "medium",
                notice_worthy=title_notice,
            )
        )

    # Step 3b: align paragraphs with difflib + rapidfuzz.
    matcher = difflib.SequenceMatcher(None, norm_old, norm_new, autojunk=False)
    removed_pool: list[str] = []
    added_pool: list[str] = []
    edited_pairs: list[tuple[str, str]] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            removed_pool.extend(norm_old[i1:i2])
        elif tag == "insert":
            added_pool.extend(norm_new[j1:j2])
        elif tag == "replace":
            pairs, rem, add = _pair_replace_block(norm_old[i1:i2], norm_new[j1:j2])
            edited_pairs.extend(pairs)
            removed_pool.extend(rem)
            added_pool.extend(add)

    # Ignore pure paragraph reorderings (exact matches across removed/added pools).
    added_counter = Counter(added_pool)
    final_removed: list[str] = []
    for p in removed_pool:
        if added_counter[p] > 0:
            added_counter[p] -= 1
        else:
            final_removed.append(p)
    final_added: list[str] = []
    removed_counter = Counter(removed_pool)
    for p in added_pool:
        if removed_counter[p] > 0:
            removed_counter[p] -= 1
        else:
            final_added.append(p)

    # Pair any moved-and-edited paragraphs across remaining pools.
    if final_removed and final_added:
        cross_pairs, final_removed, final_added = _pair_replace_block(final_removed, final_added)
        edited_pairs.extend(cross_pairs)

    # Steps 4 & 5: classify edits, removals, and additions.
    for before, after in edited_pairs:
        if before != after:
            changes.append(_classify_edit(before, after, embed_fn=embed_fn))

    for removed in final_removed:
        changes.append(
            DetectedChange(
                kind="removed",
                before_excerpt=_truncate_excerpt(removed),
                after_excerpt=None,
                importance=_importance_for_added_or_removed(removed),
                notice_worthy=True,
            )
        )

    for added in final_added:
        added_notice = _is_added_clause_notice_worthy(added)
        changes.append(
            DetectedChange(
                kind="added",
                before_excerpt=None,
                after_excerpt=_truncate_excerpt(added),
                importance="high" if added_notice else _importance_for_added_or_removed(added),
                notice_worthy=added_notice,
            )
        )

    return changes


def change_fingerprint(change: DetectedChange) -> tuple[str, str, str]:
    """Stable identity for matching a pending change against a confirmation fetch."""
    return (
        change.kind,
        _clean_text(change.before_excerpt or "").lower(),
        _clean_text(change.after_excerpt or "").lower(),
    )
