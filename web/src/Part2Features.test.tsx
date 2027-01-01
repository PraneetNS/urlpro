import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("Part 2 features (PWA share target & URL checker)", () => {
  it("pre-fills shared URL from Android share_target without auto-creating a link", () => {
    window.history.replaceState(null, "", "/?text=Check+this+out+https%3A%2F%2Fexample.com%2Fshared");
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify([]), { status: 401 }),
    );

    render(<App />);
    const input = screen.getByLabelText(/destination url/i) as HTMLInputElement;
    expect(input.value).toBe("https://example.com/shared");
    expect(screen.getByText(/shared url pre-filled/i)).toBeInTheDocument();
    // Must never auto-POST /api/links
    const postCalls = fetchSpy.mock.calls.filter(
      ([url, init]) => String(url).includes("/api/links") && init?.method === "POST",
    );
    expect(postCalls).toHaveLength(0);
  });

  it("checks a URL without shortening and shows risk stamp and reasons", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/check")) {
        return new Response(
          JSON.stringify({
            url: "https://paypa1.com/account",
            final_url: "https://paypa1.com/account",
            level: "caution",
            reasons: ["Domain 'paypa1.com' closely resembles the 'paypal' brand domain."],
            rdap_status: "unknown",
            fetched: true,
            warnings: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify([]), { status: 401 });
    });

    render(<App />);
    fireEvent.change(screen.getByLabelText(/destination url/i), {
      target: { value: "https://paypa1.com/account" },
    });
    fireEvent.click(screen.getByRole("button", { name: /check url without shortening/i }));

    await waitFor(() => {
      expect(screen.getByText(/risk: caution/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/closely resembles/i)).toBeInTheDocument();
  });
});
