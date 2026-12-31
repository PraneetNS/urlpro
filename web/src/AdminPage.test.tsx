import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AdminPage } from "./AdminPage";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("AdminPage", () => {
  it("authenticates with admin token, lists reports, and triggers dismiss/block actions", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify([
            {
              id: 1,
              link_code: "adm1234",
              target_url: "https://example.com/offer",
              link_status: "active",
              change_id: 9,
              change_kind: "price",
              change_before_excerpt: "₹100",
              change_after_excerpt: "₹200",
              change_dismissed: false,
              reason: "not_a_real_change",
              created_at: "2026-12-31T10:00:00Z",
              resolved: false,
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: 9, dismissed: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );

    render(<AdminPage />);
    fireEvent.change(screen.getByLabelText(/admin token/i), {
      target: { value: "secret-admin" },
    });
    fireEvent.click(screen.getByRole("button", { name: /review reports/i }));

    await waitFor(() => {
      expect(screen.getByText(/open reports \(1\)/i)).toBeInTheDocument();
    });
    expect(screen.getByText("not_a_real_change")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /dismiss change/i }));
    await waitFor(() => {
      expect(screen.getByText(/no open reports/i)).toBeInTheDocument();
    });
    expect(fetchSpy).toHaveBeenCalledTimes(3);
  });
});
