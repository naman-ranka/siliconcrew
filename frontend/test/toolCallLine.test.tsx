import { describe, it, expect, beforeEach, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";

const { runCommand, openArtifact } = vi.hoisted(() => ({
  runCommand: vi.fn().mockResolvedValue({ ok: true, summary: "", runId: null, ran: true }),
  openArtifact: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  projectsApi: {}, sessionsApi: {}, chatApi: {}, workspaceApi: {},
  workbenchApi: { getRunReport: vi.fn().mockResolvedValue(null) },
}));
vi.mock("@/lib/commands", async (orig) => ({
  ...(await orig<typeof import("@/lib/commands")>()),
  runCommand,
}));
vi.mock("@/lib/openArtifact", async (orig) => ({
  ...(await orig<typeof import("@/lib/openArtifact")>()),
  openArtifact,
}));

import { useStore } from "@/lib/store";
import { ActivityFeed } from "@/components/workbench/ActivityFeed";
import { ToolCallCard } from "@/components/chat/ToolCallCard";
import { ToolCallLine } from "@/components/workbench/ToolCallLine";
import { formatToolCall, argsTruncatedInLog } from "@/lib/toolCallFormat";
import type { ActivityEvent, RunSummary } from "@/types";

const SESSION = { id: "s1", name: "s1", model_name: "x", project_id: null, created_at: null, updated_at: null, total_tokens: 0, total_cost: 0 };

// One timestamp for every fixture row: the feed sorts newest-first by ts, so a
// per-call `new Date()` let rows built a millisecond apart swap order and the
// row-order assertions failed whenever the clock ticked mid-setup.
const FIXED_TS = new Date().toISOString();

const ev = (p: Partial<ActivityEvent>): ActivityEvent => ({
  id: p.id ?? `e-${Math.random()}`,
  ts: FIXED_TS,
  source: "agent",
  tool: "get_manifest",
  args: {},
  status: "ok",
  resultSummary: "",
  durationMs: 120,
  runId: null,
  threadId: null,
  ...p,
});

const SIM_PASSED: RunSummary = {
  id: "sim_0003", kind: "sim", status: "passed", createdAt: null, top: "uart_tb", pinned: false,
  vcdPath: "sim_runs/sim_0003/d.vcd", waveform: { available: true, reason: null },
};
const SIM_NO_VCD: RunSummary = {
  ...SIM_PASSED, id: "sim_0004", vcdPath: "sim_runs/sim_0004/d.vcd", waveform: { available: false, reason: "not_included" },
};

function setFeed(events: ActivityEvent[], runs: RunSummary[] = []) {
  useStore.setState({
    currentSession: SESSION as never,
    runs,
    lintResult: null,
    activity: { serverEvents: events, localEvents: [], status: "ready", nextBefore: null, error: null } as never,
  });
}

beforeEach(() => {
  cleanup();
  runCommand.mockClear();
  openArtifact.mockClear();
  useStore.setState({ currentSession: SESSION as never, runs: [], artifactCache: {} as never });
});

describe("formatToolCall — the exact call, readable", () => {
  it("renders tool(arg=value, …), one line when short", () => {
    expect(formatToolCall("linter_tool", {})).toBe("linter_tool()");
    expect(formatToolCall("run_simulation", { sim_top: "uart_tb" })).toBe('run_simulation(sim_top="uart_tb")');
    expect(formatToolCall("x", { a: 1, b: true, c: ["p.v", "q.v"] })).toBe('x(a=1, b=true, c=["p.v", "q.v"])');
  });

  it("marks what the activity log compacted, honestly", () => {
    const args = {
      filename: "uart_tx.v",
      content: { preview: "module uart_tx;" + "x".repeat(226) + "...(truncated)", length: 4812 },
      files: { type: "list", length: 30, head: ["a.v", "b.v"] },
      deep: "<truncated-depth>",
    };
    const text = formatToolCall("write_file", args);
    expect(text).toContain('filename="uart_tx.v"');
    expect(text).toContain("…(truncated in log, 4,812 chars)");
    expect(text).not.toContain("...(truncated)");
    expect(text).toContain('["a.v", "b.v", …](truncated in log, 2 of 30 shown)');
    expect(text).toContain("deep=…(truncated in log)");
    expect(argsTruncatedInLog(args)).toBe(true);
    // A short value the logger wrapped but didn't cut is shown whole, unmarked.
    expect(formatToolCall("edit_file", { content: { preview: "abc", length: 3 } })).toBe('edit_file(content="abc")');
    expect(argsTruncatedInLog({ content: { preview: "abc", length: 3 } })).toBe(false);
  });

  it("a long value this view shortens says so differently from the log", () => {
    const text = formatToolCall("write_file", { content: "y".repeat(1000) });
    expect(text).toContain("(1,000 chars, shortened here)");
    expect(text).not.toContain("truncated in log");
  });
});

describe("Activity dock rows are ToolCallLines", () => {
  it("one plain line per main tool: no raw tool names, no JSON", () => {
    setFeed(
      [
        ev({ id: "a", tool: "linter_tool", resultSummary: "Lint FAILED — 3 error(s), 0 warning(s) (engine: verilator):\nx" }),
        ev({ id: "b", tool: "run_simulation", runId: "sim_0003", args: { sim_top: "uart_tb" }, resultSummary: '{"status": "passed"}' }),
        ev({ id: "c", tool: "start_synthesis", runId: "synth_0002", resultSummary: '{"status": "queued", "run_id": "synth_0002"}' }),
        ev({ id: "d", tool: "write_file", args: { filename: "uart_tx.v" }, source: "user" }),
        ev({ id: "e", tool: "get_synthesis_status", runId: "synth_0001", status: "error", resultSummary: '{"status": "failed", "run_id": "synth_0001"}', source: "mcp" }),
      ],
      [SIM_PASSED]
    );
    render(<ActivityFeed />);
    const lines = screen.getAllByTestId("activity-summary").map((n) => n.textContent);
    expect(lines).toEqual([
      "Lint failed (verilator) · 3 errors",
      "Simulation passed",
      "Synthesis started",
      "Wrote uart_tx.v",
      "Synthesis run failed · synth_0001",
    ]);
    expect(screen.getAllByTestId("tool-call-line")).toHaveLength(5);
    const actors = screen.getAllByTestId("tool-call-actor").map((n) => n.textContent);
    expect(actors).toEqual(["agent", "agent", "agent", "you", "mcp"]);
    for (const raw of ["linter_tool", "run_simulation", "start_synthesis", "write_file", "get_synthesis_status"]) {
      expect(screen.queryByText(raw, { exact: false })).toBeNull();
    }
    expect(screen.queryByText(/"status"/)).toBeNull();
    // The run chip stays as the short outcome.
    expect(screen.getByRole("button", { name: "sim_0003" })).toBeInTheDocument();
  });

  it("expanding shows the Call and the logged Summary (not 'Output')", () => {
    setFeed([ev({ id: "b", tool: "run_simulation", runId: "sim_0003", args: { sim_top: "uart_tb" }, resultSummary: '{"status": "passed"}' })], [SIM_PASSED]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.getByTestId("tool-call-call")).toHaveTextContent('run_simulation(sim_top="uart_tb")');
    expect(screen.getByTestId("tool-call-summary")).toHaveTextContent('{"status": "passed"}');
    expect(screen.getByText("Summary")).toBeInTheDocument();
    expect(screen.queryByTestId("tool-call-output")).toBeNull();
  });

  it("a summary at the 500-char cap says it was cut by the log", () => {
    setFeed([ev({ id: "s", tool: "get_manifest", resultSummary: "z".repeat(500) })]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.getByText(/first 500 characters, as kept in the activity log/)).toBeInTheDocument();
  });

  it("marks truncated args in the expanded call", () => {
    setFeed([
      ev({
        id: "w", tool: "write_file",
        args: { filename: "a.v", content: { preview: "module a;...(truncated)", length: 9000 } },
      }),
    ]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.getByTestId("tool-call-call")).toHaveTextContent("(truncated in log, 9,000 chars)");
  });

  it("filters still apply to the rows", () => {
    setFeed([
      ev({ id: "a", tool: "linter_tool", status: "error", resultSummary: "failed (verilator) · 1 error(s), 0 warning(s)" }),
      ev({ id: "b", tool: "write_file", args: { filename: "x.v" } }),
    ]);
    render(<ActivityFeed />);
    expect(screen.getAllByTestId("tool-call-line")).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: /^Errors/ }));
    expect(screen.getAllByTestId("tool-call-line")).toHaveLength(1);
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Lint failed");
  });
});

