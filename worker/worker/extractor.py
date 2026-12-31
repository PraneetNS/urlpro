"""Text extraction into ordered paragraphs and content hashing."""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass

import trafilatura

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class ExtractedPage:
    title: str | None
    paragraphs: list[str]
    content_hash: str


def _normalize_line(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _extract_html_title_fallback(raw_html: str) -> str | None:
    match = _TITLE_RE.search(raw_html)
    if not match:
        return None
    title = _normalize_line(html.unescape(match.group(1)))
    return title or None


def compute_content_hash(paragraphs: list[str]) -> str:
    payload = "\n".join(paragraphs).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def extract_content(raw_text: str, content_type: str) -> ExtractedPage:
    media_type = content_type.split(";")[0].strip().lower()

    if media_type == "text/plain":
        raw_blocks = re.split(r"\r?\n\s*\r?\n", raw_text)
        paragraphs = [_normalize_line(block) for block in raw_blocks if _normalize_line(block)]
        return ExtractedPage(
            title=None,
            paragraphs=paragraphs,
            content_hash=compute_content_hash(paragraphs),
        )

    extracted = trafilatura.extract(
        raw_text,
        include_comments=False,
        include_tables=True,
        no_fallback=False,
    )
    metadata = trafilatura.extract_metadata(raw_text)
    title = _normalize_line(metadata.title) if metadata and metadata.title else None
    if not title:
        title = _extract_html_title_fallback(raw_text)

    paragraphs: list[str] = []
    if extracted:
        for line in extracted.splitlines():
            normalized = _normalize_line(line)
            if normalized:
                paragraphs.append(normalized)

    return ExtractedPage(
        title=title,
        paragraphs=paragraphs,
        content_hash=compute_content_hash(paragraphs),
    )
