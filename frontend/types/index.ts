// Project types
export interface Project {
  id: string;
  name: string;
  created_at: string | null;
}

// Session types
/** `GET /api/run-facts` — per-RUN facts for one workspace on the home page.
 * Read-only raw file reads server-side; null = missing/unreadable. There is
 * deliberately no workspace-level verdict (invariant 4). */
export interface WorkspaceRunFacts {
  /** Design top: newest synth run's top_module, else manifest synthTop. */
  top: string | null;
  clockNs: number | null;
  lastSim: {
    runId: string;
    /** Stored status ("passed" | "failed" | "running" | …). */
    status: string;
    mode: string | null;
    createdAt: string | null;
  } | null;
  lastSynth: {
    runId: string;
    /** Stored status; "unknown" when unreadable or past its ceiling. */
    status: string;
    /** Stopped on request: "failed" says nothing about the design. */
    cancelled?: boolean;
    createdAt: string | null;
    worstSlackNs: number | null;
    cells: number | null;
    areaUm2: number | null;
    powerMw: number | null;
  } | null;
}

export interface Session {
  id: string;
  name: string | null;
  model_name: string | null;
  project_id: string | null;
  created_at: string | null;
  updated_at: string | null;
  total_tokens: number;
  total_cost: number;
  // S0: cheap COUNT over the threads table, included in the session list so
  // launcher cards can show a chat count without hydrating any workspace.
  thread_count?: number;
  // Wave 11: provenance for a session forked from a template bundle. Populated
  // only on the single-session GET (a read-only workspace-file peek); null for a
  // normal session. Drives the "forked from <name>" chip in the workbench.
  source_template?: TemplateProvenance | null;
  // Self-host attach: the existing folder this session's workspace IS
  // (absolute, on the server's machine). Null for a normal session. Deleting
  // such a session only detaches it; the folder's files are never removed.
  attached_root?: string | null;
}

// Wave 11 — templates are repo-owned BUNDLES you can fork into a session.
export interface TemplateProvenance {
  id: string;
  name: string;
  forked_at: string;
}

// Gallery card shape (GET /api/templates).
export interface TemplateSummary {
  id: string;
  name: string;
  description: string;
  highlights: string[];
  top_module?: string | null;
  platform?: string | null;
  source_note?: string | null;
  file_count: number;
  run_count: number;
  // Present on the hosted (gcs) gallery index; "official" today (schema room for
  // a future community tier). Absent on the self-host local gallery.
  tier?: string;
}

// Preview shape (GET /api/templates/{id}) — summary + a shallow peek inside.
export interface TemplateDetail extends TemplateSummary {
  files: string[];
  conversations: string[];
}

// Model registry (the picker). `available` is per-request: false when the
// provider has no usable key (env in self-host, BYOK/hosted otherwise).
export interface ModelInfo {
  id: string;
  label: string;
  provider: "anthropic" | "openai" | "gemini" | "xai";
  tier?: "fast" | "balanced" | "capable";
  hint?: string;
  pricing?: { input: number; output: number };
  available: boolean;
  /** Served by the hosted platform key (no BYOK needed) — E5 free tier. */
  free?: boolean;
  is_default?: boolean;
  default_reasoning_effort?: string;
  reasoning_efforts?: { id: string; description?: string }[];
  input_modalities?: string[];
  upgrade?: string | null;
}

// Chat thread types — a chat = a LangGraph thread_id; many per workspace.
// Threads share the LIVE workspace (files/runs); only the conversation differs.
export interface ChatThread {
  id: string;
  session_id: string;
  title: string | null;
  model: string | null;
  runtime?: string | null; // 'langchain' (native) | 'codex'
  reasoning_effort?: string | null;
  created_at: string | null;
  last_active: string | null;
}

// Message types
export interface ToolCall {
  id: string;
  name: string;
  args: Record<string, unknown>;
}

export interface ToolResult {
  tool_call_id: string;
  status: string;
  content: string;
}

