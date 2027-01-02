/**
 * Says in words what an edit changed: prices, time limits, dates, "not", "shall" and "may".
 * Plain pattern matching for English, run in the browser. It can miss things, so the page
 * always shows the full comparison next to it.
 */

import { diffArrays } from "diff";

export type MeaningKind =
  | "price"
  | "percentage"
  | "time"
  | "date"
  | "negation"
  | "promise"
  | "stock"
  | "added"
  | "removed";

export interface MeaningChange {
  kind: MeaningKind;
  before: string | null;
  after: string | null;
  note: string;
}

export const MAX_MEANING_CHANGES = 40;
// Beyond this many changed sentences side by side, matching them up is guesswork and slow.
const MAX_PAIRED_SENTENCES = 60;

const MONTHS =
  "jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?";
const DATE_RE = new RegExp(
  [
    String.raw`\b\d{4}-\d{2}-\d{2}\b`,
    String.raw`\b\d{1,2}[/.]\d{1,2}[/.]\d{2,4}\b`,
    String.raw`\b(?:${MONTHS})\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b`,
    String.raw`\b\d{1,2}(?:st|nd|rd|th)?\s+(?:${MONTHS})(?:,?\s+\d{4})?\b`,
    String.raw`\b(?:${MONTHS})\s+\d{4}\b`,
  ].join("|"),
  "gi",
);
const NUM = String.raw`\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?`;
const MONEY_RE = new RegExp(
  String.raw`(₹|\brs\.?|\binr|\$|\busd|€|\beur|£|\bgbp|¥|\bjpy)\s*(${NUM})(?:\s*(lakhs?|lacs?|crores?|cr|million|billion|k|m|b|l)\b)?|\b(${NUM})\s*(inr|usd|eur|gbp|jpy|rupees|dollars|euros|pounds)\b`,
  "gi",
);
const PERCENT_RE = /\b(\d+(?:\.\d+)?)\s*(?:%|percent\b)/gi;
const TIME_RE =
  /\b(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fourteen|fifteen|thirty|sixty|ninety)[\s-]+(?:(?:business|working|calendar)\s+)?(hours?|hrs?|days?|weeks?|months?|years?)\b/gi;
const NEGATION_RE =
  /\b(?:not|no|never|none|cannot|can['’]t|won['’]t|don['’]t|doesn['’]t|isn['’]t|aren['’]t|without|except|excluding|unless|no longer|non-?refundable|excluded|ineligible)\b/gi;
const PROMISE_RE = /\b(?:must|shall|will|may|might|should|required|mandatory|optional|guaranteed?)\b/gi;
const STOCK_RE =
  /\b(?:in stock|out of stock|sold out|(?:currently )?unavailable|pre-?order|discontinued)\b/gi;
const FEE_RE = /\b(?:fees?|surcharges?|charges?|penalt(?:y|ies)|deposit)\b/i;
const RENEWAL_RE = /\b(?:auto(?:matic(?:ally)?)?[\s-]*renew\w*|renews? automatically|arbitration)\b/i;

const WORD_NUMBERS: Record<string, number> = {
  one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10,
  twelve: 12, fourteen: 14, fifteen: 15, thirty: 30, sixty: 60, ninety: 90,
};
const SCALES: Record<string, number> = {
  k: 1e3, l: 1e5, lakh: 1e5, lac: 1e5, m: 1e6, million: 1e6, cr: 1e7, crore: 1e7, b: 1e9, billion: 1e9,
};
const CURRENCIES: Record<string, string> = {
  "₹": "INR", rs: "INR", inr: "INR", rupees: "INR", $: "USD", usd: "USD", dollars: "USD",
  "€": "EUR", eur: "EUR", euros: "EUR", "£": "GBP", gbp: "GBP", pounds: "GBP", "¥": "JPY", jpy: "JPY",
};
const HOURS: Record<string, number> = { h: 1, d: 24, w: 168, m: 730, y: 8760 };
const STRONG = new Set(["must", "shall", "will", "required", "mandatory", "guarantee", "guaranteed"]);
const WEAK = new Set(["may", "might", "should", "optional"]);

