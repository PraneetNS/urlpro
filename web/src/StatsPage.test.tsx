import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";
import type { Stats } from "./StatsPage";

afterEach(() => {
  vi.restoreAllMocks();
  window.history.pushState({}, "", "/");
});

const STATS: Stats = {
  code: "Ab12Cd3",
  enabled: true,
  human: 1207,
  preview: 3,
  crawler: 4,
  days: [
    { day: "2026-12-30", human: 7, preview: 0, crawler: 1 },
    { day: "2026-12-31", human: 1200, preview: 3, crawler: 3 },
  ],
  countries: [
    { value: "IN", clicks: 1000 },
    { value: "", clicks: 207 },
  ],
  devices: [{ value: "mobile", clicks: 1207 }],
  referrers: [{ value: "<b>evil</b>.example", clicks: 2 }],
  sources: [{ value: "qr", clicks: 9 }],
  destinations: [{ value: "https://example.com/", clicks: 1207 }],
};

function open(stats: Partial<Stats> = {}) {
  window.history.pushState({}, "", "/stats/Ab12Cd3");
  const fetched = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async () => new Response(JSON.stringify({ ...STATS, ...stats })));
  render(<App />);
  return fetched;
}

it("counts people separately from previews and bots, with a table of the same data", async () => {
  open();
  expect(await screen.findByText("1,207", { selector: ".rcpt-hero" })).toBeInTheDocument();
  expect(screen.getByText(/3 chat and app previews, 4 bots/)).toBeInTheDocument();
  const rows = within(screen.getByRole("table", { hidden: true })).getAllByRole("row", {
    hidden: true,
  });
  expect(rows.map((r) => r.textContent)).toEqual([
    "DayPeoplePreviewsBots",
    "Dec 311,20033",
    "Dec 30701",
  ]);
  expect(screen.getByRole("region", { name: "Countries" })).toHaveTextContent(
    "India1,000Unknown country207",
  );
  expect(screen.getByText("<b>evil</b>.example")).toBeInTheDocument();
});

it("asks for another range and says when counting is off", async () => {
  const fetched = open({ enabled: false });
  expect(await screen.findByText(/turned off/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  expect(String(fetched.mock.lastCall?.[0])).toContain("days=7");
});
