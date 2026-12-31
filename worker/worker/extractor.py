"""Text extraction into ordered paragraphs and content hashing.

Uses HTMLParser (never regex) for title fallback, strips NUL characters,
and supports execution inside a killable subprocess with a hard time limit.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from html.parser import HTMLParser

import trafilatura

DEFAULT_EXTRACTION_TIMEOUT_SECONDS: float = 10.0
_WHITESPACE_RE = re.compile(r"\s+")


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


MAX_TITLE_CHARS: int = 512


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
    metadata = trafilatura.extract_metadata(cleaned_raw)
    title = _normalize_line(metadata.title) if metadata and metadata.title else None
    if not title:
        title = extract_html_title(cleaned_raw)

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
