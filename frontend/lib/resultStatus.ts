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
