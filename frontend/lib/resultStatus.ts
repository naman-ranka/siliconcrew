// Whether a tool reply's status names a failure — the client's mirror of the
// backend's `classify_result_status` (api.py), which decides the activity
// event's "error". The two must agree, or a call the activity log shows as
// failed reads as a green check in the chat (a timed-out cocotb run folding
// into "✓ Ran 3 steps").
//
// The question is "did the tool CALL fail", not "did the design pass": domain
// verdicts like `test_passed` or `queued` are not failures, and a status this
// code has never seen is not one either.

const FAILURE_STATUSES = new Set(["timeout", "cancelled", "rejected", "denied"]);

export function isFailureStatus(status: string | null | undefined): boolean {
  const s = (status ?? "").trim().toLowerCase();
  return s.includes("fail") || s.includes("error") || FAILURE_STATUSES.has(s);
}

/** The word a failed call's line uses: a timeout "timed out" and a quota or
 *  permission refusal "rejected"/"denied" — never the blanket "failed", which
 *  would tell a designer their design broke when the platform said no. */
export function failureWord(status: string | null | undefined): string {
  switch ((status ?? "").trim().toLowerCase()) {
    case "timeout":
      return "timed out";
    case "rejected":
      return "rejected";
    case "denied":
      return "denied";
    case "cancelled":
      return "cancelled";
    default:
      return "failed";
  }
}

/** The top-level `status` of a tool's JSON reply, from text that may be cut
 *  short (the activity log keeps the first 500 characters). Null when the
 *  reply is not JSON or names no status. */
export function replyStatus(text: string | null | undefined): string | null {
  const t = (text ?? "").trim();
  if (!t.startsWith("{")) return null;
  try {
    const parsed = JSON.parse(t) as unknown;
    if (parsed && typeof parsed === "object") {
      const s = (parsed as Record<string, unknown>).status;
      return typeof s === "string" && s.trim() ? s.trim() : null;
    }
    return null;
  } catch {
    // Cut short: best effort, the first "status" key in the text (tools
    // write theirs at or near the top).
    return /"status"\s*:\s*"([^"]+)"/.exec(t)?.[1]?.trim() || null;
  }
}
