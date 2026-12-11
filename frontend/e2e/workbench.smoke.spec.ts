import { test, expect, Route, Page } from "@playwright/test";

/**
 * Tier-2 visual/E2E for the v2 IDE-style workbench.
 *
 * Drives the real frontend against a *stateful mock* of the v2 action layer:
 * the ⌘K palette flow (lint → sim fail → open waveform → synth → run report → design report), the
 * lazy file tree → code tab, tab focus/close semantics, and ⌘P quick-open.
 * The full hardware flow (iverilog/ORFS) is backend-tested; what's under test
 * here is the wiring: snapshot boot, invocation, honest run/activity state,
 * and the open-artifact tab model.
 */

// ---- Home (bench-ui PR 1) -----------------------------------------------------
// `/` is the home: a focused search over a table of workspaces with per-run
// facts (GET /api/run-facts), Enter / one click opens /w/{id}, the chats drawer
// behind a row's "…" menu, and the create modal → /w/{id}.

const LAUNCHER_SESSIONS = [
  {
    id: "sync_fifo", name: "sync_fifo", model_name: "claude-sonnet-4-6", project_id: "g1",
    created_at: "2026-07-01T10:00:00Z", updated_at: "2026-07-03T09:00:00Z",
    total_tokens: 48213, total_cost: 0.82, thread_count: 3,
  },
  {
    id: "uart_tx", name: "uart_tx", model_name: "gemini-3-flash-preview", project_id: null,
    created_at: "2026-06-30T10:00:00Z", updated_at: "2026-07-02T10:00:00Z",
    total_tokens: 22100, total_cost: 0.31, thread_count: 2,
  },
];

const NEW_SESSION = {
  id: "new_block", name: "new_block", model_name: "gemini-3-flash-preview", project_id: null,
  created_at: "2026-07-03T10:00:00Z", updated_at: "2026-07-03T10:00:00Z",
  total_tokens: 0, total_cost: 0, thread_count: 1,
};

function installLauncherMocks(page: Page) {
  const json = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

  return page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    const m = route.request().method();

    if (p === "/api/sessions" && m === "GET") return json(route, LAUNCHER_SESSIONS);
    if (p === "/api/run-facts" && m === "GET")
      return json(route, {
        sync_fifo: {
          top: "sync_fifo", clockNs: 10,
          lastSim: { runId: "sim_0002", status: "passed", mode: "rtl", createdAt: "2026-07-03T08:00:00Z" },
          lastSynth: {
            runId: "synth_0001", status: "completed", createdAt: "2026-07-03T08:30:00Z",
            worstSlackNs: 9.19, cells: 237, areaUm2: 1800.5, powerMw: 0.2,
          },
        },
        uart_tx: { top: "uart_tx", clockNs: 20, lastSim: null, lastSynth: null },
      });
    if (p === "/api/sessions" && m === "POST") return json(route, NEW_SESSION);
    if (p === "/api/projects" && m === "GET")
      return json(route, [{ id: "g1", name: "asu_hackathon", created_at: null }]);
    if (p === "/api/models" && m === "GET")
      return json(route, {
        default: "gemini-3-flash-preview",
        models: [
          { id: "gemini-3-flash-preview", label: "Gemini 3 Flash", provider: "google", tier: "fast", hint: "", available: true },
        ],
      });

    // Drawer hydration (lazy, selected session only): threads + manifest.
    if (p === "/api/sessions/sync_fifo/threads" && m === "GET")
      return json(route, [
        { id: "t1", session_id: "sync_fifo", title: "FIFO signoff", model: null, created_at: "2026-07-01T10:00:00Z", last_active: "2026-07-03T09:00:00Z" },
        { id: "t2", session_id: "sync_fifo", title: "Debug overflow assert", model: null, created_at: "2026-07-01T11:00:00Z", last_active: "2026-07-03T08:30:00Z" },
        { id: "t3", session_id: "sync_fifo", title: "Timing exploration", model: null, created_at: "2026-07-01T12:00:00Z", last_active: "2026-07-02T18:00:00Z" },
      ]);
    if (p.endsWith("/threads") && m === "GET") return json(route, []);
    if (p.endsWith("/threads") && m === "POST")
      return json(route, { id: "t-new", session_id: "sync_fifo", title: null, model: null, created_at: null, last_active: null });
    if (p.endsWith("/manifest") && m === "GET")
      return json(route, {
        ok: true,
        manifest: {
          sessionId: "sync_fifo",
          files: [
            { name: "sync_fifo.v", role: "rtl", path: "sync_fifo.v" },
            { name: "fifo_mem.v", role: "rtl", path: "fifo_mem.v" },
            { name: "spec.yaml", role: "spec", path: "spec.yaml" },
            { name: "constraints.sdc", role: "sdc", path: "constraints.sdc" },
          ],
          synthTop: "sync_fifo", simTop: null, clockPeriodNs: 10, platform: "sky130hd",
          testbenches: [], ignore: [],
        },
      });

    // Post-create boot of /w/new_block (only the shape matters here).
    if (p === "/api/sessions/new_block" && m === "GET") return json(route, NEW_SESSION);
    if (p.endsWith("/workbench") && m === "GET")
      return json(route, { ok: true, manifest: null, runs: [], files: [], spec: null, code: [], synthesisRuns: [] });
    if (p.endsWith("/history")) return json(route, []);

    return json(route, []);
  });
}

