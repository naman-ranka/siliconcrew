import { create } from "zustand";
import type {
  Project,
  Session,
  ChatThread,
  ModelInfo,
  Message,
  ToolCall,
  ToolResult,
  ContentBlock,
  ArtifactTab,
  SpecData,
  CodeFile,
  WaveformData,
  FileInfo,
  DesignReport,
  RunReport,
  SynthesisRun,
  DesignManifest,
  RunSummary,
  LintResult,
  FileRole,
  SynthJobStatus,
  Toast,
  SliceStatus,
  ActivityEvent,
  DirEntry,
  SmartFile,
  ToolCatalogEntry,
  TemplateSummary,
} from "@/types";
import { projectsApi, sessionsApi, threadsApi, modelsApi, chatApi, workspaceApi, workbenchApi, codexApi, templatesApi } from "./api";
import { generateId } from "./utils";
import { makeArtifactKey, type ArtifactKey } from "./artifactKeys";
import { isDuplicateOfServer, mergeActivity, upsertActivityEvent } from "./activityMerge";
import {
  SIM_TOOLS,
  SYNTH_DISPATCH_TOOLS,
  WORKSPACE_MUTATING_TOOLS,
  dirsInvalidatedBy,
  refreshesManifest,
  refreshesRuns,
} from "./toolNames";
// UI-chrome store (react/zustand only - no import cycle): pruned on session delete.
import { useWorkbenchUiStore } from "./workbenchUiStore";
import { runFailingChecks } from "./runVerdict";

// A follow-up typed while the assistant is still responding — held client-side
// until the current turn ends, and removable until then.
export interface QueuedMessage {
  id: string;
  content: string;
  images?: string[];
}

// Hard cap on client-side queued follow-ups (bounded memory, sane UX).
export const MAX_QUEUED_MESSAGES = 10;

// Every session/thread switch must reset per-turn chat state — otherwise a
// stale `chatError` banner from a PREVIOUS conversation renders over the new
// one's (unrelated) messages, or a streaming/Stop state left over from a turn
// whose terminal frame never arrived (because the user navigated away first)
// leaks into the next conversation and pins the composer on "Stop" forever.
function chatTurnResetFields() {
  return {
    chatError: null as string | null,
    chatErrorCode: null as string | null,
    isStreaming: false,
    streamingMessage: null as Message | null,
    stopPending: false,
    activeTurnId: null as string | null,
  };
}

// F4/F5: store-level single-flight for the workspace hydrate + workbench load,
// keyed by session id. Every trigger — mount, selectSession, chat-complete,
// upload, focus revalidate, manual refresh — shares one in-flight promise, so
// the heavy hydration runs ONCE even when several fire together (e.g. the
// double-open, or focus + activity-observer overlapping). Cleared on settle.
const _inflight = new Map<string, Promise<unknown>>();
// The in-flight load of the session selectSession is opening (threads →
// history → workbench). selectSessionById's "already selected" fast path
// awaits it so no caller proceeds on a half-loaded session.
let _sessionLoad: { sessionId: string; promise: Promise<void> } | null = null;

function singleFlight<T>(key: string, fn: () => Promise<T>): Promise<T> {
  const existing = _inflight.get(key) as Promise<T> | undefined;
  if (existing) return existing;
  const p = fn().finally(() => {
    if (_inflight.get(key) === p) _inflight.delete(key);
  });
  _inflight.set(key, p);
  return p;
}

// Design-report flights that were asked to revalidate while in flight: they
// read once more after settling instead of answering with the older read.
const _designReportRerun = new Set<string>();

// Which artifact tab a file type maps to (initial-load tab selection).
const _fileTypeToTab: Record<string, ArtifactTab | undefined> = {
  spec: "spec",
  verilog: "code",
  waveform: "waveform",
  schematic: "schematic",
};
function newestArtifactTab(files: FileInfo[]): ArtifactTab | null {
  let best: { tab: ArtifactTab; ts: number } | null = null;
  for (const f of files) {
    const tab = _fileTypeToTab[f.type];
    if (!tab) continue;
    const ts = f.modified ? new Date(f.modified).getTime() : 0;
    if (!best || ts > best.ts) best = { tab, ts };
  }
  return best?.tab ?? null;
}

/**
 * Outcome of resolving a `/w/{id}` deep link. A failure says WHY so the
 * workbench can tell "this session does not exist" (a dead link) apart from
 * "the backend did not answer" (retryable) — rendering the latter as the
 * former told users their work was gone (issue #93 Bug 2).
 */
/** How long a `/w/{id}` resolve may hang before it is called unreachable. */
const SESSION_RESOLVE_TIMEOUT_MS = 20_000;

export type SessionResolution =
  | { ok: true }
  | { ok: false; reason: "not_found" | "unreachable"; message: string };

// --- Workbench v2 SWR slices -------------------------------------------------
// The iron rule for every slice below: a populated slice NEVER goes back to
// "loading" — a refetch is "revalidating" (old data stays visible) and a failed
// revalidate keeps the data and sets the error.

export interface DirSlice {
  status: SliceStatus;
  entries: DirEntry[];
  error: string | null;
}

export interface FileSlice {
  status: SliceStatus;
  file: SmartFile | null;
  modified: string | null;
  error: string | null;
  // LRU bookkeeping (monotonic access stamp; see lruTick()).
  lastAccess: number;
}

export interface ArtifactSlice {
  status: SliceStatus;
  data: unknown;
  // terminal artifacts (from passed/failed runs) can never change → cached
  // forever, never refetched.
  terminal: boolean;
  error: string | null;
  lastAccess: number;
}

export interface ActivitySlice {
  // Durable log pages from GET /activity (newest-first).
  serverEvents: ActivityEvent[];
  // Synthetic live events from WS tool frames (id "ws:<tool_call_id>").
  // Merged/deduped at read time via selectActivity().
  localEvents: ActivityEvent[];
  status: SliceStatus;
  nextBefore: string | null;
  error: string | null;
}

// Recursive workspace file-path index (GET /dir?recursive=paths) — the same
// walk quick-open uses, held as a store slice so the Command Surface's file
// suggestions cover the whole tree, not just the root (command-surface-
// simplification W2/A8). Revalidated alongside dirCache; reset per session.
export interface PathIndexSlice {
  status: SliceStatus;
  /** Workspace-relative FILE paths (dirs excluded), as the backend walks them. */
  paths: string[];
  /** The backend truncated the walk — surfaced honestly, never hidden. */
  truncated: boolean;
  error: string | null;
}

export function emptyPathIndex(): PathIndexSlice {
  return { status: "empty", paths: [], truncated: false, error: null };
}

const FILE_CACHE_CAP = 30;
const ARTIFACT_CACHE_CAP = 12;

// Monotonic access stamp for LRU eviction — strictly increasing (Date.now()
// ties within a millisecond would make eviction order nondeterministic).
let _lruCounter = 0;
function lruTick(): number {
  return ++_lruCounter;
}

// Evict least-recently-used entries beyond `cap` (in-flight entries are safe).
function evictLru<T extends { lastAccess: number; status: SliceStatus }>(
  cache: Record<string, T>,
  cap: number
): Record<string, T> {
  const keys = Object.keys(cache);
  if (keys.length <= cap) return cache;
  const next = { ...cache };
  const evictable = keys
    .filter((k) => next[k].status !== "loading" && next[k].status !== "revalidating")
    .sort((a, b) => next[a].lastAccess - next[b].lastAccess);
  let excess = keys.length - cap;
  for (const k of evictable) {
    if (excess <= 0) break;
    delete next[k];
    excess -= 1;
  }
  return next;
}

const emptyActivity = (): ActivitySlice => ({
  serverEvents: [],
  localEvents: [],
  status: "empty",
  nextBefore: null,
  error: null,
});

export interface DesignReportSlice {
  status: SliceStatus;
  data: DesignReport | null;
  error: string | null;
  /** Epoch ms of the last successful read — "checked Xm ago", never "live". */
  fetchedAt: number | null;
}

const emptyDesignReport = (): DesignReportSlice => ({
  status: "empty",
  data: null,
  error: null,
  fetchedAt: null,
});

/** Re-read the design report only if it has been read this session (the tab
 *  was opened). Never the first fetch — that is the tab's own job. */
function revalidateDesignReport(): void {
  const st = useStore.getState();
  if (st.designReport.status === "empty") return;
  void st.loadDesignReport();
}

/** Cached `report:<id>` payload (RunReport + when it was read). */
export type CachedRunReport = RunReport & { fetchedAt: number };

// Local start clocks for WS tool calls → durationMs on the synthetic events.
const _wsToolStart = new Map<string, number>();


// --- Run transition detector (Wave 9, Item 5) --------------------------------
// The UI never polls run status; the runs slice is the truth it renders. So on
// EVERY reload of that slice (loadRuns, the workbench snapshot, applyRunStatus)
// we diff prev vs next: any run leaving a non-terminal state for a terminal one
// triggers everything the old pollJob terminal hook did — unread marking, the
// completion/failure toast, the dir invalidation, and (for a passed synth) the
// synth-artifact refresh. Whatever caused the reload (activity event, user
// Refresh, focus revalidate) gets identical behavior.

function isActiveRunStatus(status: string): boolean {
  const s = (status ?? "").toLowerCase();
  return s === "running" || s === "queued" || s === "pending";
}

function isTerminalRunStatus(status: string): boolean {
  const s = (status ?? "").toLowerCase();
  return s === "passed" || s === "failed" || s === "completed" || s === "error";
}

function detectRunTransitions(sessionId: string, prev: RunSummary[], next: RunSummary[]): void {
  const state = useStore.getState();
  if (state.currentSession?.id !== sessionId) return;
  const prevById = new Map(prev.map((r) => [r.id, r]));
  for (const run of next) {
    const before = prevById.get(run.id);
    if (!before) continue; // brand-new rows aren't transitions
    if (!isActiveRunStatus(before.status) || !isTerminalRunStatus(run.status)) continue;

    useWorkbenchUiStore.getState().markUnread(sessionId, run.id);
    const ok = run.status !== "failed";
    const cancelled = run.cancelled === true;
    const label = run.kind === "synth" ? "Synthesis" : "Simulation";
    // check_notes ride the last-known status slice when a Refresh supplied them.
    const notes =
      state.synthJob?.runId === run.id && typeof state.synthJob.checkNotes === "string"
        ? state.synthJob.checkNotes
        : "";
    state.pushToast(
      cancelled
        ? { kind: "info", title: `${label} cancelled`, detail: run.id }
        : ok
        ? { kind: "success", title: `${label} completed`, detail: run.id }
        : {
            kind: "error",
            title: `${label} failed`,
            detail: [run.id, notes].filter(Boolean).join(" — ") || undefined,
          }
    );
    // The finished run's artifacts now exist on disk — refresh the tree.
    state.invalidateDirs(["", "synth_runs"]);
    if (run.kind === "synth" && ok) void state.refreshSynthArtifacts(run.id);
    // The last-known live status for this run is now history.
    if (state.synthJob?.runId === run.id) useStore.setState({ synthJob: null });
  }
}

// Debounced activity refresh after WS tool results — a burst of tool frames
// coalesces into ONE GET /activity (limit 50).
let _activityRefreshTimer: ReturnType<typeof setTimeout> | null = null;
function scheduleActivityRefresh(get: () => AppState): void {
  if (_activityRefreshTimer) return;
  _activityRefreshTimer = setTimeout(() => {
    _activityRefreshTimer = null;
    void get().loadActivity();
  }, 1200);
}

// X2A-4: the agent-shell artifact Index renders `manifest.files` and `runs` —
// slices the dir-tree invalidation does NOT touch — so during a live agent turn
// its home panel stayed empty while the inline cards streamed the same work.
// These schedulers reload those two slices off the SAME WS tool frames the
// cards render from (debounced, one refetch per burst) — an activity-event-
// driven update, never a poller (invariant 6). Which tools move which slice is
// decided in lib/toolNames.ts, against the backend's own policy flags.

let _manifestRefreshTimer: ReturnType<typeof setTimeout> | null = null;
function scheduleManifestRefresh(get: () => AppState): void {
  if (_manifestRefreshTimer) return;
  _manifestRefreshTimer = setTimeout(() => {
    _manifestRefreshTimer = null;
    void get().loadManifest();
  }, 1200);
}

// TTFT 3C: the Codex setup watch (prewarm → bounded status poll). A token
// supersedes stale watches on thread/session/runtime changes; the timer only
// runs while the worker reports "starting".
let codexSetupPollTimer: ReturnType<typeof setTimeout> | null = null;
let codexSetupToken = 0;

