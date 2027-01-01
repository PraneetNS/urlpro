/**
 * Two-stage client-side text diff powered by jsdiff (Myers O(ND) algorithm):
 * 1. Line-level diff (`diffLines`) isolates only changed blocks even when edits are
 *    thousands of lines apart or scattered across the document.
 * 2. Word-level diff (`diffWordsWithSpace`) runs inside each changed block with a size
 *    and time budget. Any block too large for word-level diffing falls back to a whole
 *    block with `wordDiffTruncated = true` so the UI informs the user.
 */

import { diffArrays, diffLines } from "diff";

export interface DiffToken {
  type: "equal" | "del" | "ins";
  text: string;
}

export interface DiffResult {
  tokens: DiffToken[];
  addedWords: number;
  removedWords: number;
  wordDiffTruncated: boolean;
  timedOut: boolean;
}

const MAX_WORD_BLOCK_WORDS = 800;
const MAX_WORD_EDIT_LENGTH = 1200;

function countWords(text: string): number {
  const matches = text.match(/\S+/g);
  return matches ? matches.length : 0;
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

export function diffText(
  before: string,
  after: string,
  options?: { timeoutMs?: number },
): DiffResult {
  if (before === after) {
    return {
      tokens: before ? [{ type: "equal", text: before }] : [],
      addedWords: 0,
      removedWords: 0,
      wordDiffTruncated: false,
      timedOut: false,
    };
  }

  const timeoutMs = options?.timeoutMs ?? 3000;
  const deadline = Date.now() + timeoutMs;

  const lineParts = diffLines(before, after, { timeout: timeoutMs });
  if (!lineParts) {
    return {
      tokens: [],
      addedWords: 0,
      removedWords: 0,
      wordDiffTruncated: false,
      timedOut: true,
    };
  }

  const rawTokens: DiffToken[] = [];
  let addedWords = 0;
  let removedWords = 0;
  let wordDiffTruncated = false;

  const flushBlock = (removedText: string, addedText: string): boolean => {
    if (!removedText && !addedText) return true;
    if (!removedText) {
      rawTokens.push({ type: "ins", text: addedText });
      addedWords += countWords(addedText);
      return true;
    }
    if (!addedText) {
      rawTokens.push({ type: "del", text: removedText });
      removedWords += countWords(removedText);
      return true;
    }

    const remCount = countWords(removedText);
    const addCount = countWords(addedText);
    const remaining = deadline - Date.now();
    if (remaining <= 0) {
      return false;
    }

    if (remCount > MAX_WORD_BLOCK_WORDS && addCount > MAX_WORD_BLOCK_WORDS) {
      wordDiffTruncated = true;
      rawTokens.push({ type: "del", text: removedText });
      rawTokens.push({ type: "ins", text: addedText });
      removedWords += remCount;
      addedWords += addCount;
      return true;
    }

    const remTokens = removedText.split(/(\s+)/).filter((t) => t.length > 0);
    const addTokens = addedText.split(/(\s+)/).filter((t) => t.length > 0);
    const wordParts = diffArrays(remTokens, addTokens, {
      maxEditLength: MAX_WORD_EDIT_LENGTH,
      timeout: Math.max(50, remaining),
    });

    if (!wordParts) {
      wordDiffTruncated = true;
      rawTokens.push({ type: "del", text: removedText });
      rawTokens.push({ type: "ins", text: addedText });
      removedWords += remCount;
      addedWords += addCount;
      return true;
    }

    for (const part of wordParts) {
      const joined = part.value.join("");
      if (part.removed) {
        rawTokens.push({ type: "del", text: joined });
        removedWords += countWords(joined);
      } else if (part.added) {
        rawTokens.push({ type: "ins", text: joined });
        addedWords += countWords(joined);
      } else {
        rawTokens.push({ type: "equal", text: joined });
      }
    }
    return true;
  };

  let pendingRemoved = "";
  let pendingAdded = "";

  for (const part of lineParts) {
    if (part.removed) {
      pendingRemoved += part.value;
    } else if (part.added) {
      pendingAdded += part.value;
    } else {
      if (pendingRemoved || pendingAdded) {
        if (!flushBlock(pendingRemoved, pendingAdded)) {
          return {
            tokens: [],
            addedWords: 0,
            removedWords: 0,
            wordDiffTruncated: false,
            timedOut: true,
          };
        }
        pendingRemoved = "";
        pendingAdded = "";
      }
      rawTokens.push({ type: "equal", text: part.value });
    }
  }

  if (pendingRemoved || pendingAdded) {
    if (!flushBlock(pendingRemoved, pendingAdded)) {
      return {
        tokens: [],
        addedWords: 0,
        removedWords: 0,
        wordDiffTruncated: false,
        timedOut: true,
      };
    }
  }

  return {
    tokens: coalesceTokens(rawTokens),
    addedWords,
    removedWords,
    wordDiffTruncated,
    timedOut: false,
  };
}
