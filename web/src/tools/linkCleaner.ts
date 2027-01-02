/**
 * Client-side link cleaner: removes ONLY known tracking parameters by editing the
 * raw query string directly. Every kept parameter and the fragment stay byte-for-byte
 * identical. Unknown parameters are NEVER removed. Runs 100% in the browser.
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

const SI_TRACKING_DOMAIN_SUFFIXES = ["youtube.com", "youtu.be", "spotify.com"] as const;

function hostMatchesDomain(hostname: string, domain: string): boolean {
  const clean = hostname.toLowerCase().replace(/\.$/, "");
  return clean === domain || clean.endsWith(`.${domain}`);
}

export function isTrackingParam(paramKey: string, hostname: string): boolean {
  const lower = paramKey.toLowerCase();
  if (KNOWN_TRACKING_PARAMS.has(lower)) {
    return true;
  }
  if (lower === "si") {
    return SI_TRACKING_DOMAIN_SUFFIXES.some((domain) => hostMatchesDomain(hostname, domain));
  }
  return false;
}

const SENSITIVE_PARAM_NAMES = new Set([
  "token",
  "access_token",
  "id_token",
  "refresh_token",
  "auth_token",
  "session",
  "session_id",
  "sessionid",
  "sid",
  "key",
  "api_key",
  "apikey",
  "secret",
  "client_secret",
  "password",
  "passwd",
  "pwd",
  "auth",
  "sig",
  "signature",
  "jwt",
  "bearer",
  "reset_token",
  "magic_token",
  "invite_token",
]);

/** True when a query parameter looks like a password, key or sign-in token. */
export function isSensitiveParam(key: string, value: string): boolean {
  return SENSITIVE_PARAM_NAMES.has(key.toLowerCase()) || /^(ghp_|sk-|eyj)/i.test(value);
}

function safeDecode(raw: string): string {
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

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

  // Split raw URL without re-encoding so kept params and fragment stay byte-for-byte identical.
  const hashIdx = trimmed.indexOf("#");
  const beforeHash = hashIdx === -1 ? trimmed : trimmed.slice(0, hashIdx);
  const rawFragment = hashIdx === -1 ? "" : trimmed.slice(hashIdx);

  const queryIdx = beforeHash.indexOf("?");
  if (queryIdx === -1) {
    return {
      originalUrl: trimmed,
      cleanedUrl: trimmed,
      removed: [],
      keptCount: 0,
    };
  }

  const base = beforeHash.slice(0, queryIdx);
  const rawQuery = beforeHash.slice(queryIdx + 1);
  if (!rawQuery) {
    return {
      originalUrl: trimmed,
      cleanedUrl: trimmed,
      removed: [],
      keptCount: 0,
    };
  }

  const hostname = parsed.hostname;
  const removed: RemovedParam[] = [];
  const keptSegments: string[] = [];

  for (const segment of rawQuery.split("&")) {
    if (segment === "") {
      keptSegments.push(segment);
      continue;
    }
    const eqIdx = segment.indexOf("=");
    const rawKey = eqIdx === -1 ? segment : segment.slice(0, eqIdx);
    const rawVal = eqIdx === -1 ? "" : segment.slice(eqIdx + 1);
    const decodedKey = safeDecode(rawKey);

    if (isTrackingParam(decodedKey, hostname)) {
      removed.push({ key: decodedKey, value: safeDecode(rawVal) });
    } else {
      keptSegments.push(segment);
    }
  }

  const cleanedUrl =
    keptSegments.length > 0 ? `${base}?${keptSegments.join("&")}${rawFragment}` : `${base}${rawFragment}`;

  return {
    originalUrl: trimmed,
    cleanedUrl,
    removed,
    keptCount: keptSegments.filter((s) => s !== "").length,
  };
}
