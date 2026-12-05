import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";

// The URL is the source of truth for the view: /w/{sid} with no ?view=
// renders the Agent view; ?view=ide renders the IDE.

let search = new URLSearchParams();
vi.mock("next/navigation", () => ({
  useParams: () => ({ sid: ["demo"] }),
  useSearchParams: () => search,
}));
vi.mock("@/components/workbench/Workbench", () => ({
  Workbench: ({ sessionId, view }: { sessionId: string; view: string }) => (
    <div data-testid="wb">{`${sessionId}:${view}`}</div>
  ),
}));

import Page from "@/app/w/[...sid]/page";

describe("/w/[...sid] view param", () => {
  it.each([
    ["", "agent"],
    ["view=agent", "agent"],
    ["view=ide", "ide"],
    ["view=nonsense", "agent"],
  ])("?%s renders the %s view", (qs, view) => {
    search = new URLSearchParams(qs);
    render(<Page />);
    expect(screen.getByTestId("wb")).toHaveTextContent(`demo:${view}`);
  });
});
