import { describe, it, expect, beforeEach, vi } from "vitest";

// Mock the API layer so these tests run with no backend (Tier 1, jsdom).
vi.mock("@/lib/api", () => ({
  projectsApi: {},
  sessionsApi: {},
  chatApi: {},
  threadsApi: {},
  modelsApi: {},
  workspaceApi: {},
  // Mirrors the real detection: by CODE, never by message (W4/A17).
  isSignInRequired: (e: unknown) =>
    (e as { code?: string } | null)?.code === "signin_required",
  workbenchApi: {
    invokeTool: vi.fn(),
    updateManifest: vi.fn(),
    getManifest: vi.fn(),
    getToolCatalog: vi.fn(),
    getActivity: vi.fn().mockResolvedValue({ ok: true, events: [], nextBefore: null }),
    // Core-command engine deps (runSurfaceCommand now AWAITS runCommand).
    lint: vi.fn(),
    simulate: vi.fn(),
    synthesize: vi.fn(),
    retryRun: vi.fn(),
    listRuns: vi.fn().mockResolvedValue([]),
  },
}));

import {
  CORE_SURFACE_COMMANDS,
  CORE_TWIN_TOOLS,
  buildSurfaceCommands,
  buildSurfacePayload,
  jsonParamErrors,
  prettifyToolName,
  runSurfaceCommand,
  surfaceDefaults,
  toolToSurfaceCommand,
  type SurfaceCtx,
} from "@/lib/commandSurface";
import { useStore } from "@/lib/store";
import { workbenchApi } from "@/lib/api";
import type { RunSummary, ToolCatalogEntry } from "@/types";

// ---- fixtures -----------------------------------------------------------------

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

const MANIFEST = {
  sessionId: "s1",
  files: [
    { name: "alu.v", role: "rtl" as const, path: "alu.v" },
    { name: "tb.v", role: "tb" as const, path: "tb.v" },
  ],
  synthTop: "alu",
  simTop: "tb",
  clockPeriodNs: 10,
  platform: "sky130hd",
};

const synthRun = (id: string): RunSummary => ({
  id, kind: "synth", status: "passed", createdAt: null, top: "alu", pinned: false,
});

const CTX: SurfaceCtx = {
  manifest: MANIFEST,
  runs: [synthRun("synth_0002"), synthRun("synth_0001")],
  wsPaths: ["alu.v", "tb.v"],
  wsPathsTruncated: false,
};

const entry = (over: Partial<ToolCatalogEntry>): ToolCatalogEntry => ({
  name: "tool",
  description: "Does a thing.\nArgs:\n  x: something.",
  category: "essential",
  argsSchema: { type: "object", properties: {}, required: [] },
  requiresSignIn: false,
  async: false,
  mutates: false,
  ...over,
});

const CATALOG: ToolCatalogEntry[] = [
  entry({ name: "write_file", category: "essential", requiresSignIn: true, mutates: true,
    description: "Writes content to a file in the workspace.\nArgs:\n  filename: Name of the file.",
    argsSchema: {
      type: "object",
      properties: {
        filename: { type: "string" },
        content: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
      },
      required: ["filename"],
    } }),
  // Core twins — must be skipped in favor of the hand-defined Flow commands.
  entry({ name: "linter_tool", category: "essential" }),
  entry({ name: "run_simulation", category: "essential", mutates: true }),
  entry({ name: "update_manifest", category: "manifest", requiresSignIn: true, mutates: true,
    description: "Upserts manifest fields.",
    argsSchema: {
      type: "object",
      properties: { updates_json: { type: "string" } },
      required: ["updates_json"],
    } }),
  entry({ name: "start_synthesis", category: "synthesis", async: true, requiresSignIn: true, mutates: true }),
  entry({ name: "retry_pd", category: "synthesis", async: true, requiresSignIn: true, mutates: true }),
  entry({ name: "get_synthesis_metrics", category: "synthesis", requiresSignIn: true,
    description: "Returns structured synthesis metrics for a run.\nParses standard ORFS outputs and returns JSON.",
    argsSchema: {
      type: "object",
      properties: { run_id: { anyOf: [{ type: "string" }, { type: "null" }], default: null } },
      required: [],
    } }),
  entry({ name: "search_logs_tool", category: "synthesis",
    description: "Searches for a keyword in OpenROAD logs and reports.\nArgs:\n  query: The string to search for.",
    argsSchema: {
      type: "object",
      properties: {
        query: { type: "string" },
        run_id: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
      },
      required: ["query"],
    } }),
  entry({ name: "run_xls_flow", category: "hls", requiresSignIn: true, mutates: true,
    description: "Executes the entire high-level XLS synthesis flow.\nArgs:\n  dslx_file: Name of the DSLX file." }),
];

