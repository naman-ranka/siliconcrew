// One plain-language line per activity event — "Simulation passed",
// "Synthesis started", "Wrote uart_tx.v", "Lint failed (verilator) · 3 errors".
// Used by every view of the event log (the IDE Activity dock and the agent
// shell's inline cards), so the same fact reads the same everywhere.
//
// Honesty rules: a verdict word ("passed", "failed", "clean") appears only
// when something authoritative says so — the run's own status from the Runs
// slice, or the verdict line the tool itself wrote. Otherwise the line says
// what is known ("finished", "started", "running"), never more.

import { prettifyToolName } from "@/lib/commandSurface";
import type { ActivityEvent, RunSummary } from "@/types";

/** Nouns for the tools a hardware designer sees most. Everything else gets
 *  the same name the ⌘K palette and Command Surface derive (prettifyToolName).
 *  Keys must name live tools (test/toolRegistry.coverage.test.ts). */
export const ACTIVITY_NOUNS: Readonly<Record<string, string>> = {
  linter_tool: "Lint",
  run_simulation: "Simulation",
  start_synthesis: "Synthesis",
  retry_pd: "P&R retry",
  write_spec: "Spec",
};

/** Tools that dispatch a background run: their call succeeding means the run
 *  STARTED, not that it finished. */
const DISPATCHERS = new Set(["start_synthesis", "retry_pd"]);

/** The synthesis-completion event the backend writes when a run ends (no
 *  agent call — `tool_call_id` "completion:<run_id>"). Not a callable tool. */
const SYNTH_COMPLETION = "synthesis_run";

const FILE_VERBS: Readonly<Record<string, string>> = {
  write_file: "Wrote",
  edit_file: "Edited",
  delete_file: "Deleted",
};

function nounFor(tool: string): string {
  return ACTIVITY_NOUNS[tool] ?? (prettifyToolName(tool) || tool);
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Lint's line from the reply's first line. Two writers exist: the agent
 *  tool ("Lint FAILED — 3 error(s), 0 warning(s) (engine: verilator):",
 *  "Lint clean. (engine: verilator)", "Syntax OK — ... (engine: iverilog)")
 *  and the ⌘K command ("failed (verilator) · 3 error(s), 0 warning(s)").
 *  The verdict word comes only from that text or the call's own error status. */
function lintLine(e: ActivityEvent): { text: string; failed: boolean } {
  const first = (e.resultSummary ?? "").split("\n", 1)[0] ?? "";
  const engine =
    /\(engine: ([\w-]+)\)/.exec(first)?.[1] ?? /^(?:passed|failed) \(([\w-]+)\)/.exec(first)?.[1];
  const errs = Number(/(\d+) error\(s\)/.exec(first)?.[1] ?? 0);
  const warns = Number(/(\d+) warning\(s\)/.exec(first)?.[1] ?? 0);
  let verdict: string;
  let failed = false;
  if (e.status === "error" || /^(Lint FAILED|failed)\b/.test(first)) {
    verdict = "Lint failed";
    failed = true;
  } else if (/^Lint clean\b/.test(first)) verdict = "Lint clean";
  else if (/^(Lint passed|passed)\b/.test(first)) verdict = "Lint passed";
  else if (/^Syntax OK\b/.test(first)) verdict = "Syntax OK";
  else verdict = "Lint finished";
  const counts = [errs ? plural(errs, "error") : null, warns ? plural(warns, "warning") : null]
    .filter(Boolean)
    .join(", ");
  return {
    text: `${verdict}${engine ? ` (${engine})` : ""}${counts ? ` · ${counts}` : ""}`,
    failed,
  };
}

export interface ActivityLine {
  text: string;
  /** The line reports a failure (a failed call, or a run/lint verdict of
   *  failed even though the call itself returned normally). */
  failed: boolean;
}

/**
 * The event's one-line summary. `run` is the event's run from the Runs slice
 * when the caller has it; its status is the only source of a sim verdict.
 */
export function activitySummary(e: ActivityEvent, run?: RunSummary | null): ActivityLine {
  const file = typeof e.args?.filename === "string" ? (e.args.filename as string) : "";
  const line = (text: string, failed = e.status === "error"): ActivityLine => ({ text, failed });

  if (e.status !== "running" && e.tool === "linter_tool") return lintLine(e);

  if (e.tool === SYNTH_COMPLETION) {
    if (e.status === "error") return line("Synthesis failed");
    return line(e.status === "ok" ? "Synthesis completed" : "Synthesis running");
  }

  const verb = FILE_VERBS[e.tool];
  if (verb) {
    const noun = prettifyToolName(e.tool);
    if (e.status === "running") return line(`${noun}${file ? ` · ${file}` : ""}`);
    if (e.status === "error") return line(`${noun} failed${file ? ` · ${file}` : ""}`);
    return line(file ? `${verb} ${file}` : `${verb} a file`);
  }

  const noun = nounFor(e.tool);
  if (e.status === "running") return line(`${noun} running`);
  if (e.status === "error") return line(`${noun} failed`);

  if (DISPATCHERS.has(e.tool)) return line(`${noun} started`);
  if (e.tool === "write_spec") {
    const mod = typeof e.args?.module_name === "string" ? (e.args.module_name as string) : "";
    return line(`Wrote spec${mod ? ` · ${mod}` : ""}`);
  }
  if (e.tool === "run_simulation") {
    // The run's own status is the verdict; the call returning normally is not.
    if (run && run.kind === "sim" && run.id === e.runId && run.status !== "running") {
      return line(`${noun} ${run.status}`, run.status === "failed");
    }
    return line(`${noun} finished`);
  }
  return line(noun);
}
