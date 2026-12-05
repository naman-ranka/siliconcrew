import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {},
  sessionsApi: {},
  chatApi: {},
  workspaceApi: {},
  workbenchApi: {},
}));

import { useStore } from "@/lib/store";
import { FileExplorer } from "@/components/workbench/FileExplorer";
import { BottomDock } from "@/components/workbench/BottomDock";
import type { ActivityEvent } from "@/types";

const SESSION = {
  id: "s1",
  name: "s1",
  model_name: "x",
  project_id: null,
  created_at: null,
  updated_at: null,
  total_tokens: 0,
  total_cost: 0,
};

beforeEach(() => {
  useStore.setState({
    currentSession: SESSION as any,
    manifest: {
      sessionId: "s1",
      files: [
        { name: "decoder.v", role: "rtl", path: "decoder.v" },
        { name: "decoder_tb.v", role: "tb", path: "decoder_tb.v" },
      ],
      synthTop: "decoder",
      simTop: "decoder_tb",
      clockPeriodNs: 10,
      platform: "sky130hd",
    },
    runs: [],
    runsLoading: false,
    lintResult: null,
    synthJob: null,
    // Seed the lazy tree so FileExplorer renders without fetching.
    dirCache: {
      "": {
        status: "ready",
        entries: [
          { name: "decoder.v", path: "decoder.v", kind: "file" },
          { name: "decoder_tb.v", path: "decoder_tb.v", kind: "file" },
        ],
        error: null,
      },
    },
    activity: { serverEvents: [], localEvents: [], status: "ready", nextBefore: null, error: null },
  });
});

describe("FileExplorer", () => {
  it("renders the workspace tree from the dirCache with manifest role badges", () => {
    // jsdom reports 0x0 boxes, which makes @tanstack/react-virtual render no
    // rows — give the scroll viewport a real size so the tree materializes.
    const hSpy = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(600);
    const wSpy = vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(300);
    render(<FileExplorer />);
    expect(screen.getByText("Explorer")).toBeInTheDocument();
    expect(screen.getByText("decoder.v")).toBeInTheDocument();
    expect(screen.getByText("decoder_tb.v")).toBeInTheDocument();
    // Root files carry their manifest roles.
    expect(screen.getByText("RTL")).toBeInTheDocument();
    expect(screen.getByText("TB")).toBeInTheDocument();
    hSpy.mockRestore();
    wSpy.mockRestore();
  });
});

