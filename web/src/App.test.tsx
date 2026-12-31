import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { App } from "./App";

describe("App", () => {
  it("renders the Receipts heading and promise limit notice", () => {
    render(<App />);
    expect(screen.getByRole("heading", { name: "Receipts" })).toBeInTheDocument();
    expect(screen.getByText(/what our server saw/i)).toBeInTheDocument();
  });
});