beforeEach(() => {
  vi.clearAllMocks();
  useStore.setState({
    currentSession: SESSION as never,
    manifest: MANIFEST,
    runs: CTX.runs,
    // storeCtx() reads the recursive path-index slice (W2/A8), not dirCache.
    pathIndex: { status: "ready", paths: ["alu.v", "tb.v"], truncated: false, error: null },
    activity: { serverEvents: [], localEvents: [], status: "empty", nextBefore: null, error: null },
    toolCatalog: { tools: [], status: "empty", error: null },
  });
});

// ---- prettify -------------------------------------------------------------------

describe("prettifyToolName", () => {
  it("strips the _tool suffix and Title-Cases snake_case", () => {
    expect(prettifyToolName("get_synthesis_metrics")).toBe("Get Synthesis Metrics");
    expect(prettifyToolName("search_logs_tool")).toBe("Search Logs");
    expect(prettifyToolName("waveform_tool")).toBe("Waveform");
    expect(prettifyToolName("write_file")).toBe("Write File");
  });
});

// ---- buildSurfaceCommands ----------------------------------------------------------

describe("buildSurfaceCommands", () => {
  it("pins Flow (the core four) first, then catalog categories in first-seen order", () => {
    const { groups } = buildSurfaceCommands(CATALOG, CTX);
    expect(groups.map((g) => g.label)).toEqual([
      "Flow",
      "Essential",
      "Manifest",
      "Synthesis",
      "HLS",
    ]);
    expect(groups[0].commands.map((c) => c.id)).toEqual(["lint", "sim", "synth", "pnr"]);
    expect(groups[0].commands.map((c) => c.tool)).toEqual(
      CORE_SURFACE_COMMANDS.map((c) => c.tool)
    );
  });

  it("skips catalog entries duplicating a core command", () => {
    const { groups } = buildSurfaceCommands(CATALOG, CTX);
    const generated = groups.slice(1).flatMap((g) => g.commands.map((c) => c.tool));
    for (const twin of Array.from(CORE_TWIN_TOOLS)) {
      expect(generated).not.toContain(twin);
    }
    expect(CORE_TWIN_TOOLS.has("run_simulation")).toBe(true);
  });

  it("generates commands with prettified labels, short descs, and policy flags", () => {
    const { groups } = buildSurfaceCommands(CATALOG, CTX);
    const synthesis = groups.find((g) => g.label === "Synthesis")!;
    const metrics = synthesis.commands.find((c) => c.id === "get_synthesis_metrics")!;
    expect(metrics.label).toBe("Get Synthesis Metrics");
    expect(metrics.tool).toBe("get_synthesis_metrics");
    // Full docstring shortened — no Args section, keeps the summary lines.
    expect(metrics.desc).toBe(
      "Returns structured synthesis metrics for a run.\nParses standard ORFS outputs and returns JSON."
    );
    expect(metrics.requiresSignIn).toBe(true);
    expect(metrics.async).toBe(false);
    expect(metrics.core).toBeUndefined();
  });

  it("builds schema-driven params (run_id convention picker on Metrics)", () => {
    const { groups } = buildSurfaceCommands(CATALOG, CTX);
    const metrics = groups.flatMap((g) => g.commands).find((c) => c.id === "get_synthesis_metrics")!;
    expect(metrics.params).toHaveLength(1);
    expect(metrics.params[0]).toMatchObject({
      key: "run_id",
      editor: "enum",
      source: "run",
      optional: true,
      def: "",
    });
    expect(metrics.params[0].options).toEqual(["", "synth_0002", "synth_0001"]);
  });

  it("with an empty catalog only Flow renders (loading/error states)", () => {
    const { groups } = buildSurfaceCommands([], CTX);
    expect(groups).toHaveLength(1);
    expect(groups[0].label).toBe("Flow");
  });

  it("takes the core four's sign-in gating and mutates from the catalog, not a literal", () => {
    // The core commands used to hand-declare requiresSignIn/mutates alongside
    // the backend's own policy for the same tool; the two could disagree.
    const flow = buildSurfaceCommands(CATALOG, CTX).groups[0].commands;
    const synth = flow.find((c) => c.id === "synth")!;
    expect(synth.requiresSignIn).toBe(true);
    expect(synth.mutates).toBe(true);
    const lint = flow.find((c) => c.id === "lint")!;
    expect(lint.requiresSignIn).toBe(false);
    // Nothing to read from → the command still renders, ungated by a guess.
    const offline = buildSurfaceCommands([], CTX).groups[0].commands;
    expect(offline.find((c) => c.id === "synth")!.requiresSignIn).toBeUndefined();
  });

  it("the synth core command describes the run_id-only dispatch contract (no job_id)", () => {
    const synth = CORE_SURFACE_COMMANDS.find((c) => c.id === "synth")!;
    expect(synth.desc).toContain("run_id");
    expect(synth.desc).not.toContain("job_id");
    expect(synth.desc).toContain("no client polling");
  });
});