export type ContentBlock =
  | { type: "text"; content: string }
  | { type: "reasoning"; content: string } // agent "thinking" stream (Codex)
  | { type: "plan"; content: string }       // agent plan/todo (Codex)
  | { type: "diff"; content: string }
  | { type: "status"; content: string }
  | { type: "tool"; toolCall: ToolCall; result?: ToolResult };

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  tool_calls?: ToolCall[];
  tool_results?: ToolResult[];
  blocks: ContentBlock[];
  timestamp?: string;
}

// Workspace types
export interface FileInfo {
  name: string;
  path: string;
  type: "verilog" | "spec" | "waveform" | "layout" | "schematic" | "report" | "yaml" | "unknown";
  size: number;
  modified: string;
}

export interface SpecData {
  filename: string;
  content: string;
  parsed: Record<string, unknown> | null;
}

export interface CodeFile {
  filename: string;
  content: string;
  language: string;
}

export interface WaveformSignal {
  name: string;
  full_name: string;
  scope?: string;
  width?: number;
  isBus?: boolean;
  times: number[];
  values: number[];
  valuesStr?: string[];
  xFlags?: boolean[];
}

export interface WaveformData {
  filename: string;
  endtime: number;
  timescale?: string | null;
  unitSeconds?: number | null; // seconds per VCD tick (for ns→tick cursor mapping)
  signalCount?: number;
  signals: WaveformSignal[];
  // Backend caps VCD parsing at VCD_PARSE_CAP (25 MB) and returns this honest
  // "too large" signal instead of parsed signals — the viewer offers the raw
  // download rather than a misleading "no signals found" empty state.
  tooLarge?: boolean;
  size?: number; // bytes, present when tooLarge
}

export interface SynthesisRun {
  run_id: string;
  status: string;
  updated_at: string | null;
  created_at: string | null;
  finished_at: string | null;
  top_module: string | null;
  platform: string | null;
  elapsed_sec: number | null;
  summary_metrics: Record<string, unknown> | null;
  auto_checks: Record<string, unknown> | null;
  current_stage?: string | null;
  check_notes?: string | null;
}

// --- Reports (mirrors src/reports/model.py + design_report.py) ---------------
// A report is computed on read: one Result record per tool run, and a design
// report that picks the newest real verdict per check. Nothing is stored.

export type ResultStatus = "running" | "passed" | "failed" | "error";
/** `none` = the check ran and gave no verdict; `detail` says why. Never a pass. */
export type Verdict = "pass" | "fail" | "warn" | "none";
export type CheckScope = "design" | "partial";
export type Freshness = "current" | "stale" | "unverified";

export interface ReportStep {
  id: string;
  label: string;
  /** pending | running | passed | failed | skipped */
  status: string;
  elapsed_sec?: number | null;
}

export interface ReportCheck {
  id: string;
  label: string;
  subject?: string | null;
  scope?: CheckScope;
  verdict: Verdict;
  detail: string;
  source?: string | null;
}

export interface ReportMetric {
  id: string;
  label: string;
  value: number;
  unit: string;
  better?: "lower" | "higher" | null;
  qualifier?: string | null;
  source?: string | null;
  // Present only when a baseline run has the same metric.
  delta?: number;
  delta_pct?: number | null;
  improved?: boolean;
}

export interface ReportFinding {
  severity: "error" | "warning" | "info";
  message: string;
  file?: string | null;
  line?: number | null;
  code?: string | null;
}

export interface ReportArtifactRef {
  /** waveform | layout | netlist | report | log | data | image | run */
  role: string;
  label: string;
  /** Workspace-relative path, or a record id when role === "run". */
  path: string;
}

export interface ResultInputFile {
  path: string;
  role?: string | null;
  sha256?: string | null;
}

export interface Result {
  schema_version: number;
  id: string;
  kind: string;
  tool: string;
  plugin?: string | null;
  status: ResultStatus;
  started_at?: string | null;
  finished_at?: string | null;
  elapsed_sec?: number | null;
  parent_id?: string | null;
  note?: string | null;
  inputs?: {
    top?: string | null;
    /** null = this run recorded no input list; [] = recorded, none. */
    files?: ResultInputFile[] | null;
    params?: Record<string, unknown>;
  };
  steps: ReportStep[];
  checks: ReportCheck[];
  metrics: ReportMetric[];
  findings: { total: number; items: ReportFinding[] };
  artifacts: ReportArtifactRef[];
  output_tail?: string | null;
}

