"use client";

import { Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { statusTextClass } from "@/components/workbench/runStatus";
import type { DesignReport, RecordBrief } from "@/types";
import { ago, clock, formatNumber, verdictMeta } from "./format";
import {
  FreshnessChip,
  MetricCards,
  RecordLink,
  RefreshButton,
  SectionTitle,
  useNow,
  VerdictMark,
} from "./ReportBits";

// The design report (mockup A, Measured half): one row per check, each naming
// the run behind it and whether that run still describes today's files.
// Deliberately NO overall verdict, score or status dot (invariant 4): a
// session has many runs, and a roll-up of them would be a claim nobody made.

const ROW = "grid grid-cols-[14px_minmax(90px,0.9fr)_minmax(0,2.2fr)_minmax(90px,0.9fr)_minmax(110px,1.3fr)] items-baseline gap-x-3 py-1.5";

export function recordStatusClass(status: string): string {
  if (status === "error") return "text-status-fail";
  return statusTextClass(status as "passed" | "failed" | "running");
}

function RecordRow({ r, now }: { r: RecordBrief; now: number }) {
  return (
    <li className="flex items-baseline gap-2 py-0.5 text-xs">
      <RecordLink id={r.id} />
      <span className={cn("text-[11px]", recordStatusClass(r.status))}>{r.status}</span>
      <span className="truncate text-[11px] text-muted-foreground">
        {r.tool}
        {r.plugin ? ` · plugin ${r.plugin}` : ""}
        {r.note ? ` · ${r.note}` : ""}
      </span>
      <span className="ml-auto shrink-0 text-[10px] text-muted-foreground" title={clock(r.finished_at)}>
        {ago(r.finished_at, now)}
      </span>
    </li>
  );
}

export function DesignReportView({
  report,
  onRefresh,
  busy,
  fetchedAt,
  error,
}: {
  report: DesignReport;
  onRefresh: () => void;
  busy: boolean;
  fetchedAt: number | null;
  error: string | null;
}) {
  const now = useNow();
  const { design } = report;
  const empty = report.record_count === 0 && report.in_flight.length === 0;

  return (
    <div className="h-full overflow-y-auto thin-scrollbar" data-testid="design-report">
      <div className="mx-auto max-w-5xl px-5 py-4">
        {/* Header: what design this is about — never a verdict about it. */}
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
              <span className="font-mono text-base font-semibold text-foreground">
                {design.top ?? "no top set"}
              </span>
              <span className="text-xs text-muted-foreground">
                {[
                  design.platform,
                  design.files_changed_at ? `design files changed ${ago(design.files_changed_at, now)}` : null,
                  `${design.file_count} design file${design.file_count === 1 ? "" : "s"}`,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            </div>
            <p className="mt-0.5 text-[11px] text-muted-foreground/80">
              Measured · recorded by tools, computed when you open or refresh this view
            </p>
          </div>
          <RefreshButton onClick={onRefresh} busy={busy} fetchedAt={fetchedAt} />
        </div>

        {error ? (
          <p className="mt-3 rounded border border-status-fail/30 bg-status-fail/5 px-2 py-1 text-[11px] text-status-fail">
            Couldn&apos;t refresh ({error}). Showing the report as last read.
          </p>
        ) : null}

        {report.in_flight.length > 0 ? (
          <>
            <SectionTitle aside="no verdict until they finish">In flight</SectionTitle>
            <ul data-testid="report-in-flight">
              {report.in_flight.map((r) => (
                <li key={r.id} className="flex items-baseline gap-2 py-0.5 text-xs">
                  <Loader2 className="h-3 w-3 shrink-0 animate-spin self-center text-status-running" aria-hidden />
                  <RecordLink id={r.id} />
                  <span className="text-[11px] text-muted-foreground">{r.tool}</span>
                </li>
              ))}
            </ul>
          </>
        ) : null}

        {empty ? (
          <div className="mt-6 rounded-md border border-dashed border-border px-4 py-6 text-center" data-testid="report-empty">
            <p className="text-sm font-medium text-foreground">No runs yet</p>
            <p className="mt-1 text-xs text-muted-foreground">
              Lint, simulate or synthesize, and each check appears here with the run that produced it.
            </p>
          </div>
        ) : null}

        <SectionTitle>Checks</SectionTitle>
        <div className="divide-y divide-border/60" data-testid="report-checks">
          {report.checks.map((c) => {
            const v = verdictMeta(c.verdict);
            return (
              <div
                key={`${c.id}:${c.subject ?? ""}`}
                className={cn("text-xs", c.freshness === "stale" && "opacity-70")}
                data-testid={`report-check-${c.id}`}
              >
                <div className={ROW}>
                  <VerdictMark verdict={c.verdict} />
                  <span className="min-w-0 text-foreground">
                    {c.label}
                    {c.subject ? <span className="ml-1 font-mono text-[11px] text-muted-foreground">{c.subject}</span> : null}
                  </span>
                  <span className="min-w-0 break-words text-muted-foreground">
                    {c.verdict === "none" ? `${v.label}${c.detail ? `: ${c.detail}` : ""}` : c.detail}
                    {c.source ? <span className="text-muted-foreground/60"> · {c.source}</span> : null}
                  </span>
                  <span className="flex min-w-0 items-baseline gap-1.5">
                    <RecordLink id={c.run_id} />
                    <span className="text-[10px] text-muted-foreground" title={clock(c.finished_at)}>
                      {ago(c.finished_at, now)}
                    </span>
                  </span>
                  <FreshnessChip freshness={c.freshness} reason={c.freshness_reason} />
                </div>
                {c.newer.length > 0 ? (
                  <ul className="mb-1.5 ml-[26px] space-y-0.5" data-testid="report-newer">
                    {c.newer.map((n) => (
                      <li key={n} className="text-[11px] text-muted-foreground">
                        newer run exists · {n}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            );
          })}
          {report.not_run.map((c) => (
            <div key={`not-run:${c.id}`} className={cn(ROW, "text-xs text-muted-foreground")} data-testid={`report-notrun-${c.id}`}>
              <span className="inline-block w-3 text-center font-mono" aria-label="not run">○</span>
              <span>{c.label}</span>
              <span>not run</span>
            </div>
          ))}
        </div>

        {report.spec.length > 0 ? (
          <>
            <SectionTitle>Spec vs measured</SectionTitle>
            <div className="divide-y divide-border/60">
              {report.spec.map((s) => (
                <div key={s.id} className={cn(ROW, "text-xs", s.freshness === "stale" && "opacity-70")}>
                  <VerdictMark verdict={s.verdict} />
                  <span className="text-foreground">{s.label}</span>
                  <span className="text-muted-foreground">
                    target <span className="font-mono">{formatNumber(s.target)} {s.unit}</span> · {s.derived ? "derived" : "achieved"}{" "}
                    <span className="font-mono">{formatNumber(s.measured)} {s.unit}</span>
                    {s.derived ? " (target − slack)" : ""}
                    {s.qualifier ? <span className="text-muted-foreground/70"> · {s.qualifier}</span> : null}
                  </span>
                  <span><RecordLink id={s.run_id} /></span>
                  <FreshnessChip freshness={s.freshness} />
                </div>
              ))}
            </div>
          </>
        ) : null}

        {report.metrics && report.metrics.items.length > 0 ? (
          <>
            <SectionTitle
              aside={
                <span className="inline-flex flex-wrap items-baseline gap-1">
                  <RecordLink id={report.metrics.run_id} />
                  {report.metrics.baseline_run_id ? (
                    <>
                      against <RecordLink id={report.metrics.baseline_run_id} />
                    </>
                  ) : (
                    "· no baseline run to compare"
                  )}
                  <FreshnessChip freshness={report.metrics.freshness} reason={report.metrics.freshness_reason} />
                </span>
              }
            >
              Metrics
            </SectionTitle>
            <MetricCards items={report.metrics.items} />
          </>
        ) : null}

        {report.records.length > 0 ? (
          <>
            <SectionTitle
              aside={
                report.record_count > report.records.length
                  ? `newest ${report.records.length} of ${report.record_count}`
                  : `${report.record_count}`
              }
            >
              Runs and records
            </SectionTitle>
            <ul data-testid="report-records">
              {report.records.map((r) => (
                <RecordRow key={r.id} r={r} now={now} />
              ))}
            </ul>
          </>
        ) : null}

        <p className="mt-5 text-[11px] text-muted-foreground/70">
          Stale rows keep their verdict but are dimmed: the result is real, it describes older inputs.
        </p>
      </div>
    </div>
  );
}
