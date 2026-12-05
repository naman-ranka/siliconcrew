"use client";

import { useState } from "react";
import { removeUserNote } from "@/lib/reportNotes";
import type { DesignReport, ReportNote, ReportNoteKind } from "@/types";
import { NoteCard } from "./NoteView";
import { NoteEditor } from "./NoteEditor";

// Where each note goes in the design report:
//   lead     — the agent's unanchored summary (it chooses the highlights)
//   userLead — the user's unanchored summary, beside/below it
//   byRow    — anchored to a check row (`<run>:check.<id>`), or to a record
//              (`<run>`) that holds a row: shown under that row
//   byRecord — anchored to a record that holds no row: under it in Runs
//   rest     — everything else (`path:line`, unknown anchors, other kinds)

export interface NotePlacement {
  lead: ReportNote[];
  userLead: ReportNote[];
  byRow: Map<string, ReportNote[]>;
  byRecord: Map<string, ReportNote[]>;
  rest: ReportNote[];
}

export const rowKey = (runId: string, checkId: string) => `${runId}:check.${checkId}`;

export function placeNotes(notes: ReportNote[] | undefined, report: DesignReport): NotePlacement {
  const out: NotePlacement = { lead: [], userLead: [], byRow: new Map(), byRecord: new Map(), rest: [] };
  if (!notes || notes.length === 0) return out;
  const rows = new Set(report.checks.map((c) => rowKey(c.run_id, c.id)));
  const firstRowOfRun = new Map<string, string>();
  for (const c of report.checks) if (!firstRowOfRun.has(c.run_id)) firstRowOfRun.set(c.run_id, rowKey(c.run_id, c.id));
  const records = new Set(report.records.map((r) => r.id));
  const push = (m: Map<string, ReportNote[]>, k: string, n: ReportNote) => m.set(k, [...(m.get(k) ?? []), n]);
  const sorted = [...notes].sort((a, b) => (a.written_at < b.written_at ? 1 : -1));
  for (const n of sorted) {
    const user = n.author?.actor === "user";
    if (!n.anchor) {
      if (n.kind === "summary") (user ? out.userLead : out.lead).push(n);
      else out.rest.push(n);
      continue;
    }
    if (rows.has(n.anchor)) push(out.byRow, n.anchor, n);
    else if (firstRowOfRun.has(n.anchor)) push(out.byRow, firstRowOfRun.get(n.anchor)!, n);
    else if (records.has(n.anchor)) push(out.byRecord, n.anchor, n);
    else out.rest.push(n);
  }
  return out;
}

export type NoteEditing =
  | { mode: "new"; anchor: string | null; kind: ReportNoteKind; at: string }
  | { mode: "edit"; key: string }
  | null;

/** Edit / Remove — rendered for the user's own notes only. */
function OwnNoteActions({ note, onEdit }: { note: ReportNote; onEdit: () => void }) {
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const btn = "rounded px-1 text-[10px] text-muted-foreground hover:bg-surface-2 hover:text-foreground disabled:opacity-50";
  return (
    <>
      {err ? <span className="text-[10px] text-status-fail" role="alert">{err}</span> : null}
      <button type="button" className={btn} onClick={onEdit}>
        Edit
      </button>
      {confirm ? (
        <button
          type="button"
          className={btn}
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            const out = await removeUserNote(note.key, note.anchor);
            setBusy(false);
            setConfirm(false);
            if (!out.ok) setErr(out.error);
          }}
        >
          Confirm remove
        </button>
      ) : (
        <button type="button" className={btn} onClick={() => setConfirm(true)}>
          Remove
        </button>
      )}
    </>
  );
}

/** A list of notes; the user's own get Edit/Remove and edit in place. */
export function NoteList({
  notes,
  now,
  report,
  editing,
  setEditing,
  compact = false,
}: {
  notes: ReportNote[];
  now: number;
  report: DesignReport | null;
  editing: NoteEditing;
  setEditing: (e: NoteEditing) => void;
  compact?: boolean;
}) {
  if (notes.length === 0) return null;
  return (
    <div className="space-y-1.5">
      {notes.map((n) => {
        const own = n.author?.actor === "user";
        if (own && editing?.mode === "edit" && editing.key === n.key) {
          return <NoteEditor key={n.key} report={report} existing={n} onDone={() => setEditing(null)} />;
        }
        return (
          <NoteCard
            key={`${n.author?.actor}:${n.key}`}
            note={n}
            now={now}
            compact={compact}
            actions={own ? <OwnNoteActions note={n} onEdit={() => setEditing({ mode: "edit", key: n.key })} /> : undefined}
          />
        );
      })}
    </div>
  );
}

/** "Add note here" — opens the editor anchored to this row. */
export function AddNoteHere({
  anchor,
  at,
  setEditing,
}: {
  anchor: string;
  at: string;
  setEditing: (e: NoteEditing) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => setEditing({ mode: "new", anchor, kind: "analysis", at })}
      className="rounded px-1 text-[10px] text-muted-foreground opacity-0 outline-none hover:bg-surface-2 hover:text-foreground focus-visible:opacity-100 group-hover/row:opacity-100"
      title={`Add a note on ${anchor}`}
      aria-label={`Add note here (${anchor})`}
    >
      + note
    </button>
  );
}
