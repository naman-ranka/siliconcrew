"use client";

import { useState } from "react";
import { Loader2, Plus } from "lucide-react";
import { cn } from "@/lib/utils";
import { statusTextClass } from "@/components/workbench/runStatus";
import type { DesignReport, RecordBrief, ReportNote } from "@/types";
import {
  ago,
  clock,
  qualifierShown,
  rowStaleReason,
  staleReasonsByRun,
  sourceSuffix,
  staleSummary,
  staleRootsByRun,
  rowStaleKey,
  verdictMeta,
} from "./format";
import {
  FreshnessChip,
  MetricCards,
  Qty,
  RecordLink,
  RefreshButton,
  SectionTitle,
  sharedQualifierOf,
  useNow,
  VerdictMark,
} from "./ReportBits";

import { AddNoteHere, NoteList, placeNotes, rowKey, type NoteEditing } from "./ReportNotes";
import { NoteEditor } from "./NoteEditor";

// The design report (mockup A, Measured half): one row per check, each naming
// the run behind it and whether that run still describes today's files.
// Deliberately NO overall verdict, score or status dot (invariant 4): a
// session has many runs, and a roll-up of them would be a claim nobody made.

/** One grid for every row: verdict | what (label, subject, detail; wraps) |
 *  run id (never wraps, truncates) | age | freshness chip. Fixed tracks so
 *  the columns line up from row to row at any dock width. */
export const REPORT_ROW =
  "grid grid-cols-[14px_minmax(0,1fr)_minmax(4.5rem,8.5rem)_3.75rem_4.5rem] items-baseline gap-x-3 py-1.5";

export function recordStatusClass(status: string): string {
  if (status === "error") return "text-status-fail";
  return statusTextClass(status as "passed" | "failed" | "running");
}

/** A small "stale" chip for a run the design report says is stale. */
export function RunStaleChip({ reason }: { reason: string }) {
  return (
    <span
      className="shrink-0 rounded border border-status-warn/40 px-1 text-[9px] leading-4 text-status-warn"
      title={`stale: ${reason || "its inputs changed since it ran"} (from the design report)`}
      data-testid="run-stale-chip"
    >
      stale
    </span>
  );
}

function RecordRow({
  r,
  now,
  staleReason,
  children,
}: {
  r: RecordBrief;
  now: number;
  staleReason: string | undefined;
  children?: React.ReactNode;
}) {
  return (
    <li className="py-0.5 text-xs" data-testid={`report-record-${r.id}`}>
     <div className="flex items-baseline gap-2">
      <RecordLink id={r.id} />
      <span className={cn("text-[11px]", recordStatusClass(r.status))}>{r.status}</span>
      {staleReason !== undefined ? <RunStaleChip reason={staleReason} /> : null}
      <span className="min-w-0 truncate text-[11px] text-muted-foreground">
        {r.tool}
        {r.plugin ? ` · plugin ${r.plugin}` : ""}
        {r.note ? ` · ${r.note}` : ""}
      </span>
      <span className="ml-auto shrink-0 whitespace-nowrap text-[10px] text-muted-foreground" title={clock(r.finished_at)}>
        {ago(r.finished_at, now)}
      </span>
     </div>
      {children ? <div className="mb-1 ml-4 mt-1">{children}</div> : null}
    </li>
  );
}

/** "spi_master.v changed" → "… changed after they ran". */
function bannerReason(reason: string): string {
  return /\bchanged$/.test(reason) ? `${reason} after they ran` : reason;
}