// ---- payload from generated commands --------------------------------------------------

describe("buildSurfacePayload (schema-driven commands)", () => {
  it("omits optional empties, keeps required fields", () => {
    const search = toolToSurfaceCommand(
      CATALOG.find((e) => e.name === "search_logs_tool")!,
      CTX
    );
    const payload = buildSurfacePayload(search, { query: "slack" }, CTX);
    expect(payload).toEqual({ tool: "search_logs_tool", arguments: { query: "slack" } });
    // Choosing a run includes it.
    const withRun = buildSurfacePayload(search, { query: "slack", run_id: "synth_0001" }, CTX);
    expect(withRun.arguments).toEqual({ query: "slack", run_id: "synth_0001" });
  });

  it("defaults come from surfaceDefaults (run pickers pre-resolve options)", () => {
    const metrics = toolToSurfaceCommand(
      CATALOG.find((e) => e.name === "get_synthesis_metrics")!,
      CTX
    );
    expect(surfaceDefaults(metrics, CTX)).toEqual({ run_id: "" });
    expect(buildSurfacePayload(metrics, {}, CTX).arguments).toEqual({});
  });
});

// ---- runSurfaceCommand -------------------------------------------------------------------

describe("runSurfaceCommand", () => {
  it("POSTs /invoke for schema-driven commands and returns the result inline", async () => {
    vi.mocked(workbenchApi.invokeTool).mockResolvedValue({
      ok: true,
      tool: "get_synthesis_metrics",
      result: { status: "ok", metrics: { wns_ns: 0.85 } },
    });
    const metrics = toolToSurfaceCommand(
      CATALOG.find((e) => e.name === "get_synthesis_metrics")!,
      CTX
    );
    const res = await runSurfaceCommand(metrics, {});
    expect(workbenchApi.invokeTool).toHaveBeenCalledWith("s1", "get_synthesis_metrics", {});
    expect(res).toMatchObject({ ok: true, result: { status: "ok" } });
    // Optimistic activity: running → ok upsert landed in local events.
    const locals = useStore.getState().activity.localEvents;
    expect(locals.some((e) => e.tool === "get_synthesis_metrics" && e.status === "ok")).toBe(true);
  });

  it("surfaces invoke errors as { ok:false } with the message (and fieldErrors when attached)", async () => {
    const err = Object.assign(new Error("Invalid arguments"), {
      details: { fields: [{ field: "run_id", message: "unknown run" }] },
    });
    vi.mocked(workbenchApi.invokeTool).mockRejectedValue(err);
    const metrics = toolToSurfaceCommand(
      CATALOG.find((e) => e.name === "get_synthesis_metrics")!,
      CTX
    );
    const res = await runSurfaceCommand(metrics, { run_id: "synth_9999" });
    expect(res).toEqual({
      ok: false,
      result: "Invalid arguments",
      fieldErrors: [{ field: "run_id", message: "unknown run" }],
    });
  });

  it("message-only errors (actionFetch today) yield no fieldErrors", async () => {
    vi.mocked(workbenchApi.invokeTool).mockRejectedValue(new Error("boom"));
    const metrics = toolToSurfaceCommand(
      CATALOG.find((e) => e.name === "get_synthesis_metrics")!,
      CTX
    );
    const res = await runSurfaceCommand(metrics, {});
    expect(res).toMatchObject({ ok: false, result: "boom" });
    expect(res?.fieldErrors).toBeUndefined();
  });

  it("update_manifest goes through /invoke so the edit is an Activity event (invariant 3)", async () => {
    vi.mocked(workbenchApi.invokeTool).mockResolvedValue({ tool: "update_manifest", result: "Manifest updated." } as any);
    vi.mocked(workbenchApi.getManifest).mockResolvedValue(MANIFEST);
    const cmd = toolToSurfaceCommand(CATALOG.find((e) => e.name === "update_manifest")!, CTX);
    const res = await runSurfaceCommand(cmd, { updates_json: '{"synthTop":"alu2"}' });
    expect(workbenchApi.invokeTool).toHaveBeenCalledWith("s1", "update_manifest", {
      updates_json: '{"synthTop":"alu2"}',
    });
    expect(workbenchApi.updateManifest).not.toHaveBeenCalled();
    expect(res?.ok).toBe(true);
  });

  it("update_manifest: the wrapper's 'Error: …' reply is a failure, not 'updated'", async () => {
    vi.mocked(workbenchApi.invokeTool).mockResolvedValue({
      tool: "update_manifest",
      result: "Error: unknown role 'rtll'",
    } as any);
    const cmd = toolToSurfaceCommand(CATALOG.find((e) => e.name === "update_manifest")!, CTX);
    const res = await runSurfaceCommand(cmd, { updates_json: '{"files":[{"path":"a.v","role":"rtll"}]}' });
    expect(res).toMatchObject({ ok: false, result: "Error: unknown role 'rtll'" });
  });

  it("update_manifest rejects invalid JSON without calling the backend", async () => {
    const cmd = toolToSurfaceCommand(CATALOG.find((e) => e.name === "update_manifest")!, CTX);
    const res = await runSurfaceCommand(cmd, { updates_json: "{not json" });
    expect(res).toEqual({ ok: false, result: "updates_json is not valid JSON" });
    expect(workbenchApi.updateManifest).not.toHaveBeenCalled();
  });

  // dev#51 (1): core commands are AWAITED — the Surface's spinner and result
  // pane reflect what actually happened instead of a detached void promise.

  it("core sync commands are awaited and return their real completion inline", async () => {
    vi.mocked(workbenchApi.lint).mockResolvedValue({
      ok: true,
      status: "passed",
      warnings: [],
      errors: [],
      byFile: {},
      command: "verilator --lint-only -Wall alu.v",
      files: ["alu.v"],
      engine: "verilator",
    } as never);
    const res = await runSurfaceCommand(CORE_SURFACE_COMMANDS[0], {});
    // lint is core: no /invoke call — but the outcome IS rendered inline now.
    expect(workbenchApi.invokeTool).not.toHaveBeenCalled();
    expect(res).toEqual({ ok: true, result: "passed (verilator) · 0 error(s), 0 warning(s)" });
  });

  it("core command failures surface inline as ok:false (never silent)", async () => {
    vi.mocked(workbenchApi.lint).mockRejectedValue(new Error("HTTP 500 — lint backend down"));
    const res = await runSurfaceCommand(CORE_SURFACE_COMMANDS[0], {});
    expect(res).toEqual({ ok: false, result: "HTTP 500 — lint backend down" });
  });

  it("async core dispatch success returns {ok, dispatched, runId} — FA7 replaces the null contract", async () => {
    vi.mocked(workbenchApi.synthesize).mockResolvedValue({
      ok: true,
      runId: "synth_0009",
      pollAfterSec: 5,
    } as never);
    const synth = CORE_SURFACE_COMMANDS.find((c) => c.id === "synth")!;
    const res = await runSurfaceCommand(synth, {});
    expect(workbenchApi.synthesize).toHaveBeenCalled(); // resolved BEFORE returning
    // The run id rides the result so the dispatch note can name it and
    // "View in Runs" has something to point at.
    expect(res).toMatchObject({ ok: true, dispatched: true, runId: "synth_0009" });
  });

  it("a sync core run carries its run id but is never 'dispatched'", async () => {
    vi.mocked(workbenchApi.simulate).mockResolvedValue({
      run: { id: "sim_0003", status: "passed" },
      manifestWarnings: [],
    } as never);
    const sim = CORE_SURFACE_COMMANDS.find((c) => c.id === "sim")!;
    const res = await runSurfaceCommand(sim, {});
    expect(res).toMatchObject({ ok: true, runId: "sim_0003" });
    expect(res.dispatched).toBeUndefined();
  });

  it("async core dispatch failure surfaces inline instead of a false 'Dispatched'", async () => {
    vi.mocked(workbenchApi.synthesize).mockRejectedValue(new Error("Quota exceeded."));
    const synth = CORE_SURFACE_COMMANDS.find((c) => c.id === "synth")!;
    const res = await runSurfaceCommand(synth, {});
    expect(res).toEqual({ ok: false, result: "Quota exceeded." });
    expect(res.dispatched).toBeUndefined();
  });

  // dev#51 (follow-up): runCommand's nothing-ran cases used to come back as
  // the SAME null as a successful async dispatch, so the Surface rendered
  // "Dispatched — follow it in Activity/Runs" when nothing was dispatched.

  it("duplicate in-flight core command reports honestly, never a false 'Dispatched'", async () => {
    let resolveSim!: (v: unknown) => void;
    vi.mocked(workbenchApi.simulate).mockReturnValue(
      new Promise((r) => { resolveSim = r; }) as never
    );
    const sim = CORE_SURFACE_COMMANDS.find((c) => c.id === "sim")!;
    const first = runSurfaceCommand(sim, {}); // holds the in-flight guard
    const second = await runSurfaceCommand(sim, {});
    // dispatched:true would render the "Dispatched" note — must be absent.
    expect(second).toMatchObject({ ok: false });
    expect(second.dispatched).toBeUndefined();
    expect(String(second!.result)).toMatch(/already running/i);
    // Only ONE simulate call ever reached the backend.
    expect(workbenchApi.simulate).toHaveBeenCalledTimes(1);
    resolveSim({ run: { id: "sim_0001", status: "passed" }, manifestWarnings: [] });
    await first;
  });

  it("no active session reports honestly instead of null", async () => {
    useStore.setState({ currentSession: null as never });
    const sim = CORE_SURFACE_COMMANDS.find((c) => c.id === "sim")!;
    const res = await runSurfaceCommand(sim, {});
    expect(res).toEqual({ ok: false, result: "No active session" });
    expect(res.dispatched).toBeUndefined();
    expect(workbenchApi.simulate).not.toHaveBeenCalled();
  });
});

