import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { describeLengthComparison, formatDisplayUrl } from "./urlDisplay";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Short link display and length feedback", () => {
  it("strips https:// and www. for display while preserving https:// for copy and href", async () => {
    expect(formatDisplayUrl("https://www.st.example/Ab3xZ")).toBe("st.example/Ab3xZ");
    expect(formatDisplayUrl("https://st.example/Ab3xZ")).toBe("st.example/Ab3xZ");
    expect(describeLengthComparison("https://example.com/a/very/long/path", "https://st.example/Ab3xZ")).toMatchObject({
      isShorter: true,
      saved: 12,
    });

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) =>
      init?.method === "POST"
        ? new Response(
            JSON.stringify({
              code: "Ab3xZ",
              short_url: "https://www.st.example/Ab3xZ",
              target_url: "https://example.com/articles/2026/a-very-long-slug-name",
              owner_token: "tok-1",
            }),
            { status: 201 },
          )
        : new Response("{}", { status: 401 }),
    );

    render(<App />);
    fireEvent.change(screen.getByLabelText(/destination url/i), {
      target: { value: "https://example.com/articles/2026/a-very-long-slug-name" },
    });
    fireEvent.click(screen.getByRole("button", { name: /create short link/i }));

    await waitFor(() => {
      const link = screen.getByRole("link", { name: "st.example/Ab3xZ" });
      expect(link).toHaveAttribute("href", "https://www.st.example/Ab3xZ");
    });

    expect(screen.getByText(/characters saved/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /copy link/i }));
    expect(writeText).toHaveBeenCalledWith("https://www.st.example/Ab3xZ");
  });

  it("says explicitly when the short link is not shorter than the original URL", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) =>
      init?.method === "POST"
        ? new Response(
            JSON.stringify({
              code: "Ab3xZ",
              short_url: "https://shorttrace.example.com/Ab3xZ",
              target_url: "https://a.co/x",
              owner_token: "tok-2",
            }),
            { status: 201 },
          )
        : new Response("{}", { status: 401 }),
    );

    render(<App />);
    fireEvent.change(screen.getByLabelText(/destination url/i), {
      target: { value: "https://a.co/x" },
    });
    fireEvent.click(screen.getByRole("button", { name: /create short link/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/this short link is not shorter than the original url/i),
      ).toBeInTheDocument();
    });
  });

  it("offers opt-in 4-character codes with a guessable warning and sends short_code_length=4", async () => {
    let sentBody: Record<string, unknown> | null = null;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
      if (init?.method === "POST") {
        sentBody = JSON.parse(String(init.body));
        return new Response(
          JSON.stringify({
            code: "Ab3x",
            short_url: "https://st.example/Ab3x",
            target_url: "https://example.com/public-announcement",
            owner_token: "tok-4",
            warnings: ["4-character links are guessable. Do not use them for private pages."],
          }),
          { status: 201 },
        );
      }
      return new Response("{}", { status: 401 });
    });

    render(<App />);
    const checkbox = screen.getByRole("checkbox", { name: /4-character code/i });
    fireEvent.click(checkbox);
    expect(screen.getByRole("note")).toHaveTextContent(/guessable/i);

    fireEvent.change(screen.getByLabelText(/destination url/i), {
      target: { value: "https://example.com/public-announcement" },
    });
    fireEvent.click(screen.getByRole("button", { name: /create short link/i }));

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "st.example/Ab3x" })).toBeInTheDocument();
    });
    expect(sentBody).toMatchObject({ short_code_length: 4 });
  });
});
