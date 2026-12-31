import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { linkApi, linkPage } from "./api";
import { App } from "./App";

afterEach(() => {
  vi.restoreAllMocks();
  window.history.pushState({}, "", "/");
});

function serve(status = 200) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const method = init?.method ?? "GET";
    const path = new URL(String(input)).pathname;
    calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const lists: Record<string, unknown> = {
      "/api/domains": [
        { hostname: "go.example.com", verified: false, txt_name: "_shorttrace.go", txt_value: "v=1" },
      ],
      "/api/tokens": [],
      "/api/webhooks": [],
    };
    const body = method === "GET" ? (lists[path] ?? []) : { token: "rcpt_new", secret: "whsec_new" };
    return new Response(JSON.stringify(body), { status });
  });
  window.history.pushState({}, "", "/developer");
  render(<App />);
  return calls;
}

it("creates a token with the chosen scopes and shows it once", async () => {
  const calls = serve();
  const section = within(screen.getByRole("region", { name: "API tokens" }));
  fireEvent.change(section.getByLabelText("Token name"), { target: { value: "ci" } });
  fireEvent.click(section.getByLabelText("See links"));
  fireEvent.click(section.getByRole("button", { name: "Create token" }));
  expect(await screen.findByText("rcpt_new")).toBeInTheDocument();
  expect(calls.find((c) => c.method === "POST")).toEqual({
    method: "POST",
    path: "/api/tokens",
    body: { name: "ci", scopes: ["links:read"], expires_in_days: 90 },
  });
});

it("shows the DNS record to add and checks it", async () => {
  const calls = serve();
  expect(await screen.findByText("_shorttrace.go")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check go.example.com" }));
  await screen.findByText("_shorttrace.go");
  expect(calls.some((c) => c.path === "/api/domains/go.example.com/verify")).toBe(true);
});

it("asks visitors to sign in", async () => {
  serve(401);
  expect(await screen.findByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/account");
});

it("keeps the custom domain in link addresses", () => {
  expect(linkApi("abc", "/stats", { days: "7" })).toBe("/api/links/abc/stats?days=7");
  expect(linkPage("manage", "abc", "go.example.com")).toBe("/manage/abc?domain=go.example.com");
  window.history.pushState({}, "", "/manage/abc?domain=go.example.com");
  expect(linkApi("abc")).toBe("/api/links/abc?domain=go.example.com");
  expect(linkPage("receipt", "abc")).toBe("/abc+?domain=go.example.com");
});
