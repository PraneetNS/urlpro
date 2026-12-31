import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("App create page", () => {
  it("renders the create form and promise limit notice", () => {
    render(<App />);
    expect(screen.getByRole("heading", { name: "Receipts" })).toBeInTheDocument();
    expect(screen.getByLabelText(/destination url/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /create short link/i })).toBeInTheDocument();
    expect(screen.getByText(/what our server saw/i)).toBeInTheDocument();
  });

  it("submits a URL and displays the short link and one-time owner token", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          code: "Ab12Cd3",
          short_url: "http://localhost:8000/Ab12Cd3",
          target_url: "https://example.com/news",
          owner_token: "secret-owner-token-123",
        }),
        { status: 201, headers: { "Content-Type": "application/json" } },
      ),
    );

    render(<App />);
    fireEvent.change(screen.getByLabelText(/destination url/i), {
      target: { value: "https://example.com/news" },
    });
    fireEvent.click(screen.getByRole("button", { name: /create short link/i }));

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "http://localhost:8000/Ab12Cd3" })).toBeInTheDocument();
    });
    expect(screen.getByText("secret-owner-token-123")).toBeInTheDocument();
    expect(screen.getByText(/shown only once/i)).toBeInTheDocument();
  });

  it("displays an error alert when the API rejects the URL", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Only http and https URLs are allowed." }), {
        status: 422,
        headers: { "Content-Type": "application/json" },
      }),
    );

    render(<App />);
    fireEvent.change(screen.getByLabelText(/destination url/i), {
      target: { value: "https://bit.ly/abc" },
    });
    fireEvent.click(screen.getByRole("button", { name: /create short link/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Only http and https URLs are allowed.");
    });
  });

  it("shows a warning when a URL contains tokens or keys and snapshot is skipped", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          code: "Tok1234",
          short_url: "http://localhost:8000/Tok1234",
          target_url: "https://example.com/doc?api_key=secret",
          owner_token: "owner-tok",
          snapshot_skipped: true,
          warnings: [
            "URL contains sensitive query parameter 'api_key'. Receipts will not fetch or snapshot this link.",
          ],
        }),
        { status: 201, headers: { "Content-Type": "application/json" } },
      ),
    );

    render(<App />);
    fireEvent.change(screen.getByLabelText(/destination url/i), {
      target: { value: "https://example.com/doc?api_key=secret" },
    });
    fireEvent.click(screen.getByRole("button", { name: /create short link/i }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent(/will not fetch or snapshot/i);
    });
  });
});