let _runsRefreshTimer: ReturnType<typeof setTimeout> | null = null;
function scheduleRunsRefresh(get: () => AppState): void {
  if (_runsRefreshTimer) return;
  _runsRefreshTimer = setTimeout(() => {
    _runsRefreshTimer = null;
    void get().loadRuns();
  }, 1200);
}

// P3-6 (adversarial review, measured): the recursive path index is a full
// tree walk (GET /dir?recursive=paths, 20k cap). invalidateDirs fired it
// directly, and singleFlight dedupes only CONCURRENT walks — so N file-
// writing tool frames whose walks had each settled = N walks, and a frame
// landing mid-walk was DROPPED (deduped onto the walk that could not see its
// write). Same shape as the three schedulers above: one debounced walk per
// burst; a walk still in flight at fire time defers one more beat instead of
// deduping, so the trailing write is always walked.
let _pathIndexRefreshTimer: ReturnType<typeof setTimeout> | null = null;
function schedulePathIndexRefresh(get: () => AppState): void {
  if (_pathIndexRefreshTimer) return;
  _pathIndexRefreshTimer = setTimeout(() => {
    _pathIndexRefreshTimer = null;
    const { currentSession, pathIndex } = get();
    // Re-read at fire time: a session switch reset the slice (nothing to
    // revalidate), and an index nobody opened still pays nothing.
    if (!currentSession) return;
    if (pathIndex.status !== "ready" && pathIndex.status !== "revalidating") return;
    if (_inflight.has(`pathIndex:${currentSession.id}`)) {
      schedulePathIndexRefresh(get);
      return;
    }
    void get().loadPathIndex({ revalidate: true });
  }, 1200);
}

interface AppState {
  // Project state
  projects: Project[];
  loadProjects: () => Promise<void>;
  createProject: (name: string) => Promise<Project>;
  deleteProject: (projectId: string) => Promise<void>;
  moveSession: (sessionId: string, projectId: string | null) => Promise<void>;
  renameSession: (sessionId: string, name: string) => Promise<void>;
  renameProject: (projectId: string, name: string) => Promise<void>;

  // Session state
  sessions: Session[];
  currentSession: Session | null;
  sessionsLoading: boolean;
  sessionsError: string | null;

  // Template gallery (Wave 11) — read-only example bundles you can fork. List
  // data only; no heavy per-template state (the preview fetches on demand).
  templates: TemplateSummary[];
  templatesLoading: boolean;
  templatesError: string | null;
  loadTemplates: () => Promise<void>;
  /** Fork a bundle → new user-owned session id (added to the sessions list).
   * Throws on failure so the caller can surface it (e.g. hosted 400). */
  forkTemplate: (templateId: string) => Promise<string>;

  // Chat state
  messages: Message[];
  isStreaming: boolean;
  streamingMessage: Message | null;
  chatError: string | null;
  // Machine-readable code from a WS error frame (e.g. "no_key",
  // "hosted_tier_exhausted") so the chat can render an actionable CTA.
  chatErrorCode: string | null;
  // Follow-ups typed while the assistant is still responding. Queued
  // client-side (ChatGPT-style) and dispatched one at a time as each turn
  // reaches a terminal frame; each stays removable until it's actually sent.
  queuedMessages: QueuedMessage[];
  // True between the user's Stop click and the server-confirmed terminal
  // frame — the button shows "Stopping…" and duplicate stops are ignored.
  stopPending: boolean;
  // Client-generated id of the in-flight turn. The server echoes it on every
  // frame, so stale frames (late after a stop/reconnect) are dropped by id.
  activeTurnId: string | null;

  // Chat threads (many conversations per workspace). The active thread keys the
  // LangGraph checkpoint; all threads share the live workspace.
  threads: ChatThread[];
  activeThreadId: string | null;
  threadsLoading: boolean;

  // Active agent runtime for the chat surface: native 'langchain' | 'codex'.
  // ONE agent occupies the panel at a time; switching filters the thread list +
  // model picker and applies the Codex theme scope. codexEnabled gates the
  // toggle (server capability).
  agentRuntime: "langchain" | "codex";
  codexEnabled: boolean;
  // Mirrors CodexAuthStatus.connected (ChatGPT device-auth login) so the model
  // picker can treat OpenAI models as available without a BYOK key while on
  // the Codex agent — codex_runtime.py skips key resolution entirely once an
  // account is connected, so the picker's usual key-based gate doesn't apply.
  codexAccountConnected: boolean;
  // TTFT 3C (plans/codex-ttft-remediation.md): the active Codex thread's
  // worker readiness, shown honestly in the chat surface. null = nothing to
  // show (native runtime, warm-keep unavailable, or state unknown). Never a
  // fake "ready": the value only ever mirrors the backend status endpoint.
  codexSetup: { threadId: string; state: "starting" | "ready" } | null;

  // Model registry (the picker). The active thread's model is what the WS uses.
  models: ModelInfo[];
  modelsLoaded: boolean;
  // The registry's declared default model id — the launcher's create modal
  // uses it (a new workspace has no model picker; model is a per-chat choice).
  defaultModel: string | null;
  // Codex model registry — curated separately from `models` (the Codex agent
  // runs on its own model set, not a provider filter of the native catalog).
  codexModels: ModelInfo[];
  codexDefaultModel: string | null;

  // WebSocket
  ws: WebSocket | null;
  wsSessionId: string | null;
  wsThreadId: string | null;

  // Artifacts panel state
  artifactsVisible: boolean;
  activeArtifactTab: ArtifactTab;

  // Settings modal (BYOK API Keys). Opened from the sidebar Settings button and
  // from the chat "Add an API key" CTA — shared state so either surface can open it.
  settingsOpen: boolean;
  setSettingsOpen: (open: boolean) => void;

  // Workspace data
  files: FileInfo[];
  // Set when the session's workspace failed to load (e.g. a transient backend
  // error / a cold hosted instance that hasn't rehydrated). Distinguishes
  // "couldn't load" from a genuinely empty new session so the UI surfaces it
  // instead of silently showing the empty onboarding.
  workspaceError: string | null;
  spec: SpecData | null;
  codeFiles: CodeFile[];
  selectedCodeFile: string | null;
  waveformFiles: string[];
  selectedWaveform: string | null;
  waveformData: WaveformData | null;
  synthesisRuns: SynthesisRun[];
  selectedSynthesisRunId: string | null;
  layoutFiles: string[];
  selectedLayout: string | null;
  schematicFiles: string[];

  // Actions
  loadSessions: () => Promise<void>;
  createSession: (name: string, model: string, projectId?: string | null) => Promise<Session>;
  deleteSession: (sessionId: string) => Promise<void>;
  selectSession: (session: Session | null) => Promise<void>;
  /** URL-driven selection (S1): resolve a session id → Session (via the list,
   * falling back to a direct fetch for fresh deep links) and select it.
   * A miss returns the REASON so the /w page can render an honest state
   * instead of an empty workbench — and can tell a dead link ("not_found")
   * apart from a backend that never answered ("unreachable", retryable). */
  selectSessionById: (sessionId: string) => Promise<SessionResolution>;

  loadChatHistory: () => Promise<void>;
  sendMessage: (content: string, images?: string[]) => void;
  stopStreaming: () => void;
  removeQueuedMessage: (id: string) => void;
  /** Send the next queued follow-up if the previous turn has ended. */
  dispatchQueuedMessage: () => void;

  // Chat thread actions
  loadThreads: () => Promise<void>;
  newThread: (runtime?: string) => Promise<void>;
  setAgentRuntime: (runtime: "langchain" | "codex") => Promise<void>;
  loadCodexCapability: () => Promise<void>;
  setCodexAccountConnected: (connected: boolean) => void;
  /** TTFT 3B/3C: kick the active Codex thread's worker spawn (pre-warm) and
   * follow its honest setup state with a bounded poll (only while starting). */
  prewarmAgentRuntime: () => Promise<void>;
  selectThread: (threadId: string) => Promise<void>;
  deleteThread: (threadId: string) => Promise<void>;
  renameThread: (threadId: string, title: string) => Promise<void>;

  // Model actions
  loadModels: () => Promise<void>;
  loadCodexModels: (force?: boolean) => Promise<void>;
  setActiveThreadModel: (modelId: string) => Promise<void>;
  setActiveThreadReasoningEffort: (effort: string) => Promise<void>;

  toggleArtifacts: () => void;
  setArtifactTab: (tab: ArtifactTab) => void;

  refreshWorkspace: () => Promise<void>;
  loadSpec: () => Promise<void>;
  loadCodeFiles: () => Promise<void>;
  selectCodeFile: (filename: string) => void;
  saveCodeFile: (filename: string, content: string) => Promise<void>;
  loadWaveforms: () => Promise<void>;
  selectWaveform: (filename: string) => Promise<void>;
  loadSynthesisRuns: () => Promise<void>;
  selectSynthesisRun: (runId: string | null) => Promise<void>;
  selectLayout: (filename: string) => void;

  // --- Workbench (Phase 1) ---
  manifest: DesignManifest | null;
  runs: RunSummary[];
  selectedRunId: string | null;
  runKindFilter: "all" | "sim" | "synth";
  lintResult: LintResult | null;
  // LAST-KNOWN ORFS synth run status (stage, elapsed, remote label). The UI is
  // a viewer: this is fed ONLY by explicit user Refresh results / run-status
  // responses via applyRunStatus — there is no client-side poller. Drives
  // RunsPane's last-known stage cell; cleared when the run reaches terminal.
  synthJob: SynthJobStatus | null;
  // Section-load flags drive skeleton loaders so a section shows shimmer rows
  // instead of flashing an empty/"No …" state before content lands.
  runsLoading: boolean;
  manifestLoading: boolean;
  codeLoading: boolean;
  toasts: Toast[];
  pushToast: (t: Omit<Toast, "id">, ttlMs?: number) => void;
  dismissToast: (id: string) => void;

  loadWorkbench: () => Promise<void>;
  loadManifest: () => Promise<void>;
  setFileRole: (name: string, role: FileRole) => Promise<void>;
  uploadFiles: (files: File[], dir?: string) => Promise<{ uploaded: string[]; notShown: string[] }>;
  loadRuns: () => Promise<void>;
  selectRun: (runId: string | null, opts?: { keepTab?: boolean }) => Promise<void>;
  pinRun: (runId: string, pinned: boolean) => Promise<void>;
  setRunKindFilter: (kind: "all" | "sim" | "synth") => void;
  refreshSynthArtifacts: (runId?: string | null) => Promise<void>;
  /** Apply a run-status payload (snake_case job shape from a user Refresh via
   *  get_synthesis_status, or a GET /runs/{id}/status read) to the matching
   *  run row + the synthJob last-known slice. Terminal transitions flow
   *  through the same detector loadRuns uses (unread, toasts, artifacts). */
  applyRunStatus: (status: Record<string, unknown>) => void;

  // --- Workbench v2 data layer (SWR slices) ---
  // Lazy directory tree: key "" = workspace root. Single-flight per path.
  dirCache: Record<string, DirSlice>;
  loadDir: (path: string, opts?: { revalidate?: boolean }) => Promise<void>;
  // Refetch every cached dir whose path matches a prefix ("" matches root
  // only), keeping old entries visible (status "revalidating").
  invalidateDirs: (prefixes: string[]) => void;

  // Recursive file-path index (quick-open + Command Surface suggestions).
  // Fetched on first need; invalidateDirs revalidates it once populated.
  pathIndex: PathIndexSlice;
  loadPathIndex: (opts?: { revalidate?: boolean }) => Promise<void>;

  // Smart file cache (LRU cap 30). Cache hit iff the caller's `modified` stamp
  // matches the cached one and both are non-null (null = always stale).
  fileCache: Record<string, FileSlice>;
  loadFile: (path: string, opts?: { modified?: string | null }) => Promise<void>;

  // Generic artifact cache (LRU cap 12), keyed by lib/artifactKeys.ts keys.
  // terminal+ready → cached forever; non-terminal → revalidate on each call.
  artifactCache: Record<ArtifactKey, ArtifactSlice>;
  loadArtifact: (
    key: ArtifactKey,
    loader: () => Promise<unknown>,
    opts: { terminal: boolean }
  ) => Promise<void>;
  loadWaveformArtifact: (runId: string, vcdPath: string) => Promise<void>;
  loadWaveformFileArtifact: (path: string) => Promise<void>;
  /** One record's report (`report:<id>` in artifactCache). Never cached as
   *  terminal: freshness is computed on read and changes when files do. */
  loadRunReport: (runId: string) => Promise<void>;

  // The design report (singleton `report` tab), computed on read by the
  // backend. SWR: populated data never blanks; a response for another session
  // is dropped. `fetchedAt` drives the honest "checked Xm ago" label.
  designReport: DesignReportSlice;
  loadDesignReport: () => Promise<void>;