/** GET /runs/{run_id}/report */
export interface RunReport {
  result: Result;
  freshness: Freshness;
  freshness_reason: string;
  baseline_run_id: string | null;
  /** Notes anchored to this record (Phase 2). Absent on older backends. */
  notes?: ReportNote[];
}

export interface DesignReportCheckRow {
  id: string;
  label: string;
  subject: string | null;
  verdict: Verdict;
  detail: string;
  source: string | null;
  run_id: string;
  kind: string;
  finished_at: string | null;
  /** null = the check never ran (e.g. skipped): there is nothing to be fresh. */
  freshness: Freshness | null;
  freshness_reason: string | null;
  /** The file-level cause behind a stale row, shared with the children that
   *  inherit it (the banner groups by it); older backends omit it. */
  freshness_root_reason?: string | null;
  /** Newer runs that reached this check and gave no verdict. */
  newer: string[];
  /** Real verdicts of older synthesis runs (or their re-times) that no longer
   *  describe the newest netlist; older backends omit it. */
  earlier?: string[];
}

export interface RecordBrief {
  id: string;
  kind: string;
  tool: string;
  plugin: string | null;
  status: ResultStatus;
  finished_at: string | null;
  note: string | null;
}

export interface DesignReportSpecRow {
  id: string;
  label: string;
  target: number;
  measured: number;
  unit: string;
  /** true = target - slack, not read from a report. */
  derived: boolean;
  /** What `measured` is ("min period" / "target minus slack"); newer backends. */
  measured_label?: string | null;
  qualifier: string | null;
  verdict: Verdict;
  run_id: string;
  freshness: Freshness | null;
  /** Not sent by every backend: the view falls back to its run's reason. */
  freshness_reason?: string | null;
}

/** GET /report — deliberately carries NO overall verdict (invariant 4). */
export interface DesignReport {
  schema_version: number;
  design: {
    top: string | null;
    platform: string | null;
    file_count: number;
    files_changed_at: string | null;
  };
  checks: DesignReportCheckRow[];
  not_run: { id: string; label: string; reason?: string }[];
  in_flight: RecordBrief[];
  spec: DesignReportSpecRow[];
  metrics: {
    run_id: string;
    baseline_run_id: string | null;
    freshness: Freshness;
    freshness_reason: string;
    freshness_root_reason?: string | null;
    items: ReportMetric[];
  } | null;
  records: RecordBrief[];
  record_count: number;
  /** Agent / user notes (Phase 2). Absent on backends without notes. */
  notes?: ReportNote[];
}

// --- Report notes (the agent's and the user's voice; never a measurement) ---
export type ReportNoteKind = "summary" | "analysis" | "risk" | "recommendation" | "question";
export type NoteActor = "agent" | "user" | "mcp" | "unknown";

export interface ReportNoteEvidence {
  ref?: string;
  file?: string;
  line?: number;
  state_at_write: string;
  state_now: string;
}

/** A token's value as the backend resolved it at read time. */
export type ResolvedRef =
  | {
      type: "metric";
      run_id: string;
      id: string;
      label: string;
      value: number;
      unit: string;
      qualifier?: string | null;
      freshness: Freshness | null;
      available: boolean;
    }
  | {
      type: "check";
      run_id: string;
      id: string;
      label: string;
      verdict: Verdict;
      detail: string;
      freshness: Freshness | null;
      available: boolean;
    }
  | {
      type: "metrics" | "checks" | "findings";
      run_id: string;
      items: unknown[];
      freshness: Freshness | null;
      available: boolean;
    }
  | { type: "file"; path: string; available: boolean };

