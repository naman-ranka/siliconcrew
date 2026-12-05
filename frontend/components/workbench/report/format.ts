import type { ArtifactKey } from "@/lib/artifactKeys";
import { artifactKeyForFile, runIdFromPath } from "@/lib/openArtifact";
import type { DesignReport, Freshness, ReportArtifactRef, ReportMetric, Verdict } from "@/types";

// Pure formatting for the report views. Every label here is a statement the
// UI makes about the design, so each one says exactly what the backend said:
// "none" is "no verdict" (never a pass), "unverified" is not "current".

/** ISO -> epoch ms, reading a naive timestamp as UTC (never local time). */
export function parseUtc(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const s = iso.trim();
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(s);
  const t = new Date(hasZone ? s : `${s}Z`).getTime();
  return Number.isNaN(t) ? null : t;
}

/** "12s ago" / "4m ago" / "3h ago" / "2d ago" from epoch ms. */
export function agoFromMs(ms: number | null, now: number = Date.now()): string {
  if (ms == null) return "";
  const s = Math.max(0, Math.floor((now - ms) / 1000));
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

export function ago(iso: string | null | undefined, now: number = Date.now()): string {
  return agoFromMs(parseUtc(iso), now);
}

/** Wall-clock "14:03" in the viewer's own zone, for tooltips beside "ago". */
export function clock(iso: string | null | undefined): string {
  const t = parseUtc(iso);
  if (t == null) return "";
  return new Date(t).toLocaleString();
}

export const VERDICT_META: Record<
  Verdict,
  { mark: string; label: string; className: string }
> = {
  pass: { mark: "✓", label: "pass", className: "text-status-pass" },
  fail: { mark: "✗", label: "fail", className: "text-status-fail" },
  warn: { mark: "!", label: "warn", className: "text-status-warn" },
  // Ran, gave no verdict. Rendered with its reason, never as a pass.
  none: { mark: "–", label: "no verdict", className: "text-muted-foreground" },
};

export function verdictMeta(v: string | null | undefined) {
  return VERDICT_META[(v as Verdict) in VERDICT_META ? (v as Verdict) : "none"];
}

export const FRESHNESS_META: Record<Freshness, { label: string; className: string; hint: string }> = {
  current: {
    label: "current",
    className: "border-status-pass/30 text-status-pass",
    hint: "Its inputs match today's files and settings.",
  },
  stale: {
    label: "stale",
    className: "border-status-warn/40 text-status-warn",
    hint: "Something it ran on has changed since. The result is real; it describes older inputs.",
  },
  unverified: {
    label: "unverified",
    className: "border-border text-muted-foreground",
    hint: "Not enough was recorded to tell whether it still matches today's files.",
  },
};

export function freshnessMeta(f: string | null | undefined) {
  // null = never ran (a skipped check): callers show no chip at all.
  return FRESHNESS_META[(f as Freshness) in FRESHNESS_META ? (f as Freshness) : "unverified"];
}

/** Compact number: integers as-is with thin grouping, others to 4 sig. digits. */
export function formatNumber(v: number): string {
  if (!Number.isFinite(v)) return String(v);
  if (Number.isInteger(v)) return v.toLocaleString("en-US");
  const abs = Math.abs(v);
  if (abs >= 1000) return v.toLocaleString("en-US", { maximumFractionDigits: 1 });
  return Number(v.toPrecision(4)).toString();
}

/** The unit as a designer writes it: um2 / um^2 → µm². */
export function formatUnit(unit: string | null | undefined): string {
  const u = (unit ?? "").trim();
  if (/^(um|µm|micron)\^?2$/i.test(u)) return "µm²";
  if (/^mm\^?2$/i.test(u)) return "mm²";
  return u;
}

const SLACK_IDS = /(^|[._])(worst_slack|wns|tns|slack|setup|hold)($|[._])/i;

/** Is this metric a slack (signed, read to the picosecond)? */
export function isSlackMetric(id: string): boolean {
  return SLACK_IDS.test(id);
}

/** A measured value at the precision a designer reads it with:
 *  area as whole µm², slack to 3 decimals (ps) with its sign, power and
 *  other floats to 3 significant figures, counts with grouping. */
export function formatQuantity(value: number, unit: string | null | undefined, id = ""): string {
  if (!Number.isFinite(value)) return String(value);
  const u = formatUnit(unit);
  if (isSlackMetric(id)) {
    if (value === 0) return "0";
    return `${value > 0 && /slack|wns|setup|hold/i.test(id) ? "+" : ""}${value.toFixed(3)}`;
  }
  if (u === "µm²" || u === "mm²") {
    const abs = Math.abs(value);
    if (abs >= 100) return Math.round(value).toLocaleString("en-US");
    return Number(value.toPrecision(3)).toLocaleString("en-US", { maximumFractionDigits: 3 });
  }
  if (Number.isInteger(value)) return value.toLocaleString("en-US");
  const abs = Math.abs(value);
  if (abs >= 1000) return Math.round(value).toLocaleString("en-US");
  return Number(value.toPrecision(3)).toString();
}

/** "2,828 µm²" / "+7.540 ns" / "171". */
export function formatValueUnit(value: number, unit: string | null | undefined, id = ""): string {
  const u = formatUnit(unit);
  return `${formatQuantity(value, unit, id)}${u ? ` ${u}` : ""}`;
}

/** Qualifiers that change how the number must be read (a clamp, a limit, a
 *  corner) are shown; bookkeeping ones ("last of 8": which sample a plugin
 *  kept) are not — they stay in the card's tooltip. */
export function qualifierShown(q: string | null | undefined): string | null {
  if (!q) return null;
  const s = q.trim();
  if (/^(first|last|min|max|mean|median|avg|average|sum)\s+of\s+\d+$/i.test(s)) return null;
  return s;
}

/** Key metrics first, in the order a designer scans them. */
const METRIC_ORDER = ["area", "cells", "worst_slack", "wns", "fmax", "power"];
export function orderMetrics<T extends { id: string }>(items: T[]): T[] {
  const rank = (id: string) => {
    const i = METRIC_ORDER.indexOf(id);
    return i === -1 ? METRIC_ORDER.length : i;
  };
  return items
    .map((m, i) => ({ m, i }))
    .sort((a, b) => rank(a.m.id) - rank(b.m.id) || a.i - b.i)
    .map(({ m }) => m);
}

/** Columns for `n` cards so every row holds the same count (±1): never a
 *  5 + 2 orphan row. `fit` = how many cards the width can hold. */
export function evenColumns(n: number, fit: number): number {
  if (n <= 0) return 1;
  const max = Math.max(1, Math.min(n, fit));
  const rows = Math.ceil(n / max);
  return Math.ceil(n / rows);
}

/** "−3.1%" (or the absolute delta when there is no percentage). */
export function formatDelta(m: ReportMetric): string | null {
  if (m.delta == null) return null;
  if (m.delta === 0) return "no change";
  const sign = m.delta > 0 ? "+" : "−";
  // A slack's change is read in ns, never as a percentage of the slack.
  if (!isSlackMetric(m.id) && m.delta_pct != null && Number.isFinite(m.delta_pct)) {
    return `${sign}${Math.abs(m.delta_pct).toFixed(1)}%`;
  }
  const mag = formatQuantity(Math.abs(m.delta), m.unit, m.id).replace(/^\+/, "");
  return `${sign}${mag}${formatUnit(m.unit) ? ` ${formatUnit(m.unit)}` : ""}`;
}

/** Tailwind class for a delta: green/red only when the metric says which way
 *  is better; otherwise neutral (a change is not a judgement by itself). */
export function deltaClass(m: ReportMetric): string {
  if (m.improved === true) return "text-status-pass";
  if (m.improved === false) return "text-status-fail";
  return "text-muted-foreground";
}

/** The tab a record's artifact opens in, or null when nothing can show it.
 *  Reuses the same file routing every surface uses (artifactKeyForFile). */
export function artifactKeyForReportArtifact(a: ReportArtifactRef): ArtifactKey | null {
  if (!a.path) return null;
  if (a.role === "run") return `report:${a.path}`;
  if (a.role === "layout") {
    const runId = runIdFromPath(a.path);
    if (runId) return `layout:${runId}`;
  }
  if (a.role === "waveform") {
    const runId = runIdFromPath(a.path);
    return runId ? `wave:${runId}` : `wavefile:${a.path}`;
  }
  return artifactKeyForFile(a.path);
}

/** "3 of 3" or "200 of 1 412" — the backend caps the list, never the count. */
export function findingsCount(shown: number, total: number): string {
  return shown === total ? `${total}` : `${shown} of ${formatNumber(total)}`;
}

export function elapsedLabel(sec: number | null | undefined): string | null {
  if (sec == null || !Number.isFinite(sec)) return null;
  if (sec < 1) return `${sec.toFixed(1)}s`;
  if (sec < 60) return `${Math.round(sec)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  if (m < 60) return `${m}m ${s}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

// --- Staleness, said once ----------------------------------------------------
// Many rows usually go stale for one reason ("spi_master.v changed"). The view
// says that reason once in a banner and keeps only the chip on each row; a row
// whose reason differs says its own inline. Every stale row has a reason: a
// row whose payload lacks one borrows the reason of the run it came from.

/** Reason each run is stale for, read from the rows that carry one. */
export function staleReasonsByRun(report: DesignReport): Map<string, string> {
  const out = new Map<string, string>();
  const take = (runId: string | undefined, f: string | null | undefined, reason: string | null | undefined) => {
    if (!runId || f !== "stale") return;
    if (reason && !out.get(runId)) out.set(runId, reason);
    else if (!out.has(runId)) out.set(runId, "");
  };
  for (const c of report.checks) take(c.run_id, c.freshness, c.freshness_reason);
  if (report.metrics) take(report.metrics.run_id, report.metrics.freshness, report.metrics.freshness_reason);
  for (const s of report.spec) take(s.run_id, s.freshness, (s as { freshness_reason?: string | null }).freshness_reason);
  return out;
}

/** The reason to show for one stale row: its own, else its run's. */
export function rowStaleReason(
  byRun: Map<string, string>,
  runId: string,
  own: string | null | undefined
): string {
  return (own && own.trim()) || byRun.get(runId) || "inputs changed since it ran";
}

/** File-level root cause per stale run (``freshness_root_reason``): a run and
 *  the STA / gate sims that inherit its staleness share one. */
export function staleRootsByRun(report: DesignReport): Map<string, string> {
  const out = new Map<string, string>();
  const take = (runId: string | undefined, f: string | null | undefined, root: string | null | undefined) => {
    if (runId && f === "stale" && root && root.trim() && !out.has(runId)) out.set(runId, root.trim());
  };
  for (const c of report.checks) take(c.run_id, c.freshness, c.freshness_root_reason);
  if (report.metrics) take(report.metrics.run_id, report.metrics.freshness, report.metrics.freshness_root_reason);
  return out;
}

/** What a stale row is grouped under in the banner: its root cause when the
 *  backend sent one (so "synth_0001 is stale (x.v changed)" on a child joins
 *  "x.v changed" on its parent), else its own reason. */
export function rowStaleKey(
  byRun: Map<string, string>,
  roots: Map<string, string>,
  runId: string,
  own: string | null | undefined,
  root?: string | null
): string {
  return (root && root.trim()) || roots.get(runId) || rowStaleReason(byRun, runId, own);
}

export interface StaleSummary {
  /** Reasons shared by two or more stale rows, with their row counts. */
  shared: { reason: string; count: number }[];
  /** Total stale rows (checks + spec + the metrics block). */
  total: number;
}

export function staleSummary(report: DesignReport): StaleSummary {
  const byRun = staleReasonsByRun(report);
  const roots = staleRootsByRun(report);
  const counts = new Map<string, number>();
  let total = 0;
  const add = (runId: string, f: string | null | undefined, own: string | null | undefined, root?: string | null) => {
    if (f !== "stale") return;
    total += 1;
    const r = rowStaleKey(byRun, roots, runId, own, root);
    counts.set(r, (counts.get(r) ?? 0) + 1);
  };
  for (const c of report.checks) add(c.run_id, c.freshness, c.freshness_reason, c.freshness_root_reason);
  for (const s of report.spec) add(s.run_id, s.freshness, (s as { freshness_reason?: string | null }).freshness_reason);
  if (report.metrics) add(report.metrics.run_id, report.metrics.freshness, report.metrics.freshness_reason, report.metrics.freshness_root_reason);
  const shared = Array.from(counts.entries())
    .filter(([, n]) => n >= 2)
    .map(([reason, count]) => ({ reason, count }))
    .sort((a, b) => b.count - a.count);
  return { shared, total };
}

/** " · iverilog" after a detail that already says "iverilog" is noise. */
export function sourceSuffix(detail: string | null | undefined, source: string | null | undefined): string | null {
  if (!source) return null;
  if (detail && detail.toLowerCase().includes(source.toLowerCase())) return null;
  return source;
}

/** Output tails this short are shown open; longer ones start collapsed. */
export const OUTPUT_OPEN_MAX_LINES = 12;
export function outputStartsOpen(tail: string | null | undefined): boolean {
  if (!tail) return false;
  return tail.replace(/\n+$/, "").split("\n").length <= OUTPUT_OPEN_MAX_LINES;
}

/** Where (if anywhere) this record shows up in the design report.
 *  `held`: labels of the rows/blocks it currently provides.
 *  `instead`: for its own checks not shown, the run whose result is shown. */
export function designReportPlacement(
  report: DesignReport | null | undefined,
  recordId: string,
  recordFinishedAt: string | null | undefined,
  checkIds: string[]
): { held: string[]; instead: { runId: string; newer: boolean }[] } | null {
  if (!report) return null;
  const held: string[] = [];
  for (const c of report.checks) if (c.run_id === recordId) held.push(c.subject ? `${c.label} (${c.subject})` : c.label);
  for (const s of report.spec) if (s.run_id === recordId) held.push(s.label);
  if (report.metrics?.run_id === recordId) held.push("Metrics");
  const mine = parseUtc(recordFinishedAt);
  const seen = new Set<string>();
  const instead: { runId: string; newer: boolean }[] = [];
  for (const c of report.checks) {
    if (!checkIds.includes(c.id) || c.run_id === recordId || seen.has(c.run_id)) continue;
    seen.add(c.run_id);
    const theirs = parseUtc(c.finished_at);
    instead.push({ runId: c.run_id, newer: mine != null && theirs != null ? theirs > mine : true });
  }
  return { held, instead };
}
