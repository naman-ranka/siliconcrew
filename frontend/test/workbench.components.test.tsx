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
import { RunsSection } from "@/components/workbench/RunsPane";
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

describe("FileExplorer — internal files hidden by default", () => {
  const seedRoot = () =>
    useStore.setState({
      dirCache: {
        "": {
          status: "ready",
          entries: [
            { name: "sim_runs", path: "sim_runs", kind: "dir" },
            { name: "synth_runs", path: "synth_runs", kind: "dir" },
            { name: "attempt_events.jsonl", path: "attempt_events.jsonl", kind: "file" },
            { name: "attempt_log.json", path: "attempt_log.json", kind: "file" },
            { name: "manifest.json", path: "manifest.json", kind: "file" },
            { name: "report_notes.jsonl", path: "report_notes.jsonl", kind: "file" },
            { name: "decoder.v", path: "decoder.v", kind: "file" },
          ],
          error: null,
        },
      } as any,
    });
  const INTERNAL = ["attempt_events.jsonl", "attempt_log.json", "manifest.json", "report_notes.jsonl"];

  it("hides the four internal files behind 'N internal files hidden · show'; run dirs stay", async () => {
    const { useWorkbenchUiStore } = await import("@/lib/workbenchUiStore");
    useWorkbenchUiStore.setState({ perSession: {}, showInternalFiles: false });
    seedRoot();
    const hSpy = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(600);
    const wSpy = vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(300);
    render(<FileExplorer />);
    expect(screen.getByText("decoder.v")).toBeInTheDocument();
    expect(screen.getByText("sim_runs")).toBeInTheDocument();
    expect(screen.getByText("synth_runs")).toBeInTheDocument();
    for (const n of INTERNAL) expect(screen.queryByText(n)).toBeNull();
    expect(screen.getByText(/4 internal files hidden/)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("explorer-internal-toggle"));
    for (const n of INTERNAL) expect(screen.getByText(n)).toBeInTheDocument();
    // Global (not per session) and persisted.
    expect(useWorkbenchUiStore.getState().showInternalFiles).toBe(true);
    expect(JSON.parse(localStorage.getItem("sc-workbench-ui")!).state.showInternalFiles).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Hide internal files" }));
    for (const n of INTERNAL) expect(screen.queryByText(n)).toBeNull();
    hSpy.mockRestore();
    wSpy.mockRestore();
  });

  it("no hint row when the workspace has no internal files", async () => {
    const { useWorkbenchUiStore } = await import("@/lib/workbenchUiStore");
    useWorkbenchUiStore.setState({ perSession: {}, showInternalFiles: false });
    render(<FileExplorer />);
    expect(screen.queryByTestId("explorer-internal-toggle")).toBeNull();
  });
});

describe("BottomDock (Activity) + RunsSection (left column)", () => {
  it("the dock is Activity only; the Runs section lists runs with their one fact", () => {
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

    const dock = render(<BottomDock />);
    expect(screen.getByRole("button", { name: /Activity/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Runs/ })).toBeNull();
    dock.unmount();

    render(<RunsSection />);
    expect(screen.getByTestId("runs-count")).toHaveTextContent("1");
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

    render(<RunsSection />);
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

    render(<RunsSection />);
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

    render(<RunsSection />);
    expect(screen.getByText(/failed @ cts/)).toBeInTheDocument();
    expect(screen.getByText("clock tree synthesis crashed (SIGILL)")).toBeInTheDocument();
  });

  it("a finished synth that failed timing reads as a failed check, with its negative slack (persona r2)", () => {
    useStore.setState({
      runs: [
        {
          id: "synth_0003",
          kind: "synth",
          status: "failed",
          createdAt: new Date().toISOString(),
          top: "alu4",
          pinned: false,
          currentStage: "finish",
          checkNotes: "timing not met: setup slack -0.12 ns",
          failedChecks: ["timing"],
          ppa: { cells: 237, worstSlackNs: -0.12, wnsNs: -0.12, timingMet: false },
        },
      ] as any,
      synthJob: null,
    });

    render(<RunsSection />);
    expect(screen.getByText("timing failed")).toBeInTheDocument();
    expect(screen.queryByText(/failed @ finish/)).toBeNull();
    expect(screen.getByTestId("run-slack-pill").textContent).toContain("-0.12");
  });

  it("a flow that crashed mid-PnR keeps 'failed @ stage' even with synth metrics (Codex P2)", () => {
    useStore.setState({
      runs: [
        {
          id: "synth_0004",
          kind: "synth",
          status: "failed",
          createdAt: new Date().toISOString(),
          top: "alu4",
          pinned: false,
          currentStage: "cts",
          failedChecks: [],
          ppa: { cells: 237 },
        },
      ] as any,
      synthJob: null,
    });
    render(<RunsSection />);
    expect(screen.getByText(/failed @ cts/)).toBeInTheDocument();
  });
});

