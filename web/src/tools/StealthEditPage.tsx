import { useState } from "react";
import { ReceiptHeader, Stamp } from "../ui";
import { getDailyPuzzle, getLocalDateKey } from "./stealthPuzzles";

export const STEALTH_STORAGE_KEY = "shorttrace-stealth-edit-v1";

interface StealthProgress {
  streak: number;
  bestStreak: number;
  lastCompletedDate: string | null;
  resultsByDate: Record<string, { guesses: number[]; solved: boolean }>;
}

function loadProgress(): StealthProgress {
  try {
    const raw = window.localStorage.getItem(STEALTH_STORAGE_KEY);
    if (!raw) {
      return { streak: 0, bestStreak: 0, lastCompletedDate: null, resultsByDate: {} };
    }
    const parsed = JSON.parse(raw) as Partial<StealthProgress>;
    return {
      streak: typeof parsed.streak === "number" ? parsed.streak : 0,
      bestStreak: typeof parsed.bestStreak === "number" ? parsed.bestStreak : 0,
      lastCompletedDate:
        typeof parsed.lastCompletedDate === "string" ? parsed.lastCompletedDate : null,
      resultsByDate:
        parsed.resultsByDate && typeof parsed.resultsByDate === "object"
          ? parsed.resultsByDate
          : {},
    };
  } catch {
    return { streak: 0, bestStreak: 0, lastCompletedDate: null, resultsByDate: {} };
  }
}

function saveProgress(progress: StealthProgress): void {
  try {
    window.localStorage.setItem(STEALTH_STORAGE_KEY, JSON.stringify(progress));
  } catch {
    // Ignore storage write errors
  }
}

function previousDateKey(dateKey: string): string {
  const [y, m, d] = dateKey.split("-").map(Number);
  const prev = new Date(Date.UTC(y, m - 1, d - 1));
  return `${prev.getUTCFullYear()}-${String(prev.getUTCMonth() + 1).padStart(2, "0")}-${String(prev.getUTCDate()).padStart(2, "0")}`;
}

