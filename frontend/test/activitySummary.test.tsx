import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {}, sessionsApi: {}, chatApi: {}, workspaceApi: {}, workbenchApi: {},
}));

import { activitySummary } from "@/lib/activitySummary";
import { useStore } from "@/lib/store";
import { ActivityFeed } from "@/components/workbench/ActivityFeed";
import { InlineActionCard } from "@/components/chat/InlineActionCard";
import type { ActivityEvent, RunSummary } from "@/types";

const ev = (p: Partial<ActivityEvent>): ActivityEvent => ({
  id: "e1",
  ts: new Date().toISOString(),
  source: "agent",
  tool: "get_manifest",
  args: {},
  status: "ok",
  resultSummary: "",
  durationMs: 100,
  runId: null,
  threadId: null,
  ...p,
});
const simRun = (status: RunSummary["status"]): RunSummary =>
  ({ id: "sim_0003", kind: "sim", status, createdAt: null, top: "tb", pinned: false }) as RunSummary;
const text = (e: ActivityEvent, run?: RunSummary) => activitySummary(e, run).text;

describe("activitySummary — plain-language activity lines", () => {
  it("takes a sim verdict only from the run's own status", () => {
    const e = ev({ tool: "run_simulation", runId: "sim_0003", resultSummary: '{"status": "passed"' });
    expect(activitySummary(e, simRun("passed"))).toEqual({ text: "Simulation passed", failed: false });
    // The call returned normally, the run failed: the line says failed.
    expect(activitySummary(e, simRun("failed"))).toEqual({ text: "Simulation failed", failed: true });
    // No run known (or still running): never claim a verdict.
    expect(text(e)).toBe("Simulation finished");
    expect(text(e, simRun("running"))).toBe("Simulation finished");
    // A gate-level sim names the synth run it simulated — not its verdict.
    expect(text(ev({ tool: "run_simulation", runId: "synth_0001" }), { ...simRun("passed"), id: "synth_0001", kind: "synth" })).toBe(
      "Simulation finished"
    );
    expect(activitySummary(ev({ tool: "run_simulation", status: "error" }))).toEqual({
      text: "Simulation failed",
      failed: true,
    });
  });

  it("dispatchers read 'started'; the completion event reads its outcome", () => {
    expect(text(ev({ tool: "start_synthesis", runId: "synth_0003" }))).toBe("Synthesis started");
    expect(text(ev({ tool: "retry_pd" }))).toBe("P&R retry started");
    expect(text(ev({ tool: "start_synthesis", status: "running" }))).toBe("Synthesis running");
    expect(text(ev({ tool: "synthesis_run", source: "agent" }))).toBe("Synthesis completed");
    expect(activitySummary(ev({ tool: "synthesis_run", status: "error" })).failed).toBe(true);
  });

  it("file tools name the file", () => {
    expect(text(ev({ tool: "write_file", args: { filename: "uart_tx.v" } }))).toBe("Wrote uart_tx.v");
    expect(text(ev({ tool: "edit_file", args: { filename: "uart_tx.v" } }))).toBe("Edited uart_tx.v");
    expect(text(ev({ tool: "delete_file", args: { filename: "old.v" } }))).toBe("Deleted old.v");
    expect(text(ev({ tool: "write_file", status: "error", args: { filename: "x.v" } }))).toBe("Write File failed · x.v");
    expect(text(ev({ tool: "write_spec", args: { module_name: "uart" } }))).toBe("Wrote spec · uart");
  });

  it("lint reads the verdict the linter wrote, from either writer", () => {
    const agentFail = ev({
      tool: "linter_tool",
      resultSummary: "Lint FAILED — 3 error(s), 0 warning(s) (engine: verilator):\nalu.v:3: error: x",
    });
    expect(activitySummary(agentFail)).toEqual({ text: "Lint failed (verilator) · 3 errors", failed: true });
    expect(text(ev({ tool: "linter_tool", resultSummary: "Lint clean. (engine: verilator)" }))).toBe(
      "Lint clean (verilator)"
    );
    expect(text(ev({ tool: "linter_tool", resultSummary: "Lint passed with 1 warning(s) (engine: verilator):\n…" }))).toBe(
      "Lint passed (verilator) · 1 warning"
    );
    expect(
      text(ev({ tool: "linter_tool", resultSummary: "Syntax OK — syntax/elaboration check only, no lint rules ran. (engine: iverilog)" }))
    ).toBe("Syntax OK (iverilog)");
    // The ⌘K command's own summary format.
    expect(
      activitySummary(ev({ tool: "linter_tool", status: "error", resultSummary: "failed (verilator) · 2 error(s), 1 warning(s)" }))
    ).toEqual({ text: "Lint failed (verilator) · 2 errors, 1 warning", failed: true });
    expect(text(ev({ tool: "linter_tool", resultSummary: "passed (iverilog) · 0 error(s), 0 warning(s)" }))).toBe(
      "Lint passed (iverilog)"
    );
    // Unrecognised text: no invented verdict.
    expect(text(ev({ tool: "linter_tool", resultSummary: "something else" }))).toBe("Lint finished");
    expect(text(ev({ tool: "linter_tool", status: "running" }))).toBe("Lint running");
  });

  it("a status read names the run and its state, not the read", () => {
    const failed = ev({
      tool: "get_synthesis_status",
      status: "error",
      runId: "synth_0003",
      args: { run_id: "synth_0003" },
      resultSummary: '{\n  "status": "failed",\n  "run_id": "synth_0003",\n  "stage": "route"',
    });
    expect(activitySummary(failed)).toEqual({ text: "Synthesis run failed · synth_0003", failed: true });
    expect(
      text(ev({ tool: "get_synthesis_status", args: { run_id: "synth_0004" }, resultSummary: '{"status": "completed", "run_id": "synth_0004"}' }))
    ).toBe("Synthesis run completed · synth_0004");
    // A read that broke (unknown run, no JSON) is still the read failing.
    expect(text(ev({ tool: "get_synthesis_status", status: "error", resultSummary: "Error: no such run" }))).toBe(
      "Get Synthesis Status failed"
    );
  });

  it("a refusal reads 'rejected' and a timeout 'timed out', never 'failed'", () => {
    const rejected = ev({
      tool: "start_synthesis",
      status: "error",
      resultSummary: '{\n  "status": "rejected",\n  "ok": false,\n  "error": {"code": "quota_exceeded"}\n}',
    });
    expect(activitySummary(rejected)).toEqual({ text: "Synthesis rejected", failed: true });
    expect(text(ev({ tool: "cocotb_tool", status: "error", resultSummary: '{"status": "timeout", "summary": "Cocotb Test DID NOT TERMINATE' }))).toBe(
      "Cocotb timed out"
    );
  });

  it("anything else falls back to the palette's humanised tool name", () => {
    expect(text(ev({ tool: "get_synthesis_metrics" }))).toBe("Get Synthesis Metrics");
    expect(text(ev({ tool: "search_logs_tool", status: "error" }))).toBe("Search Logs failed");
    expect(text(ev({ tool: "run_sta", status: "running" }))).toBe("Run Sta running");
  });
});