// ---- W4/A17: signin_required is detected by CODE across BOTH error shapes and
// surfaces as a flag the UI turns into a sign-in CTA — never a raw string
// heuristic.

describe("runSurfaceCommand signinRequired (W4/A17)", () => {
  it("/invoke 401 signin_required (envelope code) → signinRequired on the result", async () => {
    vi.mocked(workbenchApi.invokeTool).mockRejectedValue(
      Object.assign(new Error("'write_file' requires signing in."), {
        code: "signin_required",
        status: 401,
      })
    );
    const writeFile = toolToSurfaceCommand(CATALOG.find((e) => e.name === "write_file")!, CTX);
    const res = await runSurfaceCommand(writeFile, { filename: "a.v" });
    expect(res).toMatchObject({ ok: false, signinRequired: true });
  });

  it("core twin 403 signin_required (detail code) → signinRequired through runCommand", async () => {
    vi.mocked(workbenchApi.synthesize).mockRejectedValue(
      Object.assign(new Error("Sign in to run synthesis."), {
        code: "signin_required",
        status: 403,
      })
    );
    const synth = CORE_SURFACE_COMMANDS.find((c) => c.id === "synth")!;
    const res = await runSurfaceCommand(synth, {});
    expect(res).toMatchObject({ ok: false, signinRequired: true });
  });

  it("update_manifest signin_required → signinRequired too", async () => {
    vi.mocked(workbenchApi.invokeTool).mockRejectedValue(
      Object.assign(new Error("Sign in."), { code: "signin_required", status: 401 })
    );
    const cmd = toolToSurfaceCommand(CATALOG.find((e) => e.name === "update_manifest")!, CTX);
    const res = await runSurfaceCommand(cmd, { updates_json: '{"synthTop":"alu2"}' });
    expect(res).toMatchObject({ ok: false, signinRequired: true });
  });

  it("ordinary failures never carry signinRequired (message text is not a trigger)", async () => {
    vi.mocked(workbenchApi.synthesize).mockRejectedValue(
      new Error("'start_synthesis' requires signing in.") // codeless — NOT the CTA
    );
    const synth = CORE_SURFACE_COMMANDS.find((c) => c.id === "synth")!;
    const res = await runSurfaceCommand(synth, {});
    expect(res).toMatchObject({ ok: false });
    expect(res && "signinRequired" in res && res.signinRequired).toBeFalsy();
  });
});

