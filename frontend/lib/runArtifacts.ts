import { parseArtifactKey } from "@/lib/artifactKeys";
import type { RunSummary } from "@/types";

// One rule for every surface that offers "Open waveform" / "Open layout"
// (Runs table, agent artifact index, chat tool cards, activity feed, ⌘P):
// the affordance is live only when the run's artifact really exists. The
// backend computes `waveform` / `layout` availability on read (GET /runs);
// absent fields mean "unknown" and keep the old behaviour — never a guess.

export type Availability = { available: true } | { available: false; reason: string };

const AVAILABLE: Availability = { available: true };

function terminal(r: RunSummary): boolean {
  return r.status === "passed" || r.status === "failed";
}

/**
 * Why THIS sim run has no waveform — branched on the run's recorded failure so
 * the hint diagnoses the actual cause (dev#51 (3): a compile_failed run was told
 * to "add $dumpvars" even though iverilog never ran). The $dumpvars hint is
 * reserved for runs whose simulation actually executed (passed, or test_failed)
 * yet dumped nothing.
 */
export function noVcdDetail(run: RunSummary): string {
  const failure = run.failure;
  if (run.status === "failed" && failure?.type === "compile_failed") {
    return (
      "Compilation failed — the simulation never ran, so no VCD could exist. " +
      "Fix the compile error (see this run in the Runs panel) and re-run."
    );
  }
  if (run.status === "failed" && failure?.type && failure.type !== "test_failed") {
    // sim_failed (runtime crash) or a typed resolution failure (e.g. post-synth
    // netlist missing): name it honestly instead of guessing at $dumpvars.
    const firstLine = failure.firstFailureLine ? ` — ${failure.firstFailureLine}` : "";
    return `This run failed before producing a waveform (${failure.type})${firstLine}.`;
  }
  return "This run produced no VCD dump — add $dumpvars to the testbench and re-run.";
}

/** Title + detail for a run whose waveform can't be shown, or null when the
 *  backend says it exists (or didn't say). */
export function waveformUnavailable(run: RunSummary): { title: string; detail: string } | null {
  if (!terminal(run)) {
    return { title: "No waveform yet", detail: "The waveform appears when this run finishes." };
  }
  const w = run.waveform;
  if (!w || w.available) return null;
  switch (w.reason) {
    case "not_included":
      return {
        title: "Waveform not included in this example",
        detail:
          "Example bundles ship the run records but not their waveforms (VCDs are large and regenerable). Re-run the simulation to record one.",
      };
    case "missing":
      return {
        title: "Waveform file is gone",
        detail: `This run recorded ${run.vcdPath || "a VCD"}, but it is no longer on disk. Re-run the simulation to record it again.`,
      };
    default:
      return { title: "No waveform for this run", detail: noVcdDetail(run) };
  }
}

/** Title + detail for a synth run whose layout can't be shown, or null. */
export function layoutUnavailable(run: RunSummary): { title: string; detail: string } | null {
  if (!terminal(run)) {
    return { title: "No layout yet", detail: "The GDS appears once this run finishes place & route." };
  }
  const l = run.layout;
  if (!l || l.available) return null;
  if (l.reason === "not_fetched") {
    return {
      title: "Layout not included in this example",
      detail:
        "This example's GDS lives in the public templates bucket and isn't downloaded here — re-run synthesis, or fetch the example binaries (make fetch-bundles).",
    };
  }
  return {
    title: "No layout for this run",
    detail:
      run.status === "failed"
        ? "This run failed before writing a GDS."
        : "This run didn't write a GDS (it may have stopped before the final stage).",
  };
}

/** Can the artifact behind `key` be opened? Only `wave:<run>` and
 *  `layout:<run>` are checked; everything else (and any run the store doesn't
 *  know) is treated as available. */
export function artifactAvailability(key: string, runs: RunSummary[]): Availability {
  const parsed = parseArtifactKey(key);
  if (!parsed || !parsed.ref) return AVAILABLE;
  if (parsed.kind !== "wave" && parsed.kind !== "layout") return AVAILABLE;
  const run = runs.find((r) => r.id === parsed.ref);
  if (!run) return AVAILABLE;
  const why = parsed.kind === "wave" ? waveformUnavailable(run) : layoutUnavailable(run);
  return why ? { available: false, reason: why.title } : AVAILABLE;
}

/** The artifact a run opens to by default: its waveform for a sim that has
 *  one, else its run report — so clicking a row never lands on a dead end. */
export function primaryArtifactKey(r: RunSummary): string {
  if (r.kind === "sim" && artifactAvailability(`wave:${r.id}`, [r]).available) return `wave:${r.id}`;
  return `report:${r.id}`;
}
