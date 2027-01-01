/**
 * Client-side Receipt Drawer storage in localStorage.
 * Stores recent short links and characters saved; NEVER stores owner tokens.
 */

export const RECEIPT_DRAWER_KEY = "shorttrace-receipt-drawer";
const MAX_ENTRIES = 50;

export interface DrawerReceipt {
  code: string;
  short_url: string;
  target_url: string;
  created_at: string;
  chars_saved: number;
  domain?: string | null;
}

export function loadReceiptDrawer(): DrawerReceipt[] {
  try {
    const raw = window.localStorage.getItem(RECEIPT_DRAWER_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (item): item is DrawerReceipt =>
          typeof item === "object" &&
          item !== null &&
          typeof item.code === "string" &&
          typeof item.short_url === "string" &&
          typeof item.target_url === "string",
      )
      .map((item) => ({
        // Explicitly allowlist fields so owner_token can NEVER be persisted or returned.
        code: item.code,
        short_url: item.short_url,
        target_url: item.target_url,
        created_at: typeof item.created_at === "string" ? item.created_at : new Date().toISOString(),
        chars_saved: typeof item.chars_saved === "number" ? item.chars_saved : 0,
        domain: typeof item.domain === "string" ? item.domain : null,
      }));
  } catch {
    return [];
  }
}

export function addToReceiptDrawer(entry: {
  code: string;
  short_url: string;
  target_url: string;
  domain?: string | null;
  // Intentionally omit owner_token even if passed in a wider object.
}): DrawerReceipt[] {
  const saved = Math.max(0, entry.target_url.trim().length - entry.short_url.trim().length);
  const clean: DrawerReceipt = {
    code: entry.code,
    short_url: entry.short_url,
    target_url: entry.target_url,
    created_at: new Date().toISOString(),
    chars_saved: saved,
    domain: entry.domain ?? null,
  };
  const existing = loadReceiptDrawer().filter((item) => item.code !== clean.code);
  const next = [clean, ...existing].slice(0, MAX_ENTRIES);
  try {
    window.localStorage.setItem(RECEIPT_DRAWER_KEY, JSON.stringify(next));
  } catch {
    // Ignore storage quota errors
  }
  return next;
}

export function clearReceiptDrawer(): void {
  try {
    window.localStorage.removeItem(RECEIPT_DRAWER_KEY);
  } catch {
    // Ignore storage errors
  }
}

export function totalCharsSaved(items: DrawerReceipt[]): number {
  return items.reduce((sum, item) => sum + Math.max(0, item.chars_saved), 0);
}
