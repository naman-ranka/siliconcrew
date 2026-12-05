"use client";

import { useMemo, useRef, useState } from "react";
import { Loader2, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { newNoteKey, writeUserNote } from "@/lib/reportNotes";
import type { DesignReport, ReportNote, ReportNoteKind } from "@/types";
import { NOTE_KIND_LABEL } from "./NoteView";

// The user's own note editor. It never edits the agent's notes: the caller
// only opens it for `author.actor === "user"` (and the backend keys notes by
// author kind, so a user write cannot replace the agent's anyway).

const KINDS: ReportNoteKind[] = ["summary", "analysis", "risk", "recommendation", "question"];

export interface RefChoice {
  label: string;
  insert: string;
}

/** References the user can insert: today's rows and metrics, by their run. */
export function referenceChoices(report: DesignReport | null): RefChoice[] {
  if (!report) return [];
  const out: RefChoice[] = [];
  for (const c of report.checks) {
    out.push({ label: `${c.label}${c.subject ? ` (${c.subject})` : ""} · ${c.run_id}`, insert: `{{${c.run_id}:check.${c.id}}}` });
  }
  if (report.metrics) {
    const rid = report.metrics.run_id;
    for (const m of report.metrics.items) out.push({ label: `${m.label} · ${rid}`, insert: `{{${rid}:metric.${m.id}}}` });
    out.push({ label: `All metrics of ${rid} (block)`, insert: `![[${rid}:metrics]]` });
    out.push({ label: `All checks of ${rid} (block)`, insert: `![[${rid}:checks]]` });
  }
  return out;
}

export function NoteEditor({
  report,
  existing,
  anchor: initialAnchor = null,
  initialKind = "analysis",
  onDone,
}: {
  report: DesignReport | null;
  /** The user's own note being edited; omit to add one. */
  existing?: ReportNote | null;
  anchor?: string | null;
  initialKind?: ReportNoteKind;
  onDone: () => void;
}) {
  const [kind, setKind] = useState<ReportNoteKind>(existing?.kind ?? initialKind);
  const [body, setBody] = useState(existing?.body ?? "");
  const [anchor, setAnchor] = useState<string | null>(existing ? existing.anchor : initialAnchor);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const ta = useRef<HTMLTextAreaElement | null>(null);
  const choices = useMemo(() => referenceChoices(report), [report]);

  const insert = (text: string) => {
    const el = ta.current;
    const at = el ? el.selectionStart ?? body.length : body.length;
    const end = el ? el.selectionEnd ?? at : at;
    const next = body.slice(0, at) + text + body.slice(end);
    setBody(next);
    setMenuOpen(false);
    requestAnimationFrame(() => {
      if (!el) return;
      el.focus();
      el.selectionStart = el.selectionEnd = at + text.length;
    });
  };

  const save = async () => {
    if (!body.trim()) {
      setError("Write something first.");
      return;
    }
    setBusy(true);
    setError(null);
    const key = existing?.key ?? newNoteKey(kind);
    const out = await writeUserNote({ key, kind, body, anchor });
    setBusy(false);
    if (out.ok) onDone();
    else setError(out.error);
  };

  return (
    <div className="rounded-md border border-border bg-surface-1 p-2.5" data-testid="note-editor">
      <div className="mb-1.5 flex flex-wrap items-center gap-2 text-[11px]">
        <span className="font-medium text-foreground">{existing ? "Edit your note" : "Add a note"}</span>
        <label className="flex items-center gap-1 text-muted-foreground">
          kind
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value as ReportNoteKind)}
            className="rounded border border-border bg-surface-2 px-1 py-0.5 text-[11px] text-foreground"
            aria-label="Note kind"
          >
            {KINDS.map((k) => (
              <option key={k} value={k}>
                {NOTE_KIND_LABEL[k]}
              </option>
            ))}
          </select>
        </label>
        {anchor ? (
          <span className="inline-flex items-center gap-1 rounded border border-border px-1 font-mono text-[10px] text-muted-foreground" data-testid="note-editor-anchor">
            on {anchor}
            <button type="button" onClick={() => setAnchor(null)} aria-label="Detach from row" className="hover:text-foreground">
              <X className="h-3 w-3" />
            </button>
          </span>
        ) : null}
      </div>
      <textarea
        ref={ta}
        value={body}
        onChange={(e) => setBody(e.target.value)}
        maxLength={4000}
        rows={4}
        placeholder="Markdown. Reference live values instead of typing numbers."
        aria-label="Note body"
        className="w-full resize-y rounded border border-border bg-background p-2 font-mono text-[12px] text-foreground outline-none focus-visible:ring-1 focus-visible:ring-primary/60"
      />
      <div className="mt-1 flex flex-wrap items-center gap-2 text-[10.5px] text-muted-foreground">
        <span>
          Live value <code className="font-mono">{"{{run:metric.id}}"}</code> · check{" "}
          <code className="font-mono">{"{{run:check.id}}"}</code> · block <code className="font-mono">{"![[run:metrics]]"}</code> · file{" "}
          <code className="font-mono">{"![[path.png]]"}</code>
        </span>
        <span className="relative">
          <button
            type="button"
            onClick={() => setMenuOpen((o) => !o)}
            disabled={choices.length === 0}
            className="rounded border border-border px-1.5 py-0.5 text-foreground hover:bg-surface-2 disabled:opacity-50"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
          >
            Insert reference
          </button>
          {menuOpen ? (
            <ul
              role="menu"
              className="absolute left-0 z-20 mt-1 max-h-60 w-72 overflow-auto rounded border border-border bg-surface-1 py-1 shadow-lg"
            >
              {choices.map((c) => (
                <li key={c.insert}>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => insert(c.insert)}
                    className="block w-full truncate px-2 py-1 text-left text-[11px] text-foreground hover:bg-surface-2"
                    title={c.insert}
                  >
                    {c.label}
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </span>
        <span className="ml-auto tabular-nums">{body.length}/4000</span>
      </div>
      {error ? (
        <p className="mt-1.5 rounded border border-status-fail/30 bg-status-fail/5 px-2 py-1 text-[11px] text-status-fail" role="alert" data-testid="note-editor-error">
          Not saved: {error}
        </p>
      ) : null}
      <div className="mt-2 flex items-center justify-end gap-2">
        <button type="button" onClick={onDone} className="rounded px-2 py-0.5 text-[11px] text-muted-foreground hover:text-foreground">
          Cancel
        </button>
        <button
          type="button"
          onClick={() => void save()}
          disabled={busy}
          className={cn(
            "inline-flex items-center gap-1 rounded bg-primary px-2.5 py-0.5 text-[11px] font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-60"
          )}
        >
          {busy ? <Loader2 className="h-3 w-3 animate-spin" aria-hidden /> : null}
          Save note
        </button>
      </div>
    </div>
  );
}
