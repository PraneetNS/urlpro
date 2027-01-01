import { useMemo, useState } from "react";
import { ReceiptHeader, Stamp } from "../ui";

export interface DiffToken {
  type: "equal" | "del" | "ins";
  text: string;
}

function tokenizeWords(input: string): string[] {
  return input.split(/(\s+)/).filter((part) => part.length > 0);
}

/**
 * Pure client-side word-level LCS diff. Runs 100% in the browser.
 */
function diffWords(before: string, after: string): {
  tokens: DiffToken[];
  addedWords: number;
  removedWords: number;
} {
  const a = tokenizeWords(before);
  const b = tokenizeWords(after);
  const n = a.length;
  const m = b.length;

  // Guard quadratic DP for very large pastes by falling back to line-level chunks if > 1500 tokens
  if (n * m > 1_500_000) {
    const tokens: DiffToken[] = [];
    if (before) tokens.push({ type: "del", text: before });
    if (after) tokens.push({ type: "ins", text: after });
    return {
      tokens,
      addedWords: b.filter((t) => /\S/.test(t)).length,
      removedWords: a.filter((t) => /\S/.test(t)).length,
    };
  }

  const dp: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      if (a[i] === b[j]) {
        dp[i][j] = dp[i + 1][j + 1] + 1;
      } else {
        dp[i][j] = dp[i + 1][j] >= dp[i][j + 1] ? dp[i + 1][j] : dp[i][j + 1];
      }
    }
  }

  const raw: DiffToken[] = [];
  let i = 0;
  let j = 0;
  let addedWords = 0;
  let removedWords = 0;

  while (i < n && j < m) {
    if (a[i] === b[j]) {
      raw.push({ type: "equal", text: a[i] });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      raw.push({ type: "del", text: a[i] });
      if (/\S/.test(a[i])) removedWords++;
      i++;
    } else {
      raw.push({ type: "ins", text: b[j] });
      if (/\S/.test(b[j])) addedWords++;
      j++;
    }
  }
  while (i < n) {
    raw.push({ type: "del", text: a[i] });
    if (/\S/.test(a[i])) removedWords++;
    i++;
  }
  while (j < m) {
    raw.push({ type: "ins", text: b[j] });
    if (/\S/.test(b[j])) addedWords++;
    j++;
  }

  // Coalesce adjacent tokens of the same type for clean rendering
  const tokens: DiffToken[] = [];
  for (const tok of raw) {
    const prev = tokens[tokens.length - 1];
    if (prev && prev.type === tok.type) {
      prev.text += tok.text;
    } else {
      tokens.push({ ...tok });
    }
  }

  return { tokens, addedWords, removedWords };
}

export default function ComparePage() {
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");

  const result = useMemo(() => diffWords(before, after), [before, after]);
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
