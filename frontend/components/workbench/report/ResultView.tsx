"use client";

import { useState } from "react";
import { Activity, AlertTriangle, ArrowRight, BarChart3, FileCode2, FileText, Info, Layers, Loader2, XCircle } from "lucide-react";
import { cn } from "@/lib/utils";
import { openArtifact } from "@/lib/openArtifact";
import { useStore } from "@/lib/store";
import type { ReportFinding, RunReport } from "@/types";
import {
  ago,
  artifactKeyForReportArtifact,
  clock,
  designReportPlacement,
  elapsedLabel,
  findingsCount,
  outputStartsOpen,
  sourceSuffix,
  verdictMeta,
} from "./format";
import {
  FreshnessChip,
  MetricCards,
  RecordLink,
  RefreshButton,
  SectionTitle,
  sharedQualifierOf,
  useNow,
  VerdictMark,
} from "./ReportBits";
import { recordStatusClass } from "./DesignReportView";
import { NoteList, type NoteEditing } from "./ReportNotes";

// One record, any tool (mockups B, C, D): the same five primitives — checks,
// metrics, findings, artifacts, steps — for synth, sim, STA, lint, formal,
// cocotb and plugin tools alike. No per-tool branches: a tool that needs one
// is a missing primitive in the model, not a component here.

const STEP_CLASS: Record<string, string> = {
  passed: "border-b-status-pass",
  failed: "border-b-status-fail",
  running: "border-b-status-running",
  skipped: "border-b-border opacity-60",
  pending: "border-b-border opacity-60",
};

/** Roles with a viewer of their own get a clear "Open" action. */
const VIEWER_ROLE: Record<string, { label: string; Icon: React.ComponentType<{ className?: string }> }> = {
  layout: { label: "Layout", Icon: Layers },
  netlist: { label: "Netlist", Icon: FileCode2 },
  waveform: { label: "Waveform", Icon: Activity },
  log: { label: "Log", Icon: FileText },
  report: { label: "Report file", Icon: FileText },
  run: { label: "Run report", Icon: BarChart3 },
};

function FindingIcon({ severity }: { severity: ReportFinding["severity"] }) {
  if (severity === "error") return <XCircle className="mt-0.5 h-3 w-3 shrink-0 text-status-fail" aria-label="error" />;
  if (severity === "warning")
    return <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0 text-status-warn" aria-label="warning" />;
  return <Info className="mt-0.5 h-3 w-3 shrink-0 text-muted-foreground" aria-label="info" />;
}

