import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {}, sessionsApi: {}, chatApi: {}, workspaceApi: {},
  workbenchApi: { getRunReport: vi.fn() },
}));

import { useStore } from "@/lib/store";
import { workbenchApi } from "@/lib/api";
import { ToolCallCard } from "@/components/chat/ToolCallCard";
import { RUN_LINT, clone } from "./support/reportFixtures";

const SESSION = { id: "s1", name: "s1", model_name: "x", project_id: null, created_at: null, updated_at: null, total_tokens: 0, total_cost: 0 };

const card = (content: string) => (
  <ToolCallCard
    toolCall={{ id: "t1", name: "linter_tool", args: {} } as any}
    result={{ status: "success", content } as any}
  />
);

beforeEach(() => {
  vi.clearAllMocks();
  useStore.setState({ currentSession: SESSION as any, artifactCache: {}, runs: [] });
});

describe("chat card one-line record summary (mockup F)", () => {
  it("renders from the run-report cache with no fetch, once expanded", () => {
    const r = clone(RUN_LINT);
    useStore.setState({
      artifactCache: { [`report:${r.result.id}`]: { status: "ready", data: { ...r, fetchedAt: 1 }, terminal: false, error: null, lastAccess: 1 } } as any,
    });
    render(card(`Lint passed. (record: ${r.result.id})`));
    // The collapsed row is one plain line; the record's first check sits in
    // the expanded details with the call and its output.
    expect(screen.queryByTestId("tool-record-summary")).toBeNull();
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    const line = screen.getByTestId("tool-record-summary");
    expect(line).toHaveTextContent("Lint");
    expect(line.querySelector("[data-verdict]")!.getAttribute("data-verdict")).toBe(r.result.checks[0].verdict);
    expect(screen.getByRole("button", { name: "Open report" })).toBeInTheDocument();
    expect(workbenchApi.getRunReport).not.toHaveBeenCalled();
  });

  it("fetches lazily, once, only when the card is expanded", async () => {
    const r = clone(RUN_LINT);
    (workbenchApi.getRunReport as any).mockResolvedValue(r);
    render(card(`Lint passed. (record: ${r.result.id})`));
    expect(screen.queryByTestId("tool-record-summary")).toBeNull();
    expect(workbenchApi.getRunReport).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole("button")[0]);
    expect(await screen.findByTestId("tool-record-summary")).toHaveTextContent("Lint");
    expect(workbenchApi.getRunReport).toHaveBeenCalledTimes(1);
  });
});
