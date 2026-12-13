"use client";

import { useMemo, useState, type ReactNode } from "react";
import { Check, ChevronDown, ChevronRight, Loader2, Minus, RotateCcw, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { useStore } from "@/lib/store";
import { openArtifact } from "@/lib/openArtifact";
import { parseArtifactKey } from "@/lib/artifactKeys";
import { artifactAvailability, primaryArtifactKey } from "@/lib/runArtifacts";
import { activityNoun, activitySummary } from "@/lib/activitySummary";
import { COMMANDS, commandForTool, runCommand } from "@/lib/commands";
import { formatToolCall } from "@/lib/toolCallFormat";
import { relativeTime } from "./runStatus";
import { useAgeTick } from "@/hooks/useAgeTick";
import type { ActivityEvent, ArtifactKind } from "@/types";

// ONE row for a tool call, wherever it shows: the Activity dock (event log)
// and the agent panel's chat (streamed calls). Collapsed it is a plain
// sentence ("Simulation passed", "Wrote uart_tx.v"); expanded it shows the
// exact call, what came back, and the honest actions for it.
//
// Honesty rules carried here:
// - the verdict word comes only from activitySummary (run status / the tool's
//   own verdict line), never from the call merely returning;
// - "Run … again" re-runs the COMMAND with today's settings through the same
//   runCommand → /invoke path as ⌘K (so it is an event). Recorded args are
//   never replayed (they are compacted in the log);
// - an artifact button appears only when the artifact exists (lib/runArtifacts).

export type ToolCallStatus = ActivityEvent["status"] | "unknown";
export type ToolCallActor = ActivityEvent["source"];

export interface ToolCallLineProps {
  tool: string;
  args: Record<string, unknown>;
  status: ToolCallStatus;
  actor: ToolCallActor;
  /** Subagent role, when actor is "subagent". */
  role?: string | null;
  /** When the call happened; omitted where it isn't known (streamed chat). */
  ts?: string | null;
  durationMs?: number | null;
  runId?: string | null;
  /** Report record a run-less tool left (lint, formal, cocotb, plugins). */
  recordId?: string | null;
  /** Activity: the logged reply, cut at 500 chars. Rendered as "Summary". */
  summary?: string;
  /** Chat: the full streamed reply. Rendered as "Output" (40 lines, Show all). */
  output?: string;
  /** The artifact this call produced or touched (lib/toolArtifacts), if any. */
  artifactKey?: string | null;
  /** Extra expanded content (lint diagnostics, the record's first check). */
  details?: ReactNode;
  /** Controlled expansion (Activity keeps its own map); uncontrolled if omitted. */
  expanded?: boolean;
  onToggle?: () => void;
}

const OUTPUT_LINES = 40;
/** The backend's activity summary cap (src/api/activity.py _RESULT_SUMMARY_MAX). */
const SUMMARY_MAX = 500;

const KIND_OPEN_LABEL: Partial<Record<ArtifactKind, string>> = {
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

export function actorLabel(actor: ToolCallActor, role?: string | null): string {
  if (actor === "user") return "you";
  if (actor === "subagent") return role ? `subagent · ${role}` : "subagent";
  return actor; // agent | mcp
}

/** 890ms / 1.4s / 2m 10s */
export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const m = Math.floor(ms / 60_000);
  const s = Math.round((ms % 60_000) / 1000);
  return `${m}m ${s}s`;
}

/** The row's age, kept honest: it re-renders itself, not the whole row. */
function Age({ ts }: { ts: string }) {
  useAgeTick();
  return <>{relativeTime(ts)}</>;
}

function StatusMark({ status, failed }: { status: ToolCallStatus; failed: boolean }) {
  if (status === "running")
    return <Loader2 aria-label="running" className="h-3.5 w-3.5 shrink-0 animate-spin text-status-running" />;
  if (status === "unknown")
    return <Minus aria-label="no result" className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />;
  if (failed || status === "error")
    return <X aria-label="failed" className="h-3.5 w-3.5 shrink-0 text-status-fail" />;
  return <Check aria-label="done" className="h-3.5 w-3.5 shrink-0 text-status-pass" />;
}

const actionCls =
  "inline-flex items-center gap-1 rounded border border-border px-1.5 py-0.5 text-[10px] text-foreground outline-none hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-primary/60 disabled:cursor-not-allowed disabled:opacity-50";

export function ToolCallLine(props: ToolCallLineProps) {
  const {
    tool, args, status, actor, role, ts, durationMs, runId, recordId,
    summary, output, artifactKey, details,
  } = props;
  const sid = useStore((s) => s.currentSession?.id ?? null);
  const runs = useStore((s) => s.runs);
  const [ownOpen, setOwnOpen] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const open = props.expanded ?? ownOpen;
  const toggle = props.onToggle ?? (() => setOwnOpen((v) => !v));

  const run = runId ? runs.find((r) => r.id === runId) ?? null : null;
  const line = useMemo(() => {
    if (status === "unknown") return { text: `${activityNoun(tool)} · no result`, failed: false };
    return activitySummary(
      {
        id: "", ts: ts ?? "", source: actor, tool, args, status,
        resultSummary: summary ?? output ?? "", durationMs: durationMs ?? null,
        runId: runId ?? null, threadId: null,
      },
      run
    );
  }, [tool, args, status, actor, ts, summary, output, durationMs, runId, run]);

  const cmd = commandForTool(tool);

  // Open actions: each only when its artifact exists. De-duplicated by key.
  const opens = useMemo(() => {
    const keys: string[] = [];
    const add = (k: string | null | undefined) => {
      if (!k || keys.includes(k)) return;
      // A waveform/layout of a run the store doesn't know is a guess: skip it.
      const p = parseArtifactKey(k);
      if ((p?.kind === "wave" || p?.kind === "layout") && !runs.some((r) => r.id === p.ref)) return;
      if (!artifactAvailability(k, runs).available) return;
      keys.push(k);
    };
    add(artifactKey);
    if (runId) {
      // A waveform only for a sim run the store knows has one; the run's
      // report always exists once the run directory does.
      if (run && run.kind === "sim") add(`wave:${runId}`);
      add(`report:${runId}`);
    }
    if (recordId) add(`report:${recordId}`);
    return keys;
  }, [artifactKey, runId, run, recordId, runs]);
  // A known-missing artifact the tool points at: say why, never a dead button.
  const missing =
    artifactKey && !artifactAvailability(artifactKey, runs).available
      ? (artifactAvailability(artifactKey, runs) as { reason: string }).reason
      : null;

  const reply = output ?? summary ?? "";
  const replyLines = reply.split("\n");
  const longOutput = output !== undefined && replyLines.length > OUTPUT_LINES;
  const shownReply = longOutput && !showAll ? replyLines.slice(0, OUTPUT_LINES).join("\n") : reply;
  const failedText = line.failed || status === "error";

  return (
    <div data-testid="tool-call-line" data-tool={tool} className="text-xs">
      <div
        role="button"
        tabIndex={0}
        aria-expanded={open}
        onClick={toggle}
        onKeyDown={(ev) => {
          // Only the row's own keys: Enter/Space on the nested run chip must
          // reach the chip's native click (opening the run), not toggle here.
          if (ev.target !== ev.currentTarget) return;
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            toggle();
          }
        }}
        className="flex min-h-7 cursor-pointer items-center gap-2 px-2 outline-none hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-primary/60"
      >
        <StatusMark status={status} failed={line.failed} />
        {ts ? (
          <span className="w-14 shrink-0 font-mono text-[10px] text-muted-foreground" title={ts}>
            <Age ts={ts} />
          </span>
        ) : null}
        <span
          data-testid="tool-call-actor"
          className="max-w-[9rem] shrink-0 truncate text-[10px] text-muted-foreground"
        >
          {actorLabel(actor, role)}
        </span>
        <span
          data-testid="activity-summary"
          className={cn("min-w-0 flex-1 truncate", failedText ? "text-status-fail" : "text-foreground")}
        >
          {line.text}
        </span>
        {runId ? (
          <button
            type="button"
            onClick={(ev) => {
              ev.stopPropagation();
              if (sid) openArtifact(sid, run ? primaryArtifactKey(run) : `report:${runId}`);
            }}
            className="shrink-0 rounded border border-primary/40 bg-primary/10 px-1 font-mono text-[10px] text-primary outline-none hover:bg-primary/20 focus-visible:ring-1 focus-visible:ring-primary/60"
            title={`Open ${runId}`}
          >
            {runId}
          </button>
        ) : null}
        {durationMs != null && durationMs > 0 ? (
          <span className="shrink-0 tabular-nums text-[10px] text-muted-foreground">
            {formatDuration(durationMs)}
          </span>
        ) : null}
        {open ? (
          <ChevronDown className="h-3 w-3 shrink-0 text-muted-foreground" />
        ) : (
          <ChevronRight className="h-3 w-3 shrink-0 text-muted-foreground" />
        )}
      </div>

      {open && (
        <div data-testid="tool-call-details" className="space-y-2 px-8 pb-2 pt-1">
          <div>
            <div className="mb-0.5 text-[10px] text-muted-foreground">Call</div>
            <pre
              data-testid="tool-call-call"
              className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-surface-2 p-2 font-mono text-[11px] thin-scrollbar"
            >
              {formatToolCall(tool, args)}
            </pre>
          </div>
          {reply ? (
            <div>
              <div className="mb-0.5 text-[10px] text-muted-foreground">
                {output !== undefined ? "Output" : "Summary"}
                {output === undefined && reply.length >= SUMMARY_MAX
                  ? ` (first ${SUMMARY_MAX} characters, as kept in the activity log)`
                  : ""}
              </div>
              <pre
                data-testid={output !== undefined ? "tool-call-output" : "tool-call-summary"}
                className={cn(
                  "max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-surface-2 p-2 font-mono text-[11px] thin-scrollbar",
                  failedText ? "text-status-fail" : "text-foreground/80"
                )}
              >
                {shownReply}
              </pre>
              {longOutput ? (
                <button
                  type="button"
                  onClick={() => setShowAll((v) => !v)}
                  className="mt-0.5 text-[10px] text-primary hover:underline"
                >
                  {showAll ? "Show first 40 lines" : `Show all ${replyLines.length} lines`}
                </button>
              ) : null}
            </div>
          ) : null}
          {details}
          {opens.length || cmd || missing ? (
            <div className="flex flex-wrap items-center gap-2">
              {opens.map((k) => {
                const kind = parseArtifactKey(k)?.kind;
                return (
                  <button
                    key={k}
                    type="button"
                    data-testid="tool-call-open"
                    onClick={() => {
                      if (sid) openArtifact(sid, k);
                    }}
                    className={actionCls}
                  >
                    Open {(kind && KIND_OPEN_LABEL[kind]) || "artifact"}
                  </button>
                );
              })}
              {missing ? (
                <span
                  data-testid="tool-open-artifact-unavailable"
                  className="text-[10px] text-muted-foreground"
                >
                  {missing}
                </span>
              ) : null}
              {cmd ? (
                <button
                  type="button"
                  data-testid="tool-call-rerun"
                  disabled={status === "running"}
                  onClick={() => void runCommand(cmd)}
                  className={actionCls}
                >
                  <RotateCcw className="h-2.5 w-2.5" />
                  Run {COMMANDS[cmd].label} again (current settings)
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