describe("RunsSection: collapsible, compact, revealable (bench-ui A8)", () => {
  const synthPassed = {
    id: "synth_0003",
    kind: "synth",
    status: "passed",
    createdAt: new Date(Date.now() - 7 * 86_400_000).toISOString(),
    top: "uart_core",
    pinned: false,
    ppa: { worstSlackNs: 7.54, cells: 303 },
  };

  beforeEach(async () => {
    const { useWorkbenchUiStore } = await import("@/lib/workbenchUiStore");
    useWorkbenchUiStore.setState({ perSession: {} });
  });

  it("a passed synth row reads slack · cells with a short age; Compare + Refresh live in the header", () => {
    useStore.setState({ runs: [synthPassed] as any, synthJob: null });
    render(<RunsSection />);
    const row = screen.getByRole("button", { name: "Open run synth_0003" });
    expect(row).toHaveTextContent("+7.540 ns"); // SlackPill: the report's own formatting
    expect(row).toHaveTextContent("303 cells");
    expect(row).toHaveTextContent("7d");
    expect(screen.getByRole("button", { name: "Compare runs" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh runs" })).toBeInTheDocument();
  });

  it("collapses to its 'Runs N' header; revealRuns() expands it again", async () => {
    const { useWorkbenchUiStore } = await import("@/lib/workbenchUiStore");
    useStore.setState({ runs: [synthPassed] as any, synthJob: null });
    render(<RunsSection />);
    fireEvent.click(screen.getByRole("button", { name: "Collapse runs" }));
    expect(screen.queryByText("synth_0003")).toBeNull();
    expect(screen.getByTestId("runs-count")).toHaveTextContent("1");
    expect(useWorkbenchUiStore.getState().perSession.s1.runsCollapsed).toBe(true);

    const { act } = await import("@testing-library/react");
    act(() => useWorkbenchUiStore.getState().revealRuns("s1"));
    expect(screen.getByText("synth_0003")).toBeInTheDocument();
  });

  it("the kind filter cycles all → sim → synth", () => {
    useStore.setState({
      runs: [synthPassed, { id: "sim_0007", kind: "sim", status: "passed", mode: "post_synth", createdAt: null, top: "tb", pinned: false }] as any,
      synthJob: null,
    });
    render(<RunsSection />);
    expect(screen.getByText("gate · passed")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("runs-kind-filter")); // → sim
    expect(screen.queryByText("synth_0003")).toBeNull();
    expect(screen.getByText("sim_0007")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("runs-kind-filter")); // → synth
    expect(screen.queryByText("sim_0007")).toBeNull();
    expect(screen.getByText("synth_0003")).toBeInTheDocument();
  });

  it("a session switch resets the kind filter (it never leaks into another session)", async () => {
    const { act } = await import("@testing-library/react");
    useStore.setState({
      currentSession: { id: "s1", name: "s1" } as any,
      runs: [synthPassed, { id: "sim_0007", kind: "sim", status: "passed", mode: "post_synth", createdAt: null, top: "tb", pinned: false }] as any,
      synthJob: null,
    });
    render(<RunsSection />);
    fireEvent.click(screen.getByTestId("runs-kind-filter")); // → sim
    expect(screen.getByTestId("runs-kind-filter")).toHaveTextContent("sim");
    act(() => useStore.setState({ currentSession: { id: "s2", name: "s2" } as any }));
    expect(screen.getByTestId("runs-kind-filter")).toHaveTextContent("all");
    expect(screen.getByText("synth_0003")).toBeInTheDocument();
    // …and coming back starts clean too.
    act(() => useStore.setState({ currentSession: { id: "s1", name: "s1" } as any }));
    expect(screen.getByTestId("runs-kind-filter")).toHaveTextContent("all");
  });
});