// ---- L1 file-override params on the core commands (FA1) ---------------------------------

describe("core file overrides (W3/A16, FA1)", () => {
  it("lint/sim expose `files`, synth exposes `verilogFiles` — optional, manifest-suggested, override-rendered", () => {
    const byId = Object.fromEntries(CORE_SURFACE_COMMANDS.map((c) => [c.id, c]));
    const lintFiles = byId.lint.params.find((p) => p.key === "files")!;
    expect(lintFiles).toMatchObject({
      editor: "multi",
      optional: true,
      override: true,
      source: "manifest",
      valueKind: "file",
    });
    expect((lintFiles.options as (c: SurfaceCtx) => string[])(CTX)).toEqual(["alu.v"]); // rtl+include
    expect(lintFiles.subtitles?.(CTX)).toEqual({ "alu.v": "rtl", "tb.v": "tb" });
    const simFiles = byId.sim.params.find((p) => p.key === "files")!;
    expect((simFiles.options as (c: SurfaceCtx) => string[])(CTX)).toEqual(["alu.v", "tb.v"]); // rtl+tb+include
    const synthFiles = byId.synth.params.find((p) => p.key === "verilogFiles")!;
    expect((synthFiles.options as (c: SurfaceCtx) => string[])(CTX)).toEqual(["alu.v"]); // rtl only
    expect(byId.pnr.params.some((p) => p.override)).toBe(false);
  });

  it("empty override is OMITTED from the payload (manifest-driven, unchanged behavior)", () => {
    const lint = CORE_SURFACE_COMMANDS.find((c) => c.id === "lint")!;
    expect(buildSurfacePayload(lint, {}, CTX).arguments).toEqual({ engine: "auto" });
    expect(buildSurfacePayload(lint, { files: ["tb.v"] }, CTX).arguments).toEqual({
      engine: "auto",
      files: ["tb.v"],
    });
  });

  it("the override reaches the REST body through the core engine", async () => {
    vi.mocked(workbenchApi.lint).mockResolvedValue({
      ok: true,
      status: "passed",
      warnings: [],
      errors: [],
      byFile: {},
      command: "verilator --lint-only tb.v",
      files: ["tb.v"],
      engine: "verilator",
    } as never);
    const lint = CORE_SURFACE_COMMANDS.find((c) => c.id === "lint")!;
    await runSurfaceCommand(lint, { files: ["tb.v"] });
    expect(workbenchApi.lint).toHaveBeenCalledWith("s1", { engine: "auto", files: ["tb.v"] });
  });

  it("REGRESSION: optional override params still OMIT the key when empty — never an injected set", () => {
    // lint/sim/synth overrides are optional — empty must keep meaning "the
    // backend resolves the manifest", never a fillFromManifest injection.
    const sim = CORE_SURFACE_COMMANDS.find((c) => c.id === "sim")!;
    expect(buildSurfacePayload(sim, {}, CTX).arguments).not.toHaveProperty("files");
    const synth = CORE_SURFACE_COMMANDS.find((c) => c.id === "synth")!;
    expect(buildSurfacePayload(synth, {}, CTX).arguments).not.toHaveProperty("verilogFiles");
    const lint = CORE_SURFACE_COMMANDS.find((c) => c.id === "lint")!;
    expect(surfaceDefaults(lint, CTX).files).toEqual([]);
    for (const c of CORE_SURFACE_COMMANDS) {
      for (const p of c.params.filter((x) => x.override)) expect(p.fillFromManifest).toBeUndefined();
    }
  });
});