test("home boot: table rows with run facts, search + Enter opens, chats behind the … menu", async ({ page }) => {
  await installLauncherMocks(page);
  await page.goto("/");

  // Search is focused on load.
  const search = page.getByTestId("workspace-search");
  await expect(search).toBeFocused();

  const fifo = page.getByTestId("workspace-row-sync_fifo");
  const uart = page.getByTestId("workspace-row-uart_tx");
  await expect(fifo).toBeVisible();
  // Per-RUN facts: design top + clock, last sim, last synth (slack + cells).
  await expect(page.getByTestId("design-sync_fifo")).toHaveText("sync_fifo · 10 ns");
  await expect(page.getByTestId("last-sim-sync_fifo")).toContainText("rtl passed");
  await expect(page.getByTestId("last-synth-sync_fifo")).toContainText("+9.19 ns");
  await expect(page.getByTestId("last-synth-sync_fifo")).toContainText("237 cells");
  await expect(page.getByTestId("last-synth-sync_fifo")).toHaveAttribute("title", /^synth_0001 · /);
  await expect(page.getByTestId("last-synth-uart_tx")).toContainText("not run");
  // Recent view shows the group tag.
  await expect(fifo.getByText("asu_hackathon")).toBeVisible();

  // The chats list is behind the row's "…" menu (one click opens instead).
  await fifo.hover();
  await page.getByRole("button", { name: "More actions for sync_fifo" }).click();
  await page.getByText("Chats…").click();
  const drawer = page.getByTestId("thread-drawer");
  await expect(drawer).toBeVisible();
  await expect(drawer.getByText("4 files")).toBeVisible();
  await expect(drawer.getByText("FIFO signoff")).toBeVisible();
  await expect(drawer.getByRole("button", { name: "Open workspace" })).toBeVisible();
  await page.screenshot({ path: "e2e-artifacts/launcher-drawer.png", fullPage: true });
  await drawer.getByRole("button", { name: "Close drawer" }).click();

  // Type to filter, Enter opens the first visible row at /w/{id} (no view=).
  await search.fill("uart");
  await expect(fifo).toHaveCount(0);
  await expect(uart).toBeVisible();
  await search.press("Enter");
  await page.waitForURL((u) => u.pathname === "/w/uart_tx");
  expect(new URL(page.url()).search).toBe("");
});

test("home: one click on a row opens the workspace", async ({ page }) => {
  await installLauncherMocks(page);
  await page.goto("/");
  await page.getByTestId("workspace-row-sync_fifo").click();
  await page.waitForURL((u) => u.pathname === "/w/sync_fifo");
  expect(new URL(page.url()).search).toBe("");
});

test("home create flow: modal (no Start in) → POST /api/sessions → lands on /w/{id}", async ({ page }) => {
  await installLauncherMocks(page);
  await page.goto("/");
  await expect(page.getByTestId("workspace-row-sync_fifo")).toBeVisible();

  await page.getByRole("button", { name: "New workspace" }).click();
  await expect(page.getByText("Start in")).toHaveCount(0);
  await page.getByPlaceholder("Workspace name — e.g. sync_fifo").fill("New Block");
  // Live slug preview follows the name.
  await expect(page.getByText("new_block")).toBeVisible();

  const [req] = await Promise.all([
    page.waitForRequest((r) => r.url().includes("/api/sessions") && r.method() === "POST"),
    page.getByRole("button", { name: /Create session/ }).click(),
  ]);
  expect(req.postDataJSON()).toMatchObject({ name: "new_block" });

  await page.waitForURL((u) => u.pathname === "/w/new_block");
  expect(new URL(page.url()).pathname).toBe("/w/new_block");
  expect(new URL(page.url()).search).toBe("");
});

// S1: /workbench is a redirect shim. With no lastSessionId persisted (fresh
// browser context) it must land on `/` — never a half-booted workbench.
test("legacy /workbench redirects to / when no session is known", async ({ page }) => {
  await installMocks(page);
  await page.goto("/workbench");
  await page.waitForURL((u) => u.pathname === "/");
  expect(new URL(page.url()).pathname).toBe("/");
});

// ---- Stateful v2 backend mock ----------------------------------------------

const MANIFEST = {
  sessionId: "demo",
  files: [
    { name: "alu.v", role: "rtl", path: "alu.v" },
    { name: "cpu_tb.v", role: "tb", path: "cpu_tb.v" },
    { name: "constraints.sdc", role: "sdc", path: "constraints.sdc" },
  ],
  synthTop: "alu",
  simTop: "cpu_tb",
  clockPeriodNs: 10,
  platform: "sky130hd",
  testbenches: [{ file: "cpu_tb.v", module: "cpu_tb" }],
  ignore: [],
};

const CODE: Record<string, string> = {
  "alu.v": "module alu(input clk); // real content\nendmodule\n",
  "cpu_tb.v": "module cpu_tb; alu dut(.clk(clk)); endmodule\n",
  "constraints.sdc": "create_clock -period 10 [get_ports clk]\n",
};

const WAVE = (filename: string) => ({
  filename,
  endtime: 300,
  timescale: "1ns",
  unitSeconds: 1e-9,
  signalCount: 2,
  signals: [
    { name: "clk", full_name: "cpu_tb.clk", scope: "cpu_tb", width: 1, isBus: false,
      times: [0, 10, 20, 30], values: [0, 1, 0, 1], valuesStr: ["0", "1", "0", "1"], xFlags: [false, false, false, false] },
    { name: "result", full_name: "cpu_tb.dut.result", scope: "cpu_tb.dut", width: 8, isBus: true,
      times: [0, 240], values: [170, 187], valuesStr: ["10101010", "10111011"], xFlags: [false, false] },
  ],
});

type Dict = Record<string, unknown>;

