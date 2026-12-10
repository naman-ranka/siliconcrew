import { describe, it, expect, beforeEach, vi } from "vitest";
import { act, render, screen, fireEvent, within } from "@testing-library/react";

// One layout (bench-ui PR 2): the center always has a pinned first HOME tab —
// the workspace's Results (the design report). It is never "Nothing open":
// closing the last tab lands on Results, and opening the `report` key focuses
// home instead of a duplicate tab.

vi.mock("@/lib/api", () => ({
  projectsApi: {},
  sessionsApi: {},
  threadsApi: {},
  modelsApi: {},
  chatApi: {},
  workspaceApi: {},
  workbenchApi: {},
}));
// Keep viewers out of it: the tab model is what is under test.
vi.mock("@/components/workbench/viewers/CodeArtifact", () => ({
  CodeArtifact: ({ path }: { path: string }) => <div data-testid="code-viewer">{path}</div>,
}));

import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { openArtifact } from "@/lib/openArtifact";
import { ArtifactCenter } from "@/components/workbench/ArtifactCenter";

const home = <div data-testid="results-home">design report</div>;

beforeEach(() => {
  localStorage.clear();
  useWorkbenchUiStore.setState({ perSession: {}, flashKey: null });
  useStore.setState({ currentSession: { id: "s1" } as never });
});

describe("ArtifactCenter: Results home tab", () => {
  it("opens on Results with no tabs — never 'Nothing open'", () => {
    render(<ArtifactCenter homeSlot={home} homeLabel="Results" />);
    const tab = screen.getByTestId("artifact-home-tab");
    expect(tab).toHaveTextContent("Results");
    expect(tab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("results-home")).toBeVisible();
    expect(screen.queryByText("Nothing open")).toBeNull();
    // The agent-shell footer is gone.
    expect(screen.queryByText(/Back to index/)).toBeNull();
  });

  it("a file tab takes focus; closing the last tab lands back on Results", () => {
    render(<ArtifactCenter homeSlot={home} homeLabel="Results" />);
    act(() => openArtifact("s1", "code:uart_core.v"));
    expect(screen.getByTestId("artifact-home-tab")).toHaveAttribute("aria-selected", "false");
    expect(screen.getByTestId("artifact-panel-home")).toHaveClass("hidden");
    const strip = screen.getByRole("tablist");
    fireEvent.click(within(strip).getByRole("button", { name: "Close uart_core.v" }));
    expect(screen.getByTestId("artifact-home-tab")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("artifact-panel-home")).not.toHaveClass("hidden");
  });

  it("opening the `report` key focuses home and flashes it (no duplicate tab)", () => {
    render(<ArtifactCenter homeSlot={home} homeLabel="Results" />);
    act(() => openArtifact("s1", "code:a.v"));
    act(() => openArtifact("s1", "report"));
    const ui = useWorkbenchUiStore.getState().perSession.s1;
    expect(ui.openTabs).toEqual(["code:a.v"]);
    expect(ui.activeTab).toBeNull();
    expect(screen.getByTestId("artifact-home-tab")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("artifact-home-tab")).toHaveClass("animate-flash");
    // Exactly one tab says Results.
    expect(screen.getAllByRole("tab").filter((t) => t.textContent === "Results")).toHaveLength(1);
  });
});