interface Found {
  text: string;
  /** Equal keys mean the same thing, however it was written. */
  key: string;
  /** Only values of the same group can be compared as larger or smaller. */
  group: string;
  amount: number | null;
}

const clean = (text: string) => text.replace(/\s+/g, " ").trim();

function findMoney(text: string): Found[] {
  return [...text.matchAll(MONEY_RE)].map((m) => {
    const raw = m[2] ?? m[4];
    const group = CURRENCIES[(m[1] ?? m[5]).toLowerCase().replace(/\.$/, "")];
    const scale = SCALES[(m[3] ?? "").toLowerCase().replace(/(?<=..)s$/, "")] ?? 1;
    const value = Number(raw.replace(/,/g, "")) * scale;
    // "1.299" is a thousand in much of Europe, so its size is unclear.
    const unclear = /^\d{1,3}\.\d{3}$/.test(raw);
    return {
      text: clean(m[0]),
      key: `${group}:${unclear ? raw : value}`,
      group,
      amount: unclear ? null : value,
    };
  });
}

function findPercent(text: string): Found[] {
  return [...text.matchAll(PERCENT_RE)].map((m) => ({
    text: clean(m[0]),
    key: String(Number(m[1])),
    group: "%",
    amount: Number(m[1]),
  }));
}

function findTimes(text: string): Found[] {
  return [...text.matchAll(TIME_RE)].map((m) => {
    const count = WORD_NUMBERS[m[1].toLowerCase()] ?? Number(m[1]);
    const unit = m[2][0].toLowerCase();
    return {
      text: clean(m[0]),
      key: `${count}${unit}${/business|working/i.test(m[0]) ? "b" : ""}`,
      group: "time",
      amount: count * HOURS[unit],
    };
  });
}

function findWords(text: string, pattern: RegExp): Found[] {
  return [...text.matchAll(pattern)].map((m) => ({
    text: clean(m[0]),
    key: clean(m[0]).toLowerCase().replace(/’/g, "'"),
    group: "word",
    amount: null,
  }));
}

/** What is in a but not in b, counting repeats. */
function missingFrom(a: Found[], b: Found[]): Found[] {
  const left = b.map((item) => item.key);
  return a.filter((item) => {
    const at = left.indexOf(item.key);
    if (at === -1) return true;
    left.splice(at, 1);
    return false;
  });
}

function describeSize(kind: MeaningKind, was: Found, now: Found): string {
  if (was.amount === null || now.amount === null || was.group !== now.group) return "";
  if (was.amount === now.amount) return "";
  const more = now.amount > was.amount;
  if (kind === "time") return more ? "Longer" : "Shorter";
  if (kind === "percentage") return more ? "Higher" : "Lower";
  const size = Math.abs(now.amount / was.amount - 1) * 100;
  if (!Number.isFinite(size)) return more ? "Higher" : "Lower";
  return `${more ? "Up" : "Down"} ${size < 1 ? "less than 1" : Math.round(size)}%`;
}

function describePromise(was: Found, now: Found): string {
  if (STRONG.has(was.key) && WEAK.has(now.key)) return "Weaker wording";
  if (WEAK.has(was.key) && STRONG.has(now.key)) return "Stronger wording";
  return "";
}

function compareSentences(before: string, after: string): MeaningChange[] {
  const changes: MeaningChange[] = [];
  const add = (kind: MeaningKind, a: Found[], b: Found[]) => {
    const gone = missingFrom(a, b);
    const fresh = missingFrom(b, a);
    for (let i = 0; i < Math.max(gone.length, fresh.length); i++) {
      const was = gone[i];
      const now = fresh[i];
      const note =
        was && now
          ? kind === "promise"
            ? describePromise(was, now)
            : describeSize(kind, was, now)
          : "";
      changes.push({ kind, before: was?.text ?? null, after: now?.text ?? null, note });
    }
  };
  add("price", findMoney(before), findMoney(after));
  add("percentage", findPercent(before), findPercent(after));
  add("time", findTimes(before), findTimes(after));
  add("date", findWords(before, DATE_RE), findWords(after, DATE_RE));
  add("stock", findWords(before, STOCK_RE), findWords(after, STOCK_RE));
  add("negation", findWords(before, NEGATION_RE), findWords(after, NEGATION_RE));
  // "May" is also a month.
  const undated = (text: string) => text.replace(DATE_RE, " ");
  add("promise", findWords(undated(before), PROMISE_RE), findWords(undated(after), PROMISE_RE));
  return changes;
}