// Report records as GET /runs/{id}/report returns them (src/reports/model.py).
const REPORT_RECORDS: Record<string, Dict> = {
  synth_0001: {
    schema_version: 1, id: "synth_0001", kind: "synth", tool: "start_synthesis", plugin: null,
    status: "passed", started_at: "2026-12-05T10:00:00+00:00", finished_at: "2026-12-05T10:00:42+00:00",
    elapsed_sec: 42, parent_id: null, note: null,
    inputs: { top: "alu", files: [{ path: "alu.v", role: "rtl", sha256: "ab" }], params: { platform: "sky130hd" } },
    steps: [{ id: "synth", label: "synth", status: "passed", elapsed_sec: 20 }, { id: "finish", label: "finish", status: "passed", elapsed_sec: 22 }],
    checks: [{ id: "timing", label: "Timing", subject: null, scope: "design", verdict: "pass", detail: "setup slack +0.85 ns at 10 ns", source: "6_finish.rpt" }],
    metrics: [{ id: "wns", label: "WNS", value: 0.85, unit: "ns", better: "higher", qualifier: null, source: "6_finish.rpt" }],
    findings: { total: 0, items: [] },
    artifacts: [{ role: "layout", label: "6_final.gds", path: "synth_runs/synth_0001/orfs_results/6_final.gds" }],
    output_tail: null,
  },
  "lint-0000abcd": {
    schema_version: 1, id: "lint-0000abcd", kind: "lint", tool: "linter_tool", plugin: null,
    status: "failed", started_at: "2026-12-05T09:59:00+00:00", finished_at: "2026-12-05T09:59:00+00:00",
    elapsed_sec: null, parent_id: null, note: null,
    inputs: { top: null, files: [{ path: "alu.v", role: "rtl", sha256: "ab" }], params: { engine: "iverilog" } },
    steps: [],
    checks: [{ id: "lint", label: "Lint", subject: null, scope: "design", verdict: "fail", detail: "1 error · 0 warnings · iverilog", source: "iverilog" }],
    metrics: [],
    findings: { total: 1, items: [{ severity: "error", message: "syntax error near endmodule", file: "alu.v", line: 7, code: null }] },
    artifacts: [],
    output_tail: "alu.v:7: syntax error",
  },
};

// GET /report: one row per check with its run; deliberately no overall verdict.
const DESIGN_REPORT_MOCK = {
  schema_version: 1,
  design: { top: "alu", platform: "sky130hd", file_count: 1, files_changed_at: "2026-12-05T09:58:00+00:00" },
  checks: [
    { id: "lint", label: "Lint", subject: null, verdict: "fail", detail: "1 error · 0 warnings · iverilog", source: "iverilog", run_id: "lint-0000abcd", kind: "lint", finished_at: "2026-12-05T09:59:00+00:00", freshness: "current", freshness_reason: "", newer: [] },
    { id: "timing", label: "Timing", subject: null, verdict: "none", detail: "ORFS clamps a positive WNS to 0", source: "6_finish.rpt", run_id: "synth_0001", kind: "synth", finished_at: "2026-12-05T10:00:42+00:00", freshness: "stale", freshness_reason: "alu.v changed", newer: [] },
  ],
  not_run: [{ id: "sim.gate", label: "Gate sim" }],
  in_flight: [],
  spec: [],
  metrics: null,
  records: [],
  record_count: 2,
  // The agent's summary note (Phase 2): prose with a live reference chip.
  notes: [
    {
      key: "summary", kind: "summary", anchor: null,
      body: "**Lint fails** on {{lint-0000abcd:check.lint}}; fix it before re-running synthesis.",
      author: { actor: "agent", model: "claude-opus-5-5", surface: "chat" },
      written_at: "2026-12-05T10:01:00+00:00", outdated: false, outdated_reason: null, no_evidence: false,
      evidence: [{ ref: "lint-0000abcd", state_at_write: "current", state_now: "current" }],
      resolved: {
        "lint-0000abcd:check.lint": {
          type: "check", run_id: "lint-0000abcd", id: "lint", label: "Lint", verdict: "fail",
          detail: "1 error · 0 warnings · iverilog", freshness: "current", available: true,
        },
      },
    },
  ],
};

// Real-shaped subset of the backend's introspected tool catalog (GET /tools) —
// the Command Surface renders its groups/forms entirely from this.
const TOOL_CATALOG = [
  {
    name: "write_file",
    description: "Writes content to a file in the workspace.\nArgs:\n    filename: Name of the file (e.g., 'design.v', 'tb.v').\n    content: The text content to write.",
    category: "essential",
    argsSchema: {
      type: "object",
      properties: {
        filename: { type: "string" },
        content: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
      },
      required: ["filename"],
    },
    requiresSignIn: true, async: false, mutates: true,
  },
  {
    name: "waveform_tool",
    description: "Reads a VCD waveform file to inspect signal values.\nUse this when simulation fails to understand WHY.\nArgs:\n    vcd_file: Name of the .vcd file (e.g., 'dump.vcd').\n    signals: List of signal names to inspect.",
    category: "verification",
    argsSchema: {
      type: "object",
      properties: {
        vcd_file: { type: "string" },
        signals: { type: "array", items: { type: "string" } },
        start_time: { type: "integer", default: 0 },
        end_time: { type: "integer", default: 1000 },
      },
      required: ["vcd_file", "signals"],
    },
    requiresSignIn: false, async: false, mutates: false,
  },
  {
    name: "get_synthesis_metrics",
    description: "Returns structured synthesis metrics for a run.\nParses standard ORFS outputs (6_finish.rpt + synth_stat.txt) and returns JSON.",
    category: "synthesis",
    argsSchema: {
      type: "object",
      properties: { run_id: { anyOf: [{ type: "string" }, { type: "null" }], default: null } },
      required: [],
    },
    requiresSignIn: true, async: false, mutates: false,
  },
  {
    name: "search_logs_tool",
    description: "Searches for a keyword in OpenROAD logs and reports.\nArgs:\n    query: The string to search for.\n    run_id: Optional run ID for deterministic lookup.",
    category: "synthesis",
    argsSchema: {
      type: "object",
      properties: {
        query: { type: "string" },
        run_id: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
      },
      required: ["query"],
    },
    requiresSignIn: true, async: false, mutates: false,
  },
  {
    name: "run_xls_flow",
    description: "Executes the entire high-level XLS synthesis flow:\nDSLX Interpreter -> IR Conversion -> Optimization -> Codegen.\nArgs:\n    dslx_file: Name of the DSLX file (e.g. 'saturating_add.x').\n    top_module: Name of the top-level function or proc.",
    category: "hls",
    argsSchema: {
      type: "object",
      properties: {
        dslx_file: { type: "string" },
        top_module: { type: "string" },
        generator: { type: "string", default: "combinational" },
        pipeline_stages: { type: "integer", default: 0 },
        clock_period_ps: { type: "integer", default: 0 },
        delay_model: { type: "string", default: "sky130" },
        use_system_verilog: { type: "boolean", default: false },
      },
      required: ["dslx_file", "top_module"],
    },
    requiresSignIn: true, async: false, mutates: true,
  },
];