export interface ReportNote {
  key: string;
  kind: ReportNoteKind;
  /** Markdown, ≤ 4000 chars, with {{ref}} tokens and ![[embed]]s. */
  body: string;
  /** `<record id>`, `<record id>:check.<id>` or `path:line`; null = unanchored. */
  anchor: string | null;
  author: { actor: NoteActor; model: string | null; surface: string | null };
  written_at: string;
  outdated: boolean;
  outdated_reason: string | null;
  no_evidence: boolean;
  evidence: ReportNoteEvidence[];
  /** Keyed by the token text without braces/brackets. */
  resolved: Record<string, ResolvedRef>;
}

// --- Design manifest (mirrors plans/phase0/data-model.md) -------------------
export type FileRole = "rtl" | "tb" | "sdc" | "include" | "formal" | "other";

export interface DesignFile {
  name: string;
  role: FileRole;
  path: string;
}

export interface DesignManifest {
  sessionId: string;
  files: DesignFile[];
  synthTop: string;
  simTop: string;
  clockPeriodNs: number;
  platform: string;
  /** Derived by the backend on each reconcile: every role=tb file with its
   *  top module — the enumerable "which testbench?" choices. */
  testbenches?: { file: string; module: string }[];
  /** User-maintained fnmatch globs (workspace-relative) excluded from scans. */
  ignore?: string[];
  /** Derived by the backend on each reconcile: one line per problem the file
   *  set has (today: a module declared by two files, with the remedy). Nothing
   *  renders these yet — surfacing them in the IDE is deferred. */
  warnings?: string[];
}

// --- Unified run model ------------------------------------------------------
export type RunKind = "sim" | "synth";
export type RunStatus = "running" | "passed" | "failed";

export interface RunProvenance {
  repoCommit?: string | null;
  iverilogVersion?: string | null;
  orfsImageDigest?: string | null;
  pdk?: string | null;
  numCores?: number | null;
}

export interface RunSummary {
  id: string;
  kind: RunKind;
  status: RunStatus;
  createdAt: string | null;
  top: string | null;
  pinned: boolean;
  parentRunId?: string | null;
  provenance?: RunProvenance;
  // sim
  mode?: "rtl" | "post_synth";
  vcdPath?: string;
  passMarkerFound?: boolean;
  /** The exact pass-marker string the sim grepped for (default "TEST PASSED").
   *  Surfaced so a failed-for-missing-marker run can name what it expected. */
  passMarker?: string | null;
  failure?: { type?: string; firstFailureLine?: string | null; timeNs?: number | null } | null;
  compileCommand?: string;
  simCommand?: string;
  stdoutTail?: string;
  stderrTail?: string;
  // synth
  platform?: string | null;
  ppa?: PpaMetrics | null;
  /** The stage the flow reached (and, on a failed run, failed at). */
  currentStage?: string | null;
  /** One-line failure/summary reason from the run's auto-checks. */
  checkNotes?: string | null;
  /** Synth only: stopped by request. Its "failed" status is not about the design. */
  cancelled?: boolean;
  /** Synth only: the checks (timing, signoff) that made a COMPLETED flow a
   *  failed run. Empty/absent for a passing run or a flow that crashed. */
  failedChecks?: string[];
  /** Whether the run's waveform (sim) / layout (synth) exists on disk now —
   *  computed on read by GET /runs. Absent = unknown (older backend). */
  waveform?: ArtifactAvailability;
  layout?: ArtifactAvailability;
}

/** Why a run's artifact can't be opened (see src/api/actions.py
 *  `_waveform_availability` / `_layout_availability`). */
export type ArtifactUnavailableReason =
  | "not_recorded"
  | "not_included"
  | "missing"
  | "not_fetched"
  | "not_produced";

export interface ArtifactAvailability {
  available: boolean;
  reason: ArtifactUnavailableReason | null;
}

export interface PpaMetrics {
  areaUm2?: number | null;
  cells?: number | null;
  wnsNs?: number | null;
  tnsNs?: number | null;
  fmaxMhz?: number | null;
  powerMw?: number | null;
  /** The honest timing set (same fields as GET /runs/{id}). */
  worstSlackNs?: number | null;
  timingMet?: boolean | null;
  timingCorner?: string | null;
  timingNote?: string | null;
}