// ---- plural file fields: empty form, manifest set at payload time -----------------------
// Owner refinement (2026-08-14): the form must NOT pre-fill every manifest
// file as chips. The field starts empty; for tools that REQUIRE the list the
// manifest set is injected into the payload — and the payload pane renders
// exactly what buildSurfacePayload returns, so what is sent stays visible.

const SIM_BUILD_ENTRY = entry({
  name: "build_interactive_sim",
  category: "verification",
  mutates: true,
  argsSchema: {
    type: "object",
    properties: {
      verilog_files: { type: "array", items: { type: "string" } },
      top_module: { type: "string" },
      parameters: { anyOf: [{ type: "object" }, { type: "null" }], default: null },
    },
    required: ["verilog_files", "top_module"],
  },
});

describe("required plural file fields (owner refinement 2026-08-14)", () => {
  const COCOTB_ENTRY = entry({
    name: "cocotb_tool",
    category: "verification",
    mutates: true,
    argsSchema: {
      type: "object",
      properties: {
        verilog_files: { type: "array", items: { type: "string" } },
        top_module: { type: "string" },
        python_module: { type: "string" },
      },
      required: ["verilog_files", "top_module", "python_module"],
    },
  });

  it("the field's DEFAULT is empty — no pre-filled chip wall", () => {
    const cmd = toolToSurfaceCommand(COCOTB_ENTRY, CTX);
    expect(surfaceDefaults(cmd, CTX).verilog_files).toEqual([]);
    const files = cmd.params.find((p) => p.key === "verilog_files")!;
    // The manifest set is still the SUGGESTED tier and the honest placeholder.
    expect(files.options).toEqual(["alu.v"]);
    expect(files.placeholder).toBe("manifest set (1 file) — type to override");
  });

  it("an empty required list is filled from the manifest IN THE PAYLOAD (visible, not implied)", () => {
    const cmd = toolToSurfaceCommand(COCOTB_ENTRY, CTX);
    const { arguments: args } = buildSurfacePayload(
      cmd,
      { top_module: "alu", python_module: "test_alu" },
      CTX
    );
    expect(args.verilog_files).toEqual(["alu.v"]); // the manifest compile set
  });

  it("user chips REPLACE the manifest set — only what the user picked is sent", () => {
    const cmd = toolToSurfaceCommand(COCOTB_ENTRY, CTX);
    const { arguments: args } = buildSurfacePayload(
      cmd,
      { verilog_files: ["rtl/custom.v"], top_module: "alu", python_module: "t" },
      CTX
    );
    expect(args.verilog_files).toEqual(["rtl/custom.v"]);
  });

  it("no manifest set: the empty list is sent as-is — nothing is invented", () => {
    const bare: SurfaceCtx = { manifest: null, runs: [], wsPaths: [], wsPathsTruncated: false };
    const cmd = toolToSurfaceCommand(COCOTB_ENTRY, bare);
    const { arguments: args } = buildSurfacePayload(cmd, { top_module: "alu" }, bare);
    expect(args.verilog_files).toEqual([]);
  });

  it("the injected set reaches /invoke (build_interactive_sim requires the list too)", async () => {
    vi.mocked(workbenchApi.invokeTool).mockResolvedValue({ ok: true, result: "built" } as never);
    const cmd = toolToSurfaceCommand(SIM_BUILD_ENTRY, CTX);
    await runSurfaceCommand(cmd, { top_module: "alu" });
    expect(workbenchApi.invokeTool).toHaveBeenCalledWith("s1", "build_interactive_sim", {
      verilog_files: ["alu.v"],
      top_module: "alu",
    });
  });
});

