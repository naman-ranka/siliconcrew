"use client";

import { useEffect, useState } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { FileText, ImageOff } from "lucide-react";
import { cn } from "@/lib/utils";
import { useStore } from "@/lib/store";
import { openArtifact, artifactKeyForFile } from "@/lib/openArtifact";
import { workspaceApi } from "@/lib/api";
import type { ReportCheck, ReportFinding, ReportMetric, ReportNote, ReportNoteEvidence, ResolvedRef } from "@/types";
import { ago, clock, verdictMeta } from "./format";
import { MetricCards, Qty, RecordLink, VerdictMark } from "./ReportBits";
import { embedBlockKind, remarkReportTokens } from "./noteTokens";

// A note is the agent's (or the user's) voice: free Markdown in an attributed
// card, visibly NOT a measurement. Numbers inside it are never typed by the
// author: `{{…}}` tokens render the record's own value, resolved by the
// backend at read time. An overall read ("At risk") stays text inside the
// note: nothing here turns note content into a status dot, badge or verdict.

export const NOTE_KIND_LABEL: Record<string, string> = {
  summary: "Summary",
  analysis: "Analysis",
  risk: "Risk",
  recommendation: "Recommendation",
  question: "Question",
};

const IMAGE_RE = /\.(png|jpe?g|gif|webp|svg)$/i;

/** "Agent · claude-opus-5-5" / "You" / "External agent (MCP)". */
export function noteAuthorLabel(note: ReportNote): string {
  const a = note.author ?? { actor: "unknown", model: null, surface: null };
  if (a.actor === "user") return "You";
  if (a.actor === "agent") return a.model ? `Agent · ${a.model}` : "Agent";
  if (a.actor === "mcp") return a.model ? `External agent (MCP) · ${a.model}` : "External agent (MCP)";
  if (a.surface === "template") return "Template author";
  return "Unattributed";
}

/** The quiet line saying who wrote it and that it is not a measurement. */
export function noteSubtitle(note: ReportNote): string {
  const a = note.author ?? { actor: "unknown", model: null, surface: null };
  if (a.actor === "user") return "your note, not measured";
  if (a.actor === "agent") return "written by the agent, not measured";
  if (a.actor === "mcp") return "written over MCP, not measured";
  if (a.surface === "template") return "from the template, author unknown, not measured";
  return "author unknown, not measured";
}

/** How the run behind a chip stands: ``historical`` when the evidence was
 *  already stale or unverified when the note was written (the note is about
 *  history, quietly said), else the run's state now when it is not current. */
function Freshness({ freshness, historical }: { freshness: string | null | undefined; historical?: boolean }) {
  if (historical) {
    return (
      <span
        className="ml-1 text-[9px] uppercase tracking-wide text-muted-foreground/70"
        title="This evidence was already stale or unverified when the note was written"
        data-testid="ref-historical"
      >
        historical
      </span>
    );
  }
  if (freshness !== "stale" && freshness !== "unverified") return null;
  return (
    <span
      className={cn("ml-1 text-[9px] uppercase tracking-wide", freshness === "stale" ? "text-status-warn" : "text-muted-foreground")}
      title={freshness === "stale" ? "The run behind this value is stale" : "The run behind this value is unverified: its inputs were not recorded"}
      data-testid={`ref-${freshness}`}
    >
      {freshness}
    </span>
  );
}

function Unavailable({ token }: { token: string }) {
  return (
    <span
      className="rounded border border-dashed border-border px-1 font-mono text-[11px] text-muted-foreground"
      title={`${token}: the run or file it points at is no longer available`}
      data-testid="ref-unavailable"
    >
      evidence unavailable
    </span>
  );
}

