import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, within, fireEvent } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {},
  sessionsApi: {},
  chatApi: {},
  workspaceApi: {},
  workbenchApi: {},
}));

import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { DesignReportView } from "@/components/workbench/report/DesignReportView";
import { ResultView } from "@/components/workbench/report/ResultView";
import { ReportArtifact } from "@/components/workbench/viewers/ReportArtifact";
import { artifactKeyForReportArtifact, parseUtc } from "@/components/workbench/report/format";
import { DESIGN_REPORT, RUN_LINT, RUN_SIM, RUN_SYNTH, clone } from "./support/reportFixtures";
import type { DesignReport, RunReport } from "@/types";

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

const noop = () => {};

function renderDesign(report: DesignReport, extra: Partial<Parameters<typeof DesignReportView>[0]> = {}) {
  return render(
    <DesignReportView report={report} onRefresh={noop} busy={false} fetchedAt={Date.now()} error={null} {...extra} />
  );
}

function renderResult(report: RunReport) {
  return render(<ResultView report={report} onRefresh={noop} busy={false} fetchedAt={Date.now()} error={null} />);
}

beforeEach(() => {
  useStore.setState({
    currentSession: SESSION as any,
    runs: [],
    synthJob: null,
    artifactCache: {},
    designReport: { status: "empty", data: null, error: null, fetchedAt: null },
  });
});

