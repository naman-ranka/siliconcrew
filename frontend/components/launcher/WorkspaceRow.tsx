"use client";

import { MoreHorizontal } from "lucide-react";
import { cn } from "@/lib/utils";
import { relativeTime } from "@/components/workbench/runStatus";
import type { Session, WorkspaceRunFacts } from "@/types";

/** Shared column template so the header and every row line up. */
export const ROW_GRID =
  "grid grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)_minmax(0,0.85fr)_minmax(0,1.15fr)_28px] items-center gap-x-4";

type Tone = "pass" | "fail" | "running" | "none";

const DOT: Record<Tone, string> = {
  pass: "bg-status-pass",
  fail: "bg-status-fail",
  // Stored status, not liveness: no pulse (the home page never polls).
  running: "bg-status-running",
  none: "border border-muted-foreground/60",
};

export interface FactCell {
  tone: Tone;
  /** Main text (e.g. "rtl passed", "+7.54 ns"). */
  text: string;
  /** Muted trailing text (e.g. "303 cells"). */
  extra?: string;
  /** Negative slack — the number reads as a failure colour. */
  negative?: boolean;
  /** Tooltip: run id + age (+ area/power for synth). */
  title?: string;
}

const fmt = (n: number, digits = 2) =>
  n.toLocaleString("en-US", { maximumFractionDigits: digits });

function age(iso: string | null): string {
  return relativeTime(iso) || "time unknown";
}

function modeWord(mode: string | null): string {
  if (!mode) return "";
  if (mode === "post_synth" || mode === "gate") return "gate";
  return mode.replace(/_/g, "-");
}

/** Last simulation, as a per-RUN fact. null facts = not loaded / unavailable. */
export function simCell(facts: WorkspaceRunFacts | undefined): FactCell | null {
  if (!facts) return null;
  const sim = facts.lastSim;
  if (!sim) return { tone: "none", text: "not run" };
  const tone: Tone =
    sim.status === "passed" ? "pass" : sim.status === "failed" ? "fail" : sim.status === "running" ? "running" : "none";
  const mode = modeWord(sim.mode);
  return {
    tone,
    text: mode ? `${mode} ${sim.status}` : sim.status,
    title: `${sim.runId} · ${age(sim.createdAt)}`,
  };
}

/** Last synthesis, as a per-RUN fact. A run past its ceiling arrives as
 * "unknown" from the server: the home page cannot reconcile it, opening the
 * workspace does. */
export function synthCell(facts: WorkspaceRunFacts | undefined): FactCell | null {
  if (!facts) return null;
  const s = facts.lastSynth;
  if (!s) return { tone: "none", text: "not run" };
  const titleBits = [`${s.runId} · ${age(s.createdAt)}`];
  if (s.areaUm2 != null) titleBits.push(`${fmt(s.areaUm2, 0)} µm²`);
  if (s.powerMw != null) titleBits.push(`${fmt(s.powerMw, 3)} mW`);
  const title = titleBits.join(" · ");
  const cells = s.cells != null ? `${fmt(s.cells, 0)} cells` : undefined;
  if (s.status === "completed") {
    if (s.worstSlackNs == null) return { tone: "pass", text: "completed", extra: cells, title };
    const neg = s.worstSlackNs < 0;
    return {
      tone: neg ? "fail" : "pass",
      text: `${neg ? "" : "+"}${s.worstSlackNs.toFixed(2)} ns`,
      extra: cells,
      negative: neg,
      title,
    };
  }
  if (s.cancelled) return { tone: "none", text: "cancelled", title };
  if (s.status === "failed") return { tone: "fail", text: "failed", title };
  if (s.status === "running" || s.status === "queued") return { tone: "running", text: s.status, title };
  return { tone: "none", text: "unknown", extra: "open to check", title };
}

function Fact({ cell, testId }: { cell: FactCell | null; testId: string }) {
  if (!cell) {
    return (
      <span data-testid={testId} className="text-muted-foreground/50" title="Not available">
        —
      </span>
    );
  }
  return (
    <span data-testid={testId} title={cell.title} className="inline-flex items-center gap-2 min-w-0">
      <span className={cn("h-1.5 w-1.5 rounded-full shrink-0", DOT[cell.tone])} />
      <span
        className={cn(
          "truncate",
          cell.tone === "none" ? "text-muted-foreground" : "text-foreground/90",
          cell.negative && "text-status-fail",
          /ns$/.test(cell.text) && "font-mono text-[12px]"
        )}
      >
        {cell.text}
      </span>
      {cell.extra && <span className="text-muted-foreground truncate">· {cell.extra}</span>}
    </span>
  );
}