function installMocks(page: Page) {
  const state = {
    simCount: 0,
    runs: [] as Dict[],
    activity: [] as Dict[],
    simRunsDir: [] as Dict[],
  };
  let evSeq = 0;
  const serverEvent = (tool: string, status: string, summary: string, runId: string | null = null) => {
    state.activity.unshift({
      id: `srv-${evSeq++}`,
      ts: new Date().toISOString(),
      source: "user",
      tool,
      args: {},
      status,
      resultSummary: summary,
      durationMs: 850,
      runId,
      threadId: null,
    });
  };

  const rootDir = () => [
    ...(state.simRunsDir.length ? [{ name: "sim_runs", path: "sim_runs", kind: "dir" }] : []),
    { name: "alu.v", path: "alu.v", kind: "file", size: 44, modified: "2026-07-01T10:00:00" },
    { name: "constraints.sdc", path: "constraints.sdc", kind: "file", size: 40, modified: "2026-07-01T10:00:00" },
    { name: "cpu_tb.v", path: "cpu_tb.v", kind: "file", size: 46, modified: "2026-07-01T10:00:00" },
  ];

  const json = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

  // Optional JSON request body (POST /lint, /simulate now carry one).
  const bodyOf = (route: Route): Dict => {
    try {
      return (route.request().postDataJSON() as Dict) ?? {};
    } catch {
      return {};
    }
  };

  return page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    const m = route.request().method();

    if (p === "/api/sessions" && m === "GET")
      return json(route, [
        { id: "demo", name: "demo", model_name: "claude-sonnet-4-6", project_id: null, created_at: null, updated_at: null, total_tokens: 0, total_cost: 0 },
      ]);
    if (p === "/api/models" && m === "GET")
      return json(route, { default: "gemini-3-flash-preview", models: [
        { id: "claude-sonnet-4-6", label: "Claude Sonnet 4.6", provider: "anthropic", tier: "balanced", hint: "", available: true },
      ] });
    if (p === "/api/sessions/demo/threads" && m === "GET")
      return json(route, [{ id: "demo", session_id: "demo", title: "Chat 1", model: null, created_at: null, last_active: null }]);
    if (p.endsWith("/history")) return json(route, []);

    // ---- v2 snapshot boot ----
    if (p.endsWith("/workbench") && m === "GET")
      return json(route, {
        ok: true,
        manifest: MANIFEST,
        runs: state.runs,
        files: [],
        spec: null,
        code: [],
        synthesisRuns: [],
        activity: state.activity,
        rootDir: rootDir(),
      });

    // ---- lazy tree + quick-open index ----
    if (p.endsWith("/dir") && m === "GET") {
      if (url.searchParams.get("recursive") === "paths")
        return json(route, { ok: true, paths: Object.keys(CODE), truncated: false });
      const dirPath = url.searchParams.get("path") || "";
      if (dirPath === "") return json(route, { ok: true, path: "", entries: rootDir() });
      if (dirPath === "sim_runs") return json(route, { ok: true, path: dirPath, entries: state.simRunsDir });
      return json(route, { ok: false, error: { code: "not_found", message: "nope" } }, 404);
    }

    if (p.endsWith("/activity") && m === "GET")
      return json(route, { ok: true, events: state.activity, nextBefore: null });

    if (p.endsWith("/runs") && m === "GET") return json(route, { ok: true, runs: state.runs });

    // ---- actions ----
    if (p.endsWith("/lint") && m === "POST") {
      // Body is optional ({ engine } when present); auto resolves server-side.
      const requested = String(bodyOf(route).engine ?? "auto");
      const engine = requested === "auto" ? "iverilog" : requested;
      const warnings = [
        { file: "alu.v", line: 1, severity: "warning", message: "operator width mismatch", code: "WIDTH" },
      ];
      serverEvent("linter_tool", "ok", `passed (${engine}) · 0 error(s), 1 warning(s)`);
      return json(route, {
        ok: true, status: "passed", engine,
        warnings, errors: [], byFile: { "alu.v": warnings },
        command: `${engine} alu.v`, files: ["alu.v"],
      });
    }

    if (p.endsWith("/simulate") && m === "POST") {
      state.simCount += 1;
      const fail = state.simCount === 1;
      const id = `sim_000${state.simCount}`;
      // Echo the chosen testbench back as the run's top (backend behavior).
      const top = String(bodyOf(route).simTop ?? "") || "cpu_tb";
      const run = {
        id, kind: "sim", status: fail ? "failed" : "passed",
        createdAt: new Date().toISOString(), top, pinned: false, parentRunId: null,
        mode: "rtl", vcdPath: `sim_runs/${id}/dump.vcd`, passMarkerFound: !fail,
        failure: fail ? { type: "test_failed", firstFailureLine: "t=240ns ERROR result=0xBB expected 0xAA", timeNs: 240 } : null,
      };
      state.runs = [run, ...state.runs];
      state.simRunsDir.push({ name: id, path: `sim_runs/${id}`, kind: "dir" });
      serverEvent("run_simulation", fail ? "error" : "ok", `${id} ${run.status}`, id);
      return json(route, { ok: true, run });
    }

    if (p.endsWith("/synthesize") && m === "POST") {
      const run = {
        id: "synth_0001", kind: "synth", status: "running",
        createdAt: new Date().toISOString(), top: "alu", pinned: false, parentRunId: null,
        platform: "sky130hd", ppa: null,
      };
      state.runs = [run, ...state.runs];
      serverEvent("start_synthesis", "ok", "synth_0001 dispatched", "synth_0001");
      // Dispatch-only contract: { runId, pollAfterSec } — no jobId.
      return json(route, { ok: true, runId: "synth_0001", pollAfterSec: 2 });
    }
    // Self-healing run status (rich job shape). The UI never calls this on its
    // own — it exists for actor-style reads; the user-gesture Refresh goes
    // through /invoke get_synthesis_status below.
    const synthStatusJob = (status: string) => ({
      run_id: "synth_0001",
      status,
      stage: status === "completed" ? "finish" : "synthesis",
      current_stage: "finish",
      stages: {},
      stage_history: [
        { stage: "synth", status: "completed", ended_at: new Date().toISOString() },
        { stage: "finish", status, ended_at: status === "completed" ? new Date().toISOString() : null },
      ],
      dispatched_at: new Date().toISOString(),
      timeout_sec: 1800,
      top_module: "alu",
      elapsed_sec: 42,
      last_log_lines: ["Finished 6_report"],
      artifacts_found: status === "completed",
      summary_metrics: { wns_ns: 0.85 },
      auto_checks: {},
      check_notes: "",
      next_action: null,
      poll_after_sec: 5,
      backend: "local_docker",
      remote: false,
      execution_label: "local",
    });
    const completeSynthRun = () => {
      state.runs = state.runs.map((r) =>
        r.id === "synth_0001"
          ? { ...r, status: "passed", ppa: { areaUm2: 142.5, cells: 48, wnsNs: 0.85, tnsNs: 0, fmaxMhz: 120, powerMw: 1.2 } }
          : r
      );
    };
    if (/\/runs\/[^/]+\/status$/.test(p) && m === "GET") {
      completeSynthRun();
      return json(route, { ok: true, job: synthStatusJob("completed") });
    }

    // ---- artifacts ----
    if (p.includes("/waveform/")) {
      const file = decodeURIComponent(p.split("/waveform/")[1]);
      return json(route, WAVE(file));
    }
    // Reports are computed on read (src/reports): one record per run, and a
    // design report naming the run behind each check. The run route first —
    // `/report` is a suffix of it.
    const runReport = /\/runs\/([^/]+)\/report$/.exec(p);
    if (runReport && m === "GET") {
      const id = decodeURIComponent(runReport[1]);
      const rec = REPORT_RECORDS[id];
      if (!rec) return json(route, { ok: false, error: { code: "not_found", message: `Run ${id} not found.` } }, 404);
      return json(route, { ok: true, result: rec, freshness: "current", freshness_reason: "", baseline_run_id: null });
    }
    if (p.endsWith("/report") && m === "GET") return json(route, { ok: true, report: DESIGN_REPORT_MOCK });
    if (p.includes("/file/")) {
      const file = decodeURIComponent(p.split("/file/")[1].split("?")[0]);
      const content = CODE[file] ?? "// empty\n";
      return json(route, { filename: file, content, size: content.length, binary: false, tooLarge: false });
    }
    // ---- introspected tool catalog (command surface) ----
    if (p.endsWith("/tools") && m === "GET")
      return json(route, { ok: true, tools: TOOL_CATALOG });

    // ---- curated tool invocation (command surface + run Refresh gesture) ----
    if (p.endsWith("/invoke") && m === "POST") {
      const body = bodyOf(route);
      if (body.tool === "get_synthesis_status") {
        // The user-gesture Refresh: the tool's status read reconciles the run
        // to completed and is itself logged as a source-ui activity event.
        completeSynthRun();
        serverEvent("get_synthesis_status", "ok", "synth_0001 completed", "synth_0001");
        return json(route, {
          ok: true,
          tool: "get_synthesis_status",
          // /invoke returns the tool's raw result — a JSON STRING, like the
          // real registry does; the frontend must parse it defensively.
          result: JSON.stringify(synthStatusJob("completed")),
        });
      }
      return json(route, {
        ok: true,
        tool: "get_synthesis_metrics",
        result: { status: "ok", run_id: "synth_0001", metrics: { wns_ns: 0.85 } },
      });
    }

    if (p.endsWith("/layouts")) return json(route, { layouts: [], missing_binaries: [] });
    if (p.endsWith("/schematics")) return json(route, []);
    if (p.endsWith("/spec")) return json(route, { detail: "No spec" }, 404);

    return json(route, []);
  });
}

