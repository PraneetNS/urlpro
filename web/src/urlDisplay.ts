/**
 * Helpers for displaying short links cleanly (without https:// or www.) while
 * keeping the full https:// URL for href, clipboard copy, and QR codes.
 */

export function formatDisplayUrl(rawUrl: string): string {
  return rawUrl
    .trim()
    .replace(/^https?:\/\//i, "")
    .replace(/^www\./i, "");
}

export interface LengthComparison {
  saved: number;
  isShorter: boolean;
  summary: string;
}

export function describeLengthComparison(
  originalUrl: string,
  shortUrl: string,
): LengthComparison {
  const saved = originalUrl.trim().length - shortUrl.trim().length;
  if (saved > 0) {
    return {
      saved,
      isShorter: true,
      summary: `${saved} ${saved === 1 ? "character" : "characters"} saved`,
    };
  }
  return {
    saved,
    isShorter: false,
    summary: "This short link is not shorter than the original URL.",
  };
}
