import { workbenchApi } from "@/lib/api";
import { useStore } from "@/lib/store";
import type { ReportNoteKind } from "@/types";

// The user's notes are written through the SAME tool the agent and MCP use,
// over /invoke (invariant 3): the write is an event in the log like any other
// tool call, and the backend checks every reference on write.

export const TOOL_WRITE_NOTE = "write_report_note";
export const TOOL_REMOVE_NOTE = "remove_report_note";

/** The refusal message in a tool reply, or null when the write went through.
 *  Tools reply with text; a refused write names the bad token in it. */
export function noteRefusal(result: unknown): string | null {
  if (result == null) return null;
  if (typeof result === "string") {
    const t = result.trim();
    if (/^(error|refused|rejected|invalid|cannot|could not|not written|unknown)\b/i.test(t)) return t;
    return null;
  }
  if (typeof result === "object" && !Array.isArray(result)) {
    const o = result as Record<string, unknown>;
    if (o.ok === false || ["error", "refused", "rejected"].includes(String(o.status ?? "").toLowerCase()) || o.error) {
      const msg = o.error ?? o.message ?? o.reason ?? o.detail;
      return typeof msg === "string" ? msg : JSON.stringify(msg ?? o);
    }
  }
  return null;
}

export type NoteWriteOutcome = { ok: true } | { ok: false; error: string };

/** The record a note's anchor points at (`synth_0001:check.timing` → synth_0001). */
export function anchorRecord(anchor: string | null | undefined): string | null {
  if (!anchor) return null;
  const m = /^([A-Za-z0-9_][A-Za-z0-9_.-]{0,79})(?::check\.[A-Za-z0-9_.-]+)?$/.exec(anchor);
  return m ? m[1] : null;
}

async function invoke(
  tool: string,
  args: Record<string, unknown>,
  anchor: string | null = null
): Promise<NoteWriteOutcome> {
  const st = useStore.getState();
  const sid = st.currentSession?.id;
  if (!sid) return { ok: false, error: "No active session" };
  try {
    const res = await workbenchApi.invokeTool(sid, tool, args);
    const refused = noteRefusal(res?.result);
    if (refused) return { ok: false, error: refused };
  } catch (e) {
    return { ok: false, error: e instanceof Error ? e.message : String(e) };
  } finally {
    // The call is an event either way; the report shows the new note.
    void useStore.getState().loadActivity?.();
  }
  await useStore.getState().loadDesignReport();
  // A run report already open for the anchored record shows the change too.
  const rec = anchorRecord(anchor);
  if (rec && useStore.getState().artifactCache[`report:${rec}`]) void useStore.getState().loadRunReport(rec);
  return { ok: true };
}

export function writeUserNote(args: {
  key: string;
  kind: ReportNoteKind;
  body: string;
  anchor: string | null;
}): Promise<NoteWriteOutcome> {
  const payload: Record<string, unknown> = { key: args.key, kind: args.kind, body: args.body };
  if (args.anchor) payload.anchor = args.anchor;
  return invoke(TOOL_WRITE_NOTE, payload, args.anchor);
}

export function removeUserNote(key: string, anchor: string | null = null): Promise<NoteWriteOutcome> {
  return invoke(TOOL_REMOVE_NOTE, { key }, anchor);
}

/** A fresh key for a new user note (summary keeps the stable "summary"). */
export function newNoteKey(kind: ReportNoteKind, now: number = Date.now()): string {
  return kind === "summary" ? "summary" : `${kind}-${now.toString(36)}`;
}
