import { describe, it, expect, beforeEach, vi } from "vitest";

// Mock the API layer so the store tests run with no backend (Tier 1, jsdom).
vi.mock("@/lib/api", () => {
  return {
    projectsApi: { list: vi.fn().mockResolvedValue([]) },
    sessionsApi: { list: vi.fn().mockResolvedValue([]) },
    chatApi: {},
    workspaceApi: {
      listFiles: vi.fn().mockResolvedValue([]),
      listWaveforms: vi.fn().mockResolvedValue([]),
      listLayouts: vi.fn().mockResolvedValue({ layouts: [], missing_binaries: [] }),
      listSchematics: vi.fn().mockResolvedValue([]),
      listSynthesisRuns: vi.fn().mockResolvedValue([]),
      getWaveform: vi.fn().mockResolvedValue({ filename: "x.vcd", endtime: 240, signals: [] }),
    },
    workbenchApi: {
      getManifest: vi.fn(),
      updateManifest: vi.fn(),
      uploadFiles: vi.fn(),
      lint: vi.fn(),
      simulate: vi.fn(),
      synthesize: vi.fn(),
      listRuns: vi.fn(),
      getRun: vi.fn(),
      getRunStatus: vi.fn(),
      pinRun: vi.fn(),
      compareRuns: vi.fn(),
      getDesignReport: vi.fn(),
      getRunReport: vi.fn(),
    },
  };
});

import { useStore } from "@/lib/store";
import { workbenchApi, workspaceApi } from "@/lib/api";
import { DESIGN_REPORT, clone } from "./support/reportFixtures";

const SESSION = {
  id: "s1",
  name: "s1",
  model_name: "claude-sonnet-4-6",
  project_id: null,
  created_at: null,
  updated_at: null,
  total_tokens: 0,
  total_cost: 0,
};

beforeEach(() => {
  vi.clearAllMocks();
  useStore.setState({
    currentSession: SESSION as any,
    runs: [],
    selectedRunId: null,
    lintResult: null,
    manifest: null,
    activeArtifactTab: "spec",
    selectedWaveform: null,
  });
});

// (Tool execution — lint/sim/synth — moved to lib/commands.ts; the old
// runLint/runSim/runSynth store actions and the console log were removed
// with the v1 chrome.)

describe("workbench store: selectRun loads the sim waveform", () => {
  it("selecting a sim run loads its isolated VCD and shows the waveform tab", async () => {
    const simRun = {
      id: "sim_0001",
      kind: "sim" as const,
      status: "failed" as const,
      createdAt: new Date().toISOString(),
      top: "cpu_tb",
      pinned: false,
      vcdPath: "sim_runs/sim_0001/dump.vcd",
      failure: { type: "test_failed", firstFailureLine: "ERROR", timeNs: 240 },
    };
    useStore.setState({ runs: [simRun] as any });

    await useStore.getState().selectRun("sim_0001");

    const s = useStore.getState();
    expect(s.selectedRunId).toBe("sim_0001");
    expect(s.activeArtifactTab).toBe("waveform");
    expect(workspaceApi.getWaveform).toHaveBeenCalledWith("s1", "sim_runs/sim_0001/dump.vcd");
    expect(s.selectedWaveform).toBe("sim_runs/sim_0001/dump.vcd");
  });
});

describe("workbench store: selectRun on a synth run", () => {
  it("selects it without fetching or switching tabs (reports are computed on read by their tab)", async () => {
    const synthRun = {
      id: "synth_0002",
      kind: "synth" as const,
      status: "passed" as const,
      createdAt: new Date().toISOString(),
      top: "cpu_top",
      pinned: false,
    };
    useStore.setState({ runs: [synthRun] as any });

    await useStore.getState().selectRun("synth_0002");

    const s = useStore.getState();
    expect(s.selectedRunId).toBe("synth_0002");
    expect(s.selectedSynthesisRunId).toBe("synth_0002");
    expect(s.activeArtifactTab).toBe("spec");
    expect(workbenchApi.getRunReport).not.toHaveBeenCalled();
    expect(workbenchApi.getDesignReport).not.toHaveBeenCalled();
  });
});

