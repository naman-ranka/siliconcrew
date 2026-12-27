import type { ArtifactKey } from "@/lib/artifactKeys";
import { runIdFromPath } from "@/lib/openArtifact";
import type { ActivityEvent } from "@/types";

// Pure mapping: a finished tool call → the artifact it produced/touched (S5-1).
// Used by ToolCallCard ("Open <kind> →") and the inline action cards. Returns
// null whenever the mapping would be a guess — the button simply doesn't
// render; nothing opens on its own.

/** Run-id naming convention shared with the activity feed / run dirs:
 *  sim_0001, synth_0042, … (same `(sim|synth)_\d+` shape as
 *  openArtifact.runIdFromPath uses for run directories). */
export const RUN_ID_RE = /\b(?:sim|synth)_\d+\b/;

/** First run id mentioned in a blob of text (tool result, summary…). */
export function runIdFromText(text: string | null | undefined): string | null {
  if (!text) return null;
  return RUN_ID_RE.exec(text)?.[0] ?? null;
}

/** A result-record id as the backend accepts it (src/reports/model.py ID_RE). */
export const RECORD_ID_RE = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}$/;

const RECORD_LINE_RE = /\(record:\s*([A-Za-z0-9_][A-Za-z0-9_.-]{0,79})\)/g;
const RECORD_JSON_RE = /"record"\s*:\s*"([A-Za-z0-9_][A-Za-z0-9_.-]{0,79})"/;

/**
 * The report record a tool reply cites, or null. Two shapes, both written by
 * the tool itself (never inferred from prose): a trailing `(record: <id>)`
 * line (linter_tool) or a `"record": "<id>"` key in a JSON reply (cocotb,
 * plugin command tools). The LAST `(record: …)` line wins — it is appended.
 */
export function recordIdFromText(text: string | null | undefined): string | null {
  if (!text) return null;
  try {
    const parsed = JSON.parse(text) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      const rec = (parsed as Record<string, unknown>).record;
      return typeof rec === "string" && RECORD_ID_RE.test(rec) ? rec : null;
    }
  } catch {
    /* not (whole) JSON — try the line / key forms */
  }
  let last: string | null = null;
  for (const m of Array.from(text.matchAll(RECORD_LINE_RE))) last = m[1];
  if (last) return last;
  return RECORD_JSON_RE.exec(text)?.[1] ?? null;
}

function str(v: unknown): string | null {
  return typeof v === "string" && v.length > 0 ? v : null;
}

function firstStringArg(args: Record<string, unknown>, keys: string[]): string | null {
  for (const k of keys) {
    const v = str(args[k]);
    if (v) return v;
  }
  return null;
}

/** `+++ b/foo.v` (or `+++ foo.v`) target of a unified diff — edit_file's diff
 *  form carries no filename arg, only the diff itself. */
function fileFromUnifiedDiff(diff: string | null): string | null {
  if (!diff) return null;
  const m = /^\+\+\+\s+(?:b\/)?(\S+)/m.exec(diff);
  if (!m) return null;
  // "/dev/null" means the diff deletes the file — nothing to open.
  return m[1] === "/dev/null" ? null : m[1];
}

const SVG_RE = /\b[\w./-]+\.svg\b/;

/** One key per file for EVERY mutation tool (write/edit/patch must agree, or
 *  the same file opens under two tab keys — the dual-key class of bug
 *  migrateVcdTabKey exists for). Dashboards open in the interactive viewer
 *  (the sim is the point); everything else written opens as code. */
function mutationKey(file: string): ArtifactKey {
  return file.toLowerCase().endsWith(".dashboard.html")
    ? `interactive:${file}`
    : `code:${file}`;
}

/** One produced artifact from a `run_python_analysis` result payload. */
interface PyArtifact {
  path: string;
  kind: string;
  bytes?: number;
}