export interface LintDiag {
  file?: string;
  line: number | null;
  severity: "error" | "warning";
  message: string;
  /** Engine diagnostic code when the engine emits one (verilator: WIDTH, LATCH…). */
  code?: string | null;
}

export interface LintResult {
  status: "passed" | "failed";
  warnings: LintDiag[];
  errors: LintDiag[];
  byFile: Record<string, LintDiag[]>;
  command: string;
  files: string[];
  /** Engine that actually ran (auto resolves to iverilog or verilator). */
  engine?: string | null;
  /** What was checked: "lint" (verilator rules ran) or "syntax" (iverilog:
   *  syntax and elaboration only). A passed "syntax" run is NOT a lint pass. */
  scope?: "lint" | "syntax" | null;
  /** Advisory notes from the backend, on the same channel sim/synth use:
   *  which manifest files a file override left out, and — for a file-scoped
   *  lint — which instantiated modules were therefore not elaborated. */
  manifestWarnings?: string[];
}

export interface PpaDiff {
  a: string;
  b: string;
  rows: { metric: string; a: number | null; b: number | null; deltaPct?: number | null }[];
}

// Transient toast notifications (unified, replaces ad-hoc banners).
export interface Toast {
  id: string;
  kind: "success" | "error" | "info" | "running";
  title: string;
  detail?: string;
}

// Last-known synthesis (ORFS) run status — the UI is a VIEWER: this is fed
// only by explicit user Refresh results / run-status responses, never by a
// client-side poller. Mirrors the backend status payload (snake_case).
export type SynthStageId =
  | "constraints"
  | "synth"
  | "floorplan"
  | "place"
  | "cts"
  | "grt"
  | "route"
  | "finish";
export type SynthStageStatus = "pending" | "running" | "completed" | "failed" | "skipped";
export interface SynthJobStatus {
  runId: string;
  status: string; // queued | running | completed | failed
  currentStage?: SynthStageId | string | null;
  stages?: Partial<Record<SynthStageId, { status: SynthStageStatus; artifacts?: Record<string, unknown> }>>;
  /** Per-stage lifecycle derived from file evidence (backend stage truth). */
  stageHistory?: { stage: string; status: string; ended_at?: string | null }[];
  dispatchedAt?: string | null;
  lastLogLines?: string[];
  /** Backend provenance of the tail: "final", "none", or a staleness-labeled
   *  "partial (updated Ns ago)" — rendered verbatim (honest state). */
  lastLogSource?: string | null;
  elapsedSec?: number | null;
  checkNotes?: string | null;
  backend?: string | null;
  remote?: boolean | null;
  executionLabel?: string | null;
}

// --- Workbench v2 data layer (SWR slices, activity feed, file tree) ---------

// Lifecycle of a cached data slice. The SWR iron rule: a populated slice NEVER
// goes back to "loading" — a refetch is "revalidating" (old data stays visible)
// and a failed revalidate keeps the data and sets the error.
export type SliceStatus = "empty" | "loading" | "ready" | "revalidating" | "error";

export interface Slice<T> {
  data: T | null;
  status: SliceStatus;
  error: string | null;
}

// One tool invocation in the unified per-session activity feed
// (GET /api/workspace/{sid}/activity — agent WS, user REST, and MCP sources).
export interface ActivityEvent {
  id: string;
  ts: string;
  // "subagent" is a delegated child's work. The backend has always been able
  // to tell it apart; until this existed the dock rendered it as the human's.
  // "system" is the orchestrator itself (a run's completion record): no actor called it.
  source: "agent" | "user" | "mcp" | "subagent" | "system";
  /** Which delegated role produced this row, when source is "subagent". */
  role?: string | null;
  tool: string;
  args: Record<string, unknown>;
  status: "ok" | "error" | "running";
  resultSummary: string;
  durationMs: number | null;
  runId: string | null;
  /** Report record this call left (tools without a run directory). */
  recordId?: string | null;
  threadId: string | null;
}

