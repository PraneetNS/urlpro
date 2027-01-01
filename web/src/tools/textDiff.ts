/**
 * Two-stage client-side text diff:
 * 1. Diff by line/paragraph first (with O(n) prefix/suffix trimming) so large documents
 *    with localized edits run in milliseconds without freezing the UI.
 * 2. Inside each changed block, run word-level LCS diff (also with prefix/suffix trimming).
 *    If a single changed block exceeds the word-diff cell budget, fall back to block-level
 *    diff and flag `wordDiffTruncated = true` so the UI informs the user.
 */

export interface DiffToken {
  type: "equal" | "del" | "ins";
  text: string;
}

export interface DiffResult {
  tokens: DiffToken[];
  addedWords: number;
  removedWords: number;
  wordDiffTruncated: boolean;
}

const MAX_LINE_DP_CELLS = 400_000;
const MAX_WORD_DP_CELLS = 400_000;

function splitLinesKeepingNewlines(text: string): string[] {
  if (!text) return [];
  const lines: string[] = [];
  let start = 0;
  for (let i = 0; i < text.length; i++) {
    if (text[i] === "\n") {
      lines.push(text.slice(start, i + 1));
      start = i + 1;
    }
  }
  if (start < text.length) {
    lines.push(text.slice(start));
  }
  return lines;
}

function tokenizeWords(input: string): string[] {
  return input.split(/(\s+)/).filter((part) => part.length > 0);
}

function countNonSpaceWords(tokens: string[]): number {
  let count = 0;
  for (const t of tokens) {
    if (/\S/.test(t)) count++;
  }
  return count;
}

function diffWordBlock(before: string, after: string): {
  tokens: DiffToken[];
  addedWords: number;
  removedWords: number;
  truncated: boolean;
} {
  if (before === after) {
    return {
      tokens: before ? [{ type: "equal", text: before }] : [],
      addedWords: 0,
      removedWords: 0,
      truncated: false,
    };
  }
  const a = tokenizeWords(before);
  const b = tokenizeWords(after);
  if (a.length === 0) {
    return {
      tokens: after ? [{ type: "ins", text: after }] : [],
      addedWords: countNonSpaceWords(b),
      removedWords: 0,
      truncated: false,
    };
  }
  if (b.length === 0) {
    return {
      tokens: before ? [{ type: "del", text: before }] : [],
      addedWords: 0,
      removedWords: countNonSpaceWords(a),
      truncated: false,
    };
  }

  // O(w) prefix/suffix trimming
  let prefix = 0;
  const minLen = Math.min(a.length, b.length);
  while (prefix < minLen && a[prefix] === b[prefix]) {
    prefix++;
  }
  let suffix = 0;
  while (
    suffix < minLen - prefix &&
    a[a.length - 1 - suffix] === b[b.length - 1 - suffix]
  ) {
    suffix++;
  }

  const midA = a.slice(prefix, a.length - suffix);
  const midB = b.slice(prefix, b.length - suffix);
  const out: DiffToken[] = [];

  if (prefix > 0) {
    out.push({ type: "equal", text: a.slice(0, prefix).join("") });
  }

  let addedWords = 0;
  let removedWords = 0;
  let truncated = false;

  if (midA.length * midB.length > MAX_WORD_DP_CELLS) {
    truncated = true;
    if (midA.length > 0) {
      out.push({ type: "del", text: midA.join("") });
      removedWords += countNonSpaceWords(midA);
    }
    if (midB.length > 0) {
      out.push({ type: "ins", text: midB.join("") });
      addedWords += countNonSpaceWords(midB);
    }
  } else if (midA.length > 0 || midB.length > 0) {
    const n = midA.length;
    const m = midB.length;
    const dp: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        if (midA[i] === midB[j]) {
          dp[i][j] = dp[i + 1][j + 1] + 1;
        } else {
          dp[i][j] = dp[i + 1][j] >= dp[i][j + 1] ? dp[i + 1][j] : dp[i][j + 1];
        }
      }
    }

    let i = 0;
    let j = 0;
    while (i < n && j < m) {
      if (midA[i] === midB[j]) {
        out.push({ type: "equal", text: midA[i] });
        i++;
        j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        out.push({ type: "del", text: midA[i] });
        if (/\S/.test(midA[i])) removedWords++;
        i++;
      } else {
        out.push({ type: "ins", text: midB[j] });
        if (/\S/.test(midB[j])) addedWords++;
        j++;
      }
    }
    while (i < n) {
      out.push({ type: "del", text: midA[i] });
      if (/\S/.test(midA[i])) removedWords++;
      i++;
    }
    while (j < m) {
      out.push({ type: "ins", text: midB[j] });
      if (/\S/.test(midB[j])) addedWords++;
      j++;
    }
  }

  if (suffix > 0) {
    out.push({ type: "equal", text: a.slice(a.length - suffix).join("") });
  }

  return { tokens: out, addedWords, removedWords, truncated };
}

