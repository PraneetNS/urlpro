import { useEffect, useRef, useState } from "react";
import { ReceiptHeader, Stamp } from "../ui";
import { type DiffResult, diffText } from "./textDiff";

const DEFAULT_DIFF_TIMEOUT_MS = 3000;

interface CompareState {
  result: DiffResult | null;
  computing: boolean;
  timedOut: boolean;
}

export default function ComparePage({
  timeoutMs = DEFAULT_DIFF_TIMEOUT_MS,
}: {
  timeoutMs?: number;
}) {
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const [state, setState] = useState<CompareState>({
    result: null,
    computing: false,
    timedOut: false,
  });
  const reqIdRef = useRef(0);

  const hasInput = before.length > 0 || after.length > 0;

  useEffect(() => {
    if (!hasInput) {
      setState({ result: null, computing: false, timedOut: false });
      return;
    }

    const reqId = ++reqIdRef.current;

    if (typeof Worker === "undefined") {
      const res = diffText(before, after, { timeoutMs });
      setState({ result: res.timedOut ? null : res, computing: false, timedOut: res.timedOut });
      return;
    }

    setState((prev) => ({ ...prev, computing: true, timedOut: false }));
    const worker = new Worker(new URL("./compareWorker.ts", import.meta.url), {
      type: "module",
    });

    const timer = window.setTimeout(() => {
      worker.terminate();
      if (reqIdRef.current === reqId) {
        setState({ result: null, computing: false, timedOut: true });
      }
    }, timeoutMs);

    worker.onmessage = (event: MessageEvent<{ id: number; result: DiffResult }>) => {
      if (event.data.id !== reqId) return;
      window.clearTimeout(timer);
      worker.terminate();
      if (reqIdRef.current === reqId) {
        const res = event.data.result;
        setState({
          result: res.timedOut ? null : res,
          computing: false,
          timedOut: res.timedOut,
        });
      }
    };

    worker.onerror = () => {
      window.clearTimeout(timer);
      worker.terminate();
      if (reqIdRef.current === reqId) {
        const fallback = diffText(before, after, { timeoutMs });
        setState({
          result: fallback.timedOut ? null : fallback,
          computing: false,
          timedOut: fallback.timedOut,
        });
      }
    };

    worker.postMessage({ id: reqId, before, after, timeoutMs });

    return () => {
      window.clearTimeout(timer);
      worker.terminate();
    };
  }, [before, after, hasInput, timeoutMs]);

  const result = state.result;
  const unchanged =
    hasInput &&
    result !== null &&
    !state.timedOut &&
    result.addedWords === 0 &&
    result.removedWords === 0;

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

      {state.timedOut && (
        <div role="alert" className="rcpt-error">
          Comparison timed out because the texts were too complex to diff in time. Try comparing
          smaller sections.
        </div>
      )}

      {hasInput && !state.timedOut && (
        <section aria-label="Highlighted word diff" className="rcpt-card rcpt-form">
          <div className="rcpt-header rcpt-tight">
            <h2 className="rcpt-section-h2" style={{ margin: 0 }}>
              Word-level changes
            </h2>
            {state.computing ? (
              <Stamp tone="dashed">COMPARING…</Stamp>
            ) : unchanged ? (
              <Stamp tone="dashed">UNCHANGED</Stamp>
            ) : result ? (
              <Stamp tone="tinted">
                +{result.addedWords} / -{result.removedWords} WORDS
              </Stamp>
            ) : null}
          </div>

          {result?.wordDiffTruncated && (
            <div role="status" className="rcpt-notice-box">
              Some changed sections were too large for a word-level diff and are shown as whole
              blocks.
            </div>
          )}

          {result && (
            <div
              className="rcpt-excerpt-box rcpt-excerpt-after"
              style={{ whiteSpace: "pre-wrap" }}
            >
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
          )}
        </section>
      )}

      <footer className="rcpt-footer">
        Compared locally in your browser. Zero network requests made.
      </footer>
    </main>
  );
}
