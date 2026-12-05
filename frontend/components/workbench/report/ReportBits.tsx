"use client";

import { useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { cn } from "@/lib/utils";
import { openArtifact } from "@/lib/openArtifact";
import { useStore } from "@/lib/store";
import type { ReportMetric } from "@/types";
import {
  agoFromMs,
  deltaClass,
  evenColumns,
  formatDelta,
  formatQuantity,
  formatUnit,
  freshnessMeta,
  orderMetrics,
  qualifierShown,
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

/** ✓ ✗ ! – : the verdict mark. `none` carries an accessible "no verdict".
 *  `muted` (a stale row) keeps the mark and its label, drops the colour. */
export function VerdictMark({ verdict, muted = false }: { verdict: string; muted?: boolean }) {
  const m = verdictMeta(verdict);
  return (
    <span
      className={cn("inline-block w-3 shrink-0 text-center font-mono", muted ? "text-muted-foreground/70" : m.className)}
      aria-label={m.label}
      title={m.label}
      data-verdict={verdict}
    >
      {m.mark}
    </span>
  );
}

/** current / stale / unverified. The reason is the chip's tooltip; pass
 *  `showReason` to also print it beside the chip. `null` freshness (a check
 *  that never ran) renders nothing: there is nothing to be fresh about. */
export function FreshnessChip({
  freshness,
  reason,
  showReason = true,
}: {
  freshness: string | null | undefined;
  reason?: string | null;
  showReason?: boolean;
}) {
  if (freshness == null) return null;
  const m = freshnessMeta(freshness);
  const title = reason ? `${m.label}: ${reason}. ${m.hint}` : m.hint;
  return (
    <span className="inline-flex min-w-0 items-baseline gap-1" data-freshness={freshness}>
      <span className={cn("shrink-0 rounded border px-1 text-[10px] leading-4", m.className)} title={title}>
        {m.label}
      </span>
      {reason && showReason ? <span className="min-w-0 break-words text-[11px] text-muted-foreground">{reason}</span> : null}
    </span>
  );
}

/** A run/record id as a link to its run report. `truncate` keeps it on one
 *  line in a narrow column (the full id stays in the tooltip). */
export function RecordLink({ id, className, truncate = false }: { id: string; className?: string; truncate?: boolean }) {
  const sid = useStore((s) => s.currentSession?.id ?? null);
  return (
    <button
      type="button"
      onClick={() => openArtifact(sid, `report:${id}`)}
      className={cn(
        "whitespace-nowrap font-mono text-[11px] text-primary outline-none hover:underline focus-visible:ring-1 focus-visible:ring-primary/60",
        truncate && "block max-w-full truncate text-left",
        className
      )}
      title={`${id} · open its report`}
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

/** A number in mono with its unit in the text face: "10 ns", never the wide
 *  mono gap that read as "10  ns". */
export function Qty({ value, unit, id = "" }: { value: number; unit?: string | null; id?: string }) {
  const u = formatUnit(unit);
  return (
    <span className="whitespace-nowrap">
      <span className="font-mono">{formatQuantity(value, unit, id)}</span>
      {u ? <span>{"\u00a0"}{u}</span> : null}
    </span>
  );
}

/** Columns that fill every row evenly for the width we actually have. */
function useEvenColumns(n: number, minPx: number, gapPx: number) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [cols, setCols] = useState(() => evenColumns(n, n));
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const w = el.clientWidth;
      if (!w) return;
      const fit = Math.max(1, Math.floor((w + gapPx) / (minPx + gapPx)));
      setCols(evenColumns(n, fit));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [n, minPx, gapPx]);
  return { ref, cols };
}

/** Metric cards: value + unit, then the delta vs baseline and any qualifier
 *  that changes how the number reads. Key metrics first; rows always even.
 *  `sharedQualifier` is said once by the caller (e.g. the corner) and not
 *  repeated on each card. */
export function MetricCards({
  items,
  baselineRunId,
  sharedQualifier,
}: {
  items: ReportMetric[];
  baselineRunId?: string | null;
  sharedQualifier?: string | null;
}) {
  const ordered = orderMetrics(items);
  const { ref, cols } = useEvenColumns(ordered.length, 128, 8);
  return (
    <div
      ref={ref}
      className="grid gap-2"
      style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
      data-testid="report-metrics"
      data-cols={cols}
    >
      {ordered.map((m) => {
        const delta = formatDelta(m);
        const q = qualifierShown(m.qualifier);
        const shownQ = q && q !== sharedQualifier ? q : null;
        const tip = [m.source ? `from ${m.source}` : null, m.qualifier && !shownQ ? m.qualifier : null]
          .filter(Boolean)
          .join(" · ");
        const unit = formatUnit(m.unit);
        return (
          <div
            key={m.id}
            className="min-w-0 rounded-md border border-border bg-surface-1 px-3 py-2"
            title={tip || undefined}
            data-metric={m.id}
          >
            <div className="truncate text-[10px] uppercase tracking-wide text-muted-foreground">{m.label}</div>
            <div className="mt-0.5 truncate font-mono text-base font-semibold text-foreground">
              {formatQuantity(m.value, m.unit, m.id)}
              {unit ? <span className="ml-1 text-[11px] font-normal text-muted-foreground">{unit}</span> : null}
            </div>
            {delta ? (
              <div
                className={cn("truncate font-mono text-[11px]", deltaClass(m))}
                title={baselineRunId ? `change vs ${baselineRunId}` : "change vs the baseline run"}
                data-testid={`metric-delta-${m.id}`}
              >
                Δ {delta}
              </div>
            ) : null}
            {shownQ ? (
              <div className="mt-0.5 text-[10px] leading-snug text-muted-foreground" data-testid={`metric-qualifier-${m.id}`}>
                {shownQ}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

/** The one qualifier every card that has one shares (typically the timing
 *  corner), so a section header can say it once. */
export function sharedQualifierOf(items: ReportMetric[]): string | null {
  const qs = new Set(items.map((m) => qualifierShown(m.qualifier)).filter((q): q is string => !!q));
  if (qs.size !== 1) return null;
  const q = Array.from(qs)[0];
  return /clamp|limit/i.test(q) ? null : q;
}
