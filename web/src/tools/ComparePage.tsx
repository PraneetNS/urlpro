import { useMemo, useState } from "react";
import { ReceiptHeader, Stamp } from "../ui";
import { diffText } from "./textDiff";

export default function ComparePage() {
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");

  const result = useMemo(() => diffText(before, after), [before, after]);
  const hasInput = before.length > 0 || after.length > 0;
  const unchanged = hasInput && result.addedWords === 0 && result.removedWords === 0;

  return (
    <main className="rcpt-container">
      <ReceiptHeader
        brand="ShortTrace"
        right={
          <a href="/" className="rcpt-btn">
            Home
          </a>
        }
      />

      <div className="rcpt-card rcpt-form">
        <div className="rcpt-header rcpt-tight">
          <Stamp tone="solid">COMPARE</Stamp>
          <span className="rcpt-meta">100% LOCAL · OFFLINE</span>
        </div>
        <h1 className="rcpt-title">Word-level text compare</h1>
        <p className="rcpt-prose">
          Paste two versions of any clause, policy, or listing. Pasted text never leaves your
          browser.
        </p>

        <label htmlFor="compare-before">
          Before text
          <textarea
            id="compare-before"
            rows={4}
            className="rcpt-input"
            placeholder="Paste the earlier wording here…"
            value={before}
            onChange={(e) => setBefore(e.target.value)}
          />
        </label>

        <label htmlFor="compare-after">
          After text
          <textarea
            id="compare-after"
            rows={4}
            className="rcpt-input"
            placeholder="Paste the newer wording here…"
            value={after}
            onChange={(e) => setAfter(e.target.value)}
          />
        </label>

        <div className="rcpt-actions" style={{ marginTop: 0 }}>
          <button
            type="button"
            className="rcpt-btn"
            onClick={() => {
              setBefore(
                "Annual membership costs ₹4,999 and includes free cancellation within 30 days.",
              );
              setAfter(
                "Annual membership costs ₹6,499 and does not include free cancellation after 7 days.",
              );
            }}
          >
            Load sample
          </button>
          <button
            type="button"
            className="rcpt-btn"
            onClick={() => {
              const prev = before;
              setBefore(after);
              setAfter(prev);
            }}
            disabled={!hasInput}
          >
            Swap
          </button>
          <button
            type="button"
            className="rcpt-btn"
            onClick={() => {
              setBefore("");
              setAfter("");
            }}
            disabled={!hasInput}
          >
            Clear
          </button>
        </div>
      </div>

      {hasInput && (
        <section aria-label="Highlighted word diff" className="rcpt-card rcpt-form">
          <div className="rcpt-header rcpt-tight">
            <h2 className="rcpt-section-h2" style={{ margin: 0 }}>
              Word-level changes
            </h2>
            {unchanged ? (
              <Stamp tone="dashed">UNCHANGED</Stamp>
            ) : (
              <Stamp tone="tinted">
                +{result.addedWords} / -{result.removedWords} WORDS
              </Stamp>
            )}
          </div>

          {result.wordDiffTruncated && (
            <div role="status" className="rcpt-notice-box">
              Some changed sections were too large for a word-level diff and are shown as whole
              blocks.
            </div>
          )}

          <div className="rcpt-excerpt-box rcpt-excerpt-after" style={{ whiteSpace: "pre-wrap" }}>
            {result.tokens.map((tok, idx) => {
              if (tok.type === "del") {
                return (
                  <del key={idx} className="rcpt-mark-del">
                    {tok.text}
                  </del>
                );
              }
              if (tok.type === "ins") {
                return (
                  <ins key={idx} className="rcpt-mark-ins" style={{ textDecoration: "none" }}>
                    {tok.text}
                  </ins>
                );
              }
              return <span key={idx}>{tok.text}</span>;
            })}
          </div>
        </section>
      )}

      <footer className="rcpt-footer">
        Compared locally in your browser. Zero network requests made.
      </footer>
    </main>
  );
}