describe("Run … again: only where a command maps, through runCommand", () => {
  it("lint maps: the button re-runs the COMMAND with current settings, never the recorded args", () => {
    setFeed([ev({ id: "a", tool: "linter_tool", args: { files: ["old.v"] }, resultSummary: "Lint clean. (engine: verilator)" })]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    const btn = screen.getByTestId("tool-call-rerun");
    expect(btn).toHaveTextContent("Run Lint again (current settings)");
    fireEvent.click(btn);
    expect(runCommand).toHaveBeenCalledTimes(1);
    expect(runCommand).toHaveBeenCalledWith("lint");
  });

  it("a read-only tool has no run-again", () => {
    setFeed([ev({ id: "m", tool: "get_manifest" })]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.queryByTestId("tool-call-rerun")).toBeNull();
  });

  it("is disabled while the call is still running", () => {
    setFeed([ev({ id: "r", tool: "run_simulation", status: "running" })]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.getByTestId("tool-call-rerun")).toBeDisabled();
  });
});

describe("artifact buttons only when the artifact exists", () => {
  it("a sim run with a waveform offers waveform and report", () => {
    setFeed([ev({ id: "b", tool: "run_simulation", runId: "sim_0003", resultSummary: "sim_0003 passed" })], [SIM_PASSED]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    const opens = screen.getAllByTestId("tool-call-open").map((b) => b.textContent);
    expect(opens).toEqual(["Open waveform", "Open report"]);
    fireEvent.click(screen.getByRole("button", { name: "Open waveform" }));
    expect(openArtifact).toHaveBeenCalledWith("s1", "wave:sim_0003");
  });

  it("a run whose waveform is not included never offers it", () => {
    setFeed([ev({ id: "b", tool: "run_simulation", runId: "sim_0004", resultSummary: "sim_0004 passed" })], [SIM_NO_VCD]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.queryByRole("button", { name: "Open waveform" })).toBeNull();
    expect(screen.getByRole("button", { name: "Open report" })).toBeInTheDocument();
    expect(screen.getByTestId("tool-open-artifact-unavailable")).toHaveTextContent("Waveform not included in this example");
  });

  it("a run the store doesn't know: no waveform guess, report only", () => {
    setFeed([ev({ id: "b", tool: "run_simulation", runId: "sim_0099", resultSummary: "sim_0099 passed" })], []);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.getAllByTestId("tool-call-open").map((b) => b.textContent)).toEqual(["Open report"]);
    // The run chip opens the report, not a guessed waveform.
    fireEvent.click(screen.getByRole("button", { name: "sim_0099" }));
    expect(openArtifact).toHaveBeenCalledWith("s1", "report:sim_0099");
  });

  it("a tool with no artifact offers none", () => {
    setFeed([ev({ id: "m", tool: "get_manifest" })]);
    render(<ActivityFeed />);
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.queryByTestId("tool-call-open")).toBeNull();
  });
});