export function splitSentences(text: string): string[] {
  return text
    // "Rs. 500" and "No. 5" do not end a sentence.
    .split(/\n+|(?<=[.!?।])(?<!\b(?:[Rr]s|[Nn]o|Mr|Mrs|Ms|Dr|vs|approx)\.)\s+(?=[\p{Lu}\p{Lo}\d"“(₹$€£])/u)
    .map(clean)
    .filter(Boolean);
}

/** Every number counts as the same word, since a changed number is what we look for. */
const words = (text: string) =>
  new Set(text.toLowerCase().replace(/\d[\d,.]*/g, " 0 ").match(/[\p{L}\p{N}]+/gu) ?? []);

function likeness(a: Set<string>, b: Set<string>): number {
  let shared = 0;
  for (const word of a) if (b.has(word)) shared++;
  return a.size + b.size === 0 ? 0 : (2 * shared) / (a.size + b.size);
}

function describeWholeSentence(kind: "added" | "removed", sentence: string): MeaningChange {
  const about = [
    FEE_RE.test(sentence) && "a fee or charge",
    RENEWAL_RE.test(sentence) && "renewal or arbitration",
    findMoney(sentence).length > 0 && "a price",
    findTimes(sentence).length > 0 && "a time limit",
  ].filter(Boolean);
  const shown = sentence.length > 200 ? `${sentence.slice(0, 199)}…` : sentence;
  return {
    kind,
    before: kind === "removed" ? shown : null,
    after: kind === "added" ? shown : null,
    note: about.length > 0 ? `Mentions ${about.join(", ")}` : "",
  };
}

function compareBlock(gone: string[], fresh: string[]): MeaningChange[] {
  const changes: MeaningChange[] = [];
  const unused = new Set(fresh.keys());
  const small = gone.length <= MAX_PAIRED_SENTENCES && fresh.length <= MAX_PAIRED_SENTENCES;
  const freshWords = small ? fresh.map(words) : [];
  gone.forEach((sentence, index) => {
    let match = -1;
    if (small) {
      const own = words(sentence);
      let best = 0.4;
      for (const i of unused) {
        const score = likeness(own, freshWords[i]);
        if (score > best) {
          best = score;
          match = i;
        }
      }
    } else if (unused.has(index)) {
      match = index;
    }
    if (match === -1) {
      changes.push(describeWholeSentence("removed", sentence));
    } else {
      unused.delete(match);
      changes.push(...compareSentences(sentence, fresh[match]));
    }
  });
  for (const i of unused) changes.push(describeWholeSentence("added", fresh[i]));
  return changes;
}

/** Null means the texts were too different to go through in time. */
export function findMeaningChanges(
  before: string,
  after: string,
  timeoutMs = 1000,
): MeaningChange[] | null {
  if (!before.trim() || !after.trim()) return [];
  const parts = diffArrays(splitSentences(before), splitSentences(after), { timeout: timeoutMs });
  if (!parts) return null;
  const changes: MeaningChange[] = [];
  let gone: string[] = [];
  let fresh: string[] = [];
  const flush = () => {
    changes.push(...compareBlock(gone, fresh));
    gone = [];
    fresh = [];
  };
  for (const part of parts) {
    if (part.removed) gone.push(...part.value);
    else if (part.added) fresh.push(...part.value);
    else flush();
  }
  flush();
  return changes;
}
