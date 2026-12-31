"""Text extraction into ordered paragraphs and content hashing.

Uses HTMLParser (never regex) for title fallback and structured product price recovery,
strips NUL characters, and supports execution inside a killable subprocess with a hard time limit.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

import trafilatura

DEFAULT_EXTRACTION_TIMEOUT_SECONDS: float = 10.0
MAX_TITLE_CHARS: int = 512
_WHITESPACE_RE = re.compile(r"\s+")
_PRICE_VALUE_RE = re.compile(
    r"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP|¥|JPY)\s*\d[\d,]*(?:\.\d{1,2})?"
    r"|\d[\d,]*(?:\.\d{1,2})?\s*(?:INR|USD|EUR|GBP|JPY)",
    re.IGNORECASE,
)


class ExtractionError(Exception):
    """Base error for content extraction failures."""


class ExtractionTimeoutError(ExtractionError):
    """Raised when extraction exceeds its hard subprocess time limit."""


@dataclass(frozen=True)
class ExtractedPage:
    title: str | None
    paragraphs: list[str]
    content_hash: str


def strip_nul(value: str) -> str:
    return value.replace("\x00", "")


def _normalize_line(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", strip_nul(text)).strip()


class _TitleHTMLParser(HTMLParser):
    """Linear-time HTMLParser title extractor (no regex backtracking)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_title = False
        self._closed = False
        self._done = False
        self._parts: list[str] = []
        self._char_count = 0

    @property
    def title(self) -> str | None:
        if not self._closed:
            return None
        joined = _normalize_line("".join(self._parts))[:MAX_TITLE_CHARS]
        return joined or None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._done:
            return
        if tag.lower() == "title" and not self._in_title:
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if self._done:
            return
        lower = tag.lower()
        if lower == "title" and self._in_title:
            self._in_title = False
            self._closed = True
            self._done = True
        elif lower == "head":
            self._in_title = False
            self._done = True

    def handle_data(self, data: str) -> None:
        if self._in_title and not self._done and self._char_count < MAX_TITLE_CHARS * 2:
            remaining = MAX_TITLE_CHARS * 2 - self._char_count
            piece = data[:remaining]
            self._parts.append(piece)
            self._char_count += len(piece)


