"use client";

import { useMemo, useState } from "react";
import {
  Activity,
  BarChart3,
  ChevronDown,
  ChevronRight,
  CornerDownRight,
  GitCompare,
  Layers,
  Pin,
  RefreshCw,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useStore } from "@/lib/store";
import { useSessionUi } from "@/lib/workbenchUiStore";
import { isTerminal } from "@/lib/useWorkbenchSync";
import { openArtifact } from "@/lib/openArtifact";
import { groupRuns } from "@/lib/runsGrouping";
import { layoutUnavailable, primaryArtifactKey, waveformUnavailable } from "@/lib/runArtifacts";
import { refreshRunStatus, relativeTime, statusDotClass, statusTextClass } from "./runStatus";
import { Skeleton } from "@/components/ui/skeleton";
import type { PpaMetrics, RunSummary } from "@/types";
import { staleReasonsByRun, formatQuantity } from "./report/format";
import { RunStaleChip } from "./report/DesignReportView";
import { CompareDialog } from "./CompareDialog";
import { useAgeTick } from "@/hooks/useAgeTick";

type KindFilter = "all" | "sim" | "synth";
const NEXT_KIND: Record<KindFilter, KindFilter> = { all: "sim", sim: "synth", synth: "all" };

// Compact left-column row: run (dot · id) | the one fact | age / actions.
const GRID = "grid grid-cols-[minmax(0,auto)_minmax(0,1fr)_auto] items-center gap-2 pl-2 pr-1";

/** "5m ago" → "5m": the age column is narrow and "ago" is implied. */
const shortAge = (iso: string | null | undefined) => relativeTime(iso).replace(/ ago$/, "");

/** The timing pill: the honest worst slack when the run has one (the same
 *  number the report leads with); the ORFS WNS only as a fallback, and then
 *  labelled as clamped, since ORFS reports a positive slack as 0. */
export function SlackPill({ ppa }: { ppa: PpaMetrics | null | undefined }) {
  if (!ppa) return null;
  const worst = ppa.worstSlackNs;
  const value = worst ?? ppa.wnsNs;
  if (value == null) return null;
  const clamped = worst == null && value === 0;
  const title =
    worst != null
      ? `Worst slack${ppa.timingCorner ? ` (${ppa.timingCorner})` : ""}`
      : clamped
        ? "WNS from ORFS (clamped: a positive slack reads 0)"
        : "Worst negative slack (WNS)";
  return (
    <span
      title={title}
      data-testid="run-slack-pill"
      className={cn(
        "shrink-0 rounded px-1 font-mono text-[10px]",
        value >= 0 ? "bg-status-pass/10 text-status-pass" : "bg-status-fail/10 text-status-fail"
      )}
    >
      {clamped ? "WNS 0" : `${value > 0 ? "+" : ""}${formatQuantity(value, "ns", "worst_slack").replace(/^\+/, "")}`} ns
    </span>
  );
}


/**
 * A run's waveform/layout glyph: a live button only when the artifact exists;
 * otherwise visibly disabled with the honest reason as its tooltip. It stays
 * in place (not removed) so the Artifacts column doesn't jump between rows.
 */
function ArtifactGlyph({
  label,
  runId,
  unavailable,
  onOpen,
  children,
}: {
  label: "waveform" | "layout";
  runId: string;
  unavailable: { title: string; detail: string } | null;
  onOpen: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      title={unavailable ? `${unavailable.title} — ${unavailable.detail}` : `Open ${label}`}
      aria-label={unavailable ? `${unavailable.title} (${runId})` : `Open ${label} of ${runId}`}
      aria-disabled={unavailable ? true : undefined}
      data-testid={`run-${label}-${runId}`}
      onClick={(e) => {
        e.stopPropagation();
        if (!unavailable) onOpen();
      }}
      className={cn(
        "rounded p-0.5 outline-none focus-visible:ring-1 focus-visible:ring-primary/60",
        unavailable
          ? "cursor-not-allowed text-muted-foreground/30"
          : "text-muted-foreground hover:bg-surface-3 hover:text-foreground"
      )}
    >
      {children}
    </button>
  );
}

/**
 * One-line, honest failure reason for a FAILED run (F11/F12) — rendered only
 * from fields the run already carries; the full text (and any stdout tail)
 * rides along in `title` so the row stays a single line.
 */
