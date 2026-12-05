"use client";

import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { cn } from "@/lib/utils";
import { openArtifact } from "@/lib/openArtifact";
import { useStore } from "@/lib/store";
import type { ReportMetric } from "@/types";
import {
  agoFromMs,
  deltaClass,
  formatDelta,
  formatNumber,
  freshnessMeta,
  verdictMeta,
} from "./format";

/** Re-render every `ms` so "checked 4m ago" stays true. A client clock that
 *  relabels; it never fetches anything (invariant 6). */
export function useNow(ms = 30_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

export const SECTION =
  "mb-1.5 mt-5 flex items-baseline gap-2 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/80";

export function SectionTitle({ children, aside }: { children: React.ReactNode; aside?: React.ReactNode }) {
  return (
    <h3 className={SECTION}>
      <span>{children}</span>
      {aside ? <span className="font-normal normal-case tracking-normal text-muted-foreground/70">{aside}</span> : null}
    </h3>
  );
}

/** ✓ ✗ ! – : the verdict mark. `none` carries an accessible "no verdict". */
export function VerdictMark({ verdict }: { verdict: string }) {
  const m = verdictMeta(verdict);
  return (
    <span
      className={cn("inline-block w-3 shrink-0 text-center font-mono", m.className)}
      aria-label={m.label}
      title={m.label}
      data-verdict={verdict}
    >
      {m.mark}
    </span>
  );
}

/** current / stale / unverified, with the backend's reason beside it. */
export function FreshnessChip({ freshness, reason }: { freshness: string; reason?: string | null }) {
  const m = freshnessMeta(freshness);
  return (
    <span className="inline-flex min-w-0 items-baseline gap-1" data-freshness={freshness}>
      <span
        className={cn("shrink-0 rounded border px-1 text-[10px] leading-4", m.className)}
        title={m.hint}
      >
        {m.label}
      </span>
      {reason ? <span className="min-w-0 break-words text-[11px] text-muted-foreground">{reason}</span> : null}
    </span>
  );
}

/** A run/record id as a link to its run report. */
export function RecordLink({ id, className }: { id: string; className?: string }) {
  const sid = useStore((s) => s.currentSession?.id ?? null);
  return (
    <button
      type="button"
      onClick={() => openArtifact(sid, `report:${id}`)}
      className={cn(
        "font-mono text-[11px] text-primary outline-none hover:underline focus-visible:ring-1 focus-visible:ring-primary/60",
        className
      )}
      title={`Open the report of ${id}`}
    >
      {id}
    </button>
  );
}

export function RefreshButton({
  onClick,
  busy,
  fetchedAt,
}: {
  onClick: () => void;
  busy: boolean;
  fetchedAt: number | null;
}) {
  const now = useNow();
  return (
    <div className="flex shrink-0 items-center gap-2">
      {fetchedAt != null ? (
        <span className="text-[10px] text-muted-foreground" data-testid="report-checked-ago">
          checked {agoFromMs(fetchedAt, now)}
        </span>
      ) : null}
      <button
        type="button"
        onClick={onClick}
        disabled={busy}
        className="inline-flex h-6 items-center gap-1 rounded border border-border px-2 text-[11px] text-foreground outline-none hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-primary/60 disabled:opacity-60"
      >
        <RefreshCw className={cn("h-3 w-3", busy && "animate-spin")} aria-hidden />
        Refresh
      </button>
    </div>
  );
}

/** Metric cards: value + unit, then the delta vs baseline or the qualifier. */
export function MetricCards({ items }: { items: ReportMetric[] }) {
  return (
    <div className="grid grid-cols-[repeat(auto-fill,minmax(140px,1fr))] gap-2" data-testid="report-metrics">
      {items.map((m) => {
        const delta = formatDelta(m);
        return (
          <div key={m.id} className="rounded-md border border-border bg-surface-1 px-3 py-2" title={m.source ?? undefined}>
            <div className="text-[10px] uppercase tracking-wide text-muted-foreground">{m.label}</div>
            <div className="mt-0.5 font-mono text-base font-semibold text-foreground">
              {formatNumber(m.value)}
              {m.unit ? <span className="ml-1 text-[11px] font-normal text-muted-foreground">{m.unit}</span> : null}
            </div>
            {delta ? <div className={cn("font-mono text-[11px]", deltaClass(m))}>{delta}</div> : null}
            {m.qualifier ? (
              <div className="mt-0.5 text-[10px] leading-snug text-muted-foreground">{m.qualifier}</div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
