import { describe, it, expect } from "vitest";
import { render } from "@testing-library/react";
import { Logo } from "@/components/branding/Logo";

// The home page's hero strip and footer were removed with the bench-ui home
// (plans/bench-ui.md PR 1: a quiet table, repo + issues stay in the top bar).
describe("Logo", () => {
  it("renders a themeable svg mark (currentColor stroke)", () => {
    const { container } = render(<Logo />);
    const svg = container.querySelector("svg");
    expect(svg).not.toBeNull();
    expect(svg?.getAttribute("stroke")).toBe("currentColor");
  });
});