export function ResultView({
  report,
  onRefresh,
  busy,
  fetchedAt,
  error,
  live,
}: {
  report: RunReport;
  onRefresh: () => void;
  busy: boolean;
  fetchedAt: number | null;
  error: string | null;
  /** Last-known live detail for a running run (e.g. a synth log tail). */
  live?: React.ReactNode;
}) {
  const sid = useStore((s) => s.currentSession?.id ?? null);
  const r = report.result;
  const elapsed = elapsedLabel(r.elapsed_sec);
  const files = r.inputs?.files;
  const params = Object.entries(r.inputs?.params ?? {});
  const findings = r.findings ?? { total: 0, items: [] };
  const now = useNow();
  const designReport = useStore((st) => st.designReport.data);
  const placement = designReportPlacement(designReport, r.id, r.finished_at ?? r.started_at, r.checks.map((c) => c.id));
  const [editing, setEditing] = useState<NoteEditing>(null);
  const [outputOpen, setOutputOpen] = useState(() => outputStartsOpen(r.output_tail));
  const roomy = r.metrics.length === 0 && r.steps.length === 0;

  return (
    <div className="h-full overflow-y-auto thin-scrollbar" data-testid="result-view">
      <div className="mx-auto max-w-5xl px-5 py-4">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
              <span className="font-mono text-base font-semibold text-foreground">{r.id}</span>
              <span className={cn("inline-flex items-center gap-1 text-xs", recordStatusClass(r.status))} data-testid="result-status">
                {r.status === "running" ? <Loader2 className="h-3 w-3 animate-spin" aria-hidden /> : null}
                {r.status}
              </span>
              <span className="text-xs text-muted-foreground">
                {[
                  r.tool,
                  r.plugin ? `plugin ${r.plugin}` : null,
                  r.inputs?.top ? `top ${r.inputs.top}` : null,
                  elapsed,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
              {r.parent_id ? (
                <span className="text-xs text-muted-foreground">
                  · from <RecordLink id={r.parent_id} />
                </span>
              ) : null}
            </div>
            <div className="mt-1 flex flex-wrap items-baseline gap-x-2 text-[11px] text-muted-foreground">
              {r.finished_at || r.started_at ? (
                <span title={clock(r.finished_at ?? r.started_at)} data-testid="result-when">
                  {r.finished_at ? "finished" : "started"} {ago(r.finished_at ?? r.started_at, now)}
                </span>
              ) : null}
              <FreshnessChip freshness={report.freshness} reason={report.freshness_reason} />
            </div>
            {placement && r.status !== "running" ? (
              <p className="mt-1 text-[11px] text-muted-foreground" data-testid="result-placement">
                {placement.held.length > 0 ? (
                  <>Shown in the design report as: <span className="text-foreground">{placement.held.join(", ")}</span></>
                ) : placement.instead.length > 0 ? (
                  <>
                    Not the result shown in the design report (
                    {placement.instead.map((x, i) => (
                      <span key={x.runId}>
                        {i > 0 ? ", " : ""}
                        {x.newer ? "newer" : "shown"}: <RecordLink id={x.runId} />
                      </span>
                    ))}
                    )
                  </>
                ) : (
                  "Not shown in the design report."
                )}
              </p>
            ) : null}
            {r.note ? <p className="mt-1 text-xs text-status-fail" data-testid="result-note">{r.note}</p> : null}
          </div>
          <RefreshButton onClick={onRefresh} busy={busy} fetchedAt={fetchedAt} />
        </div>

        {error ? (
          <p className="mt-3 rounded border border-status-fail/30 bg-status-fail/5 px-2 py-1 text-[11px] text-status-fail">
            Couldn&apos;t refresh ({error}). Showing the record as last read.
          </p>
        ) : null}

        {live}

        {report.notes && report.notes.length > 0 ? (
          <section className="mt-4" data-testid="result-notes">
            <SectionTitle aside="anchored to this record · not measured">Notes</SectionTitle>
            <NoteList notes={report.notes} now={now} report={designReport} editing={editing} setEditing={setEditing} />
          </section>
        ) : null}

        {r.steps.length > 0 ? (
          <>
            <SectionTitle>Steps</SectionTitle>
            <div className="grid grid-cols-[repeat(auto-fill,minmax(84px,1fr))] gap-1.5" data-testid="result-steps">
              {r.steps.map((s) => (
                <div
                  key={s.id}
                  className={cn("rounded border border-border border-b-2 bg-surface-1 px-2 py-1", STEP_CLASS[s.status] ?? "border-b-border")}
                  title={s.status}
                >
                  <div className="truncate text-[11px] text-foreground">{s.label}</div>
                  <div className="text-[10px] text-muted-foreground" data-testid={`step-${s.id}`}>
                    {s.status}
                    {elapsedLabel(s.elapsed_sec) ? <span className="font-mono"> · {elapsedLabel(s.elapsed_sec)}</span> : null}
                  </div>
                </div>
              ))}
            </div>
          </>
        ) : null}

        {r.checks.length > 0 ? (
          <>
            <SectionTitle>Checks</SectionTitle>
            <div className="divide-y divide-border/60" data-testid="result-checks">
              {r.checks.map((c) => {
                const v = verdictMeta(c.verdict);
                const src = sourceSuffix(c.detail, c.source);
                return (
                  <div
                    key={`${c.id}:${c.subject ?? ""}`}
                    className="grid grid-cols-[14px_minmax(0,1fr)] items-baseline gap-x-3 py-1.5 text-xs"
                  >
                    <VerdictMark verdict={c.verdict} />
                    <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-0.5">
                      <span className="w-[8.5rem] shrink-0 text-foreground">
                        {c.label}
                        {c.subject ? <span className="block truncate font-mono text-[11px] text-muted-foreground">{c.subject}</span> : null}
                        {c.scope === "partial" ? (
                          <span
                            className="ml-1 rounded border border-border px-1 text-[9px] text-muted-foreground"
                            title="About a subset or a what-if; it does not feed the design report"
                          >
                            partial
                          </span>
                        ) : null}
                      </span>
                      <span className="min-w-[10rem] flex-1 break-words text-muted-foreground">
                        {c.verdict === "none" ? `${v.label}${c.detail ? `: ${c.detail}` : ""}` : c.detail}
                        {src ? <span className="text-muted-foreground/60"> · {src}</span> : null}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        ) : r.status !== "running" ? (
          <p className="mt-4 text-[11px] text-muted-foreground/70" data-testid="result-no-checks">
            This tool reports no pass/fail check.
          </p>
        ) : null}

        {r.metrics.length > 0 ? (
          <>
            <SectionTitle
              aside={
                report.baseline_run_id || sharedQualifierOf(r.metrics) ? (
                  <span className="inline-flex flex-wrap items-baseline gap-x-1.5">
                    {sharedQualifierOf(r.metrics) ? <span>{sharedQualifierOf(r.metrics)} corner</span> : null}
                    {report.baseline_run_id ? (
                      <span>
                        · Δ vs <RecordLink id={report.baseline_run_id} />
                      </span>
                    ) : null}
                  </span>
                ) : undefined
              }
            >
              Metrics
            </SectionTitle>
            <MetricCards
              items={r.metrics}
              baselineRunId={report.baseline_run_id}
              sharedQualifier={sharedQualifierOf(r.metrics)}
            />
          </>
        ) : null}

        {findings.total > 0 ? (
          <>
            <SectionTitle aside={findingsCount(findings.items.length, findings.total)}>Findings</SectionTitle>
            <ul className="divide-y divide-border/60" data-testid="result-findings">
              {findings.items.map((f, i) => (
                <li key={i} className="flex items-start gap-2 py-1 text-xs">
                  <FindingIcon severity={f.severity} />
                  {f.file ? (
                    <button
                      type="button"
                      onClick={() => openArtifact(sid, `code:${f.file}`)}
                      className="shrink-0 font-mono text-[11px] text-primary outline-none hover:underline focus-visible:ring-1 focus-visible:ring-primary/60"
                    >
                      {f.file}
                      {f.line != null ? `:${f.line}` : ""}
                    </button>
                  ) : null}
                  <span className="min-w-0 break-words text-foreground/90">{f.message}</span>
                  {f.code ? <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{f.code}</span> : null}
                </li>
              ))}
            </ul>
          </>
        ) : null}

        {r.output_tail ? (
          <details
            className="group mt-5"
            open={outputOpen}
            onToggle={(e) => setOutputOpen((e.currentTarget as HTMLDetailsElement).open)}
            data-testid="result-output"
          >
            <summary className="cursor-pointer select-none text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/80 outline-none hover:text-foreground">
              Output{" "}
              <span className="font-normal normal-case tracking-normal">
                {(() => {
                  const n = r.output_tail.replace(/\n+$/, "").split("\n").length;
                  return `· last ${n.toLocaleString("en-US")} line${n === 1 ? "" : "s"}`;
                })()}
              </span>
            </summary>
            <pre
              className={cn(
                "mt-1.5 overflow-auto whitespace-pre-wrap break-words rounded bg-surface-2 p-2 font-mono text-[11px] text-muted-foreground",
                roomy ? "max-h-[60vh]" : "max-h-80"
              )}
            >
              {r.output_tail}
            </pre>
          </details>
        ) : null}

        {r.artifacts.length > 0 ? (
          <>
            <SectionTitle>Artifacts</SectionTitle>
            <div className="flex flex-wrap gap-1.5" data-testid="result-artifacts">
              {r.artifacts.map((a) => {
                const key = artifactKeyForReportArtifact(a);
                const viewer = VIEWER_ROLE[a.role];
                if (key && viewer) {
                  const { Icon } = viewer;
                  return (
                    <button
                      key={`${a.role}:${a.path}`}
                      type="button"
                      onClick={() => openArtifact(sid, key)}
                      title={`Open ${a.path}`}
                      data-testid={`artifact-open-${a.role}`}
                      className="inline-flex items-center gap-1.5 rounded border border-border bg-surface-1 px-2 py-1 text-[11px] outline-none hover:border-primary/50 hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-primary/60"
                    >
                      <Icon className="h-3 w-3 text-primary" aria-hidden />
                      <span className="text-foreground">{viewer.label}</span>
                      <span className="font-mono text-muted-foreground">{a.label}</span>
                      <span className="ml-0.5 inline-flex items-center gap-0.5 text-primary">
                        Open <ArrowRight className="h-3 w-3" aria-hidden />
                      </span>
                    </button>
                  );
                }
                const body = (
                  <>
                    <span className="text-muted-foreground">{a.role} </span>
                    <span className={key ? "text-primary" : "text-foreground"}>{a.label}</span>
                  </>
                );
                return key ? (
                  <button
                    key={`${a.role}:${a.path}`}
                    type="button"
                    onClick={() => openArtifact(sid, key)}
                    title={a.path}
                    className="rounded border border-border bg-surface-1 px-1.5 py-0.5 font-mono text-[11px] outline-none hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-primary/60"
                  >
                    {body}
                  </button>
                ) : (
                  <span key={`${a.role}:${a.path}`} title={a.path} className="rounded border border-border bg-surface-1 px-1.5 py-0.5 font-mono text-[11px]">
                    {body}
                  </span>
                );
              })}
            </div>
          </>
        ) : null}

        {files !== undefined || params.length > 0 ? (
          <>
            <SectionTitle>Inputs</SectionTitle>
            <div className="flex flex-wrap gap-1.5" data-testid="result-inputs">
              {files === null ? (
                <span className="text-[11px] text-muted-foreground">This run did not record its input files.</span>
              ) : (
                (files ?? []).map((f) => (
                  <button
                    key={f.path}
                    type="button"
                    onClick={() => openArtifact(sid, `code:${f.path}`)}
                    className="rounded border border-border bg-surface-1 px-1.5 py-0.5 font-mono text-[11px] outline-none hover:bg-surface-2 focus-visible:ring-1 focus-visible:ring-primary/60"
                    title={f.sha256 ? `sha256 ${f.sha256}` : "existed but could not be hashed"}
                  >
                    {f.role ? <span className="text-muted-foreground">{f.role} </span> : null}
                    <span className="text-primary">{f.path}</span>
                  </button>
                ))
              )}
              {params.map(([k, v]) => (
                <span key={k} className="rounded border border-border bg-surface-1 px-1.5 py-0.5 font-mono text-[11px]">
                  <span className="text-muted-foreground">param </span>
                  {k}={typeof v === "string" ? v : JSON.stringify(v)}
                </span>
              ))}
            </div>
          </>
        ) : null}

      </div>
    </div>
  );
}
