import type { ArtifactKey } from "@/lib/artifactKeys";
import { artifactKeyForFile, runIdFromPath } from "@/lib/openArtifact";
import type { Freshness, ReportArtifactRef, ReportMetric, Verdict } from "@/types";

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

/** "−3.1%" (or the absolute delta when there is no percentage). */
export function formatDelta(m: ReportMetric): string | null {
  if (m.delta == null) return null;
  if (m.delta === 0) return "no change";
  const sign = m.delta > 0 ? "+" : "−";
  if (m.delta_pct != null && Number.isFinite(m.delta_pct)) {
    return `${sign}${Math.abs(m.delta_pct).toFixed(1)}%`;
  }
  return `${sign}${formatNumber(Math.abs(m.delta))}${m.unit ? ` ${m.unit}` : ""}`;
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
