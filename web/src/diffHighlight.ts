export interface DiffSegment {
  text: string;
  changed: boolean;
}

export interface WordDiffResult {
  before: DiffSegment[];
  after: DiffSegment[];
}

/**
 * Compute word-level diff segments using LCS so before/after excerpts can be
 * highlighted strictly as escaped React text nodes (never raw HTML).
 */
export function computeWordDiff(beforeText: string | null, afterText: string | null): WordDiffResult {
  if (!beforeText && !afterText) {
    return { before: [], after: [] };
  }
  if (!beforeText) {
    return { before: [], after: [{ text: afterText ?? "", changed: true }] };
  }
  if (!afterText) {
    return { before: [{ text: beforeText, changed: true }], after: [] };
  }

  const a = beforeText.split(/(\s+)/);
  const b = afterText.split(/(\s+)/);
  const m = a.length;
  const n = b.length;

  // Guard against extreme token counts; fall back to whole-string highlight.
  if (m * n > 40000) {
    return {
      before: [{ text: beforeText, changed: true }],
      after: [{ text: afterText, changed: true }],
    };
  }

  const dp: number[][] = Array.from({ length: m + 1 }, () => new Array<number>(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      if (a[i] === b[j]) {
        dp[i][j] = dp[i + 1][j + 1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
  }

  const beforeSegs: DiffSegment[] = [];
  const afterSegs: DiffSegment[] = [];
  let i = 0;
  let j = 0;

  while (i < m && j < n) {
    if (a[i] === b[j]) {
      beforeSegs.push({ text: a[i], changed: false });
      afterSegs.push({ text: b[j], changed: false });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      beforeSegs.push({ text: a[i], changed: a[i].trim().length > 0 });
      i++;
    } else {
      afterSegs.push({ text: b[j], changed: b[j].trim().length > 0 });
      j++;
    }
  }

  while (i < m) {
    beforeSegs.push({ text: a[i], changed: a[i].trim().length > 0 });
    i++;
  }
  while (j < n) {
    afterSegs.push({ text: b[j], changed: b[j].trim().length > 0 });
    j++;
  }

  return { before: beforeSegs, after: afterSegs };
}