/**
 * `run_python_analysis` returns `{…, artifacts: [{path, kind, bytes}]}` where
 * kind ∈ image|data|text|vector|file. The card opens ONE primary artifact
 * (multi-artifact cards are deferred, PA9): the first with a rich viewer
 * (image → data → text), else the input script so there is always something to
 * open. Parses defensively — a non-JSON or shapeless result yields the script
 * fallback / null.
 */
function pythonAnalysisArtifactKey(
  args: Record<string, unknown>,
  resultText?: string | null
): ArtifactKey | null {
  let artifacts: PyArtifact[] = [];
  if (resultText) {
    try {
      const parsed = JSON.parse(resultText) as { artifacts?: unknown };
      if (Array.isArray(parsed.artifacts)) {
        artifacts = parsed.artifacts.filter(
          (a): a is PyArtifact =>
            !!a && typeof (a as PyArtifact).path === "string" && typeof (a as PyArtifact).kind === "string"
        );
      }
    } catch {
      // Not JSON (or truncated) — fall through to the script fallback.
    }
  }
  const pick = (kind: string) => artifacts.find((a) => a.kind === kind);
  const primary = pick("image") ?? pick("data") ?? pick("text");
  if (primary) return `${primary.kind}:${primary.path}`;
  // vector/file artifacts have no rich viewer → open the input script instead.
  const script = firstStringArg(args, ["script_file"]);
  return script ? `code:${script}` : null;
}

/**
 * Which artifact a finished tool call produced, per tool. This is the one map
 * the catalog cannot supply: it is arg-and-result shaped, not policy — only
 * this file knows that `waveform_tool`'s `vcd_file` names a run's waveform.
 *
 * NOT total, by design: a tool with no entry (and any entry that cannot find
 * its reference) yields null and the "Open …" button simply does not render —
 * an honest absence, never a guess. What IS enforced by
 * test/toolRegistry.coverage.test.ts is that every key here is still a live
 * tool, so a renamed or merged tool takes the button down loudly.
 *
 *   write_file / edit_file (either form)           → code:<file>
 *   write_spec / read_spec                         → spec
 *   run_simulation                                 → wave:<runId from result>
 *                                                    (report:<runId> when it recorded no VCD)
 *   start_synthesis / retry_pd / get_synthesis_metrics /
 *   read_stage_report                              → report:<runId from args|result>
 *   get_design_report                              → report (the design report)
 *   get_run_report                                 → report:<run_id arg>
 *   any other tool whose reply cites a record      → report:<record id>
 *   schematic_tool                                 → schematic:<svg name> (if extractable)
 *   waveform_tool                                  → wave:<runId> (vcd_file in a run dir)
 */
type ArtifactResolver = (
  args: Record<string, unknown>,
  resultText?: string | null
) => ArtifactKey | null;

const mutationArtifact: ArtifactResolver = (args) => {
  const file = firstStringArg(args, ["filename", "target_file", "file", "path"]);
  return file ? mutationKey(file) : null;
};

const specArtifact: ArtifactResolver = () => "spec";

const simArtifact: ArtifactResolver = (_args, resultText) => {
  const runId = runIdFromText(resultText);
  if (!runId) return null;
  // The tool's own JSON reply says when the run recorded no VCD (`vcdPath: ""`:
  // no $dumpvars, or a compile failure) — then the run's report is the
  // artifact, never a waveform button that opens "No waveform".
  return simRecordedNoVcd(resultText) ? `report:${runId}` : `wave:${runId}`;
};

/** True only when the result is the run_simulation JSON and it says no VCD. */
function simRecordedNoVcd(resultText: string | null | undefined): boolean {
  if (!resultText) return false;
  try {
    const parsed = JSON.parse(resultText) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      const vcd = (parsed as Record<string, unknown>).vcdPath;
      return vcd === "" || vcd === null;
    }
  } catch {
    /* prose or truncated — no claim either way */
  }
  return false;
}