describe("json editor params (W7/A24)", () => {
  it("buildSurfacePayload parses json text into a real dict; empty text is omitted", () => {
    const cmd = toolToSurfaceCommand(SIM_BUILD_ENTRY, CTX);
    const p = cmd.params.find((x) => x.key === "parameters")!;
    expect(p.editor).toBe("json");
    expect(p.jsonKind).toBe("object");
    const withParams = buildSurfacePayload(
      cmd,
      { top_module: "alu", parameters: '{ "WIDTH": 8 }' },
      CTX
    );
    expect(withParams.arguments.parameters).toEqual({ WIDTH: 8 }); // dict, not text
    const without = buildSurfacePayload(cmd, { top_module: "alu", parameters: "  " }, CTX);
    expect(without.arguments).not.toHaveProperty("parameters");
  });

  it("jsonParamErrors: unparseable text and wrong shapes get field-level messages", () => {
    const cmd = toolToSurfaceCommand(SIM_BUILD_ENTRY, CTX);
    expect(jsonParamErrors(cmd, { parameters: "{oops" })).toEqual([
      { field: "parameters", message: "not valid JSON" },
    ]);
    expect(jsonParamErrors(cmd, { parameters: "[1, 2]" })).toEqual([
      { field: "parameters", message: "must be a JSON object" },
    ]);
    expect(jsonParamErrors(cmd, { parameters: '{ "WIDTH": 8 }' })).toEqual([]);
    expect(jsonParamErrors(cmd, { parameters: "" })).toEqual([]); // empty = omitted
  });

  it("an array-kind json param (write_spec.ports) requires a JSON array", () => {
    const portsEntry = entry({
      name: "write_spec",
      category: "essential",
      argsSchema: {
        type: "object",
        properties: {
          module_name: { type: "string" },
          ports: { type: "array", items: { type: "object" } },
        },
        required: ["module_name", "ports"],
      },
    });
    const cmd = toolToSurfaceCommand(portsEntry, CTX);
    const ports = cmd.params.find((x) => x.key === "ports")!;
    expect(ports.editor).toBe("json");
    expect(ports.jsonKind).toBe("array");
    expect(jsonParamErrors(cmd, { ports: '{ "name": "clk" }' })).toEqual([
      { field: "ports", message: "must be a JSON array" },
    ]);
    expect(
      jsonParamErrors(cmd, { ports: '[{ "name": "clk", "dir": "input" }]' })
    ).toEqual([]);
  });

  it("runSurfaceCommand blocks invalid JSON client-side — the backend is never called", async () => {
    const cmd = toolToSurfaceCommand(SIM_BUILD_ENTRY, CTX);
    const res = await runSurfaceCommand(cmd, {
      top_module: "alu",
      parameters: "{not json",
    });
    expect(res).toMatchObject({ ok: false });
    expect(res.fieldErrors).toEqual([{ field: "parameters", message: "not valid JSON" }]);
    expect(workbenchApi.invokeTool).not.toHaveBeenCalled();
  });
});

