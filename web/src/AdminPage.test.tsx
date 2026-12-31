import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AdminPage } from "./AdminPage";

afterEach(() => {
  vi.restoreAllMocks();
});

const SAMPLE_METRICS = {
  jobs_pending: 2,
  jobs_running: 1,
  jobs_failed: 0,
  jobs_completed: 14,
  stale_running_jobs: 0,
  oldest_pending_age_seconds: 12.5,
  links_total: 10,
  links_active: 9,
  links_dead: 0,
  links_blocked: 1,
  open_reports: 1,
};

describe("AdminPage", () => {
  it("authenticates with admin token, shows queue metrics, lists reports, and dismisses", async () => {
    let dismissed = false;
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/admin/metrics")) {
        return new Response(JSON.stringify(SAMPLE_METRICS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/admin/changes/9/dismiss")) {
        dismissed = true;
        return new Response(JSON.stringify({ id: 9, dismissed: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify(
          dismissed
            ? []
            : [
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
              ],
        ),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    render(<AdminPage />);
    fireEvent.change(screen.getByLabelText(/admin token/i), {
      target: { value: "secret-admin" },
    });
    fireEvent.click(screen.getByRole("button", { name: /review reports/i }));

    await waitFor(() => {
      expect(screen.getByText(/open reports \(1\)/i)).toBeInTheDocument();
    });
    expect(screen.getByText("not_a_real_change")).toBeInTheDocument();
    expect(screen.getByText(/Job queue & system status/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /dismiss change/i }));
    await waitFor(() => {
      expect(screen.getByText(/no open reports/i)).toBeInTheDocument();
    });
    expect(fetchSpy).toHaveBeenCalled();
  });
});
