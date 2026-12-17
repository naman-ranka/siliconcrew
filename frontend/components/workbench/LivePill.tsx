"use client";

import { useEffect, useState } from "react";
import { Check, Cpu, Loader2, X } from "lucide-react";
import { useStore, selectActivity } from "@/lib/store";
import { useSessionUi } from "@/lib/workbenchUiStore";
import { isTerminal } from "@/lib/useWorkbenchSync";
import { cn } from "@/lib/utils";
import { relativeTime } from "./runStatus";
import { prettifyToolName } from "@/lib/commandSurface";
import { COMMANDS } from "@/lib/commands";

/**
 * The honest status indicators in the top chrome (replaces v1's stage dots):
 *   1. The latest activity event, tinted by its real status. Clicking it
 *      opens the Activity dock so the pill is always a doorway to the full
 *      story, never a dead end.
 *   2. When any run is non-terminal, a chip with its LAST-KNOWN state
 *      ("<run_id> · <stage or status> · last known") — explicitly labeled,
 *      no fake liveness: the UI never polls run status. Clicking it reveals
 *      the Runs list (where the Refresh gesture lives).
 */

// Short labels for the pill's cramped line. Deliberately NOT the catalog's
// description or a prettified name: "P&R" and "Sim" are abbreviations no
// derivation can produce. Anything without an entry gets the SAME label the
// ⌘K palette / Command Surface derive from the tool name (prettifyToolName),
// so the pill never shows a raw function name — including tools from an old
// event log that no longer exist (a forked example's `generate_report_tool`
// reads "Generate Report"). Every key here must still name a live tool
// (test/toolRegistry.coverage.test.ts).
export const TOOL_LABELS: Record<string, string> = {
  linter_tool: "Lint",
  run_simulation: "Sim",
  start_synthesis: "Synth",
  retry_pd: "P&R",
  write_file: "Write",
  edit_file: "Write",
  delete_file: "Delete",
  write_spec: "Spec",
};

export function toolLabel(tool: string): string {
  return TOOL_LABELS[tool] ?? (prettifyToolName(tool) || tool);
}

/**
 * The pill's headline: tool label plus the run it refers to. An event's runId
 * is whatever run its arguments named, which is not always a run the tool
 * produced: a post-synth (gate-level) sim names the SYNTH run whose netlist it
 * simulates, and "Sim synth_0003" reads as a mislabel. So a sim event that
 * points at a synth run says which netlist it ran on instead.
 */
export function pillHeadline(tool: string, runId?: string | null): string {
  const label = toolLabel(tool);
  if (!runId) return label;
  if (tool === "run_simulation" && runId.startsWith("synth_")) {
    return `${label} (${runId} netlist)`;
  }
  return `${label} ${runId}`;
}

// Async dispatch tools return as soon as the job is QUEUED: their "ok" means
// the run started, not that it finished. "Synth synth_0003 · done" beside the
// "synth_0003 · running" chip read as a finished synthesis (persona round 2).
// Derived from the command registry's own `async` flag, not a second list.
const DISPATCH_TOOLS = new Set(Object.values(COMMANDS).filter((c) => c.async).map((c) => c.tool));

export function okWord(tool: string): string {
  return DISPATCH_TOOLS.has(tool) ? "started" : "done";
}

export function LivePill() {
  const events = useStore(selectActivity);
  const currentSession = useStore((s) => s.currentSession);
  const runs = useStore((s) => s.runs);
  const synthJob = useStore((s) => s.synthJob);
  const { revealRuns, revealActivity } = useSessionUi(currentSession?.id);

  // Re-render on an interval so "3m ago" stays honest without any event churn.
  const [, setTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), 30_000);
    return () => clearInterval(id);
  }, []);

  const latest = events[0];
  const activeRun = runs.find((r) => !isTerminal(r.status));
  if (!latest && !activeRun) return null;

  // Non-terminal run → last-known chip. Stage from the synthJob slice when it
  // matches (fed only by Refresh/status responses), else just the row status.
  const runChip = activeRun ? (
    <button
      type="button"
      data-testid="live-pill-run"
      title="Last-known state — the UI does not poll. Refresh from the Runs panel."
      onClick={revealRuns}
      className={cn(
        "hidden md:flex h-6 shrink-0 items-center gap-1.5 rounded-full border px-2 text-[11px]",
        "border-status-running/40 text-status-running transition-colors hover:bg-surface-2",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
      )}
    >
      <Cpu className="h-3 w-3" aria-hidden />
      <span className="max-w-[220px] truncate font-mono">
        {activeRun.id} ·{" "}
        {synthJob?.runId === activeRun.id && synthJob.currentStage
          ? synthJob.currentStage
          : activeRun.status}{" "}
        · last known
      </span>
    </button>
  ) : null;

  if (!latest) return runChip;

  const tone =
    latest.status === "running"
      ? "border-status-running/40 text-status-running"
      : latest.status === "error"
      ? "border-status-fail/40 text-status-fail"
      : "border-status-pass/40 text-status-pass";

  const Icon =
    latest.status === "running" ? (
      <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
    ) : latest.status === "error" ? (
      <X className="h-3 w-3" aria-hidden />
    ) : (
      <Check className="h-3 w-3" aria-hidden />
    );

  const text = [
    pillHeadline(latest.tool, latest.runId),
    latest.status === "ok" ? okWord(latest.tool) : latest.status,
    relativeTime(latest.ts),
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <>
      {runChip}
      <button
        type="button"
        data-testid="live-pill"
        title={latest.resultSummary || undefined}
        onClick={revealActivity}
        className={cn(
          "hidden md:flex h-6 shrink-0 items-center gap-1.5 rounded-full border px-2 text-[11px]",
          "transition-colors hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60",
          tone
        )}
      >
        {Icon}
        <span className="max-w-[280px] truncate">{text}</span>
      </button>
    </>
  );
}
