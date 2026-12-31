import sys
import time

import pytest

from worker.extractor import (
    ExtractionTimeoutError,
    compute_content_hash,
    extract_content,
    extract_content_in_subprocess,
    extract_html_title,
)


def test_extracts_html_into_ordered_paragraphs_and_hash() -> None:
    html = """
    <!doctype html>
    <html>
      <head>
        <title>Pricing Update 2026</title>
        <script>console.log("ignore me");</script>
      </head>
      <body>
        <nav><a href="/">Home</a> <a href="/about">About</a></nav>
        <main>
          <article>
            <h1>Pricing Update 2026</h1>
            <p>Our standard plan costs $19 per month starting January 1, 2026.</p>
            <p>Annual billing includes two free months and priority email support.</p>
          </article>
        </main>
        <footer>Copyright 2026 Example Corp</footer>
      </body>
    </html>
    """
    page = extract_content(html, "text/html")

    assert page.title == "Pricing Update 2026"
    assert len(page.paragraphs) >= 2
    joined = "\n".join(page.paragraphs)
    assert "$19 per month" in joined
    assert "Annual billing" in joined
    assert "console.log" not in joined
    assert page.content_hash == compute_content_hash(page.paragraphs)
    assert len(page.content_hash) == 64


def test_extracts_plain_text_paragraphs_and_hash() -> None:
    raw = "First paragraph line one.\n\nSecond   paragraph   with spaces.\n\n\nThird paragraph."
    page = extract_content(raw, "text/plain")

    assert page.title is None
    assert page.paragraphs == [
        "First paragraph line one.",
        "Second paragraph with spaces.",
        "Third paragraph.",
    ]
    assert page.content_hash == compute_content_hash(page.paragraphs)


def test_2mb_unclosed_title_tags_completes_linearly_in_subprocess() -> None:
    # 2 MiB of unclosed <title> tags would cause catastrophic O(N^2) regex backtracking.
    adversarial_html = "<title>" * 290_000
    assert len(adversarial_html) > 2_000_000

    start = time.monotonic()
    assert extract_html_title(adversarial_html) is None
    page = extract_content_in_subprocess(
        adversarial_html,
        "text/html",
        timeout_seconds=10.0,
    )
    elapsed = time.monotonic() - start

    assert elapsed < 8.0
    assert page.paragraphs == []


def test_subprocess_extraction_kills_hung_child_at_timeout() -> None:
    start = time.monotonic()
    with pytest.raises(ExtractionTimeoutError):
        extract_content_in_subprocess(
            "<html><body><p>hi</p></body></html>",
            "text/html",
            timeout_seconds=0.3,
            command=[sys.executable, "-c", "import time; time.sleep(10)"],
        )
    assert time.monotonic() - start < 2.0


def test_strips_nul_characters_from_title_and_paragraphs() -> None:
    raw = "Hello\x00World\n\nSecond\x00Paragraph"
    page = extract_content(raw, "text/plain")
    assert page.paragraphs == ["HelloWorld", "SecondParagraph"]
    assert all("\x00" not in p for p in page.paragraphs)

    html = "<html><head><title>Bad\x00Title</title></head><body><p>Ok\x00Body</p></body></html>"
    assert extract_html_title(html) == "BadTitle"