// ---- store: toolCatalog slice ----------------------------------------------------------------

describe("store.loadToolCatalog", () => {
  it("loads once; a populated slice never re-loads", async () => {
    vi.mocked(workbenchApi.getToolCatalog).mockResolvedValue(CATALOG);
    await useStore.getState().loadToolCatalog();
    expect(useStore.getState().toolCatalog.status).toBe("ready");
    expect(useStore.getState().toolCatalog.tools).toHaveLength(CATALOG.length);
    await useStore.getState().loadToolCatalog();
    expect(workbenchApi.getToolCatalog).toHaveBeenCalledTimes(1);
  });

  it("concurrent calls share one fetch (single-flight)", async () => {
    vi.mocked(workbenchApi.getToolCatalog).mockResolvedValue(CATALOG);
    await Promise.all([
      useStore.getState().loadToolCatalog(),
      useStore.getState().loadToolCatalog(),
    ]);
    expect(workbenchApi.getToolCatalog).toHaveBeenCalledTimes(1);
  });

  it("503/tools_unavailable → status error with the message; explicit retry refetches", async () => {
    vi.mocked(workbenchApi.getToolCatalog)
      .mockRejectedValueOnce(new Error("The agent tool stack is not installed on this server."))
      .mockResolvedValueOnce(CATALOG);
    await useStore.getState().loadToolCatalog();
    expect(useStore.getState().toolCatalog).toMatchObject({
      status: "error",
      error: "The agent tool stack is not installed on this server.",
    });
    await useStore.getState().loadToolCatalog(); // the Retry button path
    expect(useStore.getState().toolCatalog.status).toBe("ready");
  });
});