// One entry of the lazy directory listing (GET /api/workspace/{sid}/dir).
export interface DirEntry {
  name: string;
  path: string;
  kind: "dir" | "file";
  size?: number;
  modified?: string;
}

// Honest file payload (GET /api/workspace/{sid}/file/{path}) — content is null
// (never lossy garbage) for binary or oversized files; `?raw=1` downloads.
export interface SmartFile {
  filename: string;
  content: string | null;
  size: number;
  binary: boolean;
  tooLarge: boolean;
}

// Artifact tab/key kinds for the v2 workbench (see lib/artifactKeys.ts for the
// `kind:ref` string-key helpers).
export type ArtifactKind =
  | "code"
  | "spec"
  | "wave"
  | "wavefile"
  | "report"
  | "layout"
  | "schematic"
  | "image"
  | "data"
  | "text"
  | "interactive";

// --- Tool catalog (GET /api/workspace/{sid}/tools) ---------------------------
// The backend introspects the SAME LangChain @tool registry the agent and MCP
// clients use (src/api/tool_catalog.py), so these entries are the contract the
// Command Surface renders from — no hand-written command list.

// A single JSON-Schema property as pydantic emits it. Deliberately loose:
// only the fields the form-model mapping reads are typed.
export interface SchemaProperty {
  type?: "string" | "integer" | "number" | "boolean" | "array" | "object" | "null" | string;
  enum?: (string | number)[];
  default?: unknown;
  items?: { type?: string } & Record<string, unknown>;
  // pydantic Optional[X] arrives as anyOf: [{type: X}, {type: "null"}].
  anyOf?: SchemaProperty[];
  description?: string;
  minimum?: number;
  exclusiveMinimum?: number;
  maximum?: number;
  multipleOf?: number;
  [key: string]: unknown;
}

export interface JsonSchema {
  type?: string;
  properties?: Record<string, SchemaProperty>;
  required?: string[];
  [key: string]: unknown;
}

export type ToolCategory =
  | "essential"
  | "manifest"
  | "verification"
  | "synthesis"
  | "editing"
  | "reporting"
  | "hls";

export interface ToolCatalogEntry {
  name: string;
  /** FULL docstring incl. the "Args:" section — display only the part before it. */
  description: string;
  category: ToolCategory | string;
  argsSchema: JsonSchema;
  requiresSignIn: boolean;
  async: boolean;
  mutates: boolean;
}

// WebSocket message types
export type WSMessageType =
  | { type: "start" }
  | { type: "text"; content: string }
  | { type: "tool_call"; tool: ToolCall }
  | { type: "tool_result"; tool_call_id: string; status: string; content: string }
  | { type: "done"; tokens: { input: number; output: number } }
  | { type: "error"; error: string };

// UI State types
export type ArtifactTab = "spec" | "code" | "waveform" | "schematic" | "layout";


// =============================================================================
// Skills — two layers, four rules, and no priority language anywhere
// =============================================================================

/** Which layer answered for a name. The backend's words, not a second set. */
export type SkillLayer = "builtin" | "user" | "user-replaces-builtin";

export interface SkillSummary {
  name: string;
  layer: SkillLayer;
  enabled: boolean;
  description: string | null;
  /** The one skill with no trigger: its failure mode is silence, so the page
   *  marks it differently from every other row rather than forcing it on. */
  always_load: boolean;
  /** Only meaningful for a replacement. `null` = the question does not apply,
   *  or nobody recorded which version it was forked from — absent, not "no". */
  builtin_changed: boolean | null;
  /** A file in the user's own folder that will not parse. Shown, not obeyed. */
  error: string | null;
}

export interface SkillsIndex {
  skills: SkillSummary[];
  /** Choices that match nothing — a built-in renamed under a saved "off".
   *  Surfaced so a skill someone switched off cannot come back unannounced. */
  unmatched_disabled: string[];
}

export interface SkillDetail extends SkillSummary {
  text: string | null;
  /** The shipped text, when a built-in of this name exists: what a
   *  replacement replaced, and what "reset" would restore. */
  builtin_text: string | null;
}