function failureReason(r: RunSummary): { text: string; title?: string } | null {
  if (r.status !== "failed") return null;
  if (r.kind === "sim") {
    if (r.failure?.firstFailureLine) {
      const line = r.failure.firstFailureLine;
      return { text: line, title: r.stdoutTail ? `${line}\n\n${r.stdoutTail}` : line };
    }
    if (r.passMarkerFound === false) {
      const marker = r.passMarker ?? "TEST PASSED";
      const hint = "If your testbench prints a different pass line, set passMarker (Update Manifest).";
      return {
        text: `no pass marker — expected "${marker}"`,
        title: [hint, r.stdoutTail].filter(Boolean).join("\n\n"),
      };
    }
    return null;
  }
  // synth — the failing stage rides in the status line; checkNotes is the reason.
  if (r.checkNotes) return { text: r.checkNotes, title: r.checkNotes };
  return null;
}

/** The row's one fact, in a designer's words: sim → "rtl · passed" /
 *  "gate · failed @ 240ns"; synth → "+7.54 ns · 303 cells" when it passed,
 *  else its status and stage. Honest: only fields the run carries. */
function runFact(r: RunSummary, liveStage: string | null): string {
  if (r.kind === "sim") {
    const mode = r.mode === "post_synth" ? "gate" : r.mode === "rtl" ? "rtl" : null;
    const at = r.status === "failed" && r.failure?.timeNs != null ? ` @ ${r.failure.timeNs}ns` : "";
    return [mode, `${r.status}${at}`].filter(Boolean).join(" · ");
  }
  if (r.status === "passed") {
    const parts: string[] = [];
    const cells = r.ppa?.cells;
    if (cells != null) parts.push(`${cells} cells`);
    return parts.join(" · ") || "passed";
  }
  if (r.cancelled) return "cancelled";
  if (r.status === "failed") {
    // A flow that ran to completion but failed its own timing/signoff check
    // is not a crash "@ finish": name the check. The backend says which, so a
    // flow that crashed mid-PnR (which can still carry synth metrics) keeps
    // its "failed @ <stage>".
    if (r.failedChecks?.length) return `${r.failedChecks.join(", ")} failed`;
    return r.currentStage ? `failed @ ${r.currentStage}` : "failed";
  }
  if (liveStage === "queued") return "queued";
  return liveStage ? `${r.status} · ${liveStage}` : r.status;
}

/**
 * The Runs list — the left column, under the Explorer: sim + synth in one
 * lineage-grouped list (retries indent under their root), compact three
 * columns (dot · id · fact, age on the right), with unread markers, artifact
 * glyphs and pinning on hover. Opening a row opens its primary artifact.
 */
