import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PreviewPage, type LinkPreviewData } from "./PreviewPage";

afterEach(() => {
  vi.restoreAllMocks();
  document.head.querySelectorAll('meta[name="robots"]').forEach((el) => el.remove());
});

function mockPreviewResponse(data: LinkPreviewData) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
    new Response(JSON.stringify(data), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
}

const BASE_PREVIEW: LinkPreviewData = {
  code: "Ab12Cd3",
  target_url: "https://example.com/laptop",
  status: "active",
  state: "unchanged",
  created_at: "2026-12-31T08:00:00Z",
  next_check_at: "2026-12-31T14:00:00Z",
  snapshot_skip_reason: null,
  title: "AeroBook 15 Laptop",
  first_seen_at: "2026-12-31T08:05:00Z",
  last_checked_at: "2026-12-31T09:05:00Z",
  notice_worthy: false,
  changes: [],
};

describe("PreviewPage", () => {
  it.each<[LinkPreviewData["state"], RegExp]>([
    ["pending", /snapshot pending/i],
    ["unchanged", /unchanged/i],
    ["dead", /page unreachable/i],
    ["blocked", /has been blocked/i],
  ])("renders %s state cleanly and sets noindex", async (state, expectedText) => {
    mockPreviewResponse({
      ...BASE_PREVIEW,
      status: state === "dead" ? "dead" : state === "blocked" ? "blocked" : "active",
      state,
      first_seen_at: state === "pending" ? null : BASE_PREVIEW.first_seen_at,
      last_checked_at: state === "pending" ? null : BASE_PREVIEW.last_checked_at,
    });

    render(<PreviewPage code="Ab12Cd3" />);

    await waitFor(() => {
      expect(screen.getByText(expectedText)).toBeInTheDocument();
    });

    const robots = document.head.querySelector<HTMLMetaElement>('meta[name="robots"]');
    expect(robots?.content).toContain("noindex");

    if (state === "blocked") {
      expect(screen.queryByRole("link", { name: /continue to page/i })).not.toBeInTheDocument();
    } else {
      expect(screen.getByRole("link", { name: /continue to page/i })).toHaveAttribute(
        "href",
        "https://example.com/laptop",
      );
    }
  });

  it("renders snapshot_skipped state with recorded reason", async () => {
    mockPreviewResponse({
      ...BASE_PREVIEW,
      state: "snapshot_skipped",
      snapshot_skip_reason: "URL contains sensitive query parameter 'api_key'.",
      first_seen_at: null,
      last_checked_at: null,
    });

    render(<PreviewPage code="Ab12Cd3" />);

    await waitFor(() => {
      expect(screen.getByText(/snapshot skipped:/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/api_key/i)).toBeInTheDocument();
  });

  it("renders changed state with 'we saw', diff highlights, report button, and escapes hostile text", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ...BASE_PREVIEW,
            state: "changed",
            notice_worthy: true,
            title: '<script>alert("xss")</script> Laptop',
            changes: [
              {
                id: 42,
                kind: "price",
                before_excerpt: '<img src=x onerror="alert(1)"> Price ₹49,999',
                after_excerpt: '<img src=x onerror="alert(1)"> Price ₹59,999',
                importance: "high",
                from_fetched_at: "2026-12-31T08:05:00Z",
                to_fetched_at: "2026-12-31T10:15:00Z",
                notice_worthy: true,
              },
            ],
          } satisfies LinkPreviewData),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ id: 7, link_code: "Ab12Cd3", reason: "not_a_real_change", change_id: 42 }),
          { status: 201, headers: { "Content-Type": "application/json" } },
        ),
      );

    const { container } = render(<PreviewPage code="Ab12Cd3" />);

    await waitFor(() => {
      expect(screen.getByText(/confirmed changes \(1\)/i)).toBeInTheDocument();
    });

    // Hostile HTML is escaped as literal text (zero injected script/img elements).
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/<script>alert\("xss"\)<\/script> Laptop/)).toBeInTheDocument();

    // Uses "we saw" wording and highlights changed tokens with <mark>.
    expect(screen.getAllByText(/we saw on/i).length).toBeGreaterThanOrEqual(2);
    const marks = container.querySelectorAll("mark");
    expect(marks.length).toBeGreaterThanOrEqual(2);
    expect(marks[0].textContent).toContain("₹49,999");
    expect(marks[1].textContent).toContain("₹59,999");

    // Clicking "Not a real change" submits a report with change_id=42.
    fireEvent.click(screen.getByRole("button", { name: /not a real change/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /reported as not a real change/i })).toBeDisabled();
    });
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    const [, init] = fetchSpy.mock.calls[1];
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe(JSON.stringify({ reason: "not_a_real_change", change_id: 42 }));
  });
});
