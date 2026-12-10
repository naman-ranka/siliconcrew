import { describe, it, expect } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { LandingFooter } from "@/components/branding/LandingFooter";
import { Logo } from "@/components/branding/Logo";
import { REPO_URL, ISSUES_URL, DOCS_URL, LICENSE_URL } from "@/components/branding/links";

describe("Logo", () => {
  it("renders a themeable svg mark (currentColor stroke)", () => {
    const { container } = render(<Logo />);
    const svg = container.querySelector("svg");
    expect(svg).not.toBeNull();
    expect(svg?.getAttribute("stroke")).toBe("currentColor");
  });
});

describe("LandingFooter", () => {
  it("carries the standard OSS links with real hrefs", () => {
    render(<LandingFooter />);
    const footer = screen.getByTestId("landing-footer");
    expect(within(footer).getByRole("link", { name: /GitHub/i })).toHaveAttribute("href", REPO_URL);
    expect(within(footer).getByRole("link", { name: /Issues/i })).toHaveAttribute("href", ISSUES_URL);
    expect(within(footer).getByRole("link", { name: /Docs/i })).toHaveAttribute("href", DOCS_URL);
    expect(within(footer).getByRole("link", { name: /License/i })).toHaveAttribute("href", LICENSE_URL);
  });

  it("mentions the MIT license honestly", () => {
    render(<LandingFooter />);
    expect(screen.getByText(/MIT-licensed/)).toBeInTheDocument();
  });
});