function Age({ iso, now }: { iso: string | null | undefined; now: number }) {
  return (
    <span className="whitespace-nowrap text-[10px] text-muted-foreground" title={clock(iso)}>
      {ago(iso, now)}
    </span>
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
  const byRun = staleReasonsByRun(report);
  const stale = staleSummary(report);
  const roots = staleRootsByRun(report);
  const sharedReasons = new Set(stale.shared.map((s) => s.reason));
  /** Inline only when the banner doesn't already say it (by root cause). */
  const inlineReason = (
    runId: string,
    f: string | null | undefined,
    own: string | null | undefined,
    root?: string | null
  ) => {
    if (f !== "stale") return null;
    const r = rowStaleReason(byRun, runId, own);
    return sharedReasons.has(rowStaleKey(byRun, roots, runId, own, root)) ? null : r;
  };
  const metricsQualifier = report.metrics ? sharedQualifierOf(report.metrics.items) : null;
  const [editing, setEditing] = useState<NoteEditing>(null);
  const notes = placeNotes(report.notes, report);
  const notesSupported = Array.isArray(report.notes);
  const editorAt = (at: string) =>
    editing?.mode === "new" && editing.at === at ? (
      <NoteEditor report={report} anchor={editing.anchor} initialKind={editing.kind} onDone={() => setEditing(null)} />
    ) : null;
  const list = (ns: ReportNote[] | undefined, compact = false) =>
    ns && ns.length > 0 ? (
      <NoteList notes={ns} now={now} report={report} editing={editing} setEditing={setEditing} compact={compact} />
    ) : null;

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
              <span className="text-xs text-muted-foreground" data-testid="report-design-meta">
                {design.platform ? <>{design.platform} · </> : null}
                <span title="RTL, include and SDC files listed in manifest.json">
                  {design.file_count} design file{design.file_count === 1 ? "" : "s"} in the manifest
                </span>
                {design.files_changed_at ? (
                  <span title={clock(design.files_changed_at)}> · last changed {ago(design.files_changed_at, now)}</span>
                ) : null}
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

        {stale.shared.length > 0 ? (
          <div
            className="mt-3 space-y-0.5 rounded border border-status-warn/30 bg-status-warn/5 px-2.5 py-1.5 text-[11px] text-foreground/90"
            data-testid="report-stale-banner"
          >
            {stale.shared.map((s) => (
              <p key={s.reason}>
                <span className="font-medium text-status-warn">{s.count} results are stale:</span>{" "}
                {bannerReason(s.reason)}. Re-run to refresh.
              </p>
            ))}
          </div>
        ) : null}

        {notes.lead.length > 0 || notes.userLead.length > 0 ? (
          <section className="mt-4 space-y-1.5" data-testid="report-lead-notes">
            {list(notes.lead)}
            {list(notes.userLead)}
          </section>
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
            const isStale = c.freshness === "stale";
            const inline = inlineReason(c.run_id, c.freshness, c.freshness_reason, c.freshness_root_reason);
            const chipReason = isStale ? rowStaleReason(byRun, c.run_id, c.freshness_reason) : c.freshness_reason;
            return (
              <div
                key={`${c.id}:${c.subject ?? ""}`}
                className="group/row text-xs"
                data-testid={`report-check-${c.id}`}
                data-stale={isStale ? "true" : undefined}
              >
                <div className={REPORT_ROW}>
                  <VerdictMark verdict={c.verdict} muted={isStale} />
                  <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-0.5">
                    <span className={cn("w-[8.5rem] shrink-0", isStale ? "text-muted-foreground" : "text-foreground")}>
                      {c.label}
                      {c.subject ? (
                        <span className="block truncate font-mono text-[11px] text-muted-foreground" title={c.subject}>
                          {c.subject}
                        </span>
                      ) : null}
                    </span>
                    <span
                      className={cn(
                        "min-w-[10rem] flex-1 break-words",
                        isStale ? "text-muted-foreground/70" : "text-muted-foreground"
                      )}
                    >
                      {c.verdict === "none" ? `${v.label}${c.detail ? `: ${c.detail}` : ""}` : c.detail}
                      {sourceSuffix(c.detail, c.source) ? (
                        <span className="text-muted-foreground/60"> · {sourceSuffix(c.detail, c.source)}</span>
                      ) : null}
                    </span>
                    {inline ? (
                      <span className="basis-full text-[11px] text-status-warn/90" data-testid="row-stale-reason">
                        stale: {inline}
                      </span>
                    ) : null}
                    {notesSupported ? (
                      <AddNoteHere anchor={rowKey(c.run_id, c.id)} at={rowKey(c.run_id, c.id)} setEditing={setEditing} />
                    ) : null}
                    {c.freshness === "unverified" && c.freshness_reason ? (
                      <span className="basis-full text-[11px] text-muted-foreground/80" data-testid="row-unverified-reason">
                        unverified: {c.freshness_reason}
                      </span>
                    ) : null}
                  </div>
                  <span className="min-w-0">
                    <RecordLink id={c.run_id} truncate />
                  </span>
                  <Age iso={c.finished_at} now={now} />
                  <FreshnessChip freshness={c.freshness} reason={chipReason} showReason={false} />
                </div>
                {notes.byRow.get(rowKey(c.run_id, c.id)) || editorAt(rowKey(c.run_id, c.id)) ? (
                  <div className="mb-2 ml-[26px] space-y-1.5" data-testid={`row-notes-${c.id}`}>
                    {list(notes.byRow.get(rowKey(c.run_id, c.id)), true)}
                    {editorAt(rowKey(c.run_id, c.id))}
                  </div>
                ) : null}
                {c.newer.length > 0 ? (
                  <ul className="mb-1.5 ml-[26px] space-y-0.5" data-testid="report-newer">
                    {c.newer.map((n) => (
                      <li key={n} className="text-[11px] text-muted-foreground">
                        newer run exists · {n}
                      </li>
                    ))}
                  </ul>
                ) : null}
                {c.earlier && c.earlier.length > 0 ? (
                  <ul className="mb-1.5 ml-[26px] space-y-0.5" data-testid="report-earlier">
                    {c.earlier.map((n) => (
                      <li key={n} className="text-[11px] text-muted-foreground">
                        earlier result, not the newest synthesis run · {n}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
            );
          })}
          {report.not_run.map((c) => (
            <div key={`not-run:${c.id}`} className={cn(REPORT_ROW, "text-xs text-muted-foreground")} data-testid={`report-notrun-${c.id}`}>
              <span className="inline-block w-3 text-center font-mono" aria-label="not run">○</span>
              <span className="flex min-w-0 flex-wrap gap-x-3">
                <span className="w-[8.5rem] shrink-0">{c.label}</span>
                <span>not run{c.reason ? ` · ${c.reason}` : ""}</span>
              </span>
            </div>
          ))}
        </div>

        {report.spec.length > 0 ? (
          <>
            <SectionTitle>Spec vs measured</SectionTitle>
            <div className="divide-y divide-border/60" data-testid="report-spec">
              {report.spec.map((s) => {
                const isStale = s.freshness === "stale";
                const inline = inlineReason(s.run_id, s.freshness, s.freshness_reason);
                const q = qualifierShown(s.qualifier);
                return (
                  <div key={s.id} className="text-xs" data-testid={`report-spec-${s.id}`} data-stale={isStale ? "true" : undefined}>
                    <div className={REPORT_ROW}>
                      <VerdictMark verdict={s.verdict} muted={isStale} />
                      <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-0.5">
                        <span className={cn("w-[8.5rem] shrink-0", isStale ? "text-muted-foreground" : "text-foreground")}>
                          {s.label}
                        </span>
                        <span className={cn("min-w-[10rem] flex-1", isStale ? "text-muted-foreground/70" : "text-muted-foreground")}>
                          target <Qty value={s.target} unit={s.unit} id="clock_period" /> ·{" "}
                          {s.measured_label ?? "min period"} <Qty value={s.measured} unit={s.unit} id="min_period" />
                          {s.derived && !s.measured_label ? " (target − slack)" : ""}
                          {q ? <span className="text-muted-foreground/70"> · {q}</span> : null}
                        </span>
                        {inline ? (
                          <span className="basis-full text-[11px] text-status-warn/90" data-testid="row-stale-reason">
                            stale: {inline}
                          </span>
                        ) : null}
                      </div>
                      <span className="min-w-0">
                        <RecordLink id={s.run_id} truncate />
                      </span>
                      <span />
                      <FreshnessChip
                        freshness={s.freshness}
                        reason={isStale ? rowStaleReason(byRun, s.run_id, s.freshness_reason) : s.freshness_reason}
                        showReason={false}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        ) : null}

        {report.metrics && report.metrics.items.length > 0 ? (
          <>
            <SectionTitle
              aside={
                <span className="inline-flex flex-wrap items-baseline gap-x-1.5" data-testid="report-metrics-aside">
                  <RecordLink id={report.metrics.run_id} />
                  {metricsQualifier ? <span>· {metricsQualifier} corner</span> : null}
                  {report.metrics.baseline_run_id ? (
                    <span>
                      · Δ vs <RecordLink id={report.metrics.baseline_run_id} />
                    </span>
                  ) : (
                    <span>· no earlier synthesis to compare</span>
                  )}
                  <FreshnessChip
                    freshness={report.metrics.freshness}
                    reason={
                      report.metrics.freshness === "stale"
                        ? rowStaleReason(byRun, report.metrics.run_id, report.metrics.freshness_reason)
                        : report.metrics.freshness_reason
                    }
                    showReason={
                      inlineReason(report.metrics.run_id, report.metrics.freshness, report.metrics.freshness_reason, report.metrics.freshness_root_reason) != null
                    }
                  />
                </span>
              }
            >
              Metrics
            </SectionTitle>
            <MetricCards
              items={report.metrics.items}
              baselineRunId={report.metrics.baseline_run_id}
              sharedQualifier={metricsQualifier}
            />
          </>
        ) : null}

        {notesSupported ? (
          <section data-testid="report-notes">
            <SectionTitle
              aside={
                <span className="inline-flex items-baseline gap-2">
                  <span>written by the agent or you · not measured</span>
                  {editing?.mode === "new" && editing.at === "notes" ? null : (
                    <button
                      type="button"
                      onClick={() => setEditing({ mode: "new", anchor: null, kind: "analysis", at: "notes" })}
                      className="inline-flex items-center gap-0.5 rounded border border-border px-1.5 text-[10px] text-foreground hover:bg-surface-2"
                      data-testid="report-add-note"
                    >
                      <Plus className="h-3 w-3" aria-hidden /> Add note
                    </button>
                  )}
                </span>
              }
            >
              Notes
            </SectionTitle>
            <div className="space-y-1.5">
              {editorAt("notes")}
              {list(notes.rest)}
              {notes.rest.length === 0 && !editorAt("notes") ? (
                <p className="text-[11px] text-muted-foreground/70">
                  No other notes. Summaries lead the report; notes on a row sit under it.
                </p>
              ) : null}
            </div>
          </section>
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
                <RecordRow key={r.id} r={r} now={now} staleReason={byRun.get(r.id)}>
                  {list(notes.byRecord.get(r.id), true)}
                </RecordRow>
              ))}
            </ul>
          </>
        ) : null}

        {stale.total > 0 ? (
          <p className="mt-5 text-[11px] text-muted-foreground/70" data-testid="report-stale-footnote">
            Stale rows keep their verdict but are dimmed: the result is real, it describes older inputs.
          </p>
        ) : null}
      </div>
    </div>
  );
}