describe("FileExplorer — platform files hidden by default", () => {
  it("hides plumbing until Show all files, persisted per session", async () => {
    const { useWorkbenchUiStore } = await import("@/lib/workbenchUiStore");
    useWorkbenchUiStore.setState({ perSession: {} });
    useStore.setState({
      dirCache: {
        "": {
          status: "ready",
          entries: [
            { name: "sim_runs", path: "sim_runs", kind: "dir" },
            { name: "attempt_events.jsonl", path: "attempt_events.jsonl", kind: "file" },
            { name: "manifest.json", path: "manifest.json", kind: "file" },
            { name: ".sc_binaries.json", path: ".sc_binaries.json", kind: "file" },
            { name: "decoder.v", path: "decoder.v", kind: "file" },
          ],
          error: null,
        },
      } as any,
    });
    const hSpy = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(600);
    const wSpy = vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(300);
    render(<FileExplorer />);
    expect(screen.getByText("decoder.v")).toBeInTheDocument();
    for (const n of ["sim_runs", "attempt_events.jsonl", "manifest.json", ".sc_binaries.json"]) {
      expect(screen.queryByText(n)).toBeNull();
    }
    const toggle = screen.getByRole("button", { name: "Show all files" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(toggle);
    for (const n of ["sim_runs", "attempt_events.jsonl", "manifest.json", ".sc_binaries.json"]) {
      expect(screen.getByText(n)).toBeInTheDocument();
    }
    expect(screen.getByRole("button", { name: "Hide platform files" })).toHaveAttribute("aria-pressed", "true");
    expect(useWorkbenchUiStore.getState().perSession.s1?.showAllFiles).toBe(true);
    hSpy.mockRestore();
    wSpy.mockRestore();
  });

  it("⌘P still offers hidden files: quick-open reads the path index, not the tree", async () => {
    (globalThis as { ResizeObserver?: unknown }).ResizeObserver ??= class {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
    Element.prototype.scrollIntoView ??= function scrollIntoView() {};
    const { useWorkbenchUiStore } = await import("@/lib/workbenchUiStore");
    const { QuickOpen } = await import("@/components/workbench/QuickOpen");
    useWorkbenchUiStore.setState({ perSession: {}, quickOpenOpen: true });
    useStore.setState({
      pathIndex: { status: "ready", paths: ["decoder.v", "attempt_log.json"], truncated: false } as any,
      loadPathIndex: async () => {},
    } as any);
    render(<QuickOpen />);
    expect(screen.getByText("attempt_log.json")).toBeInTheDocument();
    useWorkbenchUiStore.setState({ quickOpenOpen: false });
  });

  it("a root of only platform files says so, with a way to show them", async () => {
    const { useWorkbenchUiStore } = await import("@/lib/workbenchUiStore");
    useWorkbenchUiStore.setState({ perSession: {} });
    useStore.setState({
      dirCache: {
        "": {
          status: "ready",
          entries: [{ name: "attempt_log.json", path: "attempt_log.json", kind: "file" }],
          error: null,
        },
      } as any,
    });
    render(<FileExplorer />);
    expect(screen.getByText(/only platform files, which are hidden/)).toBeInTheDocument();
  });
});

describe("BottomDock", () => {
  it("shows Activity/Runs tabs with counts and lists runs on the Runs tab", () => {
    const ev: ActivityEvent = {
      id: "ev1",
      ts: new Date().toISOString(),
      source: "user",
      tool: "linter_tool",
      args: {},
      status: "ok",
      resultSummary: "passed",
      durationMs: 120,
      runId: null,
      threadId: null,
    };
    useStore.setState({
      runs: [
        {
          id: "sim_0001",
          kind: "sim",
          status: "failed",
          createdAt: new Date().toISOString(),
          top: "decoder_tb",
          pinned: false,
          failure: { type: "test_failed", timeNs: 240 },
        },
      ] as any,
      activity: {
        serverEvents: [ev],
        localEvents: [],
        status: "ready",
        nextBefore: null,
        error: null,
      },
    });

    render(<BottomDock />);
    expect(screen.getByRole("button", { name: /Activity/ })).toBeInTheDocument();

    // Switch to the Runs tab — the sim run row shows up with its failure time.
    fireEvent.click(screen.getByRole("button", { name: /Runs/ }));
    expect(screen.getByText("sim_0001")).toBeInTheDocument();
    expect(screen.getByText(/failed @ 240ns/)).toBeInTheDocument();
  });

  it("running synth rows show the LAST-KNOWN stage (synthJob), started-ago, and a Refresh button", () => {
    useStore.setState({
      runs: [
        {
          id: "synth_0001",
          kind: "synth",
          status: "running",
          createdAt: new Date(Date.now() - 5 * 60_000).toISOString(),
          top: "decoder",
          pinned: false,
        },
      ] as any,
      // Last-known status — fed only by Refresh/status responses, never a poller.
      synthJob: { runId: "synth_0001", status: "running", currentStage: "place" },
    });

    render(<BottomDock />);
    fireEvent.click(screen.getByRole("button", { name: /Runs/ }));
    expect(screen.getByText("synth_0001")).toBeInTheDocument();
    expect(screen.getByText(/place/)).toBeInTheDocument(); // last-known stage
    expect(screen.getByText(/started 5m ago/)).toBeInTheDocument(); // honest staleness
    expect(screen.getByLabelText("Refresh status of synth_0001")).toBeInTheDocument();
  });

  it("failed sim row without a pass marker names the expected marker (F11)", () => {
    useStore.setState({
      runs: [
        {
          id: "sim_0002",
          kind: "sim",
          status: "failed",
          createdAt: new Date().toISOString(),
          top: "decoder_tb",
          pinned: false,
          // The TB printed a PASS-ish line but not the exact grepped marker.
          passMarkerFound: false,
          passMarker: "TEST PASSED",
          stdoutTail: "ALL TESTS PASSED\n",
        },
      ] as any,
      synthJob: null,
    });

    render(<BottomDock />);
    fireEvent.click(screen.getByRole("button", { name: /Runs/ }));
    expect(screen.getByText('no pass marker — expected "TEST PASSED"')).toBeInTheDocument();
  });

  it("failed synth row shows the failing stage and one-line notes (F12)", () => {
    useStore.setState({
      runs: [
        {
          id: "synth_0002",
          kind: "synth",
          status: "failed",
          createdAt: new Date().toISOString(),
          top: "decoder",
          pinned: false,
          currentStage: "cts",
          checkNotes: "clock tree synthesis crashed (SIGILL)",
        },
      ] as any,
      synthJob: null,
    });

    render(<BottomDock />);
    fireEvent.click(screen.getByRole("button", { name: /Runs/ }));
    expect(screen.getByText(/@ cts/)).toBeInTheDocument();
    expect(screen.getByText("clock tree synthesis crashed (SIGILL)")).toBeInTheDocument();
  });
});