  // Unified activity feed (server pages + live WS events; see selectActivity).
  activity: ActivitySlice;
  loadActivity: (opts?: { more?: boolean }) => Promise<void>;
  appendLocalActivity: (event: ActivityEvent) => void;

  // Introspected tool catalog (GET /tools). PROCESS-GLOBAL on the backend, so
  // it is NOT cleared on session switch — loaded once per app lifetime; a
  // populated slice never re-loads. Calling loadToolCatalog again after an
  // error (the explicit Retry) refetches.
  toolCatalog: { tools: ToolCatalogEntry[]; status: SliceStatus; error: string | null };
  loadToolCatalog: () => Promise<void>;
}

function buildBlocks(
  content: string,
  toolCalls?: ToolCall[],
  toolResults?: ToolResult[],
  persistedBlocks?: ContentBlock[],
): ContentBlock[] {
  if (persistedBlocks?.length) {
    return persistedBlocks.map((block) => {
      if (block.type !== "tool" || block.result) return block;
      return {
        ...block,
        result: toolResults?.find((result) => result.tool_call_id === block.toolCall.id),
      };
    });
  }

  // Legacy Codex rows predate ordered block persistence. A non-empty aggregate
  // content field is the closing answer in the common tool-turn shape, so put
  // it after the tools. Besides rendering more honestly, this prevents reopen
  // reconciliation from treating a completed turn as a dropped tool tail.
  const blocks: ContentBlock[] = [];
  for (const tc of toolCalls ?? []) {
    blocks.push({
      type: "tool",
      toolCall: tc,
      result: toolResults?.find((r) => r.tool_call_id === tc.id),
    });
  }
  if (content) blocks.push({ type: "text", content });
  return blocks;
}