describe("the agent panel's chat renders the same ToolCallLine", () => {
  it("collapsed: the same plain line; expanded: Call + full Output", () => {
    useStore.setState({ runs: [SIM_PASSED] });
    render(
      <ToolCallCard
        toolCall={{ id: "t1", name: "run_simulation", args: { sim_top: "uart_tb" } }}
        result={{ tool_call_id: "t1", status: "success", content: '{"status": "test_passed", "run_id": "sim_0003"}' }}
      />
    );
    expect(screen.getByTestId("tool-call-line")).toBeInTheDocument();
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Simulation passed");
    expect(screen.queryByText("run_simulation", { exact: false })).toBeNull();
    fireEvent.click(screen.getByTestId("activity-summary"));
    expect(screen.getByTestId("tool-call-call")).toHaveTextContent('run_simulation(sim_top="uart_tb")');
    expect(screen.getByTestId("tool-call-output")).toHaveTextContent('"run_id": "sim_0003"');
    expect(screen.getByText("Output")).toBeInTheDocument();
    expect(screen.getByTestId("tool-call-rerun")).toHaveTextContent("Run Simulate again (current settings)");
  });

  it("long output shows 40 lines, then Show all", () => {
    const content = Array.from({ length: 55 }, (_, i) => `line ${i + 1}`).join("\n");
    render(
      <ToolCallCard
        toolCall={{ id: "t1", name: "search_logs_tool", args: { query: "error" } }}
        result={{ tool_call_id: "t1", status: "success", content }}
      />
    );
    fireEvent.click(screen.getByTestId("activity-summary"));
    const out = screen.getByTestId("tool-call-output");
    expect(out.textContent).toContain("line 40");
    expect(out.textContent).not.toContain("line 41");
    fireEvent.click(screen.getByRole("button", { name: "Show all 55 lines" }));
    expect(screen.getByTestId("tool-call-output").textContent).toContain("line 55");
  });

  it("a timed-out call reads 'timed out', a cut-off call reads 'no result'", () => {
    const { unmount } = render(
      <ToolCallCard
        toolCall={{ id: "t1", name: "cocotb_tool", args: {} }}
        result={{ tool_call_id: "t1", status: "timeout", content: '{"status": "timeout"}' }}
      />
    );
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Cocotb timed out");
    unmount();
    render(<ToolCallCard toolCall={{ id: "t2", name: "run_simulation", args: {} }} />);
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Simulation · no result");
    expect(screen.getByLabelText("no result")).toBeInTheDocument();
  });

  it("a streaming call reads running", () => {
    render(<ToolCallCard toolCall={{ id: "t3", name: "linter_tool", args: {} }} isRunning />);
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Lint running");
  });

  it("a written file offers to open it", () => {
    render(
      <ToolCallCard
        toolCall={{ id: "t4", name: "write_file", args: { filename: "uart_tx.v", content: "module uart_tx; endmodule" } }}
        result={{ tool_call_id: "t4", status: "success", content: "Wrote uart_tx.v" }}
      />
    );
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Wrote uart_tx.v");
    fireEvent.click(screen.getByTestId("activity-summary"));
    const details = screen.getByTestId("tool-call-details");
    fireEvent.click(within(details).getByRole("button", { name: "Open file" }));
    expect(openArtifact).toHaveBeenCalledWith("s1", "code:uart_tx.v");
  });
});