const reportArtifact: ArtifactResolver = (args, resultText) => {
  const runId = runIdFromText(str(args.run_id)) ?? runIdFromText(resultText);
  return runId ? `report:${runId}` : null;
};

/** A DRC or LVS has its own report, under the synthesis run it checked. */
const layoutCheckArtifact: ArtifactResolver = (_args, resultText) => {
  const id = /\bsynth_\d+\.(?:drc|lvs)_\d+\b/.exec(resultText ?? "")?.[0];
  return id ? `report:${id}` : null;
};

export const TOOL_ARTIFACT_RESOLVERS: Readonly<Record<string, ArtifactResolver>> = {
  write_file: mutationArtifact,

  // One tool, two forms: an exact replacement names its file, a patch only
  // carries the diff, and both must land on the same tab key as write_file.
  edit_file: (args) => {
    const file =
      firstStringArg(args, ["filename", "target_file"]) ??
      fileFromUnifiedDiff(str(args.unified_diff));
    return file ? mutationKey(file) : null;
  },

  write_spec: specArtifact,
  read_spec: specArtifact,

  run_simulation: simArtifact,

  start_synthesis: reportArtifact,
  retry_pd: reportArtifact,
  get_synthesis_metrics: reportArtifact,
  read_stage_report: reportArtifact,
  run_drc: layoutCheckArtifact,
  run_lvs: layoutCheckArtifact,

  get_design_report: () => "report",
  get_run_report: (args) => {
    const id = str(args.run_id)?.trim() ?? null;
    return id && RECORD_ID_RE.test(id) ? `report:${id}` : null;
  },

  schematic_tool: (args, resultText) => {
    const svg =
      SVG_RE.exec(str(args.output_file) ?? "")?.[0] ??
      SVG_RE.exec(resultText ?? "")?.[0] ??
      null;
    return svg ? `schematic:${svg}` : null;
  },

  waveform_tool: (args) => {
    // Run-scoped VCDs share the run's tab; any other VCD opens by path —
    // the path-backed key is exact, so no run attribution is guessed.
    const vcd = str(args.vcd_file);
    if (!vcd) return null;
    const runId = runIdFromPath(vcd);
    return runId ? `wave:${runId}` : `wavefile:${vcd}`;
  },

  build_interactive_sim: (args) => {
    // The openable thing at build time is the websim artifact itself (the
    // dashboard usually doesn't exist yet); it's JSON → data viewer. The
    // artifact name is deterministic from the tool's own arg — never
    // scraped from result prose.
    const top = firstStringArg(args, ["top_module"]);
    return top ? `data:${top}.websim.json` : null;
  },

  run_python_analysis: pythonAnalysisArtifactKey,
};

/** Map a tool call (+ its result text) to the ArtifactKey it produced. */
export function artifactKeyForToolCall(
  toolName: string,
  args: Record<string, unknown>,
  resultText?: string | null
): ArtifactKey | null {
  const key = TOOL_ARTIFACT_RESOLVERS[toolName]?.(args, resultText) ?? null;
  if (key) return key;
  // A tool with no artifact of its own may still have left a report record
  // (lint, formal, cocotb, plugin command tools): open that.
  const record = recordIdFromText(resultText);
  return record ? `report:${record}` : null;
}

/** Same mapping for an activity event — the event's structured runId (when the
 *  backend already extracted one) beats re-parsing the summary text. */
export function artifactKeyForActivity(
  event: Pick<ActivityEvent, "tool" | "args" | "resultSummary" | "runId">
): ArtifactKey | null {
  // Structured runId FIRST: the regex takes the first match, and a summary
  // like "regressed vs synth_0001" must not beat the event's own run id.
  const hint = event.runId
    ? `${event.runId} ${event.resultSummary ?? ""}`
    : event.resultSummary;
  return artifactKeyForToolCall(event.tool, event.args ?? {}, hint);
}