export const useStore = create<AppState>((set, get) => ({
  // Initial state
  projects: [],
  sessions: [],
  currentSession: null,
  sessionsLoading: false,
  sessionsError: null,
  templates: [],
  templatesLoading: false,
  templatesError: null,

  messages: [],
  isStreaming: false,
  streamingMessage: null,
  chatError: null,
  chatErrorCode: null,
  queuedMessages: [],
  stopPending: false,
  activeTurnId: null,

  threads: [],
  activeThreadId: null,
  threadsLoading: false,
  agentRuntime: "langchain",
  codexEnabled: false,
  codexAccountConnected: false,
  codexSetup: null,

  models: [],
  modelsLoaded: false,
  defaultModel: null,
  codexModels: [],
  codexDefaultModel: null,

  ws: null,
  wsSessionId: null,
  wsThreadId: null,

  artifactsVisible: false,
  activeArtifactTab: "spec",
  settingsOpen: false,

  files: [],
  workspaceError: null,
  spec: null,
  codeFiles: [],
  selectedCodeFile: null,
  waveformFiles: [],
  selectedWaveform: null,
  waveformData: null,
  synthesisRuns: [],
  selectedSynthesisRunId: null,
  layoutFiles: [],
  selectedLayout: null,
  schematicFiles: [],

  // Workbench state
  manifest: null,
  runs: [],
  selectedRunId: null,
  runKindFilter: "all",
  lintResult: null,
  synthJob: null,
  runsLoading: false,
  manifestLoading: false,
  codeLoading: false,
  toasts: [],

  // Workbench v2 data-layer state
  dirCache: {},
  pathIndex: emptyPathIndex(),
  fileCache: {},
  artifactCache: {},
  designReport: emptyDesignReport(),
  activity: emptyActivity(),
  toolCatalog: { tools: [], status: "empty", error: null },

  pushToast: (t, ttlMs = 5000) => {
    const id = generateId();
    set((s) => ({ toasts: [...s.toasts, { ...t, id }] }));
    if (ttlMs > 0) {
      setTimeout(() => {
        useStore.setState((s) => ({ toasts: s.toasts.filter((x) => x.id !== id) }));
      }, ttlMs);
    }
  },

  dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((x) => x.id !== id) })),

  // Project actions
  loadProjects: async () => {
    try {
      const projects = await projectsApi.list();
      set({ projects });
    } catch {
      // non-fatal — sidebar still works without projects
    }
  },

  createProject: async (name: string) => {
    const project = await projectsApi.create(name);
    set((state) => ({ projects: [...state.projects, project] }));
    return project;
  },

  deleteProject: async (projectId: string) => {
    await projectsApi.delete(projectId);
    set((state) => ({
      projects: state.projects.filter((p) => p.id !== projectId),
      // Unassign sessions that belonged to this project
      sessions: state.sessions.map((s) =>
        s.project_id === projectId ? { ...s, project_id: null } : s
      ),
    }));
  },

  moveSession: async (sessionId: string, projectId: string | null) => {
    const updated = await sessionsApi.patch(sessionId, { project_id: projectId });
    set((state) => ({
      sessions: state.sessions.map((s) => (s.id === sessionId ? updated : s)),
    }));
  },

  renameSession: async (sessionId: string, name: string) => {
    const updated = await sessionsApi.patch(sessionId, { name });
    set((state) => ({
      sessions: state.sessions.map((s) => (s.id === sessionId ? updated : s)),
      currentSession:
        state.currentSession?.id === sessionId ? updated : state.currentSession,
    }));
  },

  renameProject: async (projectId: string, name: string) => {
    const updated = await projectsApi.rename(projectId, name);
    set((state) => ({
      projects: state.projects.map((p) => (p.id === projectId ? updated : p)),
    }));
  },

  // Session actions
  loadSessions: async () => {
    set({ sessionsLoading: true, sessionsError: null });
    try {
      const sessions = await sessionsApi.list();
      // Sort sessions by updated_at (most recently used first), fallback to created_at
      const sortedSessions = [...sessions].sort((a, b) => {
        const dateA = new Date(a.updated_at ?? a.created_at ?? 0).getTime();
        const dateB = new Date(b.updated_at ?? b.created_at ?? 0).getTime();
        return dateB - dateA;
      });
      set({ sessions: sortedSessions, sessionsLoading: false });
    } catch (error) {
      set({
        sessionsError: error instanceof Error ? error.message : "Failed to load sessions",
        sessionsLoading: false,
      });
    }
  },

  // Template gallery (Wave 11). SWR iron rule: a populated list never blanks on
  // a failed refresh — keep the last-good templates and surface the error.
  loadTemplates: async () => {
    set({ templatesLoading: true, templatesError: null });
    try {
      const templates = await templatesApi.list();
      // Defensive: a malformed/absent payload must never make `templates`
      // non-array (the Launcher reads `templates.length`).
      set({ templates: Array.isArray(templates) ? templates : [], templatesLoading: false });
    } catch (error) {
      set({
        templatesError: error instanceof Error ? error.message : "Failed to load examples",
        templatesLoading: false,
      });
    }
  },

  forkTemplate: async (templateId: string) => {
    const { sessionId } = await templatesApi.fork(templateId);
    // Best-effort: pull the fresh session into the list so a return to the
    // launcher shows it immediately (the caller routes into /w/{id} regardless).
    try {
      const session = await sessionsApi.get(sessionId);
      set((state) => ({
        sessions: [session, ...state.sessions.filter((s) => s.id !== sessionId)],
      }));
    } catch {
      // The fork succeeded server-side; a failed refresh must not fail the fork.
    }
    return sessionId;
  },

  createSession: async (name: string, model: string, projectId?: string | null) => {
    try {
      const { ws } = get();
      set({ ws: null, wsSessionId: null });
      if (ws) ws.close();
      const session = await sessionsApi.create(name, model, projectId);
      set((state) => ({
        sessions: [session, ...state.sessions],
        currentSession: session,
        messages: [],
        queuedMessages: [],
        threads: [],
        activeThreadId: null,
        ws: null,
        wsSessionId: null,
        wsThreadId: null,
        files: [],
        spec: null,
        codeFiles: [],
        synthesisRuns: [],
        selectedSynthesisRunId: null,
        // v2 runs slice is per-session too — a stale runs list would make the
        // transition detector fire (or miss) across sessions.
        runs: [],
        selectedRunId: null,
        synthJob: null,
        designReport: emptyDesignReport(),
        artifactsVisible: false,
        // v2 caches are per-session — never leak across a switch.
        dirCache: {},
        pathIndex: emptyPathIndex(),
        fileCache: {},
        artifactCache: {},
        activity: emptyActivity(),
      }));
      // Load the session's chats for the switcher (read-only — "Chat 1" is
      // seeded at creation; browsing never materializes rows).
      await get().loadThreads();
      return session;
    } catch (error) {
      throw error;
    }
  },

  deleteSession: async (sessionId: string) => {
    try {
      await sessionsApi.delete(sessionId);
      // Prune the persisted per-session UI chrome (tabs/tree/dock) and the
      // /workbench-shim redirect target — otherwise localStorage grows without
      // bound and the shim keeps redirecting to a 404 for the dead session.
      useWorkbenchUiStore.setState((u) => {
        const perSession = { ...u.perSession };
        delete perSession[sessionId];
        return {
          perSession,
          lastSessionId: u.lastSessionId === sessionId ? null : u.lastSessionId,
        };
      });
      set((state) => {
        const newSessions = state.sessions.filter((s) => s.id !== sessionId);
        const newCurrentSession =
          state.currentSession?.id === sessionId
            ? newSessions[0] || null
            : state.currentSession;
        return {
          sessions: newSessions,
          currentSession: newCurrentSession,
          messages: state.currentSession?.id === sessionId ? [] : state.messages,
        };
      });
    } catch (error) {
      throw error;
    }
  },

  selectSession: async (session: Session | null) => {
    // Close existing WebSocket
    const { ws } = get();
    set({ ws: null, wsSessionId: null });
    if (ws) {
      ws.close();
    }

    set({
      currentSession: session,
      messages: [],
      queuedMessages: [],
      ...chatTurnResetFields(),
      threads: [],
      activeThreadId: null,
      ws: null,
      wsSessionId: null,
      wsThreadId: null,
      spec: null,
      codeFiles: [],
      selectedCodeFile: null,
      waveformFiles: [],
      selectedWaveform: null,
      waveformData: null,
      synthesisRuns: [],
      selectedSynthesisRunId: null,
      // v2 runs slice is per-session too — a stale runs list would make the
      // transition detector fire (or miss) across sessions.
      runs: [],
      selectedRunId: null,
      synthJob: null,
      designReport: emptyDesignReport(),
      files: [],
      // v2 caches are per-session — never leak across a switch.
      dirCache: {},
      pathIndex: emptyPathIndex(),
      fileCache: {},
      artifactCache: {},
      activity: emptyActivity(),
    });

    if (session) {
      // Threads first (sets activeThreadId), then that thread's history, then the
      // workbench (manifest + runs + workspace) in ONE snapshot hydration. This
      // is the single load on open — callers no longer follow with loadWorkbench
      // (F4: was a double refresh).
      const load = (async () => {
        await get().loadThreads();
        await get().loadChatHistory();
        await get().loadWorkbench();
      })();
      _sessionLoad = { sessionId: session.id, promise: load };
      try {
        await load;
      } finally {
        if (_sessionLoad?.promise === load) _sessionLoad = null;
      }
    }
  },

  selectSessionById: async (sessionId: string) => {
    // The URL is the source of truth (S1). Resolve against the session list
    // (loaded anyway for the picker); a deep link to a session not in the list
    // yet falls back to a direct fetch. A miss reports WHY: only a real 404
    // means "not found" — a transport/5xx failure must never be rendered as
    // "your session is gone" (honest state), it is a retryable outage.
    let list = get().sessions;
    if (list.length === 0) {
      await get().loadSessions();
      list = get().sessions;
    }
    let target = list.find((s) => s.id === sessionId) ?? null;
    if (!target) {
      try {
        // Bounded: a backend that accepts the connection and never answers
        // (hung worker) would otherwise leave this pending forever — the
        // workbench would sit on the empty shell it promises never to show,
        // and the failure screen's Retry would stick at "Retrying…".
        target = await sessionsApi.get(sessionId, {
          signal: AbortSignal.timeout(SESSION_RESOLVE_TIMEOUT_MS),
        });
        set((state) => ({ sessions: [target as Session, ...state.sessions] }));
      } catch (err) {
        const status = (err as { status?: number }).status;
        const message = err instanceof Error ? err.message : String(err);
        // 401/403 are the auth layer's business (the caller renders the
        // sign-in screen); everything that is not a 404 is an outage.
        if (status === 404) return { ok: false, reason: "not_found" as const, message };
        return { ok: false, reason: "unreachable" as const, message };
      }
    }
    // Back/forward no-op: already on this session — compare before dispatch.
    // currentSession is set synchronously at the START of selectSession, so a
    // second caller can land here while the first is still loading; it must
    // wait for that load, or it would act on an empty runs/threads slice
    // (e.g. two overlapping Workbench load effects across an auth change).
    if (get().currentSession?.id === sessionId) {
      if (_sessionLoad?.sessionId === sessionId) await _sessionLoad.promise.catch(() => {});
      return { ok: true as const };
    }
    await get().selectSession(target);
    return { ok: true as const };
  },

  // Chat actions
  loadChatHistory: async () => {
    const { currentSession, activeThreadId } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    const requestedThreadId = activeThreadId;

    try {
      const history = activeThreadId
        ? await chatApi.getThreadHistory(sid, activeThreadId)
        : await chatApi.getHistory(sid);
      // Stale-response guard: session switched while fetching (see loadThreads).
      if (
        get().currentSession?.id !== sid
        || get().activeThreadId !== requestedThreadId
      ) return;
      const messages: Message[] = history.map((msg) => ({
        id: generateId(),
        role: msg.role as "user" | "assistant",
        content: msg.content,
        tool_calls: msg.tool_calls,
        tool_results: msg.tool_results,
        blocks: buildBlocks(msg.content ?? "", msg.tool_calls, msg.tool_results, msg.blocks),
      }));
      // Reopen reconciliation (F4): if the last assistant turn ends on a tool
      // call with no closing summary, the connection was lost before this
      // client saw the end of it. The agent may STILL be running server-side
      // (Cloud Run keeps the container), so don't declare it dead — say what
      // is actually known and point at the live status surface.
      const last = messages[messages.length - 1];
      if (last && last.role === "assistant") {
        const b = last.blocks ?? [];
        const tail = b[b.length - 1];
        if (tail && tail.type === "tool") {
          // X2A-5: only synthesis dispatches leave a durable Runs record — a
          // dropped sim ran ephemerally (/tmp, no run row), so pointing at the
          // Runs panel would send the user to an empty list. Tailor the hint to
          // what actually happened.
          const toolName = tail.toolCall?.name ?? "";
          const isSynth = SYNTH_DISPATCH_TOOLS.has(toolName);
          const isSim = SIM_TOOLS.has(toolName);
          const content = isSynth
            ? "_The connection was lost during this step — synthesis may still be running. Check the Runs panel for live status, or send a message to continue._"
            : isSim
              ? "_The connection was lost during this step — it may still be running. Simulation results are ephemeral and stream inline only (no Runs entry), so send a message to continue._"
              : "_The connection was lost during this step — it may still be running. Send a message to continue._";
          last.blocks = [...b, { type: "text", content }];
        }
      }
      set({ messages, chatError: null });
    } catch (error) {
      if (
        get().currentSession?.id !== sid
        || get().activeThreadId !== requestedThreadId
      ) return;
      // A fresh session with no history is NOT an error — the backend now
      // returns 200 [] for it. Treat "session not found"/empty-history failures
      // as a calm empty state (no messages, no red banner) rather than alarming
      // the user before they've even started.
      const msg = error instanceof Error ? error.message : "Failed to load history";
      if (/session not found|not found|no history/i.test(msg)) {
        set({ messages: [], chatError: null });
      } else {
        set({ chatError: msg });
      }
    }
  },

  sendMessage: (content: string, images: string[] = []) => {
    const { currentSession, ws: existingWs, wsSessionId, wsThreadId, activeThreadId, messages, isStreaming, queuedMessages } = get();
    if (!currentSession || !content.trim()) return;
    // Mid-turn follow-ups queue instead of interleaving into the running turn;
    // they dispatch (in order) as each turn ends and stay removable until then.
    if (isStreaming) {
      if (queuedMessages.length >= MAX_QUEUED_MESSAGES) return;
      set({ queuedMessages: [...queuedMessages, { id: generateId(), content, images }] });
      return;
    }
    const messageContent = content;
    // Client-generated turn id: sent with the message, echoed by the server on
    // every frame of the turn, and used below to drop stale frames by id.
    const turnId = generateId();
    // The chat thread this message belongs to (defaults to Chat 1 = session id).
    const threadId = activeThreadId || currentSession.id;

    // Add user message
    const userMessage: Message = {
      id: generateId(),
      role: "user",
      content: messageContent,
      blocks: [{ type: "text", content: messageContent }],
      timestamp: new Date().toISOString(),
    };

    set({ messages: [...messages, userMessage] });

    // Create or reuse WebSocket. Reconnect when the session OR the active thread
    // changed, so each chat checkpoints under its own thread_id.
    let ws = existingWs;
    const mismatch = wsSessionId !== currentSession.id || wsThreadId !== threadId;
    if (ws && (ws.readyState !== WebSocket.OPEN || mismatch)) {
      ws.close();
      ws = null;
    }

    if (!ws) {
      ws = chatApi.createConnection(currentSession.id, threadId);
      const socket = ws;
      set({ ws: socket, wsSessionId: currentSession.id, wsThreadId: threadId });

      socket.onopen = () => {
        // Ignore stale socket opens after session/socket replacement.
        if (get().ws !== socket) return;
        socket.send(JSON.stringify({ message: messageContent, images, thread_id: threadId, turn_id: turnId }));
      };
    } else {
      ws.send(JSON.stringify({ message: messageContent, images, thread_id: threadId, turn_id: turnId }));
    }

    // Create streaming message placeholder
    const streamingMessage: Message = {
      id: generateId(),
      role: "assistant",
      content: "",
      tool_calls: [],
      tool_results: [],
      blocks: [],
      timestamp: new Date().toISOString(),
    };

    set({ isStreaming: true, streamingMessage, chatError: null, chatErrorCode: null, stopPending: false, activeTurnId: turnId });

    let terminalReceived = false;
    const socket = ws;

    // Liveness watchdog: during a run the server sends SOMETHING at least
    // every heartbeat (~20s) — content or a ping. 45s of total silence means
    // the connection or turn is dead; close the socket so finalizeDrop
    // recovers. Guarantees the Stop/streaming state can never stay stuck.
    let watchdog: ReturnType<typeof setTimeout> | null = null;
    const disarmWatchdog = () => {
      if (watchdog) clearTimeout(watchdog);
      watchdog = null;
    };
    const armWatchdog = () => {
      disarmWatchdog();
      watchdog = setTimeout(() => {
        if (get().ws === socket && !terminalReceived) socket.close();
      }, 45000);
    };
    armWatchdog();

    socket.onmessage = (event) => {
      if (get().ws !== socket) return;
      const data = JSON.parse(event.data);
      // Stale-frame guard: frames from a previous turn (late arrivals after a
      // stop or reconnect) are dropped by id. Frames without a turn_id (older
      // backend) pass through unchanged.
      if (data.turn_id && data.turn_id !== turnId) return;
      if (["done", "stopped", "error"].includes(data.type)) disarmWatchdog();
      else armWatchdog();
      const { streamingMessage: msg, messages: currentMessages } = get();

      // Terminal + keepalive frames MUST be processed even if the local
      // streaming placeholder is somehow gone — otherwise a missed
      // placeholder pins the composer in "streaming/Stop" forever.
      if (!msg && !["done", "stopped", "error", "ping"].includes(data.type)) return;

      switch (data.type) {
        case "text_delta":
        case "text": {
          if (!msg) break;
          const updatedBlocks = [...(msg.blocks ?? [])];
          const lastIdx = updatedBlocks.length - 1;
          if (lastIdx >= 0 && updatedBlocks[lastIdx].type === "text") {
            updatedBlocks[lastIdx] = { type: "text", content: data.content };
          } else {
            updatedBlocks.push({ type: "text", content: data.content });
          }
          set({ streamingMessage: { ...msg, content: data.content, blocks: updatedBlocks } });
          break;
        }

        case "reasoning": {
          // Agent "thinking" stream (Codex) — accumulate deltas into a single
          // reasoning block (rendered collapsed).
          if (!msg) break;
          const blocks = [...(msg.blocks ?? [])];
          const last = blocks.length - 1;
          if (last >= 0 && blocks[last].type === "reasoning") {
            blocks[last] = { type: "reasoning", content: (blocks[last] as { content: string }).content + data.content };
          } else {
            blocks.push({ type: "reasoning", content: data.content });
          }
          set({ streamingMessage: { ...msg, blocks } });
          break;
        }

        case "plan": {
          // Agent plan/todo (Codex) — full snapshot each update; replace the
          // single plan block.
          if (!msg) break;
          const blocks: ContentBlock[] = (msg.blocks ?? []).filter((b) => b.type !== "plan");
          blocks.push({ type: "plan", content: data.content });
          set({ streamingMessage: { ...msg, blocks } });
          break;
        }

        case "diff": {
          if (!msg) break;
          const blocks: ContentBlock[] = (msg.blocks ?? []).filter((block) => block.type !== "diff");
          blocks.push({ type: "diff", content: data.content });
          set({ streamingMessage: { ...msg, blocks } });
          break;
        }

        case "compaction": {
          if (!msg) break;
          set({ streamingMessage: { ...msg, blocks: [...(msg.blocks ?? []), { type: "status", content: data.content }] } });
          break;
        }

        case "model_rerouted": {
          if (!msg) break;
          const content = `Codex rerouted this turn from ${data.from_model || "the selected model"} to ${data.to_model || "another model"}.`;
          set({ streamingMessage: { ...msg, blocks: [...(msg.blocks ?? []), { type: "status", content }] } });
          break;
        }

        case "tool_call": {
          if (!msg) break;
          const newToolBlock: ContentBlock = { type: "tool", toolCall: data.tool as ToolCall };
          set({
            streamingMessage: {
              ...msg,
              tool_calls: [...(msg.tool_calls || []), data.tool as ToolCall],
              blocks: [...(msg.blocks ?? []), newToolBlock],
            },
          });
          // Live activity: surface the tool immediately as a synthetic running
          // event (the server log page catches up on the debounced refresh).
          const tc = data.tool as ToolCall;
          _wsToolStart.set(tc.id, Date.now());
          get().appendLocalActivity({
            id: `ws:${tc.id}`,
            ts: new Date().toISOString(),
            source: "agent",
            tool: tc.name,
            args: tc.args ?? {},
            status: "running",
            resultSummary: "",
            durationMs: null,
            runId: null,
            threadId,
          });
          break;
        }

        case "tool_result": {
          if (!msg) break;
          const result: ToolResult = {
            tool_call_id: data.tool_call_id,
            status: data.status,
            content: data.content,
          };
          const updatedBlocks = (msg.blocks ?? []).map((block) =>
            block.type === "tool" && block.toolCall.id === data.tool_call_id
              ? { ...block, result }
              : block
          );
          set({
            streamingMessage: {
              ...msg,
              tool_results: [...(msg.tool_results || []), result],
              blocks: updatedBlocks,
            },
          });
          // Refresh workspace when file-writing tools complete to show artifacts immediately
          const toolCall = msg.tool_calls?.find((tc) => tc.id === data.tool_call_id);
          if (toolCall && WORKSPACE_MUTATING_TOOLS.has(toolCall.name)) {
            get().refreshWorkspace();
          }
          // Live activity: upgrade the synthetic running event to ok/error with
          // a local-clock duration; keep the original (call-time) timestamp.
          const startedAt = _wsToolStart.get(data.tool_call_id);
          _wsToolStart.delete(data.tool_call_id);
          const prevLocal = get().activity.localEvents.find(
            (e) => e.id === `ws:${data.tool_call_id}`
          );
          const resultStatus = String(data.status ?? "").toLowerCase();
          get().appendLocalActivity({
            id: `ws:${data.tool_call_id}`,
            ts: prevLocal?.ts ?? new Date().toISOString(),
            source: "agent",
            tool: toolCall?.name ?? prevLocal?.tool ?? "unknown",
            args: toolCall?.args ?? prevLocal?.args ?? {},
            status: ["error", "fail", "failed"].includes(resultStatus) ? "error" : "ok",
            resultSummary: typeof data.content === "string" ? data.content.slice(0, 200) : "",
            durationMs: startedAt != null ? Date.now() - startedAt : null,
            runId: null,
            threadId,
          });
          // Reconcile with the durable log soon (one debounced GET /activity per
          // burst of tool frames) and refetch the dirs this tool may have changed.
          scheduleActivityRefresh(get);
          if (toolCall) {
            const dirPrefixes = dirsInvalidatedBy(toolCall.name);
            if (dirPrefixes.length > 0) get().invalidateDirs(dirPrefixes);
            // Keep the agent-shell Index (manifest.files + runs) live with the
            // inline cards — refresh those slices off this same tool frame.
            if (refreshesManifest(toolCall.name)) scheduleManifestRefresh(get);
            if (refreshesRuns(toolCall.name)) scheduleRunsRefresh(get);
          }
          break;
        }

        case "ping":
          break; // server keepalive during long tool jobs; no UI effect

        case "done":
          terminalReceived = true;
          const { streamingMessage: finalMsg, messages: finalMessages } = get();
          if (finalMsg) {
            set({
              messages: [...finalMessages, finalMsg],
              isStreaming: false,
              streamingMessage: null,
              stopPending: false,
            });
          } else {
            // No local placeholder (odd path) — still leave streaming state,
            // or the composer shows Stop forever after the turn ended.
            set({ isStreaming: false, streamingMessage: null, stopPending: false });
          }
          // Final workspace refresh after completion
          get().refreshWorkspace();
          // X2A-4: reconcile the Index's slices with the turn's end state (a
          // final guarantee beyond the debounced per-frame refreshes above).
          get().loadManifest();
          get().loadRuns();
          // Reflect server-side auto-title / last-active reordering in the switcher.
          get().loadThreads();
          // A follow-up typed during the turn goes out now, in order.
          setTimeout(() => get().dispatchQueuedMessage(), 0);
          break;

        case "stopped": {
          // Server confirmed the user's stop: the run was cancelled cleanly.
          // Keep the partial trace with an explicit marker; the socket stays open.
          terminalReceived = true;
          const { streamingMessage: sm, messages: smsgs } = get();
          if (sm) {
            const stoppedText = "\n\n[Stopped]";
            const blocks = [...(sm.blocks ?? [])];
            const last = blocks.length - 1;
            if (last >= 0 && blocks[last].type === "text") {
              const prev = blocks[last] as { type: "text"; content: string };
              blocks[last] = { type: "text", content: prev.content + stoppedText };
            } else {
              blocks.push({ type: "text", content: stoppedText });
            }
            set({
              messages: [...smsgs, { ...sm, content: sm.content + stoppedText, blocks }],
              isStreaming: false,
              streamingMessage: null,
              stopPending: false,
            });
          } else {
            set({ isStreaming: false, streamingMessage: null, stopPending: false });
          }
          get().refreshWorkspace();
          setTimeout(() => get().dispatchQueuedMessage(), 0);
          break;
        }

        case "error": {
          // A `busy` rejection is informational (the server refused a frame it
          // received mid-run) — the turn is still streaming, don't finalize.
          if (data.code === "busy") break;
          terminalReceived = true;
          // Keep whatever streamed so far instead of discarding the trace.
          const { streamingMessage: em, messages: emsgs } = get();
          const keep = em && ((em.blocks?.length ?? 0) > 0 || em.content);
          set({
            messages: keep ? [...emsgs, em!] : emsgs,
            chatError: data.error,
            chatErrorCode: data.code ?? null,
            isStreaming: false,
            streamingMessage: null,
            stopPending: false,
          });
          // Attempt queued follow-ups too — each gets an honest error frame if
          // the condition persists, and the queue never silently swallows them.
          setTimeout(() => get().dispatchQueuedMessage(), 0);
          break;
        }
      }
    };

    // A socket that closes/errors WITHOUT a done/error frame is an unexpected drop
    // (e.g. an idle/proxy timeout during a long tool job). Recover instead of
    // leaving the UI stuck "streaming": preserve the partial trace, re-enable
    // input, surface the state, and refetch persisted history — the agent can keep
    // running server-side (Cloud Run), so the completed result often lands there.
    // Guarded so error+close only handle the drop once.
    const finalizeDrop = () => {
      disarmWatchdog();
      if (get().ws !== socket) return;
      if (terminalReceived) {
        set({ ws: null, wsSessionId: null, wsThreadId: null });
        return;
      }
      terminalReceived = true;
      const { streamingMessage: dm, messages: dmsgs } = get();
      const keep = dm && ((dm.blocks?.length ?? 0) > 0 || dm.content);
      set({
        messages: keep ? [...dmsgs, dm!] : dmsgs,
        streamingMessage: null,
        isStreaming: false,
        stopPending: false,
        ws: null,
        wsSessionId: null,
        wsThreadId: null,
        chatError: "Connection lost — fetching the latest result from the server…",
        chatErrorCode: "ws_dropped",
      });
      // Pragmatic resume: refetch persisted history (with a couple of backoff
      // retries) to pick up a run the server finished after the socket dropped.
      let attempt = 0;
      const poll = () => {
        attempt += 1;
        void get().loadChatHistory().finally(() => {
          if (attempt < 3) setTimeout(poll, attempt * 2000);
          // Once reconciled, let a queued follow-up go out on a fresh socket.
          else get().dispatchQueuedMessage();
        });
      };
      setTimeout(poll, 1500);
    };

    socket.onerror = finalizeDrop;
    socket.onclose = finalizeDrop;
  },

  stopStreaming: () => {
    const { ws, isStreaming, stopPending, activeTurnId } = get();
    if (!isStreaming || stopPending) return; // duplicate stops are no-ops
    if (ws && ws.readyState === WebSocket.OPEN) {
      // Real server-side cancel: the backend aborts the agent run and replies
      // with a terminal `stopped` frame (handled in onmessage). The socket
      // stays open, so the next message reuses it. `stopPending` drives the
      // "Stopping…" button state until that confirmation lands.
      set({ stopPending: true });
      ws.send(JSON.stringify({ type: "stop", turn_id: activeTurnId }));
      // Fallback: if no terminal frame lands (older backend, wedged run),
      // close the socket — finalizeDrop preserves the partial and recovers.
      const socket = ws;
      setTimeout(() => {
        if (get().ws === socket && get().isStreaming) socket.close();
      }, 4000);
    } else if (ws) {
      ws.close(); // not OPEN — closing triggers the drop-recovery path
    } else {
      set({ isStreaming: false, streamingMessage: null, stopPending: false });
    }
  },

  removeQueuedMessage: (id: string) => {
    set({ queuedMessages: get().queuedMessages.filter((q) => q.id !== id) });
  },

  dispatchQueuedMessage: () => {
    const { queuedMessages, isStreaming, currentSession } = get();
    if (isStreaming || !currentSession || queuedMessages.length === 0) return;
    const [next, ...rest] = queuedMessages;
    set({ queuedMessages: rest });
    get().sendMessage(next.content, next.images);
  },

  // Chat thread actions — many conversations per workspace. Threads share the
  // LIVE workspace; switching a thread only swaps the conversation history.
  loadThreads: async () => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    set({ threadsLoading: true });
    try {
      const threads = await threadsApi.list(sid);
      // Session switched mid-flight (rapid back/forward across /w/A → /w/B):
      // dropping the stale result is the only honest move — the new session's
      // own loadThreads is already running. Same guard loadWorkbench uses.
      if (get().currentSession?.id !== sid) return;
      const cur = get().activeThreadId;
      // Keep the active thread if it still exists; else land on the newest-active
      // thread of the CURRENT agent runtime (so the panel stays on its agent),
      // falling back to any thread.
      const isCodex = get().agentRuntime === "codex";
      const mine = threads.filter((t) => (t.runtime === "codex") === isCodex);
      const active = cur && threads.some((t) => t.id === cur)
        ? cur
        : mine[0]?.id ?? threads[0]?.id ?? null;
      // Derive the agent runtime from the ACTIVE thread, so opening a Codex
      // thread (e.g. via URL on reload) puts the panel in Codex mode (violet
      // theme + OpenAI model filter) instead of defaulting to Workbench.
      const activeThread = threads.find((t) => t.id === active);
      const agentRuntime = activeThread?.runtime === "codex" ? "codex" : "langchain";
      set({ threads, activeThreadId: active, threadsLoading: false, agentRuntime });
    } catch (error) {
      if (get().currentSession?.id !== sid) return;
      set({
        threadsLoading: false,
        chatError: error instanceof Error ? error.message : "Failed to load chats",
      });
    }
  },

  newThread: async (runtime?: string) => {
    const { currentSession, ws, codexModels } = get();
    if (!currentSession) return;
    // Routine Codex chats favor the balanced model at low effort. Apply this
    // only to NEW chats and only when the authenticated SDK catalog reports
    // the model as available; existing and explicitly pinned chats never move.
    const routineModel = runtime === "codex"
      ? codexModels.find((model) => model.available && model.id === "gpt-5.6-terra")
        ?? codexModels.find((model) => model.available && model.id === "gpt-5.6-luna")
      : undefined;
    const thread = await threadsApi.create(
      currentSession.id, undefined, routineModel?.id, runtime,
    );
    let activatedThread = thread;
    const supportsLow = !routineModel?.reasoning_efforts?.length
      || routineModel.reasoning_efforts.some((option) => option.id === "low");
    if (routineModel && supportsLow) {
      try {
        const patched = await threadsApi.patch(
          currentSession.id, thread.id, { reasoning_effort: "low" },
        );
        activatedThread = { ...thread, ...patched, reasoning_effort: "low" };
      } catch {
        // The chat itself was created successfully; keep it even if the
        // optional speed preference could not be persisted.
      }
    }
    if (ws) ws.close();
    set((state) => ({
      threads: [activatedThread, ...state.threads],
      activeThreadId: activatedThread.id,
      messages: [],
      queuedMessages: [],
      ws: null,
      wsSessionId: null,
      wsThreadId: null,
      ...chatTurnResetFields(),
    }));
  },

  setAgentRuntime: async (runtime) => {
    const { agentRuntime, threads } = get();
    if (runtime === agentRuntime) return;
    set({ agentRuntime: runtime });
    // Move the panel onto this agent's newest thread, or start a fresh one.
    // AWAIT it so callers can sync the URL against the resulting active thread
    // (URL is the source of truth — a fire-and-forget select would let the URL
    // read the OLD thread and desync the panel from its runtime).
    const isCodex = runtime === "codex";
    const mine = threads.filter((t) => (t.runtime === "codex") === isCodex);
    if (mine.length) await get().selectThread(mine[0].id);
    else await get().newThread(isCodex ? "codex" : undefined);
  },

  loadCodexCapability: async () => {
    try {
      const s = await codexApi.status();
      set({ codexEnabled: !!s.runtime_enabled, codexAccountConnected: !!s.connected });
    } catch {
      set({ codexEnabled: false, codexAccountConnected: false });
    }
  },

  setCodexAccountConnected: (connected) => {
    const changed = get().codexAccountConnected !== connected;
    set({ codexAccountConnected: connected });
    if (changed) void get().loadCodexModels(true);
  },

  prewarmAgentRuntime: async () => {
    const { currentSession, activeThreadId, agentRuntime } = get();
    // Any change of thread/session/runtime supersedes the previous setup watch
    // (the token guard below drops stale responses — SWR iron rule).
    const token = ++codexSetupToken;
    if (codexSetupPollTimer) {
      clearTimeout(codexSetupPollTimer);
      codexSetupPollTimer = null;
    }
    if (!currentSession || !activeThreadId || agentRuntime !== "codex") {
      set({ codexSetup: null });
      return;
    }
    const sid = currentSession.id;
    const tid = activeThreadId;
    // Apply an honest backend state; returns true while we should keep watching.
    const apply = (state: string): boolean => {
      if (token !== codexSetupToken || get().activeThreadId !== tid) return false;
      if (state === "starting" || state === "ready") {
        set({ codexSetup: { threadId: tid, state } });
        return state === "starting";
      }
      set({ codexSetup: null }); // unavailable/cold/unknown → show nothing
      return false;
    };
    let watching: boolean;
    try {
      watching = apply((await threadsApi.prewarmRuntime(sid, tid)).state);
    } catch {
      if (token === codexSetupToken) set({ codexSetup: null });
      return;
    }
    // Bounded poll ONLY while the worker is starting (setup is a short,
    // explicit window — this is not run-status polling); stops at ready/cold,
    // on thread switch, or after 2 minutes (an honest give-up: chip clears).
    const startedAt = Date.now();
    const pollOnce = async () => {
      if (!watching || token !== codexSetupToken) return;
      if (Date.now() - startedAt > 120_000) {
        apply("cold");
        return;
      }
      try {
        watching = apply((await threadsApi.runtimeStatus(sid, tid)).state);
      } catch {
        watching = apply("cold");
      }
      if (watching) codexSetupPollTimer = setTimeout(pollOnce, 1200);
    };
    if (watching) codexSetupPollTimer = setTimeout(pollOnce, 1200);
  },

  selectThread: async (threadId: string) => {
    const { currentSession, activeThreadId, ws, threads, agentRuntime } = get();
    if (!currentSession || threadId === activeThreadId) return;
    if (ws) ws.close();
    // The runtime FOLLOWS the active thread, always — a Codex thread selected
    // via URL (?chat=) or any future cross-runtime path must flip the panel to
    // Codex mode (violet theme + Codex picker), never leave it showing the
    // native model list against a Codex conversation.
    const target = threads.find((t) => t.id === threadId);
    const runtime = target ? (target.runtime === "codex" ? "codex" : "langchain") : agentRuntime;
    set({
      activeThreadId: threadId, messages: [], queuedMessages: [],
      agentRuntime: runtime,
      ws: null, wsSessionId: null, wsThreadId: null,
      ...chatTurnResetFields(),
    });
    await get().loadChatHistory();
  },

  deleteThread: async (threadId: string) => {
    const { currentSession, activeThreadId, threads, ws } = get();
    if (!currentSession) return;
    await threadsApi.delete(currentSession.id, threadId);
    const remaining = threads.filter((t) => t.id !== threadId);
    const wasActive = activeThreadId === threadId;
    if (wasActive && ws) ws.close();
    set({
      threads: remaining,
      activeThreadId: wasActive ? remaining[0]?.id ?? null : activeThreadId,
      ...(wasActive ? { messages: [], queuedMessages: [], ws: null, wsSessionId: null, wsThreadId: null, ...chatTurnResetFields() } : {}),
    });
    if (wasActive) {
      // Reload the list (it may come back EMPTY — listing is read-only; the
      // default chat re-materializes on the next message) and load the next
      // conversation.
      await get().loadThreads();
      await get().loadChatHistory();
    }
  },

  renameThread: async (threadId: string, title: string) => {
    const { currentSession } = get();
    if (!currentSession) return;
    await threadsApi.patch(currentSession.id, threadId, { title });
    set((state) => ({
      threads: state.threads.map((t) => (t.id === threadId ? { ...t, title } : t)),
    }));
  },

  // Model actions — the chosen model lives on the active thread; the WS reads it.
  loadModels: async () => {
    if (get().modelsLoaded) return;
    try {
      const data = await modelsApi.list();
      // Be defensive about the response shape so the picker never crashes.
      set({
        models: Array.isArray(data?.models) ? data.models : [],
        defaultModel: typeof data?.default === "string" ? data.default : null,
        codexModels: Array.isArray(data?.codex_models) ? data.codex_models : [],
        codexDefaultModel: typeof data?.codex_default === "string" ? data.codex_default : null,
        modelsLoaded: true,
      });
    } catch {
      set({ models: [], codexModels: [], modelsLoaded: true });
    }
  },

  loadCodexModels: async (force = false) => {
    if (!force && get().codexModels.some((m) => m.reasoning_efforts?.length)) return;
    await singleFlight("codex-models", async () => {
      try {
        const data = await codexApi.models();
        if (Array.isArray(data.models) && data.models.length > 0) {
          set({ codexModels: data.models, codexDefaultModel: data.default });
        } else {
          const fallback = await modelsApi.list();
          set({
            codexModels: Array.isArray(fallback.codex_models) ? fallback.codex_models : [],
            codexDefaultModel: typeof fallback.codex_default === "string" ? fallback.codex_default : null,
          });
        }
      } catch {
        // Retain the curated fallback loaded from /api/models.
      }
    });
  },

  setActiveThreadModel: async (modelId: string) => {
    const { currentSession, activeThreadId } = get();
    if (!currentSession) return;
    let tid = activeThreadId;
    if (!tid) {
      await get().loadThreads();
      tid = get().activeThreadId;
    }
    // Legacy sessions (pre-seeding) can have ZERO thread rows: the DEFAULT
    // thread id is the session id by design, and the PATCH below materializes
    // it server-side — a deliberate act on the chat, unlike read-only browsing.
    if (!tid) tid = currentSession.id;
    // Persist on the thread; the next message uses it (WS reads the thread model).
    await threadsApi.patch(currentSession.id, tid, { model: modelId });
    if (!get().threads.some((t) => t.id === tid)) {
      // The PATCH just materialized the default row — pick it up.
      await get().loadThreads();
    }
    set((state) => ({
      activeThreadId: tid,
      threads: state.threads.map((t) => (t.id === tid ? { ...t, model: modelId } : t)),
    }));
  },

  setActiveThreadReasoningEffort: async (effort: string) => {
    const { currentSession, activeThreadId } = get();
    if (!currentSession || !activeThreadId) return;
    await threadsApi.patch(currentSession.id, activeThreadId, { reasoning_effort: effort });
    set((state) => ({
      threads: state.threads.map((thread) =>
        thread.id === activeThreadId ? { ...thread, reasoning_effort: effort } : thread),
    }));
  },

  // UI actions
  toggleArtifacts: () => {
    set((state) => ({ artifactsVisible: !state.artifactsVisible }));
  },

  setArtifactTab: (tab: ArtifactTab) => {
    set({ activeArtifactTab: tab, artifactsVisible: true });
  },

  setSettingsOpen: (open: boolean) => {
    set({ settingsOpen: open });
  },

  // Workspace actions
  refreshWorkspace: async () => {
    const { currentSession } = get();
    if (!currentSession) return;
    return singleFlight(`refresh:${currentSession.id}`, async () => {

    const parseModified = (modified?: string) => (modified ? new Date(modified).getTime() : 0);

    const fileTypeToArtifactTab = (type: FileInfo["type"]): ArtifactTab | null => {
      switch (type) {
        case "spec":
          return "spec";
        case "verilog":
          return "code";
        case "waveform":
          return "waveform";
        case "schematic":
          return "schematic";
        default:
          return null;
      }
    };

    const getNewestArtifactFromFiles = (files: FileInfo[]) => {
      let best: { tab: ArtifactTab; ts: number } | null = null;
      for (const f of files) {
        const tab = fileTypeToArtifactTab(f.type);
        if (!tab) continue;
        const ts = parseModified(f.modified);
        if (!best || ts > best.ts) best = { tab, ts };
      }
      return best;
    };

    const prevNewestArtifact = getNewestArtifactFromFiles(get().files);

    // Capture previous state for comparison
    const prevSpec = get().spec;
    const prevCodeCount = get().codeFiles.length;
    const prevWaveformCount = get().waveformFiles.length;
    const prevSchematicCount = get().schematicFiles.length;

    try {
      // listFiles is the canonical "did the workspace load" probe — track its
      // failure explicitly so a transient/unavailable workspace surfaces a
      // banner instead of masquerading as an empty new session. The secondary
      // lists stay best-effort.
      let workspaceLoadFailed = false;
      const [files, waveformFiles, layoutFiles, schematicFiles, synthesisRuns] = await Promise.all([
        workspaceApi.listFiles(currentSession.id).catch(() => {
          workspaceLoadFailed = true;
          return [];
        }),
        workspaceApi.listWaveforms(currentSession.id).catch(() => []),
        workspaceApi.listLayouts(currentSession.id).then((r) => r.layouts).catch(() => []),
        workspaceApi.listSchematics(currentSession.id).catch(() => []),
        workspaceApi.listSynthesisRuns(currentSession.id).catch(() => []),
      ]);

      set({
        workspaceError: workspaceLoadFailed
          ? "Couldn't load this session's workspace. It may be temporarily unavailable — retry."
          : null,
      });

      const currentRunId = get().selectedSynthesisRunId;
      const nextRunId =
        synthesisRuns.find((run) => run.run_id === currentRunId)?.run_id ??
        synthesisRuns[0]?.run_id ??
        null;

      set({ files, waveformFiles, layoutFiles, schematicFiles, synthesisRuns, selectedSynthesisRunId: nextRunId });

      const newNewestArtifact = getNewestArtifactFromFiles(files);

      // Auto-load spec and code if they exist
      const hasSpec = files.some((f) => f.type === "spec");
      const hasCode = files.some((f) => f.type === "verilog");
      // Load content in parallel — spec and code set independent state
      // slices, so serial awaits only added latency. Fetch them concurrently.
      await Promise.all([
        hasSpec ? get().loadSpec() : Promise.resolve(),
        hasCode ? get().loadCodeFiles() : Promise.resolve(),
      ]);

      // Get updated state after loading
      const newState = get();
      let newTab: ArtifactTab | null = null;

      // Prefer switching to the most recently modified artifact type
      const newestArtifactIsNewer =
        newNewestArtifact &&
        (!prevNewestArtifact || newNewestArtifact.ts > prevNewestArtifact.ts);

      if (newestArtifactIsNewer) {
        newTab = newNewestArtifact!.tab;
      } else {
        // Fallback: detect "new" by presence/count deltas
        // (priority: waveform > code > schematic > spec)
        const specIsNew = hasSpec && newState.spec && !prevSpec;
        const codeIsNew = newState.codeFiles.length > prevCodeCount;
        const waveformIsNew = waveformFiles.length > prevWaveformCount;
        const schematicIsNew = schematicFiles.length > prevSchematicCount;

        if (waveformIsNew) {
          newTab = "waveform";
        } else if (codeIsNew) {
          newTab = "code";
        } else if (schematicIsNew) {
          newTab = "schematic";
        } else if (specIsNew) {
          newTab = "spec";
        }
      }

      // Show artifacts panel and switch tab if we have content
      const hasContent = hasSpec || hasCode || waveformFiles.length > 0 || schematicFiles.length > 0;
      if (hasContent) {
        if (newTab) {
          set({ artifactsVisible: true, activeArtifactTab: newTab });
        } else if (!newState.artifactsVisible) {
          // Open panel if it's closed and we have content
          set({ artifactsVisible: true });
        }
      }
    } catch (error) {
      console.error("Failed to refresh workspace:", error);
    }
    });
  },

  loadSpec: async () => {
    const { currentSession } = get();
    if (!currentSession) return;

    try {
      const spec = await workspaceApi.getSpec(currentSession.id);
      set({ spec });
    } catch {
      set({ spec: null });
    }
  },

  loadCodeFiles: async () => {
    const { currentSession } = get();
    if (!currentSession) return;

    set({ codeLoading: true });
    try {
      const codeFiles = await workspaceApi.getCodeFiles(currentSession.id);
      set({
        codeFiles,
        selectedCodeFile: codeFiles[0]?.filename || null,
      });
    } catch {
      set({ codeFiles: [], selectedCodeFile: null });
    } finally {
      set({ codeLoading: false });
    }
  },

  selectCodeFile: (filename: string) => {
    set({ selectedCodeFile: filename });
  },

  saveCodeFile: async (filename: string, content: string) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const res = await workbenchApi.saveCode(currentSession.id, filename, content);
    set({ manifest: res.manifest });
    // Reflect the edit in the open viewer + refresh roles/files.
    set((state) => ({
      codeFiles: state.codeFiles.map((f) => (f.filename === filename ? { ...f, content } : f)),
    }));
    await get().loadCodeFiles();
    set({ selectedCodeFile: filename });
    // The save is an Activity event now (server-side, #87); with no run
    // active nothing else polls the feed, so pull it in here.
    void get().loadActivity();
  },

  loadWaveforms: async () => {
    const { currentSession } = get();
    if (!currentSession) return;

    try {
      const waveformFiles = await workspaceApi.listWaveforms(currentSession.id);
      set({ waveformFiles });
    } catch {
      set({ waveformFiles: [] });
    }
  },

  selectWaveform: async (filename: string) => {
    const { currentSession } = get();
    if (!currentSession) return;

    set({ selectedWaveform: filename });

    try {
      const waveformData = await workspaceApi.getWaveform(currentSession.id, filename);
      set({ waveformData });
    } catch {
      set({ waveformData: null });
    }
  },

  loadSynthesisRuns: async () => {
    const { currentSession } = get();
    if (!currentSession) return;

    try {
      const synthesisRuns = await workspaceApi.listSynthesisRuns(currentSession.id);
      set((state) => ({
        synthesisRuns,
        selectedSynthesisRunId:
          synthesisRuns.find((run) => run.run_id === state.selectedSynthesisRunId)?.run_id ??
          synthesisRuns[0]?.run_id ??
          null,
      }));
    } catch {
      set({ synthesisRuns: [], selectedSynthesisRunId: null });
    }
  },

  selectSynthesisRun: async (runId: string | null) => {
    set({ selectedSynthesisRunId: runId });
  },

  selectLayout: (filename: string) => {
    set({ selectedLayout: filename });
  },

  // ====================== Workbench actions ======================

  loadWorkbench: async () => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    // F4: single-flight + a ONE-hydration snapshot instead of the ~18-call
    // fan-out. Falls back to the granular loaders if the snapshot is
    // unavailable (older backend) or errors — behavior stays correct.
    return singleFlight(`workbench:${sid}`, async () => {
      try {
        const snap = await workbenchApi.getWorkbench(sid);
        if (get().currentSession?.id !== sid) return; // switched away mid-flight
        const files = snap.files ?? [];
        const runs = snap.runs ?? [];
        const synthesisRuns = snap.synthesisRuns ?? [];
        const prevRuns = get().runs;
        set((state) => ({
          manifest: snap.manifest ?? null,
          manifestLoading: false,
          runs,
          runsLoading: false,
          selectedRunId:
            runs.find((r) => r.id === state.selectedRunId)?.id ?? runs[0]?.id ?? null,
          files,
          spec: snap.spec ?? null,
          codeFiles: snap.code ?? [],
          selectedCodeFile:
            snap.code?.find((f) => f.filename === state.selectedCodeFile)?.filename ??
            snap.code?.[0]?.filename ??
            null,
          synthesisRuns,
          selectedSynthesisRunId:
            synthesisRuns.find((r) => r.run_id === state.selectedSynthesisRunId)?.run_id ??
            synthesisRuns[0]?.run_id ??
            null,
          // Derive the artifact file-lists from the single files listing.
          waveformFiles: files.filter((f) => f.type === "waveform").map((f) => f.name),
          layoutFiles: files.filter((f) => f.type === "layout").map((f) => f.name),
          schematicFiles: files.filter((f) => f.type === "schematic").map((f) => f.name),
          // v2: seed the file-tree root + activity feed from the snapshot so
          // their first paint costs no extra round trips.
          ...(snap.rootDir
            ? {
                dirCache: {
                  ...state.dirCache,
                  "": { status: "ready" as SliceStatus, entries: snap.rootDir, error: null },
                },
              }
            : {}),
          ...(snap.activity
            ? {
                activity: {
                  ...state.activity,
                  serverEvents: snap.activity,
                  status: "ready" as SliceStatus,
                  error: null,
                  // Snapshot carries the newest 50 — if full, older pages may
                  // exist past the last event id.
                  nextBefore:
                    snap.activity.length >= 50
                      ? snap.activity[snap.activity.length - 1]?.id ?? null
                      : null,
                },
              }
            : {}),
        }));
        detectRunTransitions(sid, prevRuns, runs);
        // Focus revalidate lands here: keep an already-viewed design report
        // current with it (no timer of its own — invariant 6).
        revalidateDesignReport();
        // Reveal the artifacts panel on the newest artifact (initial-load UX).
        const hasContent =
          !!snap.spec || (snap.code?.length ?? 0) > 0 || files.length > 0;
        if (hasContent) {
          const tab = newestArtifactTab(files);
          set((s) => ({
            artifactsVisible: true,
            activeArtifactTab: tab ?? s.activeArtifactTab,
          }));
        }
      } catch {
        // Snapshot unavailable → the original granular fan-out (still correct).
        await Promise.all([get().loadManifest(), get().loadRuns(), get().refreshWorkspace()]);
      }
    });
  },

  loadManifest: async () => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    set({ manifestLoading: true });
    try {
      const manifest = await workbenchApi.getManifest(sid);
      // Session switched mid-flight (X2A-4 fires this off live WS frames now):
      // dropping the stale result is the only honest move, or A's manifest
      // cross-writes into B. Same guard loadThreads uses; B's own load owns
      // its slice and its loading flag.
      if (get().currentSession?.id !== sid) return;
      set({ manifest, manifestLoading: false });
    } catch {
      if (get().currentSession?.id !== sid) return;
      // Populated data never blanks (invariant 4/7): a transient 500 mid-turn
      // keeps the last-known manifest rather than flashing the Index empty.
      set({ manifestLoading: false });
    }
  },

  setFileRole: async (name: string, role: FileRole) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const manifest = await workbenchApi.updateManifest(currentSession.id, { files: [{ name, role }] });
    set({ manifest });
  },

  uploadFiles: async (files: File[], dir = "") => {
    const { currentSession } = get();
    if (!currentSession || files.length === 0) return { uploaded: [], notShown: [] };
    const sid = currentSession.id;
    const res = await workbenchApi.uploadFiles(sid, files, dir);
    // Stale-response guard, same as every sibling loader: an upload started in
    // A and landing after the user switched to B must not cross-write A's
    // manifest (and A's success toast) into B. The files ARE uploaded — the
    // guard only stops this session's state from being overwritten.
    if (get().currentSession?.id !== sid) return { uploaded: res.uploaded, notShown: [] };
    set({ manifest: res.manifest });
    // Files the server stored but the manifest doesn't surface (non-design types
    // like .txt) — so the upload isn't a silent black box (hobbyist feedback).
    // Compare on `path`, the manifest's canonical workspace-relative key —
    // `name` is a display basename that collides across directories, so a
    // subdirectory upload would otherwise be reported as "not shown".
    const shown = new Set(res.manifest.files.map((f) => f.path));
    const notShown = res.uploaded.filter((n) => !shown.has(n));
    // Store-driven so the confirmation shows regardless of which surface triggered
    // the upload (file-tree button or drag-drop).
    get().pushToast({
      kind: "success",
      title: `Uploaded ${res.uploaded.length} file(s)`,
      detail: notShown.length ? `${notShown.length} non-design file(s) stored, not shown` : undefined,
    });
    // The v2 explorer reads dirCache, which refreshWorkspace does NOT touch —
    // without this the uploaded files stay invisible in the tree. Filenames are
    // basenamed server-side, so exactly ONE directory changes: the upload
    // target ("" = root).
    get().invalidateDirs([dir]);
    // The upload is an Activity event too (#87): refresh the feed, which is
    // only polled while a run is active.
    void get().loadActivity();
    await get().refreshWorkspace();
    return { uploaded: res.uploaded, notShown };
  },

  loadRuns: async () => {
    const { currentSession, runKindFilter } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    // F5: single-flight so concurrent triggers (activity observer, command
    // dispatch refresh, focus revalidate) never double-pull the run list.
    return singleFlight(`runs:${sid}:${runKindFilter}`, async () => {
      set({ runsLoading: true });
      try {
        const runs = await workbenchApi.listRuns(sid, runKindFilter);
        // Session switched mid-flight (X2A-4 fires this off live WS frames now):
        // discard, or A's runs cross-write into B and detectRunTransitions
        // announces A's transitions against B. Same guard loadThreads uses.
        if (get().currentSession?.id !== sid) return;
        // Prev captured AFTER the fetch: a Refresh applied mid-flight already
        // ran the detector — don't re-announce the same transition.
        const prevRuns = get().runs;
        set((state) => ({
          runs,
          selectedRunId:
            runs.find((r) => r.id === state.selectedRunId)?.id ?? runs[0]?.id ?? null,
          runsLoading: false,
        }));
        detectRunTransitions(sid, prevRuns, runs);
        // Whatever moved the runs list (an activity event, a dispatch, the
        // user's Refresh) can move the design report too.
        revalidateDesignReport();
      } catch {
        if (get().currentSession?.id !== sid) return;
        // Populated data never blanks (invariant 4/7): keep the prior runs on a
        // transient error rather than flashing the Index empty mid-turn.
        set({ runsLoading: false });
      }
    });
  },

  setRunKindFilter: (kind) => {
    // Clicking the already-active filter shouldn't trigger a refetch.
    if (get().runKindFilter === kind) return;
    set({ runKindFilter: kind });
    void get().loadRuns();
  },

  selectRun: async (runId: string | null, opts?: { keepTab?: boolean }) => {
    set({ selectedRunId: runId });
    if (!runId) return;
    const run = get().runs.find((r) => r.id === runId);
    if (!run) return;

    if (run.kind === "sim") {
      if (run.vcdPath) {
        await get().selectWaveform(run.vcdPath);
        if (!opts?.keepTab) set({ artifactsVisible: true, activeArtifactTab: "waveform" });
      }
    } else {
      set({ selectedSynthesisRunId: runId });
    }
  },

  pinRun: async (runId: string, pinned: boolean) => {
    const { currentSession } = get();
    if (!currentSession) return;
    await workbenchApi.pinRun(currentSession.id, runId, pinned);
    set((state) => ({ runs: state.runs.map((r) => (r.id === runId ? { ...r, pinned } : r)) }));
  },

  // After a synth reaches a passed state, re-pull the artifact file lists so
  // Layout/Schematic update live (the review found they said "No layout yet"
  // until a hard reload). Reports are computed on read — nothing to generate.
  refreshSynthArtifacts: async () => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    try {
      const [layoutFiles, schematicFiles] = await Promise.all([
        workspaceApi.listLayouts(sid).then((r) => r.layouts).catch(() => get().layoutFiles),
        workspaceApi.listSchematics(sid).catch(() => get().schematicFiles),
      ]);
      set({ layoutFiles, schematicFiles });
      if (layoutFiles.length > 0 && !get().selectedLayout) {
        set({ selectedLayout: layoutFiles[0] });
      }
      await get().loadSynthesisRuns();
    } catch {
      /* best-effort refresh */
    }
  },

  applyRunStatus: (status) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const job = status ?? {};
    if (job.error === "unknown_run") return; // stale/foreign id — nothing to update
    const runId = typeof job.run_id === "string" ? job.run_id : null;
    if (!runId) return;
    // Last-known live status first, so the transition detector below can pick
    // up check_notes for its failure toast.
    set({ synthJob: toSynthJobStatus(runId, job) });
    const jobStatus = String(job.status ?? "").toLowerCase();
    // Map the run lifecycle onto the runs-list vocabulary.
    // A completed flow that failed its own timing/signoff check is a failed
    // run, the same rule the runs list applies server-side (failedChecks), so
    // the verdict never depends on which refresh path ran.
    const failedChecks = jobStatus === "completed" ? runFailingChecks(job.auto_checks) : [];
    const rowStatus: RunSummary["status"] =
      jobStatus === "completed"
        ? failedChecks.length ? "failed" : "passed"
        : jobStatus === "failed" ? "failed" : "running";
    const prevRuns = get().runs;
    if (!prevRuns.some((r) => r.id === runId)) return; // row not loaded (yet)
    // A status change makes the read-time artifact availability stale (a
    // `layout: not_produced` stamped while the run was running would keep
    // "Open layout" dead after completion). Drop it: absent = unknown = live,
    // and the next runs read (focus, activity event) re-stamps it from disk.
    // No extra fetch here — the UI stays a viewer (invariant 6).
    const nextRuns = prevRuns.map((r) => {
      if (r.id !== runId || r.status === rowStatus) return r;
      const { waveform: _w, layout: _l, ...rest } = r;
      return { ...rest, status: rowStatus, failedChecks, cancelled: job.cancelled === true };
    });
    set({ runs: nextRuns });
    detectRunTransitions(currentSession.id, prevRuns, nextRuns);
  },

  // ====================== Workbench v2 data layer ======================

  loadDir: async (path, opts) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    const cached = get().dirCache[path];
    const populated =
      !!cached && (cached.status === "ready" || cached.status === "revalidating");
    // Ready and not asked to revalidate → serve the cache, no fetch.
    if (populated && !opts?.revalidate) return;
    // SWR iron rule: populated → "revalidating" (entries stay visible),
    // never back to "loading".
    set((s) => ({
      dirCache: {
        ...s.dirCache,
        [path]: {
          status: populated ? "revalidating" : "loading",
          entries: cached?.entries ?? [],
          error: null,
        },
      },
    }));
    await singleFlight(`dir:${sid}:${path}`, async () => {
      try {
        const res = await workspaceApi.getDir(sid, path);
        if (get().currentSession?.id !== sid) return;
        set((s) => ({
          dirCache: {
            ...s.dirCache,
            [path]: { status: "ready", entries: res.entries, error: null },
          },
        }));
      } catch (e) {
        if (get().currentSession?.id !== sid) return;
        // Failed revalidate keeps the old entries visible + records the error.
        set((s) => ({
          dirCache: {
            ...s.dirCache,
            [path]: {
              status: "error",
              entries: s.dirCache[path]?.entries ?? [],
              error: errMsg(e),
            },
          },
        }));
      }
    });
  },

  invalidateDirs: (prefixes) => {
    const matches = (path: string, prefix: string): boolean =>
      prefix === "" ? path === "" : path === prefix || path.startsWith(`${prefix}/`);
    for (const path of Object.keys(get().dirCache)) {
      if (prefixes.some((p) => matches(path, p))) {
        void get().loadDir(path, { revalidate: true });
      }
    }
    // The recursive path index is a view of the SAME tree — any dir
    // invalidation revalidates it too, but only once populated (sessions that
    // never opened quick-open/the Surface pay nothing) and coalesced: one
    // walk per burst of invalidations, never one per tool frame (P3-6).
    const pi = get().pathIndex;
    if (pi.status === "ready" || pi.status === "revalidating") {
      schedulePathIndexRefresh(get);
    }
  },

  loadPathIndex: async (opts) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    const cached = get().pathIndex;
    const populated = cached.status === "ready" || cached.status === "revalidating";
    if (populated && !opts?.revalidate) return;
    // SWR iron rule: populated → "revalidating" (paths stay visible).
    set({
      pathIndex: {
        status: populated ? "revalidating" : "loading",
        paths: cached.paths,
        truncated: cached.truncated,
        error: null,
      },
    });
    await singleFlight(`pathIndex:${sid}`, async () => {
      try {
        const res = await workspaceApi.getDirPaths(sid);
        if (get().currentSession?.id !== sid) return; // stale-response guard
        set({
          pathIndex: { status: "ready", paths: res.paths, truncated: res.truncated, error: null },
        });
      } catch (e) {
        if (get().currentSession?.id !== sid) return;
        // Failed revalidate keeps the old paths visible + records the error.
        set((s) => ({
          pathIndex: {
            status: "error",
            paths: s.pathIndex.paths,
            truncated: s.pathIndex.truncated,
            error: errMsg(e),
          },
        }));
      }
    });
  },

  loadFile: async (path, opts) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    const cached = get().fileCache[path];
    const wanted = opts?.modified ?? null;
    // Cache hit only when both modified stamps agree AND are non-null — a null
    // stamp means we can't prove freshness, so it's always stale.
    if (cached?.file && wanted !== null && cached.modified === wanted) {
      set((s) => ({
        fileCache: {
          ...s.fileCache,
          [path]: { ...s.fileCache[path], lastAccess: lruTick() },
        },
      }));
      return;
    }
    const populated = !!cached?.file;
    set((s) => ({
      fileCache: {
        ...s.fileCache,
        [path]: {
          status: populated ? "revalidating" : "loading",
          file: cached?.file ?? null,
          modified: cached?.modified ?? null,
          error: null,
          lastAccess: lruTick(),
        },
      },
    }));
    await singleFlight(`file:${sid}:${path}`, async () => {
      try {
        const file = await workspaceApi.getFileSmart(sid, path);
        if (get().currentSession?.id !== sid) return;
        set((s) => ({
          fileCache: evictLru(
            {
              ...s.fileCache,
              [path]: {
                status: "ready",
                file,
                modified: wanted,
                error: null,
                lastAccess: lruTick(),
              },
            },
            FILE_CACHE_CAP
          ),
        }));
      } catch (e) {
        if (get().currentSession?.id !== sid) return;
        set((s) => {
          const prev = s.fileCache[path];
          return {
            fileCache: {
              ...s.fileCache,
              [path]: {
                status: "error",
                file: prev?.file ?? null, // keep stale content visible
                modified: prev?.modified ?? null,
                error: errMsg(e),
                lastAccess: lruTick(),
              },
            },
          };
        });
      }
    });
  },

  loadArtifact: async (key, loader, opts) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    const cached = get().artifactCache[key];
    // Terminal + ready → immutable, never refetch (just bump LRU recency).
    if (cached && cached.terminal && cached.status === "ready") {
      set((s) => ({
        artifactCache: {
          ...s.artifactCache,
          [key]: { ...s.artifactCache[key], lastAccess: lruTick() },
        },
      }));
      return;
    }
    const populated = cached != null && cached.data != null;
    set((s) => ({
      artifactCache: {
        ...s.artifactCache,
        [key]: {
          status: populated ? "revalidating" : "loading",
          data: cached?.data ?? null,
          terminal: opts.terminal,
          error: null,
          lastAccess: lruTick(),
        },
      },
    }));
    await singleFlight(`artifact:${sid}:${key}`, async () => {
      try {
        const data = await loader();
        if (get().currentSession?.id !== sid) return;
        set((s) => ({
          artifactCache: evictLru(
            {
              ...s.artifactCache,
              [key]: {
                status: "ready",
                data,
                terminal: opts.terminal,
                error: null,
                lastAccess: lruTick(),
              },
            },
            ARTIFACT_CACHE_CAP
          ),
        }));
      } catch (e) {
        if (get().currentSession?.id !== sid) return;
        set((s) => {
          const prev = s.artifactCache[key];
          return {
            artifactCache: {
              ...s.artifactCache,
              [key]: {
                status: "error",
                data: prev?.data ?? null, // keep stale data visible
                terminal: opts.terminal,
                error: errMsg(e),
                lastAccess: lruTick(),
              },
            },
          };
        });
      }
    });
  },

  loadWaveformArtifact: async (runId, vcdPath) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    const run = get().runs.find((r) => r.id === runId);
    const terminal = run?.status === "passed" || run?.status === "failed";
    await get().loadArtifact(
      makeArtifactKey("wave", runId),
      () => workspaceApi.getWaveform(sid, vcdPath),
      { terminal }
    );
  },

  loadWaveformFileArtifact: async (path) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    // A loose VCD has no run to declare it terminal — always revalidate.
    await get().loadArtifact(
      makeArtifactKey("wavefile", path),
      () => workspaceApi.getWaveform(sid, path),
      { terminal: false }
    );
  },

  loadRunReport: async (runId) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    // terminal:false on purpose — even a finished record's freshness is
    // computed on read and goes stale when its inputs change.
    await get().loadArtifact(
      makeArtifactKey("report", runId),
      async () => ({ ...(await workbenchApi.getRunReport(sid, runId)), fetchedAt: Date.now() }),
      { terminal: false }
    );
  },

  loadDesignReport: async () => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    const populated = get().designReport.data != null;
    set((s) => ({
      designReport: { ...s.designReport, status: populated ? "revalidating" : "loading", error: null },
    }));
    // A revalidate that lands while a read is in flight must NOT merge into
    // it: that read started before whatever prompted the revalidate (a lint
    // finished, a file changed), so its answer can predate the change and
    // "checked 0s ago" would vouch for old data. Same idea as P3-6
    // (schedulePathIndexRefresh): mark the flight dirty and let it read once
    // more after it settles; every caller awaits the trailing read.
    const key = `design-report:${sid}`;
    if (_inflight.has(key)) _designReportRerun.add(key);
    await singleFlight(key, async () => {
      do {
        _designReportRerun.delete(key);
        try {
          const data = await workbenchApi.getDesignReport(sid);
          // Switched away mid-flight: A's report must never land in B.
          if (get().currentSession?.id !== sid) return;
          // A newer request arrived while this one was out: its answer is
          // already behind, so don't stamp it "checked now"; read again.
          if (_designReportRerun.has(key)) continue;
          set({ designReport: { status: "ready", data, error: null, fetchedAt: Date.now() } });
        } catch (e) {
          if (get().currentSession?.id !== sid) return;
          if (_designReportRerun.has(key)) continue;
          // Populated data never blanks: keep the last report, say it failed.
          set((s) => ({
            designReport: { ...s.designReport, status: "error", error: errMsg(e) },
          }));
        }
      } while (_designReportRerun.has(key));
    });
    // A revalidate that ran after the loop's last check but before the
    // flight's .finally cleared it joined a flight that will not read again:
    // its trailing read happens here (one caller starts it; the flag is
    // cleared by that new flight's loop).
    if (_designReportRerun.has(key) && !_inflight.has(key) && get().currentSession?.id === sid) {
      await get().loadDesignReport();
    }
  },

  loadActivity: async (opts) => {
    const { currentSession } = get();
    if (!currentSession) return;
    const sid = currentSession.id;
    const more = opts?.more === true;
    const before = more ? get().activity.nextBefore : null;
    if (more && !before) return; // log exhausted
    const populated =
      get().activity.serverEvents.length > 0 || get().activity.status === "ready";
    set((s) => ({
      activity: { ...s.activity, status: populated ? "revalidating" : "loading" },
    }));
    await singleFlight(`activity:${sid}:${before ?? "head"}`, async () => {
      try {
        // Ids known before this fetch — the activity→runs observer diffs
        // against them to spot brand-new run-scoped events.
        const knownIds = new Set(get().activity.serverEvents.map((e) => e.id));
        const res = await workbenchApi.getActivity(sid, {
          limit: 50,
          before: before ?? undefined,
        });
        if (get().currentSession?.id !== sid) return;
        set((s) => {
          let serverEvents: ActivityEvent[];
          let nextBefore: string | null;
          if (more) {
            const known = new Set(s.activity.serverEvents.map((e) => e.id));
            serverEvents = [
              ...s.activity.serverEvents,
              ...res.events.filter((e) => !known.has(e.id)),
            ];
            nextBefore = res.nextBefore;
          } else {
            // Head refresh: fresh page wins; retain older, already-paged events
            // past the page boundary so "load more" state isn't lost.
            const pageIds = new Set(res.events.map((e) => e.id));
            const olderRetained = s.activity.serverEvents.filter((e) => !pageIds.has(e.id));
            serverEvents = [...res.events, ...olderRetained];
            nextBefore = olderRetained.length > 0 ? s.activity.nextBefore : res.nextBefore;
          }
          // Prune local events the server log now covers (bounds memory).
          const localEvents = s.activity.localEvents.filter(
            (l) => !serverEvents.some((sv) => isDuplicateOfServer(l, sv))
          );
          return {
            activity: {
              serverEvents,
              localEvents,
              status: "ready",
              nextBefore,
              error: null,
            },
          };
        });
        // Activity→runs observer (Wave 9, Item 5): the UI watches the LOG, not
        // run status. A NEW head event carrying a runId means some actor
        // touched a run (dispatch, status read, the system completion event) —
        // pull the runs list; its transition detector owns unread/toasts.
        // Skipped on the very first page (everything is "new"; the initial
        // hydration loads runs anyway) and on older-page loads.
        if (!more && populated) {
          const fresh = res.events.filter((e) => !knownIds.has(e.id));
          if (fresh.some((e) => e.runId)) void get().loadRuns(); // re-reads the design report too
          // Any other new tool event (a lint, a file edit) can move a check or
          // its freshness: re-read an already-viewed design report.
          else if (fresh.length > 0) revalidateDesignReport();
        }
      } catch (e) {
        if (get().currentSession?.id !== sid) return;
        // Failed (re)fetch keeps whatever events we have + records the error.
        set((s) => ({
          activity: { ...s.activity, status: "error", error: errMsg(e) },
        }));
      }
    });
  },

  appendLocalActivity: (event) => {
    set((s) => ({
      activity: {
        ...s.activity,
        localEvents: upsertActivityEvent(s.activity.localEvents, event),
      },
    }));
  },

  loadToolCatalog: async () => {
    const { currentSession, toolCatalog } = get();
    if (!currentSession) return;
    // Populated NEVER re-loads (the catalog is process-global on the backend);
    // "loading" is a synchronous double-call guard alongside the single-flight.
    if (toolCatalog.status === "ready" || toolCatalog.status === "loading") return;
    set({ toolCatalog: { tools: toolCatalog.tools, status: "loading", error: null } });
    await singleFlight("toolCatalog", async () => {
      try {
        const tools = await workbenchApi.getToolCatalog(get().currentSession!.id);
        set({ toolCatalog: { tools, status: "ready", error: null } });
      } catch (e) {
        // Includes the 503 tools_unavailable envelope — its message surfaces
        // in the surface's error state, with the explicit Retry re-calling us.
        set({ toolCatalog: { tools: [], status: "error", error: errMsg(e) } });
      }
    });
  },
}));