const openPalette = async (page: Page) => {
  await page.keyboard.press("ControlOrMeta+k");
  await expect(page.getByPlaceholder("Run a command…")).toBeVisible();
};

test("one layout boots from the snapshot — tree + runs, Results home, Activity dock, agent closed", async ({ page }) => {
  await installMocks(page);
  await page.goto("/w/demo");

  await expect(page.getByTestId("workbench-v2")).toBeVisible();
  // Left column: real tree from the snapshot rootDir, the Runs list under it.
  await expect(page.getByRole("tree").getByText("alu.v")).toBeVisible();
  await expect(page.getByRole("tree").getByText("cpu_tb.v")).toBeVisible();
  await expect(page.getByTestId("runs-section")).toBeVisible();
  // Runs collapse to their header row and back WITHOUT remounting: the kind
  // filter survives, and the header stays fully visible while collapsed.
  const runs = page.getByTestId("runs-section");
  await runs.getByTestId("runs-kind-filter").click();
  await expect(runs.getByTestId("runs-kind-filter")).toHaveText("sim");
  await runs.getByRole("button", { name: "Collapse runs" }).click();
  await expect(runs.getByRole("button", { name: "Expand runs" })).toBeVisible();
  const box = await runs.boundingBox();
  expect(box && box.height).toBeGreaterThanOrEqual(31);
  expect(box && box.height).toBeLessThanOrEqual(36);
  await runs.getByRole("button", { name: "Expand runs" }).click();
  await expect(runs.getByTestId("runs-kind-filter")).toHaveText("sim");
  await runs.getByTestId("runs-kind-filter").click();
  await runs.getByTestId("runs-kind-filter").click();
  await expect(runs.getByTestId("runs-kind-filter")).toHaveText("all");
  // Center: the workspace opens on its pinned Results tab (the design report).
  await expect(page.getByTestId("artifact-home-tab")).toHaveText("Results");
  await expect(page.getByTestId("artifact-home-tab")).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("design-report")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText("Nothing open")).toHaveCount(0);
  // Dock: Activity only.
  const dock = page.getByTestId("bottom-dock");
  await expect(dock.getByRole("button", { name: /Activity/ })).toBeVisible();
  await expect(dock.getByRole("button", { name: /^Runs/ })).toHaveCount(0);
  // The agent panel rests closed (kept mounted, zero width, inert); the top
  // bar offers it.
  await expect(page.getByTestId("agent-panel")).toHaveAttribute("data-state", "closed");
  await expect(page.getByTestId("agent-panel")).not.toBeVisible();
  await expect(page.getByTestId("topbar-agent")).toContainText("⌘I");
  // The v1 pipeline spine is gone.
  await expect(page.locator("[data-stage]")).toHaveCount(0);
  await page.screenshot({ path: "e2e-artifacts/wb2-shell.png", fullPage: true });
});