/** `{{rec:metric.x}}` / `{{rec:check.x}}` as a live chip. */
export function RefChip({ token, r, historical }: { token: string; r: ResolvedRef | undefined; historical?: boolean }) {
  if (!r) {
    // Not resolved by the backend: show the literal token, never a guess.
    return (
      <span className="font-mono text-[11px] text-muted-foreground" title="not resolved" data-testid="ref-unresolved">
        {`{{${token}}}`}
      </span>
    );
  }
  if (!r.available) return <Unavailable token={token} />;
  if (r.type === "metric") {
    return (
      <span
        className="inline-flex items-baseline gap-1 whitespace-nowrap rounded border border-border bg-surface-2 px-1 text-[11.5px]"
        title={`${r.label} from ${r.run_id}${r.qualifier ? ` · ${r.qualifier}` : ""}`}
        data-testid="ref-metric"
      >
        <Qty value={r.value} unit={r.unit} id={r.id} />
        <RecordLink id={r.run_id} className="text-[10px]" />
        <Freshness freshness={r.freshness} historical={historical} />
      </span>
    );
  }
  if (r.type === "check") {
    const v = verdictMeta(r.verdict);
    return (
      <span
        className="inline-flex items-baseline gap-1 whitespace-nowrap rounded border border-border bg-surface-2 px-1 text-[11.5px]"
        title={`${r.label}: ${r.verdict === "none" ? v.label : r.verdict}${r.detail ? ` · ${r.detail}` : ""}`}
        data-testid="ref-check"
      >
        <VerdictMark verdict={r.verdict} />
        <span>{r.label}</span>
        <RecordLink id={r.run_id} className="text-[10px]" />
        <Freshness freshness={r.freshness} historical={historical} />
      </span>
    );
  }
  return <span className="font-mono text-[11px] text-muted-foreground">{token}</span>;
}

function WorkspaceImage({ path }: { path: string }) {
  const sid = useStore((s) => s.currentSession?.id ?? null);
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!sid || typeof workspaceApi.fetchRawObjectUrl !== "function") return;
    let cancelled = false;
    let obj: string | null = null;
    workspaceApi
      .fetchRawObjectUrl(sid, path)
      .then((u) => {
        if (cancelled) return URL.revokeObjectURL(u);
        obj = u;
        setUrl(u);
      })
      .catch(() => !cancelled && setFailed(true));
    return () => {
      cancelled = true;
      if (obj) URL.revokeObjectURL(obj);
    };
  }, [sid, path]);
  if (failed) return <ImageOff className="h-5 w-5 text-muted-foreground" aria-label="image could not be loaded" />;
  if (!url) return <div className="h-24 w-40 animate-pulse rounded bg-surface-2" />;
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={url} alt={path} className="max-h-72 max-w-full rounded border border-border object-contain" />;
}

function FileLink({ path }: { path: string }) {
  const sid = useStore((s) => s.currentSession?.id ?? null);
  return (
    <button
      type="button"
      onClick={() => sid && openArtifact(sid, artifactKeyForFile(path))}
      className="inline-flex items-center gap-1 font-mono text-[11px] text-primary hover:underline"
      data-testid="embed-file"
    >
      <FileText className="h-3 w-3" aria-hidden />
      {path}
    </button>
  );
}

/** `![[…]]` as a block: the record's own metric/check/finding block, or a
 *  workspace image / file link. `inline` = embedded mid-sentence: a link. */