// Memoized merged Activity view (server pages + live WS events, newest-first,
// deduped). Reference-stable while neither input list changes, so components
// can use it directly as a zustand selector without re-render churn.
let _activityMemo: {
  server: ActivityEvent[];
  local: ActivityEvent[];
  merged: ActivityEvent[];
} | null = null;
export function selectActivity(state: Pick<AppState, "activity">): ActivityEvent[] {
  const { serverEvents, localEvents } = state.activity;
  if (
    _activityMemo &&
    _activityMemo.server === serverEvents &&
    _activityMemo.local === localEvents
  ) {
    return _activityMemo.merged;
  }
  const merged = mergeActivity(serverEvents, localEvents);
  _activityMemo = { server: serverEvents, local: localEvents, merged };
  return merged;
}

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

// Normalize the backend run-status payload (snake_case job shape) into the
// typed SynthJobStatus the last-known-stage UI consumes.
export function toSynthJobStatus(runId: string, job: Record<string, unknown>): SynthJobStatus {
  const num = (v: unknown): number | null => (typeof v === "number" ? v : null);
  const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
  return {
    runId,
    status: String(job.status ?? ""),
    currentStage: str(job.current_stage) ?? str(job.stage),
    stages: (job.stages as SynthJobStatus["stages"]) ?? undefined,
    stageHistory: Array.isArray(job.stage_history)
      ? (job.stage_history as SynthJobStatus["stageHistory"])
      : undefined,
    dispatchedAt: str(job.dispatched_at),
    lastLogLines: Array.isArray(job.last_log_lines)
      ? (job.last_log_lines as unknown[]).filter((l): l is string => typeof l === "string")
      : undefined,
    lastLogSource: str(job.last_log_source),
    elapsedSec: num(job.elapsed_sec),
    checkNotes: str(job.check_notes),
    backend: str(job.backend),
    remote: typeof job.remote === "boolean" ? job.remote : null,
    executionLabel: str(job.execution_label),
  };
}

// Token so a newer upload notice isn't cleared early by an older timeout.