class _StructuredPriceParser(HTMLParser):
    """Linear-time HTMLParser that recovers product prices placed outside article bodies."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta_price: str | None = None
        self.meta_currency: str | None = None
        self.price_texts: list[str] = []
        self.jsonld_blocks: list[str] = []
        self._skip_depth = 0
        self._price_depth = 0
        self._current_price_parts: list[str] = []
        self._in_jsonld = False
        self._jsonld_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}

        if lower == "script":
            if attr_map.get("type", "").lower() == "application/ld+json":
                self._in_jsonld = True
                self._jsonld_parts = []
            else:
                self._skip_depth += 1
            return

        if lower in {"style", "noscript", "nav", "footer"}:
            self._skip_depth += 1
            return

        if self._skip_depth > 0:
            return

        if lower == "meta":
            prop = attr_map.get("property", "").lower() or attr_map.get("name", "").lower()
            content = attr_map.get("content", "")
            if prop in {"product:price:amount", "og:price:amount"} and content:
                self.meta_price = content
            elif prop in {"product:price:currency", "og:price:currency"} and content:
                self.meta_currency = content
            return

        cls_id = f"{attr_map.get('class', '')} {attr_map.get('id', '')}".lower()
        if any(ad in cls_id for ad in ("ad-", "ads", "advert", "sponsor", "promo", "banner")):
            self._skip_depth += 1
            return

        itemprop = attr_map.get("itemprop", "").lower()
        is_price_el = itemprop == "price" or "price" in cls_id
        if is_price_el and self._price_depth == 0:
            self._price_depth = 1
            self._current_price_parts = []
            content_attr = attr_map.get("content", "")
            if content_attr:
                self._current_price_parts.append(content_attr)
        elif self._price_depth > 0:
            self._price_depth += 1

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower == "script" and self._in_jsonld:
            self._in_jsonld = False
            block = "".join(self._jsonld_parts).strip()
            if block and len(block) <= 65536:
                self.jsonld_blocks.append(block)
            self._jsonld_parts = []
            return

        if self._skip_depth > 0:
            if lower in {"script", "style", "noscript", "nav", "footer", "div", "aside", "section"}:
                self._skip_depth = max(0, self._skip_depth - 1)
            return

        if self._price_depth > 0:
            self._price_depth -= 1
            if self._price_depth == 0:
                text = _normalize_line(" ".join(self._current_price_parts))
                if text and len(text) <= 200 and _PRICE_VALUE_RE.search(text):
                    self.price_texts.append(text)
                self._current_price_parts = []

    def handle_data(self, data: str) -> None:
        if self._in_jsonld:
            if len(self._jsonld_parts) < 64:
                self._jsonld_parts.append(data)
            return
        if self._skip_depth > 0:
            return
        if self._price_depth > 0 and len(self._current_price_parts) < 32:
            self._current_price_parts.append(data)


def _extract_jsonld_prices(obj: Any, out: list[str]) -> None:
    if isinstance(obj, list):
        for item in obj:
            _extract_jsonld_prices(item, out)
        return
    if not isinstance(obj, dict):
        return
    offers = obj.get("offers")
    if offers is not None:
        _extract_jsonld_prices(offers, out)
    price = obj.get("price")
    if price is not None and str(price).strip():
        currency = str(obj.get("priceCurrency") or "").strip()
        label = f"{currency} {price}".strip() if currency else str(price).strip()
        out.append(f"Price: {label}")


def _extract_supplementary_prices(raw_html: str) -> list[str]:
    parser = _StructuredPriceParser()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        return []

    found: list[str] = []
    if parser.meta_price:
        label = (
            f"{parser.meta_currency} {parser.meta_price}".strip()
            if parser.meta_currency
            else parser.meta_price
        )
        found.append(f"Price: {label}")

    for block in parser.jsonld_blocks:
        try:
            data = json.loads(block)
        except ValueError:
            continue
        _extract_jsonld_prices(data, found)

    found.extend(parser.price_texts)

    deduped: list[str] = []
    seen: set[str] = set()
    for item in found:
        norm = _normalize_line(item)
        if norm and norm.lower() not in seen:
            seen.add(norm.lower())
            deduped.append(norm)
    return deduped


def extract_html_title(raw_html: str) -> str | None:
    parser = _TitleHTMLParser()
    parser.feed(strip_nul(raw_html))
    parser.close()
    return parser.title


def compute_content_hash(paragraphs: list[str]) -> str:
    payload = "\n".join(paragraphs).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def extract_content(raw_text: str, content_type: str) -> ExtractedPage:
    cleaned_raw = strip_nul(raw_text)
    media_type = content_type.split(";")[0].strip().lower()

    if media_type == "text/plain":
        raw_blocks = re.split(r"\r?\n\s*\r?\n", cleaned_raw)
        paragraphs = [_normalize_line(block) for block in raw_blocks if _normalize_line(block)]
        return ExtractedPage(
            title=None,
            paragraphs=paragraphs,
            content_hash=compute_content_hash(paragraphs),
        )

    extracted = trafilatura.extract(
        cleaned_raw,
        include_comments=False,
        include_tables=True,
        no_fallback=False,
    )
    title = extract_html_title(cleaned_raw)
    if not title:
        metadata = trafilatura.extract_metadata(cleaned_raw)
        title = _normalize_line(metadata.title) if metadata and metadata.title else None

    paragraphs: list[str] = []
    if extracted:
        for line in extracted.splitlines():
            normalized = _normalize_line(line)
            if normalized:
                paragraphs.append(normalized)

    # Recover product prices placed outside article bodies (e.g. sidebar buy-box, JSON-LD, meta).
    if paragraphs:
        existing_blob = "\n".join(paragraphs).lower()
        for price_text in _extract_supplementary_prices(cleaned_raw):
            digits = re.sub(r"[^\d.]", "", price_text)
            if price_text.lower() not in existing_blob and (
                not digits or digits not in re.sub(r"[^\d.]", "", existing_blob)
            ):
                paragraphs.append(price_text)
                existing_blob += f"\n{price_text.lower()}"

    return ExtractedPage(
        title=title,
        paragraphs=paragraphs,
        content_hash=compute_content_hash(paragraphs),
    )


def extract_content_in_subprocess(
    raw_text: str,
    content_type: str,
    *,
    timeout_seconds: float = DEFAULT_EXTRACTION_TIMEOUT_SECONDS,
    command: list[str] | None = None,
) -> ExtractedPage:
    """Run extraction in a killable child subprocess with a hard wall-clock time limit."""
    media_type = content_type.split(";")[0].strip().lower()
    cmd = command or [sys.executable, "-m", "worker.extractor", media_type]

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        stdout, stderr = proc.communicate(
            input=strip_nul(raw_text).encode("utf-8"),
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise ExtractionTimeoutError(
            f"Content extraction exceeded {timeout_seconds}s time limit."
        ) from exc

    if proc.returncode != 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip()
        raise ExtractionError(
            f"Content extraction subprocess failed (exit {proc.returncode}): {err_msg}"
        )

    try:
        payload = json.loads(stdout.decode("utf-8"))
        title = strip_nul(payload["title"]) if payload.get("title") is not None else None
        paragraphs = [strip_nul(str(p)) for p in payload.get("paragraphs", [])]
        content_hash = str(payload["content_hash"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ExtractionError(f"Malformed extraction subprocess output: {exc}") from exc

    return ExtractedPage(title=title, paragraphs=paragraphs, content_hash=content_hash)


def _cli_main() -> int:
    media_type = sys.argv[1] if len(sys.argv) > 1 else "text/html"
    raw_text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    page = extract_content(raw_text, media_type)
    sys.stdout.write(
        json.dumps(
            {
                "title": page.title,
                "paragraphs": page.paragraphs,
                "content_hash": page.content_hash,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
