import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PrivacyPage } from "./PrivacyPage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("PrivacyPage", () => {
  it("renders privacy details and configured removal contact", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            removal_contact_email: "abuse@receipts.example",
            bot_contact_url: "https://receipts.example/privacy",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    render(<PrivacyPage />);
    expect(screen.getByText(/Privacy & Removal Contact/i)).toBeInTheDocument();
    expect(screen.getAllByText(/what our server saw/i).length).toBeGreaterThanOrEqual(1);

    await waitFor(() => {
      const link = screen.getByRole("link", { name: "abuse@receipts.example" });
      expect(link).toHaveAttribute("href", "mailto:abuse@receipts.example");
    });
  });
});