describe("workbench store: design report slice (SWR)", () => {
  const SESSION_B = { ...SESSION, id: "s2", name: "s2" };

  beforeEach(() => {
    useStore.setState({
      designReport: { status: "empty", data: null, error: null, fetchedAt: null },
    });
  });

  it("loads the report and stamps when it was read", async () => {
    (workbenchApi.getDesignReport as any).mockResolvedValue(clone(DESIGN_REPORT));
    await useStore.getState().loadDesignReport();
    const slice = useStore.getState().designReport;
    expect(workbenchApi.getDesignReport).toHaveBeenCalledWith("s1");
    expect(slice.status).toBe("ready");
    expect(slice.data?.checks.length).toBe(DESIGN_REPORT.checks.length);
    expect(typeof slice.fetchedAt).toBe("number");
  });

  it("a refetch error never blanks a populated report", async () => {
    (workbenchApi.getDesignReport as any).mockResolvedValueOnce(clone(DESIGN_REPORT));
    await useStore.getState().loadDesignReport();
    const fetchedAt = useStore.getState().designReport.fetchedAt;
    (workbenchApi.getDesignReport as any).mockRejectedValueOnce(new Error("HTTP 500"));
    await useStore.getState().loadDesignReport();
    const slice = useStore.getState().designReport;
    expect(slice.status).toBe("error");
    expect(slice.error).toContain("500");
    expect(slice.data).not.toBeNull();
    expect(slice.data?.design.top).toBe("counter");
    // The honest "checked Xm ago" keeps pointing at the last SUCCESSFUL read.
    expect(slice.fetchedAt).toBe(fetchedAt);
  });

  it("a response for a session the user switched away from is dropped", async () => {
    let resolve!: (v: unknown) => void;
    (workbenchApi.getDesignReport as any).mockReturnValueOnce(new Promise((r) => (resolve = r)));
    const p = useStore.getState().loadDesignReport();
    // Switch to B mid-flight (the session-switch reset is what selectSession does).
    useStore.setState({
      currentSession: SESSION_B as any,
      designReport: { status: "empty", data: null, error: null, fetchedAt: null },
    });
    resolve(clone(DESIGN_REPORT));
    await p;
    expect(useStore.getState().designReport.data).toBeNull();
    expect(useStore.getState().designReport.status).toBe("empty");
  });

  it("a revalidate landing after the flight's last check still gets its trailing read", async () => {
    // Review 2 (PR 145), extra B: the flight's body finished (no rerun asked),
    // but singleFlight's .finally has not cleared it yet. A revalidate that
    // runs in that window joins the finished flight; it must still read again.
    let resolveFirst!: (v: unknown) => void;
    const first = new Promise((r) => (resolveFirst = r));
    (workbenchApi.getDesignReport as any)
      .mockReturnValueOnce(first)
      .mockResolvedValue(clone(DESIGN_REPORT));
    const p1 = useStore.getState().loadDesignReport();
    let p2: Promise<void> | null = null;
    // Registered after the store's own await on `first`: runs right after the
    // flight's body returns, before the .finally that clears the flight.
    first.then(() => {
      p2 = useStore.getState().loadDesignReport();
    });
    resolveFirst(clone(DESIGN_REPORT));
    await p1;
    await p2;
    expect(workbenchApi.getDesignReport).toHaveBeenCalledTimes(2);
  });

  it("a runs refresh re-reads the design report only once it has been read", async () => {
    (workbenchApi.listRuns as any).mockResolvedValue([]);
    await useStore.getState().loadRuns();
    expect(workbenchApi.getDesignReport).not.toHaveBeenCalled();

    (workbenchApi.getDesignReport as any).mockResolvedValue(clone(DESIGN_REPORT));
    await useStore.getState().loadDesignReport();
    expect(workbenchApi.getDesignReport).toHaveBeenCalledTimes(1);
    await useStore.getState().loadRuns();
    await Promise.resolve();
    expect(workbenchApi.getDesignReport).toHaveBeenCalledTimes(2);
  });
});

describe("workbench store: setFileRole", () => {
  it("persists a role override via the manifest endpoint", async () => {
    (workbenchApi.updateManifest as any).mockResolvedValue({
      sessionId: "s1",
      files: [{ name: "harness.v", role: "tb", path: "harness.v" }],
      synthTop: "",
      simTop: "harness",
      clockPeriodNs: 10,
      platform: "sky130hd",
    });

    await useStore.getState().setFileRole("harness.v", "tb");

    expect(workbenchApi.updateManifest).toHaveBeenCalledWith("s1", {
      files: [{ name: "harness.v", role: "tb" }],
    });
    expect(useStore.getState().manifest?.files[0].role).toBe("tb");
  });
});

describe("workbench store: refreshWorkspace surfaces load failures", () => {
  it("sets workspaceError when listFiles fails (not a silent empty workspace)", async () => {
    (workspaceApi.listFiles as any).mockRejectedValueOnce(new Error("Session not found"));
    useStore.setState({ workspaceError: null });

    await useStore.getState().refreshWorkspace();

    expect(useStore.getState().workspaceError).toMatch(/couldn't load/i);
  });

  it("clears workspaceError on a successful load", async () => {
    (workspaceApi.listFiles as any).mockResolvedValue([]);
    useStore.setState({ workspaceError: "stale error" });

    await useStore.getState().refreshWorkspace();

    expect(useStore.getState().workspaceError).toBeNull();
  });
});

describe("workbench store: pinRun", () => {
  it("optimistically updates the pinned flag", async () => {
    useStore.setState({
      runs: [{ id: "sim_0001", kind: "sim", status: "passed", createdAt: null, top: "tb", pinned: false }] as any,
    });
    (workbenchApi.pinRun as any).mockResolvedValue({ ok: true, runId: "sim_0001", pinned: true });

    await useStore.getState().pinRun("sim_0001", true);

    expect(useStore.getState().runs[0].pinned).toBe(true);
  });
});