describe("DesignReportView", () => {
  it("renders a 'none' verdict as 'no verdict' with its reason — never as a pass", () => {
    renderDesign(clone(DESIGN_REPORT));
    const timing = screen.getByTestId("report-check-timing");
    const mark = timing.querySelector("[data-verdict]")!;
    expect(mark.getAttribute("data-verdict")).toBe("none");
    expect(mark.getAttribute("aria-label")).toBe("no verdict");
    expect(mark.textContent).not.toBe("✓");
    expect(within(timing).getByText(/no verdict: the reports carry no worst-slack line/)).toBeInTheDocument();
    expect(within(timing).queryByLabelText("pass")).toBeNull();
  });

  it("shows current / stale / unverified freshness with the backend's reason", () => {
    const r = clone(DESIGN_REPORT);
    r.checks[1].freshness = "stale";
    r.checks[1].freshness_reason = "counter.v changed";
    renderDesign(r);
    const lint = screen.getByTestId("report-check-lint");
    expect(lint.querySelector("[data-freshness]")!.getAttribute("data-freshness")).toBe("current");
    const sim = screen.getByTestId("report-check-sim.rtl");
    expect(within(sim).getByText("stale")).toBeInTheDocument();
    // One stale row with its own reason: said inline, no banner.
    expect(within(sim).getByTestId("row-stale-reason")).toHaveTextContent("stale: counter.v changed");
    expect(screen.queryByTestId("report-stale-banner")).toBeNull();
    // Stale rows are dimmed (muted mark + text), not hidden and not re-verdicted.
    expect(sim.getAttribute("data-stale")).toBe("true");
    const mark = sim.querySelector("[data-verdict]")!;
    expect(mark.getAttribute("data-verdict")).toBe("pass");
    expect(mark.className).toContain("text-muted-foreground");
    expect(mark.className).not.toContain("text-status-pass");
    const signoff = screen.getByTestId("report-check-signoff");
    expect(within(signoff).getByText("unverified")).toBeInTheDocument();
    expect(within(signoff).getByText("unverified: this run did not record its input files")).toBeInTheDocument();
  });

  it("has no overall verdict, score or session-level status element (invariant 4)", () => {
    const { container } = renderDesign(clone(DESIGN_REPORT));
    // Every verdict mark lives inside a check row, never in the header.
    const marks = Array.from(container.querySelectorAll("[data-verdict]"));
    expect(marks.length).toBe(DESIGN_REPORT.checks.length);
    for (const m of marks) expect(m.closest('[data-testid^="report-check-"]')).not.toBeNull();
    expect(screen.queryByText(/overall|all checks pass|ready to tape/i)).toBeNull();
    expect(container.querySelector('[data-testid="report-verdict"], [data-testid="session-status"]')).toBeNull();
  });

  it("lists never-run checks quietly, names each row's run, and says when a newer run gave no verdict", () => {
    const r = clone(DESIGN_REPORT);
    r.checks[0].newer = ["lint-aaaa1111: no verdict (engine missing)"];
    renderDesign(r);
    const gate = screen.getByTestId("report-notrun-sim.gate");
    expect(within(gate).getByText("not run")).toBeInTheDocument();
    expect(gate.querySelector("[data-verdict]")).toBeNull();
    expect(within(screen.getByTestId("report-check-lint")).getByRole("button", { name: "lint-d52bf43d" })).toBeInTheDocument();
    expect(screen.getByText(/newer run exists · lint-aaaa1111: no verdict/)).toBeInTheDocument();
  });

  it("says why a check that cannot run on this platform has not run", () => {
    const r = clone(DESIGN_REPORT);
    r.not_run.push({ id: "lvs", label: "LVS (Netgen)", reason: "not available for asap7" });
    renderDesign(r);
    expect(screen.getByTestId("report-notrun-lvs")).toHaveTextContent("not run · not available for asap7");
  });

  it("clicking a run id opens that record's report tab", () => {
    renderDesign(clone(DESIGN_REPORT));
    fireEvent.click(within(screen.getByTestId("report-check-sim.rtl")).getByRole("button", { name: "sim_0001" }));
    const ui = useWorkbenchUiStore.getState().perSession["s1"];
    expect(ui.openTabs).toContain("report:sim_0001");
  });

  it("says 'No runs yet' for an empty session, and lists in-flight runs without a verdict", () => {
    const r = clone(DESIGN_REPORT);
    r.checks = [];
    r.records = [];
    r.record_count = 0;
    r.metrics = null;
    renderDesign(r);
    expect(screen.getByTestId("report-empty")).toHaveTextContent("No runs yet");

    const r2 = clone(DESIGN_REPORT);
    r2.in_flight = [{ id: "synth_0004", kind: "synth", tool: "start_synthesis", plugin: null, status: "running", finished_at: null, note: null }];
    renderDesign(r2);
    expect(within(screen.getByTestId("report-in-flight")).getByText("synth_0004")).toBeInTheDocument();
  });

  it("keeps the last report visible on a refresh error and says so", () => {
    renderDesign(clone(DESIGN_REPORT), { error: "HTTP 500" });
    expect(screen.getByText(/Couldn't refresh \(HTTP 500\)/)).toBeInTheDocument();
    expect(screen.getByTestId("report-checks")).toBeInTheDocument();
  });
});

describe("ResultView", () => {
  it("renders the synth record: steps, 'none' checks as no verdict, metric qualifier, unverified inputs", () => {
    renderResult(clone(RUN_SYNTH));
    expect(screen.getByTestId("result-status")).toHaveTextContent("passed");
    expect(within(screen.getByTestId("result-steps")).getByText("cts")).toBeInTheDocument();
    const checks = screen.getByTestId("result-checks");
    expect(within(checks).getByText(/no verdict: this flow does not run an equivalence check/)).toBeInTheDocument();
    const verdicts = Array.from(checks.querySelectorAll("[data-verdict]")).map((e) => e.getAttribute("data-verdict"));
    expect(verdicts).toEqual(["pass", "none", "pass", "none"]);
    expect(screen.getByText("clamped by ORFS: positive slack reads 0")).toBeInTheDocument();
    expect(screen.getByText("This run did not record its input files.")).toBeInTheDocument();
    expect(screen.getByText("unverified")).toBeInTheDocument();
  });

  it("renders located findings as file:line links and opens them as code", () => {
    const r = clone(RUN_LINT);
    r.result.status = "failed";
    r.result.checks[0].verdict = "fail";
    r.result.findings = {
      total: 3,
      items: [
        { severity: "error", message: "Signal bit_cnt is multiply driven", file: "uart_tx.v", line: 42, code: "MULTIDRIVEN" },
        { severity: "warning", message: "Unused parameter", file: "baud_gen.v", line: 12, code: null },
      ],
    };
    renderResult(r);
    const findings = screen.getByTestId("result-findings");
    expect(screen.getByText("2 of 3")).toBeInTheDocument();
    fireEvent.click(within(findings).getByRole("button", { name: "uart_tx.v:42" }));
    expect(useWorkbenchUiStore.getState().perSession["s1"].openTabs).toContain("code:uart_tx.v");
    expect(within(findings).getByText("MULTIDRIVEN")).toBeInTheDocument();
  });

  it("artifacts open existing viewers; a short output tail is open, a long one collapsed", () => {
    renderResult(clone(RUN_SIM));
    const arts = screen.getByTestId("result-artifacts");
    fireEvent.click(within(arts).getByText("w.vcd"));
    expect(useWorkbenchUiStore.getState().perSession["s1"].openTabs).toContain("wave:sim_0001");
    expect((screen.getByTestId("result-output") as HTMLDetailsElement).open).toBe(true);
  });

  it("a long output tail starts collapsed", () => {
    const r = clone(RUN_SIM);
    r.result.output_tail = Array.from({ length: 40 }, (_, i) => `line ${i}`).join("\n");
    renderResult(r);
    expect((screen.getByTestId("result-output") as HTMLDetailsElement).open).toBe(false);
  });

  it("a failed run's note is shown as its reason", () => {
    const r = clone(RUN_SYNTH);
    r.result.status = "failed";
    r.result.note = "failed at cts";
    renderResult(r);
    expect(screen.getByTestId("result-note")).toHaveTextContent("failed at cts");
  });
});

describe("artifactKeyForReportArtifact", () => {
  it("maps roles onto the existing viewers", () => {
    expect(artifactKeyForReportArtifact({ role: "layout", label: "6_final.gds", path: "synth_runs/synth_0002/x/6_final.gds" })).toBe("layout:synth_0002");
    expect(artifactKeyForReportArtifact({ role: "netlist", label: "6_final.v", path: "synth_runs/synth_0002/r/6_final.v" })).toBe("code:synth_runs/synth_0002/r/6_final.v");
    expect(artifactKeyForReportArtifact({ role: "report", label: "6_finish.rpt", path: "synth_runs/synth_0002/r/6_finish.rpt" })).toBe("text:synth_runs/synth_0002/r/6_finish.rpt");
    expect(artifactKeyForReportArtifact({ role: "log", label: "sim.log", path: "sim_runs/sim_0001/sim.log" })).toBe("text:sim_runs/sim_0001/sim.log");
    expect(artifactKeyForReportArtifact({ role: "waveform", label: "t.vcd", path: "formal/trace.vcd" })).toBe("wavefile:formal/trace.vcd");
    expect(artifactKeyForReportArtifact({ role: "run", label: "sta", path: "synth_0003.sta_0001" })).toBe("report:synth_0003.sta_0001");
  });

  it("reads a naive timestamp as UTC, never local time", () => {
    expect(parseUtc("2026-12-05T00:54:53")).toBe(Date.UTC(2026, 11, 5, 0, 54, 53));
    expect(parseUtc("2026-12-05T00:54:53+00:00")).toBe(Date.UTC(2026, 11, 5, 0, 54, 53));
    expect(parseUtc(null)).toBeNull();
  });
});

describe("ReportArtifact (tab wrapper)", () => {
  it("`report` renders the design report from the store slice", () => {
    useStore.setState({
      designReport: { status: "ready", data: clone(DESIGN_REPORT), error: null, fetchedAt: Date.now() },
      loadDesignReport: (async () => {}) as any,
    });
    render(<ReportArtifact recordId={null} />);
    expect(screen.getByTestId("design-report")).toBeInTheDocument();
    expect(screen.getByTestId("report-checked-ago")).toHaveTextContent(/checked \d+s ago/);
  });

  it("`report` with no data and an error offers Retry, not an empty report", () => {
    useStore.setState({
      designReport: { status: "error", data: null, error: "HTTP 503", fetchedAt: null },
      loadDesignReport: (async () => {}) as any,
    });
    render(<ReportArtifact recordId={null} />);
    expect(screen.getByText("Couldn't load the design report")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("`report:<id>` for a RUNNING synth shows the record plus the last-known log tail with its provenance", () => {
    const r = clone(RUN_SYNTH);
    r.result.id = "synth_0010";
    r.result.status = "running";
    useStore.setState({
      runs: [{ id: "synth_0010", kind: "synth", status: "running", createdAt: null, top: "t", pinned: false }] as any,
      synthJob: {
        runId: "synth_0010",
        status: "running",
        lastLogLines: ["Placement 42% done"],
        lastLogSource: "partial (updated 12s ago)",
      } as any,
      artifactCache: {
        "report:synth_0010": { status: "ready", data: { ...r, fetchedAt: Date.now() }, terminal: false, error: null, lastAccess: 1 },
      },
      loadRunReport: (async () => {}) as any,
    });
    render(<ReportArtifact recordId="synth_0010" />);
    expect(screen.getByTestId("result-status")).toHaveTextContent("running");
    expect(screen.getByText(/Placement 42% done/)).toBeInTheDocument();
    expect(screen.getByText(/partial \(updated 12s ago\)/)).toBeInTheDocument();
  });

  it("`report:<id>` that does not exist says so with Retry", () => {
    useStore.setState({
      artifactCache: {
        "report:lint-00000000": { status: "error", data: null, terminal: false, error: "Run lint-00000000 not found.", lastAccess: 1 },
      },
      loadRunReport: (async () => {}) as any,
    });
    render(<ReportArtifact recordId="lint-00000000" />);
    expect(screen.getByText("Couldn't load the report of lint-00000000")).toBeInTheDocument();
    expect(screen.getByText("Run lint-00000000 not found.")).toBeInTheDocument();
  });
});

describe("ResultView reads like a run report", () => {
  it("step durations, relative time with the absolute one in the title", () => {
    const r = clone(RUN_SYNTH);
    r.result.steps[0].elapsed_sec = 12;
    renderResult(r);
    expect(screen.getByTestId(`step-${r.result.steps[0].id}`)).toHaveTextContent(/passed · 12s/);
    const when = screen.getByTestId("result-when");
    expect(when).toHaveTextContent(/finished \d+[smhd] ago/);
    expect(when.getAttribute("title")).toBeTruthy();
  });

  it("artifacts with a viewer are an explicit Open action", () => {
    renderResult(clone(RUN_SYNTH));
    const open = screen.getAllByTestId(/artifact-open-/);
    expect(open.length).toBeGreaterThan(0);
    for (const b of open) expect(b).toHaveTextContent("Open");
  });

  it("no checks: one quiet line, no Checks section", () => {
    const r = clone(RUN_LINT);
    r.result.checks = [];
    renderResult(r);
    expect(screen.getAllByText("This tool reports no pass/fail check.")).toHaveLength(1);
    expect(screen.queryByTestId("result-checks")).toBeNull();
  });

  it("bookkeeping qualifiers ('last of 8') are hidden", () => {
    const r = clone(RUN_LINT);
    r.result.metrics = [{ id: "cells", label: "Cells", value: 297, unit: "", qualifier: "last of 8", source: "yosys_stat" }];
    renderResult(r);
    expect(screen.queryByText("last of 8")).toBeNull();
  });

  it("says whether this record is the one the design report shows", () => {
    const dr = clone(DESIGN_REPORT);
    useStore.setState({ designReport: { status: "ready", data: dr, error: null, fetchedAt: 1 } });
    const lintRow = dr.checks.find((c) => c.id === "lint")!;
    const r = clone(RUN_LINT);
    r.result.id = lintRow.run_id;
    renderResult(r);
    expect(screen.getByTestId("result-placement")).toHaveTextContent("Shown in the design report as: Lint");
  });

  it("an older record names the newer one the design report shows instead", () => {
    const dr = clone(DESIGN_REPORT);
    const lintRow = dr.checks.find((c) => c.id === "lint")!;
    lintRow.finished_at = "2099-01-01T00:00:00Z";
    useStore.setState({ designReport: { status: "ready", data: dr, error: null, fetchedAt: 1 } });
    const r = clone(RUN_LINT);
    r.result.id = "lint-00000001";
    renderResult(r);
    const p = screen.getByTestId("result-placement");
    expect(p).toHaveTextContent(`Not the result shown in the design report (newer: ${lintRow.run_id})`);
  });

  it("without a loaded design report it says nothing about placement (no fetch)", () => {
    renderResult(clone(RUN_LINT));
    expect(screen.queryByTestId("result-placement")).toBeNull();
  });
});