test("palette flow: lint → sim (fail) → waveform → synth → run report → design report", async ({ page }) => {
  await installMocks(page);
  await page.goto("/w/demo");
  await expect(page.getByText("alu.v", { exact: true })).toBeVisible();

  // ⌘K → Lint (manifest defaults, no modal). The toast names the engine the
  // backend resolved (auto → iverilog in the mock).
  await openPalette(page);
  await page.getByRole("option", { name: /^Lint/ }).click();
  // Scoped to the toast: the Activity row reads the same plain words.
  const toasts = page.getByRole("region", { name: "Notifications" });
  await expect(toasts.getByText(/Lint passed \(iverilog\)/)).toBeVisible();
  // The activity feed shows the user-initiated call as a plain-language line.
  await expect(
    page.getByTestId("bottom-dock").getByTestId("activity-summary").filter({ hasText: /^Lint passed \(iverilog\)/ }).first()
  ).toBeVisible();
  await page.screenshot({ path: "e2e-artifacts/wb2-lint.png", fullPage: true });

  // ⌘K → Simulate → failed run appears in Runs with honest failure time + unread dot
  await openPalette(page);
  await page.getByRole("option", { name: /^Simulate/ }).click();
  await expect(toasts.getByText(/Simulation failed/)).toBeVisible();
  const dock = page.getByTestId("runs-section");
  await expect(dock.getByText("sim_0001")).toBeVisible();
  // Anchor on the status chip — the run-reason line also mentions 240ns, so a
  // bare /240ns/ is ambiguous under strict mode.
  await expect(dock.getByText(/failed @ 240\s?ns/)).toBeVisible();
  await expect(dock.locator('[title="new"]')).toBeVisible();
  await page.screenshot({ path: "e2e-artifacts/wb2-sim-fail.png", fullPage: true });

  // Open the failed run → its waveform tab (per-run artifact, unread cleared)
  await dock.getByText("sim_0001").click();
  await expect(page.getByText("Waveform · sim_0001")).toBeVisible();
  await expect(dock.locator('[title="new"]')).toHaveCount(0);
  await page.screenshot({ path: "e2e-artifacts/wb2-waveform.png", fullPage: true });

  // ⌘K → Synthesize → DISPATCH-ONLY: the running row appears and the UI does
  // NOT poll. The user-gesture Refresh on the row (→ /invoke
  // get_synthesis_status, logged as a ui activity event) applies the terminal
  // status: unread marker + completion toast, then the report opens on click.
  await openPalette(page);
  await page.getByRole("option", { name: /^Synthesize/ }).click();
  await expect(page.getByText(/Synthesis dispatched/)).toBeVisible();
  await expect(dock.getByText("synth_0001")).toBeVisible();
  await expect(dock.locator('[data-run-id="synth_0001"]').getByText("running")).toBeVisible();
  await dock.getByTestId("run-refresh-synth_0001").click();
  await expect(toasts.getByText(/Synthesis completed/)).toBeVisible();
  // running → terminal marked the run unread (no auto-switching).
  await expect(dock.locator('[title="new"]')).toBeVisible();
  await dock.getByText("synth_0001").click();
  await expect(page.getByText("Report · synth_0001")).toBeVisible();
  // The run report is the record itself: its check, metric and artifacts.
  const result = page.getByTestId("result-view");
  await expect(result.getByText("setup slack +0.85 ns at 10 ns", { exact: false })).toBeVisible({ timeout: 10_000 });
  await expect(result.getByText("WNS")).toBeVisible();
  await page.screenshot({ path: "e2e-artifacts/wb2-report.png", fullPage: true });

  // The design report (the Results home tab): one row per check naming its
  // run, stale rows say why, a 'none' verdict reads "no verdict", and a
  // record opens from its row.
  await page.getByTestId("artifact-home-tab").click();
  const design = page.getByTestId("design-report");
  await expect(design.getByText("alu.v changed")).toBeVisible({ timeout: 10_000 });
  await expect(design.getByText("no verdict: ORFS clamps a positive WNS to 0")).toBeVisible();
  await expect(design.getByText("not run")).toBeVisible();
  // The agent's summary leads, attributed, with a live chip — not a verdict.
  const lead = design.getByTestId("report-lead-notes");
  await expect(lead.getByText("Agent · claude-opus-5-5")).toBeVisible();
  await expect(lead.getByTestId("ref-check")).toBeVisible();
  await design.getByTestId("report-check-lint").getByRole("button", { name: "lint-0000abcd", exact: true }).click();
  await expect(page.getByText("Report · lint-0000abcd")).toBeVisible();
  await expect(page.getByTestId("result-findings").getByText("syntax error near endmodule")).toBeVisible();
  await page.screenshot({ path: "e2e-artifacts/wb2-design-report.png", fullPage: true });

  // No auto-switching happened along the way: the report tab was opened by us,
  // and the waveform tab is still there.
  await expect(page.getByText("Waveform · sim_0001")).toBeVisible();
});

