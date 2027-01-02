import { useState } from "react";
import { ReceiptHeader, Stamp } from "../ui";
import { CompareResult } from "./CompareResult";
import { DEFAULT_DIFF_TIMEOUT_MS, useTextCompare } from "./useTextCompare";

export default function ComparePage({
  timeoutMs = DEFAULT_DIFF_TIMEOUT_MS,
}: {
  timeoutMs?: number;
}) {
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const hasInput = before.length > 0 || after.length > 0;
  const state = useTextCompare(before, after, timeoutMs);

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
        <h1 className="rcpt-title">Compare two versions of a text</h1>
        <p className="rcpt-prose">
          Paste two versions of any clause, policy, or listing to see what changed in price, time
          limits and promises. The text never leaves your browser.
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

      {hasInput && <CompareResult state={state} />}

      <footer className="rcpt-footer">
        Compared locally in your browser. Zero network requests made.
      </footer>
    </main>
  );
}
