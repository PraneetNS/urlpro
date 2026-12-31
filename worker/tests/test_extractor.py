from worker.extractor import compute_content_hash, extract_content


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
