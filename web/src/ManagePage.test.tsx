import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { parseCode, toLocalInput } from "./format";
import type { ManagedLink } from "./ManagePage";

const LINK: ManagedLink = {
  code: "Ab12Cd3",
  short_url: "https://rcpt.example/Ab12Cd3",
  target_url: "https://example.com/old",
  status: "active",
  availability: "open",
  redirect_type: 302,
  starts_at: null,
  expires_at: null,
  max_clicks: null,
  click_count: 0,
  gate_type: null,
  unused_gate_codes: 0,
  claimed: false,
  card_title: null,
  card_description: null,
  edits: [],
  rules: [],
  variants: [],
  warnings: [],
};

type Reply = { status?: number; body: unknown };
let requests: { method: string; path: string; body: unknown; token: string | undefined }[];

function serve(routes: Record<string, Reply | ((body: never) => Reply)>) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const method = init?.method ?? "GET";
    const path = new URL(String(input)).pathname;
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    const token = (init?.headers as Record<string, string>)["X-Owner-Token"];
    requests.push({ method, path, body, token });
    const route = routes[`${method} ${path}`] ?? { status: 401, body: { detail: "No." } };
    const reply = typeof route === "function" ? route(body as never) : route;
    return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200 });
  });
}

const sent = (method: string) => requests.filter((r) => r.method === method);

beforeEach(() => {
  requests = [];
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  window.history.pushState({}, "", "/");
});