describe("activity rows lead with the summary; raw call one click deeper", () => {
  const SESSION = { id: "s1", name: "s1", model_name: "x", project_id: null, created_at: null, updated_at: null, total_tokens: 0, total_cost: 0 };
  const e = ev({
    tool: "run_simulation",
    runId: "sim_0003",
    args: { sim_top: "uart_tb" },
    resultSummary: '{"status": "passed", "run_id": "sim_0003"}',
  });

  it("IDE Activity dock row", () => {
    useStore.setState({
      currentSession: SESSION as any,
      runs: [simRun("passed")] as any,
      activity: { serverEvents: [e], localEvents: [], status: "ready", nextBefore: null, error: null },
    });
    render(<ActivityFeed />);
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Simulation passed");
    expect(screen.getByRole("button", { name: "sim_0003" })).toBeInTheDocument(); // run chip stays
    expect(screen.queryByText("run_simulation")).toBeNull();
    expect(screen.queryByText(/"status": "passed"/)).toBeNull();
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.getByText("run_simulation")).toBeInTheDocument();
    expect(screen.getByText(/"sim_top": "uart_tb"/)).toBeInTheDocument();
  });

  it("agent-shell inline card renders the same line", () => {
    useStore.setState({ currentSession: SESSION as any, runs: [simRun("passed")] as any });
    render(<InlineActionCard event={{ ...e, source: "user" }} />);
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Simulation passed");
    expect(screen.queryByText("run_simulation")).toBeNull();
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.getByText("run_simulation")).toBeInTheDocument();
  });
});
