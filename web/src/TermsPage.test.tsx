import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TermsPage } from "./TermsPage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("TermsPage", () => {
  it("renders terms of use and abuse contact", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ removal_contact_email: "abuse@shorttrace.example" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    render(<TermsPage />);
    expect(screen.getByText(/Terms of Use & Abuse Contact/i)).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("link", { name: "abuse@shorttrace.example" })).toHaveAttribute(
        "href",
        "mailto:abuse@shorttrace.example",
      );
    });
  });
});