export function Embed({
  token,
  r,
  inline = false,
  historical,
}: {
  token: string;
  r: ResolvedRef | undefined;
  inline?: boolean;
  historical?: boolean;
}) {
  if (!r) {
    return (
      <span className="font-mono text-[11px] text-muted-foreground" title="not resolved" data-testid="ref-unresolved">
        {`![[${token}]]`}
      </span>
    );
  }
  if (!r.available) return <Unavailable token={token} />;
  if (r.type === "file") {
    if (!inline && IMAGE_RE.test(r.path)) {
      return (
        <figure className="my-2" data-testid="embed-image">
          <WorkspaceImage path={r.path} />
          <figcaption className="mt-0.5">
            <FileLink path={r.path} />
          </figcaption>
        </figure>
      );
    }
    return <FileLink path={r.path} />;
  }
  if (r.type === "metrics" || r.type === "checks" || r.type === "findings") {
    if (inline) return <RecordLink id={r.run_id} />;
    const head = (
      <div className="mb-1 flex items-baseline gap-1.5 text-[10px] text-muted-foreground">
        <span className="uppercase tracking-wide">{r.type}</span>
        <span>from</span>
        <RecordLink id={r.run_id} className="text-[10px]" />
        <Freshness freshness={r.freshness} historical={historical} />
      </div>
    );
    if (r.type === "metrics") {
      return (
        <div className="my-2 not-prose" data-testid="embed-metrics">
          {head}
          <MetricCards items={r.items as ReportMetric[]} />
        </div>
      );
    }
    if (r.type === "checks") {
      return (
        <div className="my-2 not-prose" data-testid="embed-checks">
          {head}
          <ul className="divide-y divide-border/60">
            {(r.items as ReportCheck[]).map((c) => {
              const v = verdictMeta(c.verdict);
              return (
                <li key={`${c.id}:${c.subject ?? ""}`} className="flex items-baseline gap-2 py-1 text-xs">
                  <VerdictMark verdict={c.verdict} />
                  <span className="shrink-0 text-foreground">{c.label}</span>
                  <span className="min-w-0 break-words text-muted-foreground">
                    {c.verdict === "none" ? `${v.label}${c.detail ? `: ${c.detail}` : ""}` : c.detail}
                  </span>
                </li>
              );
            })}
          </ul>
        </div>
      );
    }
    return (
      <div className="my-2 not-prose" data-testid="embed-findings">
        {head}
        <ul className="divide-y divide-border/60">
          {(r.items as ReportFinding[]).map((f, i) => (
            <li key={i} className="flex items-baseline gap-2 py-1 text-xs">
              <span className={cn("shrink-0 text-[10px] uppercase", f.severity === "error" ? "text-status-fail" : f.severity === "warning" ? "text-status-warn" : "text-muted-foreground")}>
                {f.severity}
              </span>
              {f.file ? (
                <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
                  {f.file}
                  {f.line != null ? `:${f.line}` : ""}
                </span>
              ) : null}
              <span className="min-w-0 break-words text-foreground/90">{f.message}</span>
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return null;
}

/** The note body: Markdown (no raw HTML, react-markdown's URL sanitising)
 *  with tokens replaced by live chips/blocks from `resolved`. */
export function NoteMarkdown({
  body,
  resolved,
  evidence,
}: {
  body: string;
  resolved: Record<string, ResolvedRef>;
  /** The note's evidence: a run cited while already stale or unverified is
   *  marked "historical" rather than with its state now. */
  evidence?: ReportNoteEvidence[];
}) {
  const historicalRuns = new Set(
    (evidence ?? []).filter((e) => e.ref && e.state_at_write !== "current").map((e) => e.ref as string),
  );
  const hist = (r: ResolvedRef | undefined) => !!r && "run_id" in r && historicalRuns.has(r.run_id as string);
  const components = {
    "report-ref": ({ token }: { token: string }) => <RefChip token={token} r={resolved[token]} historical={hist(resolved[token])} />,
    "report-embed": ({ token }: { token: string }) => <Embed token={token} r={resolved[token]} historical={hist(resolved[token])} />,
    "report-embed-inline": ({ token }: { token: string }) => (
      <Embed token={token} r={resolved[token]} inline historical={hist(resolved[token])} />
    ),
    a: ({ href, children }: { href?: string; children?: React.ReactNode }) => (
      <a href={href} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">
        {children}
      </a>
    ),
    code: ({ children }: { children?: React.ReactNode }) => (
      <code className="rounded bg-surface-2 px-1 font-mono text-[0.9em]">{children}</code>
    ),
    pre: ({ children }: { children?: React.ReactNode }) => (
      <pre className="my-1.5 overflow-x-auto rounded border border-border bg-surface-2 p-2 text-[11px] [&_code]:bg-transparent [&_code]:p-0">
        {children}
      </pre>
    ),
    p: ({ children }: { children?: React.ReactNode }) => <p className="my-1 leading-relaxed">{children}</p>,
    ul: ({ children }: { children?: React.ReactNode }) => <ul className="my-1 list-disc pl-5">{children}</ul>,
    ol: ({ children }: { children?: React.ReactNode }) => <ol className="my-1 list-decimal pl-5">{children}</ol>,
    h1: ({ children }: { children?: React.ReactNode }) => <p className="my-1 font-semibold">{children}</p>,
    h2: ({ children }: { children?: React.ReactNode }) => <p className="my-1 font-semibold">{children}</p>,
    h3: ({ children }: { children?: React.ReactNode }) => <p className="my-1 font-semibold">{children}</p>,
    img: ({ alt }: { alt?: string }) => (
      // Plain Markdown images could load any URL; notes embed workspace files
      // with ![[path]] instead, so a bare image renders as its alt text.
      <span className="text-muted-foreground">[image: {alt}]</span>
    ),
  } as unknown as Components;
  return (
    <div className="text-[12.5px] text-foreground/90" data-testid="note-body">
      <ReactMarkdown remarkPlugins={[remarkGfm, remarkReportTokens]} components={components}>
        {body}
      </ReactMarkdown>
    </div>
  );
}

/** The attributed card. Agent notes are violet (mockup A), the user's own are
 *  neutral; both are visibly separate from the Measured rows. */
export function NoteCard({
  note,
  now,
  compact = false,
  actions,
}: {
  note: ReportNote;
  now: number;
  compact?: boolean;
  /** Edit / remove, offered by the caller only for the user's own notes. */
  actions?: React.ReactNode;
}) {
  const mine = note.author?.actor === "user";
  return (
    <article
      className={cn(
        "rounded-r-md border-l-2 px-3",
        compact ? "py-1.5" : "py-2",
        mine ? "border-l-sky-400/60 bg-sky-500/[0.04]" : "border-l-violet-400/70 bg-violet-500/[0.06]"
      )}
      data-testid={`note-${note.author?.actor ?? "unknown"}-${note.key}`}
      data-note-actor={note.author?.actor ?? "unknown"}
    >
      <header className="mb-1 flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 text-[11px]">
        <span className={cn("font-medium", mine ? "text-sky-400" : "text-violet-400")} data-testid="note-author">
          {noteAuthorLabel(note)}
        </span>
        <span className="text-muted-foreground" title={clock(note.written_at)}>
          · {ago(note.written_at, now)}
        </span>
        <span className="rounded border border-border px-1 text-[10px] text-muted-foreground" data-testid="note-kind">
          {NOTE_KIND_LABEL[note.kind] ?? note.kind}
        </span>
        {note.no_evidence ? (
          <span className="rounded border border-dashed border-border px-1 text-[10px] text-muted-foreground" data-testid="note-no-evidence">
            no evidence linked
          </span>
        ) : null}
        <span className="text-[10px] text-muted-foreground/70" data-testid="note-subtitle">
          {noteSubtitle(note)}
        </span>
        {actions ? <span className="ml-auto flex items-center gap-1">{actions}</span> : null}
      </header>
      {note.outdated ? (
        <p
          className="mb-1 rounded border border-border bg-surface-2/60 px-2 py-0.5 text-[11px] text-muted-foreground"
          data-testid="note-outdated"
        >
          Outdated{note.outdated_reason ? `: ${note.outdated_reason}` : ""}
        </p>
      ) : null}
      <div className={cn(note.outdated && "opacity-75")}>
        <NoteMarkdown body={note.body} resolved={note.resolved ?? {}} evidence={note.evidence} />
      </div>
    </article>
  );
}