test("sim options: TB combobox suggests manifest testbenches; POST carries simTop", async ({ page }) => {
  await installMocks(page);
  await page.goto("/w/demo");
  await expect(page.getByText("alu.v", { exact: true })).toBeVisible();

  // ⌘K → gear on Simulate opens the param modal instead of running.
  await openPalette(page);
  await page.getByRole("button", { name: "Simulate options" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("run_simulation")).toBeVisible();

  // The TB combo defaults to the manifest simTop and suggests the manifest's
  // derived testbench modules on focus.
  const combo = dialog.getByRole("combobox", { name: "Testbench" });
  await expect(combo).toHaveValue("cpu_tb");
  await combo.fill("");
  await combo.click();
  await expect(dialog.getByRole("option", { name: "cpu_tb" })).toBeVisible();
  await dialog.getByRole("option", { name: "cpu_tb" }).click();
  await expect(combo).toHaveValue("cpu_tb");

  // Run → the POST /simulate body carries the chosen testbench.
  const [req] = await Promise.all([
    page.waitForRequest((r) => r.url().includes("/simulate") && r.method() === "POST"),
    dialog.getByRole("button", { name: /^Run/ }).click(),
  ]);
  expect(req.postDataJSON()).toMatchObject({ simTop: "cpu_tb", mode: "rtl" });

  // The mock echoes simTop into run.top; the run lands in the Runs list.
  await expect(page.getByTestId("runs-section").getByText("sim_0001")).toBeVisible();
});

test("file tree → code tab: open, focus-if-open, close", async ({ page }) => {
  await installMocks(page);
  await page.goto("/w/demo");
  await expect(page.getByText("alu.v", { exact: true })).toBeVisible();

  await page.getByText("alu.v", { exact: true }).click();
  // Tab appears; content loads via the smart-file endpoint (Monaco may fall
  // back to the plain renderer if its CDN is unreachable — content either way).
  await expect(page.getByRole("tab", { name: /alu\.v/ })).toBeVisible();
  // String matching (not regex): Monaco renders spaces as &nbsp; — Playwright
  // normalizes whitespace for string matchers but not for regexes.
  await expect(page.getByText("real content")).toBeVisible({ timeout: 15_000 });

  // Opening the same file again focuses the existing tab, not a duplicate.
  await page.getByText("cpu_tb.v", { exact: true }).first().click();
  await expect(page.getByRole("tab", { name: /cpu_tb\.v/ })).toBeVisible();
  await page.getByText("alu.v", { exact: true }).first().click();
  await expect(page.getByRole("tab", { name: /alu\.v/ })).toHaveCount(1);

  await page.screenshot({ path: "e2e-artifacts/wb2-code.png", fullPage: true });
});

test("quick open (⌘P) opens an artifact by fuzzy name", async ({ page }) => {
  await installMocks(page);
  await page.goto("/w/demo");
  await expect(page.getByText("alu.v", { exact: true })).toBeVisible();

  await page.keyboard.press("ControlOrMeta+p");
  const input = page.getByPlaceholder("Open artifact…");
  await expect(input).toBeVisible();
  await input.fill("cpu_tb");
  // Wait for the filtered row before Enter: the path index loads async, and
  // an Enter that lands mid-refilter selects nothing.
  await expect(page.getByRole("option", { name: /cpu_tb\.v/ })).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tab", { name: /cpu_tb\.v/ })).toBeVisible();
});

// S3: ⌘O session quick-switch — grouped list (left) + detail pane (right) with
// the shell choice and the lazily-fetched chat list; Esc closes.
test("quick switch (⌘O): current session, detail pane, empty state, esc closes", async ({ page }) => {
  await installMocks(page);
  await page.goto("/w/demo");
  await expect(page.getByText("alu.v", { exact: true })).toBeVisible();

  await page.keyboard.press("ControlOrMeta+o");
  const qs = page.getByTestId("quick-switch");
  await expect(qs).toBeVisible();

  // The active session row carries the "current" chip.
  const row = qs.getByTestId("qs-session-demo");
  await expect(row).toBeVisible();
  await expect(row.getByText("current")).toBeVisible();

  // Detail pane: one Open (one layout) and the jump-to-chat list, hydrated
  // lazily (debounced threadsApi.list).
  const detail = qs.getByTestId("qs-detail");
  await expect(detail.getByRole("button", { name: "Open", exact: true })).toBeVisible();
  await expect(detail.getByRole("button", { name: "Open in Chat" })).toHaveCount(0);
  await expect(detail.getByText("Chat 1")).toBeVisible();

  // Nonsense query → honest empty state (and the detail pane goes blank).
  await page.getByPlaceholder("Switch to a session…").fill("zzznope");
  await expect(qs.getByTestId("qs-empty")).toHaveText('No sessions match "zzznope"');

  await page.keyboard.press("Escape");
  await expect(qs).toHaveCount(0);
});

// One layout (bench-ui PR 2): the agent is a right panel, closed by default;
// ⌘I toggles it; an old `?view=agent` bookmark opens it once and the param is
// dropped from the URL; ⌥L lints (the run keys moved off ⌘L/⌘R/⌘Y).
test("agent panel: ?view=agent opens it and drops view; ⌘I toggles; ⌥L lints", async ({ page }) => {
  await installMocks(page);
  await page.goto("/w/demo?view=agent");

  await expect(page.getByTestId("workbench-v2")).toBeVisible();
  await expect(page.getByTestId("agent-panel")).toBeVisible();
  await expect(page.getByPlaceholder("Describe your RTL design requirements...")).toBeVisible();
  await page.waitForURL((u) => !u.searchParams.has("view"));
  // Same layout as always: Results home + tree + Activity dock.
  await expect(page.getByTestId("artifact-home-tab")).toBeVisible();
  await expect(page.getByTestId("bottom-dock")).toBeVisible();

  // ⌘I closes and reopens the panel — from the page and from inside the
  // composer (navigation keys work while typing).
  // The panel is keep-alive: an unsent draft survives the toggle.
  const composer = page.getByPlaceholder("Describe your RTL design requirements...");
  await page.getByTestId("artifact-home-tab").click();
  await page.keyboard.press("ControlOrMeta+i");
  await expect(page.getByTestId("agent-panel")).toHaveAttribute("data-state", "closed");
  await expect(page.getByTestId("agent-panel")).not.toBeVisible();
  await page.keyboard.press("ControlOrMeta+i");
  await expect(page.getByTestId("agent-panel")).toBeVisible();
  // Opening hands focus to the composer: typing right after ⌘I lands in the
  // agent box, never in whatever the editor or dock held before.
  await expect(composer).toBeFocused();
  await page.keyboard.type("make the fifo 32 deep");
  await page.keyboard.press("ControlOrMeta+i");
  await expect(page.getByTestId("agent-panel")).toHaveAttribute("data-state", "closed");
  await expect(page.getByTestId("agent-panel")).not.toBeVisible();
  // Focus left the inert panel: the next ⌘I still works, and Tab never
  // lands inside the closed panel.
  await page.keyboard.press("Tab");
  expect(
    await page.evaluate(() => !!document.activeElement?.closest('[data-testid="agent-panel"]'))
  ).toBe(false);
  await page.keyboard.press("ControlOrMeta+i");
  await expect(page.getByTestId("agent-panel")).toBeVisible();
  await expect(composer).toHaveValue("make the fifo 32 deep");
  await expect(composer).toBeFocused();
  await page.keyboard.press("ControlOrMeta+i");
  await expect(page.getByTestId("agent-panel")).not.toBeVisible();

  // ⌥L lints with the manifest defaults (focus outside any text field).
  await page.getByTestId("artifact-home-tab").click();
  await page.keyboard.press("Alt+KeyL");
  await expect(
    page.getByRole("region", { name: "Notifications" }).getByText(/Lint passed \(iverilog\)/)
  ).toBeVisible();
  await page.screenshot({ path: "e2e-artifacts/wb2-one-layout.png", fullPage: true });
});

test("command surface: browse → Metrics → live payload → invoke → inline result", async ({ page }) => {
  await installMocks(page);
  await page.goto("/w/demo");
  await expect(page.getByText("alu.v", { exact: true })).toBeVisible();

  // The Metrics run_id param needs a synth run — dispatch Synthesize first,
  // exactly like the palette flow test does.
  await openPalette(page);
  await page.getByRole("option", { name: /^Synthesize/ }).click();
  await expect(page.getByText(/Synthesis dispatched/)).toBeVisible();
  await expect(page.getByTestId("runs-section").getByText("synth_0001")).toBeVisible();

  // ⌘K → "All commands…" opens the command surface.
  await openPalette(page);
  await page.getByRole("option", { name: /All commands/ }).click();
  const surface = page.getByTestId("command-surface");
  await expect(surface).toBeVisible();

  // Left rail → the schema-driven catalog's generated label for
  // get_synthesis_metrics: the right pane shows the live tool-call payload.
  await surface.getByRole("button", { name: "Get Synthesis Metrics", exact: true }).click();
  await expect(surface.locator('[aria-label="tool call payload"]')).toContainText(
    "get_synthesis_metrics"
  );

  // Invoke → the curated /invoke result renders inline in the result pane.
  await page.getByTestId("command-surface-invoke").click();
  await expect(surface.getByText("wns_ns")).toBeVisible();
  await page.screenshot({ path: "e2e-artifacts/wb2-command-surface.png", fullPage: true });
});

