/**
 * Client-side link cleaner: strips ONLY known tracking parameters.
 * Unknown parameters are NEVER removed. Runs 100% in the browser.
 */

export const KNOWN_TRACKING_PARAMS: ReadonlySet<string> = new Set([
  "utm_source",
  "utm_medium",
  "utm_campaign",
  "utm_term",
  "utm_content",
  "utm_id",
  "utm_name",
  "utm_reader",
  "utm_viz_id",
  "utm_pubreferrer",
  "utm_swu",
  "fbclid",
  "gclid",
  "gbraid",
  "wbraid",
  "dclid",
  "msclkid",
  "ttclid",
  "twclid",
  "li_fat_id",
  "mc_cid",
  "mc_eid",
  "igshid",
  "igsh",
  "si",
  "spm",
  "ref_src",
  "ref_url",
  "yclid",
  "_hsenc",
  "_hsmi",
  "mkt_tok",
  "vero_id",
  "oly_enc_id",
  "oly_anon_id",
  "rb_clickid",
  "s_cid",
  "wickedid",
  "epik",
  "scid",
  "zanpid",
]);

export interface RemovedParam {
  key: string;
  value: string;
}

export interface CleanUrlResult {
  originalUrl: string;
  cleanedUrl: string;
  removed: RemovedParam[];
  keptCount: number;
}

export function cleanTrackingParams(rawUrl: string): CleanUrlResult | null {
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    return null;
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return null;
  }

  const removed: RemovedParam[] = [];
  const kept = new URLSearchParams();
  for (const [key, value] of parsed.searchParams.entries()) {
    if (KNOWN_TRACKING_PARAMS.has(key.toLowerCase())) {
      removed.push({ key, value });
    } else {
      kept.append(key, value);
    }
  }

  const next = new URL(parsed.toString());
  next.search = kept.toString();
  return {
    originalUrl: trimmed,
    cleanedUrl: next.toString(),
    removed,
    keptCount: Array.from(kept.keys()).length,
  };
}