export function RunsPane({ kind = "all" }: { kind?: KindFilter }) {
  useAgeTick(); // the age column must not freeze at the age it first printed
  const currentSession = useStore((s) => s.currentSession);
  const runs = useStore((s) => s.runs);
  const runsLoading = useStore((s) => s.runsLoading);
  const pinRun = useStore((s) => s.pinRun);
  const synthJob = useStore((s) => s.synthJob);
  // Staleness comes only from a design report already read (never fetched
  // here, never polled): a run it says is stale gets a small chip.
  const designReport = useStore((s) => s.designReport.data);
  const staleByRun = useMemo(
    () => (designReport ? staleReasonsByRun(designReport) : new Map<string, string>()),
    [designReport]
  );
  const sid = currentSession?.id ?? null;
  const { unreadRunIds, clearUnread } = useSessionUi(sid);

  // Run id whose user-gesture Refresh is in flight (one at a time).
  const [refreshing, setRefreshing] = useState<string | null>(null);

  const refreshRun = async (runId: string) => {
    if (!sid || refreshing) return;
    setRefreshing(runId);
    try {
      await refreshRunStatus(sid, runId);
    } catch {
      // Best-effort gesture — the row keeps its last-known status.
    } finally {
      setRefreshing(null);
    }
  };

  const groups = useMemo(() => {
    const filtered = kind === "all" ? runs : runs.filter((r) => r.kind === kind);
    return groupRuns(filtered);
  }, [runs, kind]);

  const openKey = (r: RunSummary, key: string) => {
    if (!sid) return;
    openArtifact(sid, key);
    clearUnread(r.id);
  };

  const glyphClass =
    "rounded p-0.5 text-muted-foreground outline-none hover:bg-surface-3 hover:text-foreground focus-visible:ring-1 focus-visible:ring-primary/60";

  const renderRow = (r: RunSummary, isChild: boolean) => {
    const unread = unreadRunIds.includes(r.id);
    const reason = failureReason(r);
    const liveStage =
      r.kind === "synth" && r.status === "running" && r.id === synthJob?.runId
        ? synthJob.status === "queued" ? "queued" : synthJob.currentStage ?? null
        : null;
    const live = !isTerminal(r.status);
    const fact = runFact(r, liveStage);
    return (
      <div
        key={r.id}
        role="button"
        tabIndex={0}
        onClick={() => openKey(r, primaryArtifactKey(r))}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openKey(r, primaryArtifactKey(r));
          }
        }}
        aria-label={`Open run ${r.id}`}
        title={[r.id, r.top, fact, reason?.title ?? reason?.text, r.createdAt && `created ${relativeTime(r.createdAt)}`]
          .filter(Boolean)
          .join("\n")}
        className={cn(
          GRID,
          "group h-6 cursor-pointer outline-none hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-primary/60"
        )}
        data-run-id={r.id}
        data-run-kind={r.kind}
      >
        {/* Run: dot · id */}
        <span className={cn("flex min-w-0 items-center gap-1.5", isChild && "pl-3")}>
          {isChild ? <CornerDownRight className="h-3 w-3 shrink-0 text-muted-foreground" /> : null}
          <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", statusDotClass(r.cancelled ? undefined : r.status))} />
          <span className="truncate font-mono text-[11px]">{r.id}</span>
          {unread ? (
            <span title="new" className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary animate-pulse-subtle" />
          ) : null}
        </span>

        {/* The one fact */}
        <span className="flex min-w-0 items-center gap-1 text-[11px] text-muted-foreground">
          {r.kind === "synth" && r.status !== "running" ? <SlackPill ppa={r.ppa} /> : null}
          <span className={cn("shrink-0", r.status === "failed" && !r.cancelled && "text-status-fail")}>{fact}</span>
          {reason ? (
            <span className="min-w-0 truncate text-[10px]" title={reason.title} data-testid={`run-reason-${r.id}`}>
              {reason.text}
            </span>
          ) : null}
          {staleByRun.has(r.id) ? <RunStaleChip reason={staleByRun.get(r.id) ?? ""} /> : null}
          {live && r.createdAt ? (
            <span className="shrink-0 text-[10px]">· started {relativeTime(r.createdAt)}</span>
          ) : null}
          {live ? (
            <button
              type="button"
              title="Refresh run status (logged as a UI event)"
              aria-label={`Refresh status of ${r.id}`}
              data-testid={`run-refresh-${r.id}`}
              disabled={refreshing === r.id}
              onClick={(e) => {
                e.stopPropagation();
                void refreshRun(r.id);
              }}
              className={cn(glyphClass, "shrink-0 disabled:opacity-50")}
            >
              <RefreshCw className={cn("h-3 w-3", refreshing === r.id && "animate-spin")} />
            </button>
          ) : null}
        </span>

        {/* Age — swapped for the artifact glyphs + pin on hover/focus. */}
        <span className="relative flex items-center justify-end">
          <span
            className={cn(
              "text-[10px] text-muted-foreground group-hover:invisible group-focus-within:invisible",
              r.pinned && "hidden"
            )}
          >
            {shortAge(r.createdAt)}
          </span>
          <span
            className={cn(
              "flex items-center gap-0.5",
              r.pinned ? "" : "absolute right-0 hidden group-hover:flex group-focus-within:flex"
            )}
          >
            <button
              type="button"
              title="Open report"
              aria-label={`Open report of ${r.id}`}
              onClick={(e) => {
                e.stopPropagation();
                openKey(r, `report:${r.id}`);
              }}
              className={glyphClass}
            >
              <BarChart3 className="h-3 w-3" />
            </button>
            {r.kind === "sim" ? (
              <ArtifactGlyph
                label="waveform"
                runId={r.id}
                unavailable={waveformUnavailable(r)}
                onOpen={() => openKey(r, `wave:${r.id}`)}
              >
                <Activity className="h-3 w-3" />
              </ArtifactGlyph>
            ) : (
              <ArtifactGlyph
                label="layout"
                runId={r.id}
                unavailable={layoutUnavailable(r)}
                onOpen={() => openKey(r, `layout:${r.id}`)}
              >
                <Layers className="h-3 w-3" />
              </ArtifactGlyph>
            )}
            <button
              type="button"
              title={r.pinned ? "Unpin" : "Pin (protect from prune)"}
              aria-label={r.pinned ? `Unpin ${r.id}` : `Pin ${r.id}`}
              aria-pressed={r.pinned}
              onClick={(e) => {
                e.stopPropagation();
                void pinRun(r.id, !r.pinned);
              }}
              className={cn(glyphClass, r.pinned && "text-primary")}
            >
              <Pin className={cn("h-3 w-3", r.pinned && "fill-current")} />
            </button>
          </span>
        </span>
      </div>
    );
  };

  if (runsLoading && runs.length === 0) {
    return (
      <div aria-hidden="true" className="py-1">
        {Array.from({ length: 3 }).map((_, i) => (
          <div key={i} className={cn(GRID, "h-6")}>
            <span className="flex items-center gap-1.5">
              <Skeleton className="h-1.5 w-1.5 rounded-full" />
              <Skeleton className="h-3 w-16" />
            </span>
            <Skeleton className="h-3 w-20" />
            <Skeleton className="h-3 w-6" />
          </div>
        ))}
      </div>
    );
  }
  if (runs.length === 0) {
    return (
      <div className="px-3 py-4 text-[11px] text-muted-foreground">
        No runs yet — Lint ⌥L, Simulate ⌥S or Synthesize ⌥Y.
      </div>
    );
  }
  if (groups.length === 0) {
    return <div className="px-3 py-4 text-[11px] text-muted-foreground">No {kind} runs.</div>;
  }
  return (
    <div className="py-0.5">
      {groups.map((g) => (
        <div key={g.root.id}>
          {renderRow(g.root, false)}
          {g.children.map((c) => renderRow(c, true))}
        </div>
      ))}
    </div>
  );
}

