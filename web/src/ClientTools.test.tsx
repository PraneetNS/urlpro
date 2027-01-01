import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import ComparePage from "./tools/ComparePage";
import { cleanTrackingParams } from "./tools/linkCleaner";
import QrStudioPage from "./tools/QrStudioPage";
import {
  addToReceiptDrawer,
  loadReceiptDrawer,
  RECEIPT_DRAWER_KEY,
} from "./tools/receiptDrawerStorage";
import StealthEditPage, { STEALTH_STORAGE_KEY } from "./tools/StealthEditPage";
import { getDailyPuzzle, getLocalDateKey } from "./tools/stealthPuzzles";
import XrayPage from "./tools/XrayPage";

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  vi.restoreAllMocks();
});

describe("1. Link cleaner on create form", () => {
  it("strips known tracking params, keeps unknown params intact, and supports undo", async () => {
    const cleaned = cleanTrackingParams(
      "https://shop.example/item?id=42&utm_source=newsletter&fbclid=abc123&coupon=SAVE10",
    );
    expect(cleaned).not.toBeNull();
    expect(cleaned?.removed.map((r) => r.key)).toEqual(["utm_source", "fbclid"]);
    expect(cleaned?.cleanedUrl).toBe("https://shop.example/item?id=42&coupon=SAVE10");

    // Never strips unknown params
    const unknownOnly = cleanTrackingParams("https://shop.example/item?id=42&custom_param=xyz");
    expect(unknownOnly?.removed).toEqual([]);
    expect(unknownOnly?.cleanedUrl).toBe("https://shop.example/item?id=42&custom_param=xyz");

    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 401 }));
    render(<App />);
    const input = screen.getByLabelText(/destination url/i) as HTMLInputElement;
    const dirtyUrl = "https://shop.example/item?id=42&utm_source=news&gclid=999";
    fireEvent.change(input, { target: { value: dirtyUrl } });

    expect(screen.getByText(/utm_source=news/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /remove tracking params/i }));
    expect(input.value).toBe("https://shop.example/item?id=42");

    fireEvent.click(screen.getByRole("button", { name: /undo clean/i }));
    expect(input.value).toBe(dirtyUrl);
  });

  it("edits raw query string byte-for-byte (%20, bare flags, ~, repeated keys, signed URL) and scopes 'si' to YouTube/Spotify", () => {
    // 1) %20, bare flag, ~, repeated keys, and fragment must stay byte-for-byte identical
    const tricky =
      "https://example.com/search?q=hello%20world&debug&tilde=~user&tag=a&utm_source=x&tag=b&fbclid=9#sec%20~1";
    const res = cleanTrackingParams(tricky);
    expect(res?.removed.map((r) => r.key)).toEqual(["utm_source", "fbclid"]);
    expect(res?.cleanedUrl).toBe(
      "https://example.com/search?q=hello%20world&debug&tilde=~user&tag=a&tag=b#sec%20~1",
    );

    // 2) Signed URL: every kept parameter stays byte-for-byte identical
    const signed =
      "https://bucket.s3.amazonaws.com/file%20name.pdf?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIA%2F20270101&utm_campaign=share&X-Amz-Signature=ab%2Bcd%2Fef%3D%3D&gclid=xyz#page=2";
    const signedRes = cleanTrackingParams(signed);
    expect(signedRes?.removed.map((r) => r.key)).toEqual(["utm_campaign", "gclid"]);
    expect(signedRes?.cleanedUrl).toBe(
      "https://bucket.s3.amazonaws.com/file%20name.pdf?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIA%2F20270101&X-Amz-Signature=ab%2Bcd%2Fef%3D%3D#page=2",
    );

    // 3) 'si' is stripped on YouTube and Spotify, but KEPT on unrelated hosts
    expect(cleanTrackingParams("https://youtu.be/dQw4w9WgXcQ?si=track123&t=42")?.cleanedUrl).toBe(
      "https://youtu.be/dQw4w9WgXcQ?t=42",
    );
    expect(
      cleanTrackingParams("https://www.youtube.com/watch?v=abc123&si=track456")?.cleanedUrl,
    ).toBe("https://www.youtube.com/watch?v=abc123");
    expect(
      cleanTrackingParams("https://open.spotify.com/track/123?si=spot789")?.cleanedUrl,
    ).toBe("https://open.spotify.com/track/123");
    const nonTrackerSi = cleanTrackingParams("https://example.com/item?si=42&utm_medium=email");
    expect(nonTrackerSi?.removed.map((r) => r.key)).toEqual(["utm_medium"]);
    expect(nonTrackerSi?.cleanedUrl).toBe("https://example.com/item?si=42");
  });
});