function coalesceTokens(raw: DiffToken[]): DiffToken[] {
  const merged: DiffToken[] = [];
  for (const tok of raw) {
    if (!tok.text) continue;
    const prev = merged[merged.length - 1];
    if (prev && prev.type === tok.type) {
      prev.text += tok.text;
    } else {
      merged.push({ ...tok });
    }
  }
  return merged;
}

export function diffText(before: string, after: string): DiffResult {
  if (before === after) {
    return {
      tokens: before ? [{ type: "equal", text: before }] : [],
      addedWords: 0,
      removedWords: 0,
      wordDiffTruncated: false,
    };
  }

  const linesA = splitLinesKeepingNewlines(before);
  const linesB = splitLinesKeepingNewlines(after);

  // Stage 1: O(n) prefix/suffix trimming on lines/paragraphs
  let prefix = 0;
  const minLines = Math.min(linesA.length, linesB.length);
  while (prefix < minLines && linesA[prefix] === linesB[prefix]) {
    prefix++;
  }
  let suffix = 0;
  while (
    suffix < minLines - prefix &&
    linesA[linesA.length - 1 - suffix] === linesB[linesB.length - 1 - suffix]
  ) {
    suffix++;
  }

  const midA = linesA.slice(prefix, linesA.length - suffix);
  const midB = linesB.slice(prefix, linesB.length - suffix);

  const rawTokens: DiffToken[] = [];
  let addedWords = 0;
  let removedWords = 0;
  let wordDiffTruncated = false;

  if (prefix > 0) {
    rawTokens.push({ type: "equal", text: linesA.slice(0, prefix).join("") });
  }

  const flushChangedBlock = (delLines: string[], insLines: string[]) => {
    if (delLines.length === 0 && insLines.length === 0) return;
    const res = diffWordBlock(delLines.join(""), insLines.join(""));
    rawTokens.push(...res.tokens);
    addedWords += res.addedWords;
    removedWords += res.removedWords;
    if (res.truncated) wordDiffTruncated = true;
  };

  if (midA.length * midB.length > MAX_LINE_DP_CELLS) {
    flushChangedBlock(midA, midB);
  } else if (midA.length > 0 || midB.length > 0) {
    const n = midA.length;
    const m = midB.length;
    const dp: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        if (midA[i] === midB[j]) {
          dp[i][j] = dp[i + 1][j + 1] + 1;
        } else {
          dp[i][j] = dp[i + 1][j] >= dp[i][j + 1] ? dp[i + 1][j] : dp[i][j + 1];
        }
      }
    }

    let i = 0;
    let j = 0;
    let delBuf: string[] = [];
    let insBuf: string[] = [];

    while (i < n && j < m) {
      if (midA[i] === midB[j]) {
        if (delBuf.length > 0 || insBuf.length > 0) {
          flushChangedBlock(delBuf, insBuf);
          delBuf = [];
          insBuf = [];
        }
        rawTokens.push({ type: "equal", text: midA[i] });
        i++;
        j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        delBuf.push(midA[i]);
        i++;
      } else {
        insBuf.push(midB[j]);
        j++;
      }
    }
    while (i < n) {
      delBuf.push(midA[i]);
      i++;
    }
    while (j < m) {
      insBuf.push(midB[j]);
      j++;
    }
    flushChangedBlock(delBuf, insBuf);
  }

  if (suffix > 0) {
    rawTokens.push({ type: "equal", text: linesA.slice(linesA.length - suffix).join("") });
  }

  return {
    tokens: coalesceTokens(rawTokens),
    addedWords,
    removedWords,
    wordDiffTruncated,
  };
}
