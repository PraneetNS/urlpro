import { Stamp } from "../ui";
import { MAX_MEANING_CHANGES, type MeaningChange, type MeaningKind } from "./meaning";
import type { CompareState } from "./useTextCompare";

const KIND_NAMES: Record<MeaningKind, string> = {
  price: "Price",
  percentage: "Percentage",
  time: "Time limit",
  date: "Date",
  stock: "Availability",
  negation: "“Not” wording",
  promise: "Promise wording",
  added: "New sentence",
  removed: "Sentence gone",
};

function MeaningItem({ change }: { change: MeaningChange }) {
  const { kind, before, after, note } = change;
  return (
    <li className="rcpt-meaning">
      <strong>{KIND_NAMES[kind]}</strong>
      <span>
        {before !== null && <del className="rcpt-mark-del">{before}</del>}
        {before !== null && after !== null && " → "}
        {after !== null && <ins className="rcpt-mark-ins">{after}</ins>}
        {kind !== "added" && kind !== "removed" && (before === null || after === null) && (
          <> ({before === null ? "added" : "removed"})</>
        )}
        {note && <> · {note}</>}
      </span>
    </li>
  );
}

function MeaningSummary({ changes }: { changes: MeaningChange[] }) {
  const more = changes.length - MAX_MEANING_CHANGES;
  return (
    <section aria-label="What the edit means" className="rcpt-card rcpt-form">
      <h2 className="rcpt-section-h2">What the edit means</h2>
      {changes.length === 0 ? (
        <p className="rcpt-prose">
          No change to prices, time limits, dates or words like “not” and “may” was found.
        </p>
      ) : (
        <ul className="rcpt-meanings">
          {changes.slice(0, MAX_MEANING_CHANGES).map((change, index) => (
            <MeaningItem key={index} change={change} />
          ))}
        </ul>
      )}
      {more > 0 && <p className="rcpt-meta">And {more} more. Compare a shorter part to see them.</p>}
      <p className="rcpt-meta">
        Found by simple English word patterns, which can miss things. Read the wording below too.
      </p>
    </section>
  );
}

export function CompareResult({ state }: { state: CompareState }) {
  const result = state.result;
  const unchanged =
    result !== null &&
    !state.timedOut &&
    result.addedWords === 0 &&
    result.removedWords === 0;

  return (
    <>
      {state.meaning && !unchanged && <MeaningSummary changes={state.meaning} />}
      {state.timedOut && (
        <div role="alert" className="rcpt-error">
          Comparison timed out because the texts were too complex to diff in time. Try comparing
          smaller sections.
        </div>
      )}

      {!state.timedOut && (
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
    </>
  );
}
