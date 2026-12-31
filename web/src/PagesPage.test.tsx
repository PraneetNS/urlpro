import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";

afterEach(() => {
  vi.restoreAllMocks();
  window.history.pushState({}, "", "/");
});

it("builds a page from the owner's links", async () => {
  const posted: unknown[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    if (init?.method === "POST") {
      posted.push(JSON.parse(String(init.body)));
      return new Response("{}", { status: 201 });
    }
    const links = ["one", "two"].map((code) => ({
      code,
      domain: null,
      short_url: `https://rcpt.example/${code}`,
      target_url: `https://${code}.example/`,
    }));
    const isLinks = String(input).endsWith("/api/auth/links");
    return new Response(JSON.stringify(isLinks ? links : []));
  });
  window.history.pushState({}, "", "/pages");
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "New page" }));
  await screen.findByRole("option", { name: /two/ });
  fireEvent.change(screen.getByLabelText(/Page address/), { target: { value: "ada" } });
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Ada" } });
  for (const code of ["one", "two"]) {
    fireEvent.change(screen.getByLabelText("Add one of your links"), {
      target: { value: `/${code}` },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add link" }));
  }
  fireEvent.click(screen.getByRole("button", { name: "Move two.example up" }));
  fireEvent.change(screen.getByLabelText("Label for /two"), { target: { value: "Second" } });
  fireEvent.click(screen.getByRole("button", { name: "Save page" }));
  await waitFor(() =>
    expect(posted).toEqual([
      {
        slug: "ada",
        title: "Ada",
        bio: "",
        items: [
          { title: "Second", code: "two", domain: null },
          { title: "one.example", code: "one", domain: null },
        ],
      },
    ]),
  );
});