export default function StealthEditPage() {
  const todayKey = getLocalDateKey();
  const { puzzle, puzzleNumber } = getDailyPuzzle(todayKey);

  const [progress, setProgress] = useState<StealthProgress>(() => loadProgress());
  const [copied, setCopied] = useState(false);

  const todayEntry = progress.resultsByDate[todayKey] ?? { guesses: [], solved: false };
  const solved = todayEntry.solved;

  function handlePick(index: number) {
    if (solved || todayEntry.guesses.includes(index)) {
      return;
    }
    const nextGuesses = [...todayEntry.guesses, index];
    const isHit = index === puzzle.stealthIndex;

    let nextStreak = progress.streak;
    let nextBest = progress.bestStreak;
    let nextLast = progress.lastCompletedDate;

    if (isHit) {
      if (progress.lastCompletedDate === previousDateKey(todayKey)) {
        nextStreak = progress.streak + 1;
      } else if (progress.lastCompletedDate !== todayKey) {
        nextStreak = 1;
      }
      nextBest = Math.max(nextBest, nextStreak);
      nextLast = todayKey;
    }

    const updated: StealthProgress = {
      streak: nextStreak,
      bestStreak: nextBest,
      lastCompletedDate: nextLast,
      resultsByDate: {
        ...progress.resultsByDate,
        [todayKey]: { guesses: nextGuesses, solved: isHit },
      },
    };
    saveProgress(updated);
    setProgress(updated);
  }

  const shareText = [
    `ShortTrace — Spot the Stealth Edit #${puzzleNumber} (${todayKey})`,
    `Case: ${puzzle.title} [${puzzle.category}]`,
    `Attempts: ${todayEntry.guesses.map((g) => (g === puzzle.stealthIndex ? "[X]" : "[.]")).join(" ")} (${todayEntry.guesses.length}/${puzzle.updatedClauses.length})`,
    `Streak: ${progress.streak} (best ${progress.bestStreak})`,
  ].join("\n");

  async function copyShare() {
    try {
      await navigator.clipboard.writeText(shareText);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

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
          <Stamp tone="solid">DAILY PUZZLE #{puzzleNumber}</Stamp>
          <span className="rcpt-meta">
            STREAK: {progress.streak} · BEST: {progress.bestStreak}
          </span>
        </div>
        <h1 className="rcpt-title">Spot the Stealth Edit</h1>
        <p className="rcpt-prose">
          Compare the original fictional page below with the later capture. Tap the one clause with
          a meaningful stealth edit — ignore harmless noise like timestamps and view counts.
        </p>
        <p className="rcpt-meta" style={{ margin: 0 }}>
          {puzzle.title} · <code>{puzzle.siteLabel}</code> · {todayKey}
        </p>
      </div>

      <section aria-label="Original snapshot" className="rcpt-card rcpt-form">
        <div className="rcpt-header rcpt-tight">
          <h2 className="rcpt-section-h2" style={{ margin: 0 }}>
            Earlier capture
          </h2>
          <Stamp tone="dashed">BEFORE</Stamp>
        </div>
        <ol className="rcpt-codes" style={{ paddingLeft: "1.2rem", display: "grid", gap: "0.45rem" }}>
          {puzzle.originalClauses.map((clause, idx) => (
            <li key={idx}>{clause}</li>
          ))}
        </ol>
      </section>

      <section aria-label="Updated snapshot" className="rcpt-card rcpt-form">
        <div className="rcpt-header rcpt-tight">
          <h2 className="rcpt-section-h2" style={{ margin: 0 }}>
            Later capture — tap the stealth edit
          </h2>
          <Stamp tone="tinted">AFTER</Stamp>
        </div>

        <div className="rcpt-form" style={{ gap: "0.55rem" }}>
          {puzzle.updatedClauses.map((clause, idx) => {
            const picked = todayEntry.guesses.includes(idx);
            const isAnswer = idx === puzzle.stealthIndex;
            const labelPrefix = picked
              ? isAnswer
                ? "[SPOTTED] "
                : "[NOISE / UNCHANGED] "
              : `[${idx + 1}] `;

            return (
              <button
                key={idx}
                type="button"
                className={`rcpt-btn ${picked && isAnswer ? "rcpt-btn-primary" : ""}`}
                style={{
                  textAlign: "left",
                  justifyContent: "flex-start",
                  width: "100%",
                  whiteSpace: "normal",
                  fontWeight: picked ? 700 : 500,
                  borderStyle: picked && !isAnswer ? "dashed" : "solid",
                  opacity: picked && !isAnswer ? 0.65 : 1,
                }}
                disabled={solved || picked}
                onClick={() => handlePick(idx)}
              >
                {labelPrefix}
                {clause}
              </button>
            );
          })}
        </div>
      </section>

      {solved && (
        <section aria-label="Puzzle result" className="rcpt-card rcpt-form rcpt-print-in">
          <div className="rcpt-header rcpt-tight">
            <Stamp tone="solid">STEALTH EDIT SPOTTED</Stamp>
            <span className="rcpt-meta">
              {todayEntry.guesses.length}{" "}
              {todayEntry.guesses.length === 1 ? "attempt" : "attempts"}
            </span>
          </div>
          <p className="rcpt-prose">{puzzle.explanation}</p>
          <pre
            className="rcpt-excerpt-box rcpt-excerpt-before"
            style={{ margin: 0, whiteSpace: "pre-wrap" }}
          >
            {shareText}
          </pre>
          <div className="rcpt-actions" style={{ marginTop: 0 }}>
            <button type="button" className="rcpt-btn rcpt-btn-primary" onClick={copyShare}>
              {copied ? "Copied result" : "Copy shareable result"}
            </button>
          </div>
        </section>
      )}

      <footer className="rcpt-footer">
        Bundled fictional cases · 100% offline · Streak saved only in this browser.
      </footer>
    </main>
  );
}