describe("ToolCallLine standalone", () => {
  it("shows a subagent's role as its actor", () => {
    render(<ToolCallLine tool="start_synthesis" args={{}} status="ok" actor="subagent" role="pd-sweep" />);
    expect(screen.getByTestId("tool-call-actor")).toHaveTextContent("subagent · pd-sweep");
  });
});

describe("keyboard on the run chip", () => {
  it("Enter on the run chip is left to the chip (no row toggle, default kept)", () => {
    setFeed([ev({ id: "b", tool: "run_simulation", runId: "sim_0003", resultSummary: "sim_0003 passed" })], [SIM_PASSED]);
    render(<ActivityFeed />);
    const chip = screen.getByTitle("Open sim_0003");
    const notPrevented = fireEvent.keyDown(chip, { key: "Enter" });
    expect(notPrevented).toBe(true);
    expect(screen.queryByTestId("tool-call-details")).toBeNull();
  });

  it("Enter on the row itself still expands it", () => {
    setFeed([ev({ id: "b", tool: "run_simulation", runId: "sim_0003", resultSummary: "sim_0003 passed" })], [SIM_PASSED]);
    render(<ActivityFeed />);
    const row = screen.getByTitle("Open sim_0003").closest('[role="button"]') as HTMLElement;
    fireEvent.keyDown(row, { key: "Enter" });
    expect(screen.getByTestId("tool-call-details")).toBeInTheDocument();
  });
});
