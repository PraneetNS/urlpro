import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ComparePage from "./tools/ComparePage";
import { findMeaningChanges, splitSentences } from "./tools/meaning";
import PocketPage from "./tools/PocketPage";
import {
  bookmarklet,
  highlightUrl,
  MAX_QUOTE,
  packReceipt,
  type PocketReceipt,
  readDraft,
  receiptCode,
  unpackReceipt,
} from "./tools/pocketReceipt";

const RECEIPT: PocketReceipt = {
  url: "https://shop.example/orders/42?item=9",
  title: "Order 42",
  quote: "Free returns within 30 days.\nPrice ₹4,999 — नमस्ते",
  note: "From my order page",
  savedAt: "2027-01-02T10:30:00.000Z",
};

beforeEach(() => {
  vi.stubGlobal("fetch", () => {
    throw new Error("Tools must not use the network");
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

/** [kind, before, after, note] of every change found. */
const meaning = (before: string, after: string) =>
  findMeaningChanges(before, after)?.map((c) => [c.kind, c.before, c.after, c.note]);

describe("meaning of an edit", () => {
  it.each([
    ["The plan costs ₹4,999 a year.", "The plan costs ₹6,499 a year.", ["price", "₹4,999", "₹6,499", "Up 30%"]],
    ["Price: Rs. 1,25,000 only.", "Price: ₹1 lakh only.", ["price", "Rs. 1,25,000", "₹1 lakh", "Down 20%"]],
    ["Pay $10 today.", "Pay €10 today.", ["price", "$10", "€10", ""]],
    // 1.299 is a thousand in parts of Europe, so no size is claimed.
    ["Kostet €1.299 heute.", "Kostet €1.399 heute.", ["price", "€1.299", "€1.399", ""]],
    ["Refunds within 30 days.", "Refunds within 7 days.", ["time", "30 days", "7 days", "Shorter"]],
    ["Warranty lasts 24 months.", "Warranty lasts one year.", ["time", "24 months", "one year", "Shorter"]],
    ["Save 20% today.", "Save 15 percent today.", ["percentage", "20%", "15 percent", "Lower"]],
    ["Ends 15 March 2027 at noon.", "Ends 1 February 2027 at noon.", ["date", "15 March 2027", "1 February 2027", ""]],
    ["We shall repair defects.", "We may repair defects.", ["promise", "shall", "may", "Weaker wording"]],
    ["The blue bag is in stock.", "The blue bag is sold out.", ["stock", "in stock", "sold out", ""]],
    ["We sponsor visas for staff.", "We do not sponsor visas for staff.", ["negation", null, "not", ""]],
  ])("%s → %s", (before, after, expected) => {
    expect(meaning(before, after)).toEqual([expected]);
  });

  it("stays quiet about rewording, order of writing and the month of May", () => {
    expect(meaning("It costs $1,000 in all.", "It costs $1000 altogether.")).toEqual([]);
    expect(meaning("Open until 3 May 2027 daily.", "Open until 3 May 2027 every day.")).toEqual([]);
    expect(meaning("Same text.", "Same text.")).toEqual([]);
    expect(meaning("", "Anything for $5.")).toEqual([]);
  });

  it("pairs edited sentences and reports whole ones that came or went", () => {
    const before = "Delivery is free over ₹199. Cancel online at any time. Support is open daily.";
    const after = "Support is open daily. Delivery is free over ₹599. A $49 exit fee applies.";
    expect(meaning(before, after)).toEqual(
      expect.arrayContaining([
        ["removed", "Cancel online at any time.", null, ""],
        ["added", null, "A $49 exit fee applies.", "Mentions a fee or charge, a price"],
      ]),
    );
  });

  it("handles long texts quickly", () => {
    const text = (price: number) =>
      Array.from({ length: 3000 }, (_, i) => `Item ${i} has its own price of $${price + i} now.`).join(" ");
    const start = performance.now();
    findMeaningChanges(text(1), text(5000), 500);
    expect(performance.now() - start).toBeLessThan(4000);
    expect(splitSentences(text(1))).toHaveLength(3000);
  });

  it("is shown above the comparison", () => {
    render(<ComparePage />);
    fireEvent.change(screen.getByLabelText("Before text"), { target: { value: "Costs $10 now." } });
    fireEvent.change(screen.getByLabelText("After text"), { target: { value: "Costs $15 now." } });
    const summary = screen.getByRole("region", { name: "What the edit means" });
    expect(summary).toHaveTextContent("Price$10 → $15 · Up 50%");
  });
});

describe("pocket receipt links", () => {
  it("survive packing, in any script", async () => {
    const packed = await packReceipt(RECEIPT);
    expect(packed).toMatch(/^1\.[\w-]+$/);
    expect(await unpackReceipt(packed)).toEqual(RECEIPT);
  });

  it("also work in browsers without compression", async () => {
    vi.stubGlobal("CompressionStream", undefined);
    const packed = await packReceipt(RECEIPT);
    expect(packed).toMatch(/^0\.[\w-]+$/);
    expect(await unpackReceipt(packed)).toEqual(RECEIPT);
  });

  it("are refused when cut off, forged or too large", async () => {
    const packed = await packReceipt(RECEIPT);
    expect(await unpackReceipt(packed.slice(0, -5))).toBeNull();
    expect(await unpackReceipt("1.!!!")).toBeNull();
    expect(await unpackReceipt("top")).toBeNull();
    for (const bad of [
      { url: "javascript:alert(1)" },
      { url: "data:text/html,x" },
      { quote: " " },
      { quote: "x".repeat(MAX_QUOTE + 1) },
      { savedAt: "yesterday" },
      // Packs into a few hundred bytes, unpacks into megabytes.
      { note: "x".repeat(5_000_000) },
    ]) {
      expect(await unpackReceipt(await packReceiptUnchecked({ ...RECEIPT, ...bad }))).toBeNull();
    }
  });

  it("have a code that changes with any edit", async () => {
    const code = await receiptCode(RECEIPT);
    expect(code).toMatch(/^([0-9A-F]{4}-){3}[0-9A-F]{4}$/);
    expect(await receiptCode({ ...RECEIPT })).toBe(code);
    expect(await receiptCode({ ...RECEIPT, quote: `${RECEIPT.quote}!` })).not.toBe(code);
  });

  it("open the page at the quote", () => {
    expect(highlightUrl("https://a.example/p", "Non-refundable, sorry")).toBe(
      "https://a.example/p#:~:text=Non%2Drefundable%2C%20sorry",
    );
    expect(highlightUrl("https://a.example/p#top", "a b c d e f g\nh i")).toBe(
      "https://a.example/p#top:~:text=a%20b%20c%20d%20e%20f,h%20i",
    );
  });

  it("can be started from a bookmark button", () => {
    const script = bookmarklet("https://st.example").replace("javascript:", "");
    const open = vi.fn();
    const run = (selected: string) =>
      new Function("getSelection", "location", "document", "open", "alert", script)(
        () => selected,
        { href: "https://shop.example/?q=a&b=%25" },
        { title: 'The "shop"' },
        open,
        () => undefined,
      );
    run("  ");
    expect(open).not.toHaveBeenCalled();
    run(" 100% cotton ");
    const [, draft] = (open.mock.calls[0][0] as string).split("/tools/pocket#draft=");
    expect(readDraft(draft)).toEqual({
      url: "https://shop.example/?q=a&b=%25",
      title: 'The "shop"',
      quote: "100% cotton",
    });
    expect(readDraft("%")).toBeNull();
  });
});

/** Like packReceipt, for data the page itself would never make. */
async function packReceiptUnchecked(receipt: PocketReceipt): Promise<string> {
  const json = JSON.stringify([
    receipt.url, receipt.title, receipt.quote, receipt.note, receipt.savedAt,
  ]);
  const { deflateRawSync } = await import("node:zlib");
  return `1.${deflateRawSync(json).toString("base64url")}`;
}

describe("pocket receipt page", () => {
  it("makes a link that opens as the same receipt and compares it with today's text", async () => {
    window.history.replaceState(null, "", "/tools/pocket");
    const maker = render(<PocketPage />);
    fireEvent.change(await screen.findByLabelText("Page address"), {
      target: { value: "https://shop.example/terms" },
    });
    fireEvent.change(screen.getByLabelText(/What the page says/), {
      target: { value: "Free returns within 30 days." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Make the link" }));
    const link = (await screen.findByLabelText<HTMLTextAreaElement>("Link")).value;
    expect(link).toMatch(/^http:\/\/localhost:\d+\/tools\/pocket#1\./);
    maker.unmount();

    window.history.replaceState(null, "", new URL(link).pathname + new URL(link).hash);
    render(<PocketPage />);
    expect(await screen.findByText("Free returns within 30 days.")).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("ShortTrace has not checked it");
    expect(screen.getByRole("link", { name: "Open shop.example" })).toHaveAttribute(
      "href",
      "https://shop.example/terms#:~:text=Free%20returns%20within%2030%20days.",
    );
    fireEvent.change(screen.getByLabelText(/Paste the same part/), {
      target: { value: "Free returns within 7 days." },
    });
    const summary = await screen.findByRole("region", { name: "What the edit means" });
    expect(within(summary).getByText(/Shorter/)).toBeInTheDocument();
  });

  it("fills in a draft, cleans the address and keeps it out of the history", async () => {
    const draft = ["https://shop.example/p?id=1&utm_source=x&token=abc", "Shop", "In stock"];
    window.history.replaceState(
      null, "", `/tools/pocket#draft=${encodeURIComponent(JSON.stringify(draft))}`,
    );
    render(<PocketPage />);
    expect(await screen.findByLabelText("Page address")).toHaveValue(
      "https://shop.example/p?id=1&token=abc",
    );
    expect(screen.getByLabelText(/What the page says/)).toHaveValue("In stock");
    expect(screen.getByRole("status")).toHaveTextContent("password or sign-in key");
    expect(window.location.hash).toBe("");
  });

  it("explains a damaged link and refuses an incomplete form", async () => {
    window.history.replaceState(null, "", "/tools/pocket#1.abc");
    const view = render(<PocketPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("damaged or incomplete");
    view.unmount();

    window.history.replaceState(null, "", "/tools/pocket");
    render(<PocketPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Make the link" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("full page address"));
  });
});