describe("ManagePage", () => {
  function open(routes: Parameters<typeof serve>[0]) {
    sessionStorage.setItem("rcpt-owner-Ab12Cd3", "tok");
    window.history.pushState({}, "", "/manage/Ab12Cd3");
    serve({ "GET /api/links/Ab12Cd3/manage": { body: LINK }, ...routes });
    render(<App />);
    return screen.findByLabelText("Destination URL");
  }

  it("asks for the owner token, then keeps it for this tab", async () => {
    window.history.pushState({}, "", "/manage/Ab12Cd3");
    serve({});
    render(<App />);
    const field = await screen.findByLabelText("Owner token");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    serve({ "GET /api/links/Ab12Cd3/manage": { body: LINK } });
    fireEvent.change(field, { target: { value: " tok " } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByLabelText("Destination URL")).toHaveValue(LINK.target_url);
    expect(requests.at(-1)?.token).toBe("tok");
    expect(sessionStorage.getItem("rcpt-owner-Ab12Cd3")).toBe("tok");
  });

  it("changes the destination and shows the logged edit", async () => {
    const url = "https://example.com/new";
    const field = await open({
      "PATCH /api/links/Ab12Cd3": {
        body: {
          ...LINK,
          target_url: url,
          edits: [{ old_url: LINK.target_url, new_url: url, edited_at: "2026-12-31T08:00:00Z" }],
        },
      },
    });
    fireEvent.change(field, { target: { value: url } });
    fireEvent.click(screen.getByRole("button", { name: "Change destination" }));
    expect(await screen.findByRole("region", { name: "Destination history" })).toHaveTextContent(
      `${LINK.target_url} → ${url}`,
    );
    expect(sent("PATCH")[0].body).toEqual({ target_url: url });
  });

  it("sends only the rules that changed, with a time zone", async () => {
    await open({ "PATCH /api/links/Ab12Cd3": { body: { ...LINK, max_clicks: 5 } } });
    fireEvent.change(screen.getByLabelText("Click cap"), { target: { value: "5" } });
    fireEvent.change(screen.getByLabelText(/^Expires/), { target: { value: "2030-01-02T03:04" } });
    fireEvent.click(screen.getByRole("button", { name: "Save rules" }));
    expect(await screen.findByText(/0 of 5 clicks used/)).toBeInTheDocument();
    expect(sent("PATCH")[0].body).toEqual({
      max_clicks: 5,
      expires_at: new Date("2030-01-02T03:04").toISOString(),
    });
  });

  it("shows why the server refused a change", async () => {
    await open({
      "PATCH /api/links/Ab12Cd3": { status: 409, body: { detail: "Use 302 instead." } },
    });
    fireEvent.change(screen.getByLabelText("Redirect type"), { target: { value: "301" } });
    fireEvent.click(screen.getByRole("button", { name: "Save rules" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Use 302 instead.");
  });

  it("saves routing rules and only accepts shares that total 100", async () => {
    await open({ "PUT /api/links/Ab12Cd3/rules": { body: LINK } });
    fireEvent.click(screen.getByRole("button", { name: "Add a rule" }));
    fireEvent.change(screen.getByLabelText("System"), { target: { value: "ios" } });
    fireEvent.change(screen.getByLabelText("Send to"), { target: { value: "https://a.example/" } });
    fireEvent.click(screen.getByRole("button", { name: "Add a rule" }));
    fireEvent.change(screen.getAllByLabelText("Match by")[1], { target: { value: "geo" } });
    fireEvent.change(screen.getByLabelText("Country"), { target: { value: "in" } });
    fireEvent.change(screen.getAllByLabelText("Send to")[1], {
      target: { value: "https://b.example/" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Start a split test" }));
    fireEvent.change(screen.getByLabelText("Destination 2"), {
      target: { value: "https://c.example/" },
    });
    const save = screen.getByRole("button", { name: "Save routing" });
    fireEvent.change(screen.getByLabelText("Share 2 (%)"), { target: { value: "40" } });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Share 1 (%)"), { target: { value: "60" } });
    fireEvent.click(save);
    expect(await screen.findByRole("status")).toHaveTextContent("Routing saved.");
    const blank = { device: null, os: null, country: null, region: null, language: null };
    expect(sent("PUT")[0].body).toEqual({
      rules: [
        { ...blank, url: "https://a.example/", os: "ios" },
        { ...blank, url: "https://b.example/", country: "IN" },
      ],
      variants: [
        { url: LINK.target_url, weight: 60 },
        { url: "https://c.example/", weight: 40 },
      ],
    });
  });

  it("disables the link", async () => {
    await open({
      "POST /api/links/Ab12Cd3/disable": { body: { ...LINK, availability: "disabled" } },
    });
    fireEvent.click(screen.getByRole("button", { name: "Disable link now" }));
    expect(await screen.findByRole("button", { name: "Enable link" })).toBeInTheDocument();
  });

  it("turns on one-time codes and shows new codes once", async () => {
    const gated = { ...LINK, gate_type: "code" as const };
    let current: ManagedLink = LINK;
    await open({
      "GET /api/links/Ab12Cd3/manage": () => ({ body: current }),
      "PATCH /api/links/Ab12Cd3": () => ({ body: (current = gated) }),
      "POST /api/links/Ab12Cd3/gate-codes": { status: 201, body: { codes: ["ABCDE-FGH23"] } },
    });
    fireEvent.change(screen.getByLabelText("Who can open this link"), {
      target: { value: "code" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save access" }));
    fireEvent.click(await screen.findByRole("button", { name: "Create codes" }));
    expect(await screen.findByText("ABCDE-FGH23")).toBeInTheDocument();
    expect(sent("PATCH")[0].body).toEqual({ gate: { type: "code" } });
  });
});

describe("AccountPage", () => {
  it("signs in and lists links, including after a wrong password", async () => {
    window.history.pushState({}, "", "/account");
    let signedIn = false;
    serve({
      "POST /api/auth/login": (body: { password: string }) => {
        signedIn = body.password === "right password";
        return signedIn
          ? { body: { email: "ada@example.com" } }
          : { status: 401, body: { detail: "Wrong email or password." } };
      },
      "GET /api/auth/me": () =>
        signedIn ? { body: { email: "ada@example.com" } } : { status: 401, body: {} },
      "GET /api/auth/links": { body: [{ ...LINK, disabled: false }] },
    });
    render(<App />);
    fireEvent.change(await screen.findByLabelText("Email"), {
      target: { value: "ada@example.com" },
    });
    const password = screen.getByLabelText("Password");
    fireEvent.change(password, { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong email or password.");

    fireEvent.change(password, { target: { value: "right password" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("link", { name: "Manage" })).toHaveAttribute(
      "href",
      "/manage/Ab12Cd3",
    );
  });

  it("claims a link from its full address", async () => {
    window.history.pushState({}, "", "/account");
    serve({
      "GET /api/auth/me": { body: { email: "ada@example.com" } },
      "GET /api/auth/links": { body: [] },
      "POST /api/links/Ab12Cd3/claim": { body: LINK },
    });
    render(<App />);
    fireEvent.change(await screen.findByLabelText("Short link or code"), {
      target: { value: "https://rcpt.example/Ab12Cd3+" },
    });
    fireEvent.change(screen.getByLabelText("Owner token"), { target: { value: "tok" } });
    fireEvent.click(screen.getByRole("button", { name: "Claim link" }));
    await waitFor(() => expect(sent("POST")[0]?.body).toEqual({ owner_token: "tok" }));
  });
});

describe("AccountPage security", () => {
  async function openSignedIn(routes: Parameters<typeof serve>[0]) {
    window.history.pushState({}, "", "/account");
    serve({
      "GET /api/auth/me": { body: { email: "ada@example.com" } },
      "GET /api/auth/links": { body: [] },
      ...routes,
    });
    render(<App />);
    await screen.findByLabelText("Current password");
  }

  const type = (label: string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });

  it("changes the password", async () => {
    await openSignedIn({ "POST /api/auth/password": { body: { email: "ada@example.com" } } });
    type("Current password", "old password");
    type("New password", "new password");
    fireEvent.click(screen.getByText("Save new password"));
    expect(await screen.findByText(/Password changed/)).toBeInTheDocument();
    expect(sent("POST")[0].body).toEqual({
      current_password: "old password",
      new_password: "new password",
    });
    expect(screen.getByLabelText("Current password")).toHaveValue("");
  });

  it("deletes the account only with the right password", async () => {
    await openSignedIn({
      "POST /api/auth/delete": (body: { current_password: string }) =>
        body.current_password === "right"
          ? { body: {} }
          : { status: 403, body: { detail: "The current password is wrong." } },
    });
    fireEvent.click(screen.getByLabelText(/Keep them working/));
    type("Password to confirm", "wrong");
    fireEvent.click(screen.getByText("Delete my account"));
    expect(await screen.findByRole("alert")).toHaveTextContent("The current password is wrong.");
    fireEvent.click(screen.getByLabelText(/Delete them/));
    type("Password to confirm", "right");
    fireEvent.click(screen.getByText("Delete my account"));
    expect(await screen.findByText("Your account has been deleted.")).toBeInTheDocument();
    expect(screen.queryByText(/Signed in as/)).not.toBeInTheDocument();
    expect(sent("POST").map((r) => r.body)).toEqual([
      { current_password: "wrong", delete_links: false },
      { current_password: "right", delete_links: true },
    ]);
  });
});

describe("Password reset", () => {
  it("is offered only when the server can send email", async () => {
    window.history.pushState({}, "", "/account");
    serve({ "GET /api/info": { body: { password_reset: false } } });
    render(<App />);
    await screen.findByRole("button", { name: "I need an account" });
    await waitFor(() => expect(requests.some((r) => r.path === "/api/info")).toBe(true));
    expect(screen.queryByRole("button", { name: "Forgot password?" })).not.toBeInTheDocument();
  });

  it("asks for a reset link", async () => {
    window.history.pushState({}, "", "/account");
    serve({
      "GET /api/info": { body: { password_reset: true } },
      "POST /api/auth/forgot": { status: 202, body: { accepted: true } },
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Forgot password?" }));
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ada@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Email me a reset link" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "If an account uses ada@example.com",
    );
    expect(sent("POST")[0].body).toEqual({ email: "ada@example.com" });
  });

  it("uses the token from the link and hides it from the address bar", async () => {
    window.history.pushState({}, "", "/reset#token=secret-token");
    serve({ "POST /api/auth/reset": { body: { email: "ada@example.com" } } });
    render(<App />);
    expect(window.location.href).not.toContain("secret-token");
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "a new password" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save new password" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Password changed");
    expect(sent("POST")[0].body).toEqual({
      token: "secret-token",
      new_password: "a new password",
    });
  });

  it("explains a link without a token", () => {
    window.history.pushState({}, "", "/reset");
    render(<App />);
    expect(screen.getByText("This link is incomplete")).toBeInTheDocument();
  });
});

it("reads codes from links and round-trips local times", () => {
  for (const input of ["Ab12Cd3", " https://rcpt.example/Ab12Cd3 ", "rcpt.example/Ab12Cd3+"]) {
    expect(parseCode(input)).toBe("Ab12Cd3");
  }
  const iso = "2030-06-01T10:30:00.000Z";
  expect(new Date(toLocalInput(iso)).toISOString()).toBe(iso);
});
