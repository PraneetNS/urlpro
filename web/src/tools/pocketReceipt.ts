/**
 * A pocket receipt is a quote from a page, packed into the link itself. The data sits after
 * "#", which browsers never send to a server, so ShortTrace neither stores nor sees it.
 */

export interface PocketReceipt {
  url: string;
  title: string;
  quote: string;
  note: string;
  /** When it was made, by the maker's own clock. */
  savedAt: string;
}

export const MAX_QUOTE = 4000;
export const MAX_TITLE = 200;
export const MAX_NOTE = 280;
/** Some apps cut off links that are longer than this. */
export const LONG_LINK = 2000;
const MAX_URL = 2000;
// Far more than any valid receipt. Stops a tiny link from unpacking into gigabytes.
const MAX_UNPACKED_BYTES = 64 * 1024;

const PLAIN = "0.";
const PACKED = "1.";

export const isWebAddress = (value: string) =>
  URL.canParse(value) && /^https?:$/.test(new URL(value).protocol);

function toBase64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromBase64Url(text: string): Uint8Array<ArrayBuffer> {
  return Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
}

async function pipe(
  bytes: Uint8Array<ArrayBuffer>,
  through: CompressionStream | DecompressionStream,
): Promise<Uint8Array<ArrayBuffer>> {
  const source = new ReadableStream<Uint8Array<ArrayBuffer>>({
    start(controller) {
      controller.enqueue(bytes);
      controller.close();
    },
  });
  const reader = source.pipeThrough(through).getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > MAX_UNPACKED_BYTES) {
      await reader.cancel();
      throw new Error("Too large");
    }
    chunks.push(value);
  }
  const all = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) {
    all.set(chunk, at);
    at += chunk.length;
  }
  return all;
}

const toJson = (r: PocketReceipt) =>
  JSON.stringify([r.url, r.title, r.quote, r.note, r.savedAt]);

function checked(fields: unknown): PocketReceipt | null {
  if (!Array.isArray(fields) || !fields.every((f) => typeof f === "string")) return null;
  const [url, title, quote, note, savedAt] = fields as string[];
  const valid =
    fields.length === 5 &&
    url.length <= MAX_URL &&
    isWebAddress(url) &&
    title.length <= MAX_TITLE &&
    quote.trim().length > 0 &&
    quote.length <= MAX_QUOTE &&
    note.length <= MAX_NOTE &&
    !Number.isNaN(Date.parse(savedAt));
  return valid ? { url, title, quote, note, savedAt } : null;
}

export async function packReceipt(receipt: PocketReceipt): Promise<string> {
  const bytes = new Uint8Array(new TextEncoder().encode(toJson(receipt)));
  if (typeof CompressionStream === "undefined") return PLAIN + toBase64Url(bytes);
  return PACKED + toBase64Url(await pipe(bytes, new CompressionStream("deflate-raw")));
}

/** Null means the link is damaged, usually because an app cut off its end. */
export async function unpackReceipt(packed: string): Promise<PocketReceipt | null> {
  try {
    const bytes = fromBase64Url(packed.slice(2));
    const json = packed.startsWith(PLAIN)
      ? bytes
      : await pipe(bytes, new DecompressionStream("deflate-raw"));
    return checked(JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(json)));
  } catch {
    return null;
  }
}

/** A short code that changes if anything in the receipt does, for two people to compare. */
export async function receiptCode(receipt: PocketReceipt): Promise<string | null> {
  // Browsers offer this only on https and localhost.
  if (!globalThis.crypto?.subtle) return null;
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(toJson(receipt)));
  const hex = [...new Uint8Array(digest).slice(0, 8)].map((b) => b.toString(16).padStart(2, "0"));
  return hex.join("").toUpperCase().replace(/(.{4})(?=.)/g, "$1-");
}

/** Opens the page at the quote. The browser highlights it only if the words are still there. */
export function highlightUrl(url: string, quote: string): string {
  const lines = quote.split(/\n+/).map((line) => line.trim()).filter(Boolean);
  const words = (lines[0] ?? "").split(/\s+/);
  const encode = (text: string) => encodeURIComponent(text).replace(/-/g, "%2D");
  let text: string;
  if (lines.length === 1 && words.length <= 20) {
    text = encode(words.join(" "));
  } else {
    const last = lines[lines.length - 1].split(/\s+/);
    text = `${encode(words.slice(0, 6).join(" "))},${encode(last.slice(-6).join(" "))}`;
  }
  return `${url}${url.includes("#") ? "" : "#"}:~:text=${text}`;
}

/** Saved as a bookmark, this turns the text selected on any page into a draft. */
export function bookmarklet(origin: string): string {
  const target = JSON.stringify(`${origin}/tools/pocket#draft=`);
  return (
    "javascript:(()=>{const s=String(getSelection()).trim();" +
    'if(!s){alert("Select some text first.");return}' +
    `open(${target}+encodeURIComponent(JSON.stringify([location.href,document.title,s.slice(0,${MAX_QUOTE})])))})()`
  );
}

export function readDraft(raw: string): { url: string; title: string; quote: string } | null {
  try {
    const fields: unknown = JSON.parse(decodeURIComponent(raw));
    if (!Array.isArray(fields) || !fields.every((f) => typeof f === "string")) return null;
    const [url = "", title = "", quote = ""] = fields as string[];
    return { url, title: title.slice(0, MAX_TITLE), quote: quote.slice(0, MAX_QUOTE) };
  } catch {
    return null;
  }
}