export interface WorkspaceRowProps {
  session: Session;
  facts: WorkspaceRunFacts | undefined;
  selected: boolean;
  /** Group tag (Recent sort only) — null hides it. */
  groupName?: string | null;
  groupColor?: string | null;
  onOpen: () => void;
  onHover: () => void;
  onMenu: (e: React.MouseEvent) => void;
  draggable?: boolean;
  dragging?: boolean;
  onDragStart?: () => void;
  onDragEnd?: () => void;
}

/**
 * One workspace on the home table: name · design (top + clock) · last sim ·
 * last synth. Every fact is a per-RUN fact with its run id and age in the
 * tooltip; there is no workspace-level verdict (invariant 4). One click
 * opens the workspace; the chats list lives behind the row's "…" menu.
 */
export function WorkspaceRow({
  session,
  facts,
  selected,
  groupName,
  groupColor,
  onOpen,
  onHover,
  onMenu,
  draggable,
  dragging,
  onDragStart,
  onDragEnd,
}: WorkspaceRowProps) {
  const name = session.name ?? session.id;
  const design = facts?.top
    ? `${facts.top}${facts.clockNs != null ? ` · ${fmt(facts.clockNs)} ns` : ""}`
    : null;
  return (
    <div
      role="option"
      aria-selected={selected}
      id={`ws-row-${session.id}`}
      data-testid={`workspace-row-${session.id}`}
      draggable={draggable}
      onDragStart={(e) => {
        onDragStart?.();
        e.dataTransfer.effectAllowed = "move";
      }}
      onDragEnd={onDragEnd}
      onClick={onOpen}
      onMouseMove={onHover}
      onContextMenu={onMenu}
      className={cn(
        ROW_GRID,
        "group relative h-12 px-3.5 border-b border-border/60 cursor-pointer select-none text-[13px]",
        "before:absolute before:left-0 before:top-0 before:bottom-0 before:w-0.5",
        selected ? "bg-surface-1 before:bg-primary" : "hover:bg-surface-1/60",
        dragging && "opacity-40"
      )}
    >
      <div className="min-w-0 flex items-center gap-2">
        <span className="font-mono font-medium text-foreground truncate">{name}</span>
        {session.attached_root && (
          <span
            data-testid={`session-attached-${session.id}`}
            className="font-mono text-[11px] text-muted-foreground truncate min-w-0"
            title={`Attached folder: ${session.attached_root}`}
          >
            {session.attached_root}
          </span>
        )}
        {groupName && (
          <span className="ml-auto inline-flex items-center gap-1.5 text-[11px] text-muted-foreground/80 min-w-0 shrink-0">
            <span
              className="h-1.5 w-1.5 rounded-full shrink-0"
              style={groupColor ? { background: groupColor } : undefined}
            />
            <span className="truncate max-w-[120px]">{groupName}</span>
          </span>
        )}
      </div>
      <div className="min-w-0 font-mono text-[12px] text-muted-foreground truncate" data-testid={`design-${session.id}`}>
        {design ?? <span className="text-muted-foreground/50">—</span>}
      </div>
      <div className="min-w-0 truncate">
        <Fact cell={simCell(facts)} testId={`last-sim-${session.id}`} />
      </div>
      <div className="min-w-0 truncate">
        <Fact cell={synthCell(facts)} testId={`last-synth-${session.id}`} />
      </div>
      <button
        type="button"
        aria-label={`More actions for ${name}`}
        onClick={(e) => {
          e.stopPropagation();
          onMenu(e);
        }}
        className={cn(
          "h-7 w-7 grid place-items-center rounded-md text-muted-foreground hover:bg-surface-2 hover:text-foreground",
          selected ? "opacity-100" : "opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
        )}
      >
        <MoreHorizontal className="h-4 w-4" />
      </button>
    </div>
  );
}
