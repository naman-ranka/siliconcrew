"use client";

import { useMemo, useState } from "react";
import {
  Activity,
  BarChart3,
  CornerDownRight,
  Cpu,
  Layers,
  Pin,
  RefreshCw,
  Waves,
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

const KIND_FILTERS: { id: "all" | "sim" | "synth"; label: string }[] = [
  { id: "all", label: "All" },
  { id: "sim", label: "Sim" },
  { id: "synth", label: "Synth" },
];

// Shared column template: Run | Top | Result | Age | Artifacts | Pin
const GRID = "grid grid-cols-[minmax(0,1.4fr)_minmax(0,0.9fr)_minmax(0,1.3fr)_60px_72px_28px] items-center gap-2 px-2";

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
      return { text: `no pass marker — expected "${marker}"`, title: r.stdoutTail ?? undefined };
    }
    return null;
  }
  // synth — the failing stage rides in the status line; checkNotes is the reason.
  if (r.checkNotes) return { text: r.checkNotes, title: r.checkNotes };
  return null;
}

/**
 * The Runs table (BottomDock "Runs" tab): sim + synth in one lineage-grouped
 * table — retries indent under their root — with unread markers, artifact
 * glyphs and pinning.
 */
export function RunsPane() {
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

  const [kind, setKind] = useState<"all" | "sim" | "synth">("all");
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

  const open = (r: RunSummary) => {
    if (!sid) return;
    openArtifact(sid, primaryArtifactKey(r));
    clearUnread(r.id);
  };

  const renderRow = (r: RunSummary, isChild: boolean) => {
    const unread = unreadRunIds.includes(r.id);
    const reason = failureReason(r);
    return (
      <div
        key={r.id}
        role="button"
        tabIndex={0}
        onClick={() => open(r)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            open(r);
          }
        }}
        aria-label={`Open run ${r.id}`}
        className={cn(
          GRID,
          "h-8 cursor-pointer border-b border-border/50 outline-none hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-primary/60"
        )}
        data-run-id={r.id}
        data-run-kind={r.kind}
      >
        {/* Run */}
        <span className={cn("flex min-w-0 items-center gap-1.5", isChild && "pl-4")}>
          {isChild ? (
            <CornerDownRight className="h-3 w-3 shrink-0 text-muted-foreground" />
          ) : null}
          <span className={cn("h-2 w-2 shrink-0 rounded-full", statusDotClass(r.status))} />
          <span className="shrink-0 text-muted-foreground">
            {r.kind === "sim" ? <Waves className="h-3 w-3" /> : <Cpu className="h-3 w-3" />}
          </span>
          <span className="truncate font-mono text-xs">{r.id}</span>
          {staleByRun.has(r.id) ? <RunStaleChip reason={staleByRun.get(r.id) ?? ""} /> : null}
          {unread ? (
            <span
              title="new"
              className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary animate-pulse-subtle"
            />
          ) : null}
        </span>

        {/* Top */}
        <span className="truncate font-mono text-[11px] text-muted-foreground">
          {r.top ?? "—"}
        </span>

        {/* Result */}
        <span className="flex min-w-0 items-center gap-1.5 text-[11px]">
          <span className={cn("shrink-0", statusTextClass(r.status))}>
            {r.status}
            {r.kind === "sim" && r.status === "failed" && r.failure?.timeNs != null
              ? ` @ ${r.failure.timeNs}ns`
              : ""}
            {r.kind === "synth" && r.status === "failed" && r.currentStage
              ? ` @ ${r.currentStage}`
              : ""}
          </span>
          {reason ? (
            <span
              className="min-w-0 truncate text-[10px] text-muted-foreground"
              title={reason.title}
              data-testid={`run-reason-${r.id}`}
            >
              {reason.text}
            </span>
          ) : null}
          {r.kind === "synth" &&
          r.status === "running" &&
          r.id === synthJob?.runId &&
          synthJob.currentStage ? (
            <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
              · {synthJob.currentStage}
            </span>
          ) : null}
          {!isTerminal(r.status) ? (
            <>
              {r.createdAt ? (
                <span className="shrink-0 text-[10px] text-muted-foreground">
                  · started {relativeTime(r.createdAt)}
                </span>
              ) : null}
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
                className="shrink-0 rounded p-0.5 text-muted-foreground outline-none hover:bg-surface-3 hover:text-foreground focus-visible:ring-1 focus-visible:ring-primary/60 disabled:opacity-50"
              >
                <RefreshCw className={cn("h-3 w-3", refreshing === r.id && "animate-spin")} />
              </button>
            </>
          ) : null}
          {r.kind === "synth" && r.status === "passed" ? <SlackPill ppa={r.ppa} /> : null}
        </span>

        {/* Age */}
        <span className="text-[10px] text-muted-foreground">{relativeTime(r.createdAt)}</span>

        {/* Artifacts */}
        <span className="flex items-center justify-end gap-1">
          {r.kind === "sim" ? (
            <>
              <button
                type="button"
                title="Open report"
                aria-label={`Open report of ${r.id}`}
                onClick={(e) => {
                  e.stopPropagation();
                  if (!sid) return;
                  openArtifact(sid, `report:${r.id}`);
                  clearUnread(r.id);
                }}
                className="rounded p-0.5 text-muted-foreground outline-none hover:bg-surface-3 hover:text-foreground focus-visible:ring-1 focus-visible:ring-primary/60"
              >
                <BarChart3 className="h-3 w-3" />
              </button>
              <ArtifactGlyph
                label="waveform"
                runId={r.id}
                unavailable={waveformUnavailable(r)}
                onOpen={() => {
                  if (!sid) return;
                  openArtifact(sid, `wave:${r.id}`);
                  clearUnread(r.id);
                }}
              >
                <Activity className="h-3 w-3" />
              </ArtifactGlyph>
            </>
          ) : (
            <>
              <button
                type="button"
                title="Open report"
                aria-label={`Open report of ${r.id}`}
                onClick={(e) => {
                  e.stopPropagation();
                  if (!sid) return;
                  openArtifact(sid, `report:${r.id}`);
                  clearUnread(r.id);
                }}
                className="rounded p-0.5 text-muted-foreground outline-none hover:bg-surface-3 hover:text-foreground focus-visible:ring-1 focus-visible:ring-primary/60"
              >
                <BarChart3 className="h-3 w-3" />
              </button>
              <ArtifactGlyph
                label="layout"
                runId={r.id}
                unavailable={layoutUnavailable(r)}
                onOpen={() => {
                  if (!sid) return;
                  openArtifact(sid, `layout:${r.id}`);
                  clearUnread(r.id);
                }}
              >
                <Layers className="h-3 w-3" />
              </ArtifactGlyph>
            </>
          )}
        </span>

        {/* Pin */}
        <span className="flex items-center justify-end">
          <button
            type="button"
            title={r.pinned ? "Unpin" : "Pin (protect from prune)"}
            aria-label={r.pinned ? `Unpin ${r.id}` : `Pin ${r.id}`}
            aria-pressed={r.pinned}
            onClick={(e) => {
              e.stopPropagation();
              void pinRun(r.id, !r.pinned);
            }}
            className={cn(
              "rounded p-0.5 outline-none focus-visible:ring-1 focus-visible:ring-primary/60",
              r.pinned
                ? "text-primary"
                : "text-muted-foreground hover:bg-surface-3 hover:text-foreground"
            )}
          >
            <Pin className={cn("h-3 w-3", r.pinned && "fill-current")} />
          </button>
        </span>
      </div>
    );
  };

  return (
    <div className="flex flex-col">
      {/* Kind filter */}
      <div className="flex h-7 shrink-0 items-center gap-1 border-b border-border px-2">
        {KIND_FILTERS.map((f) => (
          <button
            key={f.id}
            type="button"
            onClick={() => setKind(f.id)}
            aria-pressed={kind === f.id}
            className={cn(
              "rounded-full border px-1.5 py-px text-[10px] outline-none focus-visible:ring-2 focus-visible:ring-primary/60",
              kind === f.id
                ? "border-primary/50 bg-primary/10 text-primary"
                : "border-border text-muted-foreground hover:bg-surface-2"
            )}
          >
            {f.label}
          </button>
        ))}
        <button
          type="button"
          title="Open the design report: every check with the run behind it"
          data-testid="runs-open-design-report"
          onClick={() => {
            if (sid) openArtifact(sid, "report");
          }}
          className="ml-auto flex items-center gap-1 rounded px-1 py-px text-[10px] text-muted-foreground outline-none hover:bg-surface-2 hover:text-foreground focus-visible:ring-1 focus-visible:ring-primary/60"
        >
          <BarChart3 className="h-3 w-3" aria-hidden />
          Design report
        </button>
      </div>

      {/* Table header */}
      <div
        className={cn(
          GRID,
          "h-6 shrink-0 border-b border-border text-[10px] uppercase tracking-wide text-muted-foreground"
        )}
      >
        <span>Run</span>
        <span>Top</span>
        <span>Result</span>
        <span>Age</span>
        <span className="text-right">Artifacts</span>
        <span />
      </div>

      {runsLoading && runs.length === 0 ? (
        <div aria-hidden="true">
          {Array.from({ length: 3 }).map((_, i) => (
            <div key={i} className={cn(GRID, "h-8 border-b border-border/50")}>
              <span className="flex items-center gap-1.5">
                <Skeleton className="h-2 w-2 rounded-full" />
                <Skeleton className="h-3 w-3 rounded" />
                <Skeleton className="h-3 w-20" />
              </span>
              <Skeleton className="h-3 w-14" />
              <Skeleton className="h-3 w-16" />
              <Skeleton className="h-3 w-10" />
              <Skeleton className="ml-auto h-3 w-8" />
              <span />
            </div>
          ))}
        </div>
      ) : runs.length === 0 ? (
        <div className="px-3 py-6 text-center text-xs text-muted-foreground">
          No runs yet — lint, simulate or synthesize from ⌘K.
        </div>
      ) : (
        <div>
          {groups.map((g) => (
            <div key={g.root.id}>
              {renderRow(g.root, false)}
              {g.children.map((c) => renderRow(c, true))}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