/**
 * The left column's Runs section: a collapsible "Runs N" header carrying the
 * running pill, the kind filter, Compare and Refresh, over the RunsPane list
 * (omitted when collapsed). Collapsed state is per session
 * (workbenchUiStore.runsCollapsed); every "go to runs" gesture calls
 * revealRuns().
 */
export function RunsSection() {
  const sid = useStore((s) => s.currentSession?.id ?? null);
  const runs = useStore((s) => s.runs);
  const loadRuns = useStore((s) => s.loadRuns);
  const { runsCollapsed, setRunsCollapsed } = useSessionUi(sid);
  const [kind, setKind] = useState<KindFilter>("all");
  const [compareOpen, setCompareOpen] = useState(false);
  // Filter + Compare are per-session view state: a session switch resets
  // them (run ids collide across sessions). Adjusted during render — React's
  // "state from a changed prop" pattern — so the new session never paints
  // one frame with the old filter.
  const [stateSid, setStateSid] = useState(sid);
  if (stateSid !== sid) {
    setStateSid(sid);
    setKind("all");
    setCompareOpen(false);
  }

  const anyRunning = runs.some((r) => !isTerminal(r.status));
  const comparableCount = runs.filter((r) => r.kind === "synth" && r.ppa).length;
  const iconBtn =
    "rounded p-1 text-muted-foreground outline-none hover:bg-surface-2 hover:text-foreground focus-visible:ring-1 focus-visible:ring-primary/60 disabled:cursor-not-allowed disabled:opacity-40";

  return (
    <div
      className={cn("flex min-h-0 flex-col border-t border-border", runsCollapsed ? "shrink-0" : "h-full")}
      data-testid="runs-section"
    >
      <div className="flex h-8 shrink-0 items-center gap-1 px-1">
        <button
          type="button"
          onClick={() => setRunsCollapsed(!runsCollapsed)}
          aria-expanded={!runsCollapsed}
          aria-label={runsCollapsed ? "Expand runs" : "Collapse runs"}
          className="flex h-6 items-center gap-1 rounded px-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground outline-none hover:text-foreground focus-visible:ring-1 focus-visible:ring-primary/60"
        >
          {runsCollapsed ? <ChevronRight className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
          Runs
          <span className="font-normal normal-case tracking-normal" data-testid="runs-count">
            {runs.length}
          </span>
        </button>
        {anyRunning ? (
          <span className="flex items-center gap-1 rounded-full bg-status-running/10 px-1.5 py-px text-[10px] text-status-running animate-pulse-subtle">
            <span className="h-1.5 w-1.5 rounded-full bg-status-running" />
            running
          </span>
        ) : null}
        <div className="ml-auto flex items-center gap-0.5">
          {!runsCollapsed ? (
            <button
              type="button"
              title="Show: all runs → sim only → synth only"
              aria-label={`Run filter: ${kind}`}
              data-testid="runs-kind-filter"
              onClick={() => setKind(NEXT_KIND[kind])}
              className={cn(
                "h-6 rounded px-1 text-[10px] outline-none hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-primary/60",
                kind === "all" ? "text-muted-foreground" : "text-primary"
              )}
            >
              {kind}
            </button>
          ) : null}
          <button
            type="button"
            title={comparableCount >= 2 ? "Compare two synth runs" : "Compare needs two synth runs with PPA"}
            aria-label="Compare runs"
            disabled={comparableCount < 2}
            onClick={() => setCompareOpen(true)}
            className={iconBtn}
          >
            <GitCompare className="h-3 w-3" />
          </button>
          <button
            type="button"
            title="Refresh runs"
            aria-label="Refresh runs"
            onClick={() => void loadRuns()}
            className={iconBtn}
          >
            <RefreshCw className="h-3 w-3" />
          </button>
        </div>
      </div>
      {!runsCollapsed ? (
        <div className="min-h-0 flex-1 overflow-y-auto thin-scrollbar">
          <RunsPane kind={kind} />
        </div>
      ) : null}
      <CompareDialog open={compareOpen} onOpenChange={setCompareOpen} />
    </div>
  );
}
