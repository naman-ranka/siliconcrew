"use client";

import { useEffect, useMemo, useState } from "react";
import {
  Activity,
  ArrowRight,
  BarChart3,
  CircuitBoard,
  Code2,
  FileText,
  Image as ImageIcon,
  Layers,
  MonitorPlay,
  Table2,
  Type,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { useStore } from "@/lib/store";
import { useElapsedSeconds } from "@/lib/useElapsed";
import { parseArtifactKey } from "@/lib/artifactKeys";
import { openArtifact } from "@/lib/openArtifact";
import { RUN_ID_RE, artifactKeyForToolCall } from "@/lib/toolArtifacts";
import { artifactAvailability } from "@/lib/runArtifacts";
import { isFailureStatus } from "@/lib/resultStatus";
import { ToolCallLine } from "@/components/workbench/ToolCallLine";
import type { ArtifactKind, RunReport, ToolCall, ToolResult } from "@/types";
import { verdictMeta } from "@/components/workbench/report/format";

interface ToolCallCardProps {
  toolCall: ToolCall;
  result?: ToolResult;
  isRunning?: boolean;
}

const KIND_ICON: Record<ArtifactKind, React.ComponentType<{ className?: string }>> = {
  code: Code2,
  spec: FileText,
  wave: Activity,
  wavefile: Activity,
  report: BarChart3,
  layout: Layers,
  schematic: CircuitBoard,
  image: ImageIcon,
  data: Table2,
  text: Type,
  interactive: MonitorPlay,
};

const KIND_OPEN_LABEL: Record<ArtifactKind, string> = {
  code: "file",
  spec: "spec",
  wave: "waveform",
  wavefile: "waveform",
  report: "report",
  layout: "layout",
  schematic: "schematic",
  image: "image",
  data: "data",
  text: "text",
  interactive: "interactive sim",
};

/** "Open <kind> →" — a tool call whose result maps to an artifact gets a
 *  one-click route into the SINGLE open-artifact model: it opens (or
 *  focuses) a center tab. */
export function OpenArtifactButton({ artifactKey }: { artifactKey: string }) {
  const sessionId = useStore((s) => s.currentSession?.id ?? null);
  const runs = useStore((s) => s.runs);
  const parsed = parseArtifactKey(artifactKey);
  if (!parsed || !sessionId) return null;
  const Icon = KIND_ICON[parsed.kind];
  // A run whose waveform/layout is known not to exist (no VCD recorded, an
  // example bundle without binaries) gets a visibly disabled chip with the
  // reason, never a button into "No waveform" / "File not found".
  const availability = artifactAvailability(artifactKey, runs);
  if (!availability.available) {
    return (
      <span
        data-testid="tool-open-artifact-unavailable"
        title={availability.reason}
        aria-disabled="true"
        className="mt-1.5 ml-5 inline-flex h-6 cursor-not-allowed items-center gap-1.5 rounded px-2 text-[11px] text-muted-foreground/50"
      >
        <Icon className="h-3 w-3" aria-hidden />
        {availability.reason}
      </span>
    );
  }
  return (
    <button
      type="button"
      data-testid="tool-open-artifact"
      onClick={() => openArtifact(sessionId, artifactKey)}
      className="mt-1.5 ml-5 inline-flex h-6 items-center gap-1.5 rounded bg-surface-2 px-2 text-[11px] text-foreground/80 transition-colors hover:bg-surface-3"
    >
      <Icon className="h-3 w-3 text-primary" aria-hidden />
      Open {KIND_OPEN_LABEL[parsed.kind]}
      <ArrowRight className="h-3 w-3 text-muted-foreground/50" aria-hidden />
    </button>
  );
}

/** The record a finished call left (report/wave/layout keys name a run). */
function recordIdOf(key: string | null): string | null {
  if (!key) return null;
  const p = parseArtifactKey(key);
  if (!p || !p.ref) return null;
  return p.kind === "report" || p.kind === "wave" || p.kind === "layout" ? p.ref : null;
}

/** Mockup F: the first line of the record's run report — verdict mark,
 *  check label, key detail — from the run-report cache only. The record is
 *  read lazily once, when the card is expanded; never on a timer. */
export function RecordSummaryLine({
  recordId,
  expanded,
  showOpen = true,
}: {
  recordId: string;
  expanded: boolean;
  /** false when the card's own "Open report" button already sits below. */
  showOpen?: boolean;
}) {
  const sessionId = useStore((s) => s.currentSession?.id ?? null);
  const data = useStore((s) => (s.artifactCache[`report:${recordId}`]?.data ?? null) as RunReport | null);
  const load = useStore((s) => s.loadRunReport);
  useEffect(() => {
    if (expanded && !data && sessionId) void load(recordId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [expanded, recordId, sessionId]);
  if (!data || !data.result) return null;
  const checks = data.result.checks ?? [];
  const lead = checks.find((c) => c.verdict === "fail") ?? checks.find((c) => c.verdict === "warn") ?? checks[0];
  if (!lead) return null;
  const v = verdictMeta(lead.verdict);
  const detail = lead.verdict === "none" ? `${v.label}${lead.detail ? `: ${lead.detail}` : ""}` : lead.detail;
  return (
    <div className="ml-5 mt-1 flex min-w-0 items-baseline gap-1.5 text-[11px]" data-testid="tool-record-summary">
      <span className={cn("shrink-0 font-mono", v.className)} aria-label={v.label} data-verdict={lead.verdict}>
        {v.mark}
      </span>
      <span className="shrink-0 text-foreground/80">{lead.label}</span>
      {detail ? <span className="min-w-0 truncate text-muted-foreground" title={detail}>{detail}</span> : null}
      {checks.length > 1 ? (
        <span className="shrink-0 text-muted-foreground/60">+{checks.length - 1} more</span>
      ) : null}
      {sessionId && showOpen ? (
        <button
          type="button"
          onClick={() => openArtifact(sessionId, `report:${recordId}`)}
          className="ml-auto shrink-0 text-primary hover:underline"
        >
          Open report
        </button>
      ) : null}
    </div>
  );
}

/** The run a finished call names: the run its artifact key points at. */
function runIdOf(key: string | null): string | null {
  const ref = recordIdOf(key);
  return ref && RUN_ID_RE.exec(ref)?.[0] === ref ? ref : null;
}

/** A streamed chat tool call, rendered as the shared ToolCallLine so the
 *  agent panel and the Activity dock read the same. The chat keeps its own
 *  source (the streamed call + its full reply); only the row is shared. */
export function ToolCallCard({ toolCall, result, isRunning }: ToolCallCardProps) {
  const [isExpanded, setIsExpanded] = useState(false);

  // Live elapsed while the tool runs, frozen once it returns — so a 60s synth
  // reads differently from a 0.2s lint. Times only from mount, so a reopened
  // (already-complete) card shows no bogus duration. (Shared clock — W5/A21.)
  const elapsed = useElapsedSeconds(!result);

  // Artifact routing (S5): only a FINISHED call maps — the result often
  // carries the run id, and "Open" mid-run would open a half-truth.
  const openKey = useMemo(
    () =>
      result ? artifactKeyForToolCall(toolCall.name, toolCall.args, result.content) : null,
    [toolCall, result]
  );
  const runId = runIdOf(openKey);
  const recordId = runId ? null : recordIdOf(openKey);
  // No result and no longer streaming: the call was cut off (stopped turn,
  // dropped socket). Say so; don't call it running or done.
  const status = result
    ? isFailureStatus(result.status)
      ? "error"
      : "ok"
    : isRunning
      ? "running"
      : "unknown";

  return (
    <ToolCallLine
      tool={toolCall.name}
      args={toolCall.args ?? {}}
      status={status}
      actor="agent"
      durationMs={elapsed > 0 ? elapsed * 1000 : null}
      runId={runId}
      recordId={recordId}
      output={result ? result.content : undefined}
      artifactKey={openKey}
      expanded={isExpanded}
      onToggle={() => setIsExpanded((v) => !v)}
      details={
        recordId || runId ? (
          <RecordSummaryLine recordId={(recordId || runId)!} expanded={isExpanded} showOpen={false} />
        ) : null
      }
    />
  );
}
