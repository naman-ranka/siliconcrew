// The checks whose FAIL makes a completed synthesis flow a failed run.
// Mirrors src/reports/adapters.py `_RUN_FAILING_CHECKS`: the runs list gets
// `failedChecks` computed server-side; this copy exists only for the
// get_synthesis_status payload a row Refresh applies, which carries raw
// `auto_checks`. Keep the two lists identical.
export const RUN_FAILING_CHECKS = ["timing", "signoff"] as const;

export function runFailingChecks(autoChecks: unknown): string[] {
  if (!autoChecks || typeof autoChecks !== "object" || Array.isArray(autoChecks)) return [];
  const a = autoChecks as Record<string, unknown>;
  return RUN_FAILING_CHECKS.filter((k) => String(a[k]) === "fail");
}