describe("2. Link X-ray (zero network requests, never says 'safe')", () => {
  it("parses host, path, and params locally with zero network requests and never says safe", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(() => {
      throw new Error("X-ray must never call fetch");
    });

    const { container } = render(<XrayPage />);
    const input = screen.getByLabelText(/url to inspect/i);
    fireEvent.change(input, {
      target: {
        value:
          "https://auth.billing.example.com/redirect?to=https://other.test&utm_source=mail&token=secret123&page=2#sec",
      },
    });

    expect(screen.getByText("auth.billing.example.com")).toBeInTheDocument();
    expect(screen.getByText("example.com")).toBeInTheDocument();
    expect(screen.getByText("TRACKING")).toBeInTheDocument();
    expect(screen.getByText("SENSITIVE")).toBeInTheDocument();
    expect(screen.getByText("REDIRECT")).toBeInTheDocument();
    expect(screen.getByText("ORDINARY")).toBeInTheDocument();
    expect(container.textContent?.toLowerCase()).not.toContain("safe");
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

describe("3. Compare (word-level diff, zero network requests)", () => {
  it("highlights removed and added words locally with zero network requests", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(() => {
      throw new Error("Compare must never call fetch");
    });

    const { container } = render(<ComparePage />);
    fireEvent.change(screen.getByLabelText(/before text/i), {
      target: { value: "Plan costs $10 per month with free cancellation." },
    });
    fireEvent.change(screen.getByLabelText(/after text/i), {
      target: { value: "Plan costs $20 per month without free cancellation." },
    });

    const dels = Array.from(container.querySelectorAll("del")).map((el) => el.textContent);
    const ins = Array.from(container.querySelectorAll("ins")).map((el) => el.textContent);
    expect(dels.join(" ")).toContain("$10");
    expect(dels.join(" ")).toContain("with");
    expect(ins.join(" ")).toContain("$20");
    expect(ins.join(" ")).toContain("without");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("diffs two 20,000-word texts with one small edit quickly and highlights only the changed word", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(() => {
      throw new Error("Compare must never call fetch");
    });

    const paragraphs = Array.from(
      { length: 1000 },
      (_, i) =>
        `Paragraph ${i} explains the standard service terms and conditions for account holders number ${i} across all regions and billing cycles.`,
    );
    const before20k = paragraphs.join("\n");
    const afterParagraphs = [...paragraphs];
    afterParagraphs[500] = afterParagraphs[500].replace("standard", "revised");
    const after20k = afterParagraphs.join("\n");

    const t0 = performance.now();
    const { container } = render(<ComparePage />);
    fireEvent.change(screen.getByLabelText(/before text/i), { target: { value: before20k } });
    fireEvent.change(screen.getByLabelText(/after text/i), { target: { value: after20k } });
    const elapsedMs = performance.now() - t0;

    expect(elapsedMs).toBeLessThan(2000);
    const dels = Array.from(container.querySelectorAll("del")).map((el) => el.textContent?.trim());
    const ins = Array.from(container.querySelectorAll("ins")).map((el) => el.textContent?.trim());
    expect(dels).toEqual(["standard"]);
    expect(ins).toEqual(["revised"]);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("announces on screen when a changed block is too large for a word-level diff", () => {
    const bigBefore = Array.from({ length: 1200 }, (_, i) => `oldword${i}`).join(" ");
    const bigAfter = Array.from({ length: 1200 }, (_, i) => `newword${i}`).join(" ");

    render(<ComparePage />);
    fireEvent.change(screen.getByLabelText(/before text/i), { target: { value: bigBefore } });
    fireEvent.change(screen.getByLabelText(/after text/i), { target: { value: bigAfter } });

    expect(screen.getByText(/too large for a word-level diff/i)).toBeInTheDocument();
  });

  it("handles 1,500 lines with one-word edits on lines 4 and 1401 (1 added & 1 removed per edit)", async () => {
    const lines = Array.from(
      { length: 1500 },
      (_, i) => `Line ${i + 1}: standard service clause for account ${i + 1}.`,
    );
    const before = lines.join("\n");
    const edited = [...lines];
    edited[3] = edited[3].replace("standard", "premium"); // line 4 (1-indexed)
    edited[1400] = edited[1400].replace("standard", "revised"); // line 1401 (1-indexed)
    const after = edited.join("\n");

    const { container } = render(<ComparePage />);
    fireEvent.change(screen.getByLabelText(/before text/i), { target: { value: before } });
    fireEvent.change(screen.getByLabelText(/after text/i), { target: { value: after } });

    await waitFor(() => {
      expect(screen.getByText(/\+2 \/ -2 WORDS/i)).toBeInTheDocument();
    });
    const dels = Array.from(container.querySelectorAll("del")).map((el) => el.textContent?.trim());
    const ins = Array.from(container.querySelectorAll("ins")).map((el) => el.textContent?.trim());
    expect(dels).toEqual(["standard", "standard"]);
    expect(ins).toEqual(["premium", "revised"]);
  });

  it("handles many scattered edits across 1,000 lines and moved paragraphs accurately", async () => {
    // 1) 25 scattered one-word edits across 1,000 lines
    const lines = Array.from(
      { length: 1000 },
      (_, i) => `Row ${i + 1} keeps alpha value for record ${i + 1}.`,
    );
    const scattered = [...lines];
    for (let idx = 10; idx < 1000; idx += 40) {
      scattered[idx] = scattered[idx].replace("alpha", "beta");
    }
    const expectedEdits = 25;

    const { unmount } = render(<ComparePage />);
    fireEvent.change(screen.getByLabelText(/before text/i), {
      target: { value: lines.join("\n") },
    });
    fireEvent.change(screen.getByLabelText(/after text/i), {
      target: { value: scattered.join("\n") },
    });

    await waitFor(() => {
      expect(
        screen.getByText(new RegExp(`\\+${expectedEdits} / -${expectedEdits} WORDS`, "i")),
      ).toBeInTheDocument();
    });
    unmount();

    // 2) Moved paragraph: paragraph 1 moved to the end while middle paragraphs stay equal
    const paras = Array.from(
      { length: 30 },
      (_, i) => `Paragraph ${i + 1} describes policy section ${i + 1} in clear detail.`,
    );
    const moved = [...paras.slice(1), paras[0]];
    const { container } = render(<ComparePage />);
    fireEvent.change(screen.getByLabelText(/before text/i), {
      target: { value: paras.join("\n") },
    });
    fireEvent.change(screen.getByLabelText(/after text/i), {
      target: { value: moved.join("\n") },
    });

    await waitFor(() => {
      const dels = Array.from(container.querySelectorAll("del")).map((el) => el.textContent ?? "");
      const ins = Array.from(container.querySelectorAll("ins")).map((el) => el.textContent ?? "");
      expect(dels.join("")).toContain("Paragraph 1 describes policy section 1");
      expect(ins.join("")).toContain("Paragraph 1 describes policy section 1");
      // Middle paragraph 15 must NOT be marked deleted or inserted
      expect(dels.join("")).not.toContain("Paragraph 15");
      expect(ins.join("")).not.toContain("Paragraph 15");
    });
  });

  it("terminates a slow Web Worker after the time limit and shows a clear give-up message", async () => {
    const terminate = vi.fn();
    class _HangingWorker {
      onmessage: ((ev: MessageEvent) => void) | null = null;
      onerror: ((ev: ErrorEvent) => void) | null = null;
      postMessage() {
        // Intentionally never responds to trigger timeout
      }
      terminate() {
        terminate();
      }
    }
    vi.stubGlobal("Worker", _HangingWorker);
    try {
      render(<ComparePage timeoutMs={40} />);
      fireEvent.change(screen.getByLabelText(/before text/i), { target: { value: "hello world" } });
      fireEvent.change(screen.getByLabelText(/after text/i), { target: { value: "hello there" } });

      await waitFor(() => {
        expect(screen.getByRole("alert")).toHaveTextContent(/timed out/i);
      });
      expect(terminate).toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("4. Spot the Stealth Edit daily puzzle", () => {
  it("solves today's bundled puzzle offline, increments streak, and builds shareable result", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(() => {
      throw new Error("Stealth Edit must never call fetch");
    });

    const today = getLocalDateKey();
    const { puzzle } = getDailyPuzzle(today);

    render(<StealthEditPage />);
    expect(screen.getByText(new RegExp(puzzle.title, "i"))).toBeInTheDocument();

    const answerClause = puzzle.updatedClauses[puzzle.stealthIndex];
    const buttons = screen.getAllByRole("button");
    const targetBtn = buttons.find((b) => b.textContent?.includes(answerClause));
    expect(targetBtn).toBeDefined();
    fireEvent.click(targetBtn!);

    expect(screen.getByText(/stealth edit spotted/i)).toBeInTheDocument();
    expect(screen.getAllByText(/streak: 1/i).length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole("button", { name: /copy shareable result/i })).toBeInTheDocument();

    const saved = JSON.parse(window.localStorage.getItem(STEALTH_STORAGE_KEY) || "{}");
    expect(saved.streak).toBe(1);
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});

describe("5. Receipt drawer (localStorage, never stores owner tokens)", () => {
  it("stores recent links & chars saved without owner tokens and supports clear & export", async () => {
    const noisyInput = {
      code: "Ab3xZ",
      short_url: "https://st.example/Ab3xZ",
      target_url: "https://example.com/articles/a-very-long-article-path",
      owner_token: "SUPER-SECRET-OWNER-TOKEN",
    };
    addToReceiptDrawer(noisyInput);

    const raw = window.localStorage.getItem(RECEIPT_DRAWER_KEY) || "";
    expect(raw).not.toContain("SUPER-SECRET-OWNER-TOKEN");
    expect(raw).not.toContain("owner_token");
    expect(loadReceiptDrawer()).toHaveLength(1);

    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 401 }));
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: /receipt drawer/i }));

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "st.example/Ab3xZ" })).toBeInTheDocument();
    });

    const createObjectURL = vi.fn(() => "blob:mock");
    const revokeObjectURL = vi.fn();
    Object.assign(URL, { createObjectURL, revokeObjectURL });
    fireEvent.click(screen.getByRole("button", { name: /export json/i }));
    expect(createObjectURL).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: /clear drawer/i }));
    expect(loadReceiptDrawer()).toHaveLength(0);
  });
});

describe("6. QR receipt studio (local canvas, zero network requests)", () => {
  it("renders a QR receipt card onto canvas locally with zero network requests", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(() => {
      throw new Error("QR studio must never call fetch");
    });

    const mockCtx = {
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
      font: "",
      fillRect: vi.fn(),
      strokeRect: vi.fn(),
      setLineDash: vi.fn(),
      fillText: vi.fn(),
      measureText: vi.fn(() => ({ width: 120 })),
      beginPath: vi.fn(),
      moveTo: vi.fn(),
      lineTo: vi.fn(),
      closePath: vi.fn(),
      stroke: vi.fn(),
      fill: vi.fn(),
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      mockCtx as unknown as CanvasRenderingContext2D,
    );
    const toDataURL = vi
      .spyOn(HTMLCanvasElement.prototype, "toDataURL")
      .mockReturnValue("data:image/png;base64,iVBORw0KGgo=");

    render(<QrStudioPage />);
    expect(screen.getByLabelText(/qr receipt card canvas/i)).toBeInTheDocument();
    expect(mockCtx.fillRect).toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /download qr receipt png/i }));
    expect(toDataURL).toHaveBeenCalledWith("image/png");
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
