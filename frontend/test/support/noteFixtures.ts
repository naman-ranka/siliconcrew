import type { ReportNote } from "@/types";

// Notes as the backend contract describes them (report.notes), written
// against the live spi_master payload's run ids.
export const AGENT_SUMMARY: ReportNote = {
  key: "summary",
  kind: "summary",
  body:
    "**At risk.** Timing closes with {{synth_0001:metric.worst_slack}} of margin and the gate sim passes " +
    "{{sim_0002:check.sim.gate}}, but `spi_master.v` changed after both ran.\n\n" +
    "![[synth_0001:metrics]]\n\nNext: re-run lint, sim and synthesis.",
  anchor: null,
  author: { actor: "agent", model: "claude-opus-5-5", surface: "chat" },
  written_at: "2026-12-05T01:30:00Z",
  outdated: false,
  outdated_reason: null,
  no_evidence: false,
  evidence: [{ ref: "synth_0001", state_at_write: "current", state_now: "stale" }],
  resolved: {
    "synth_0001:metric.worst_slack": {
      type: "metric", run_id: "synth_0001", id: "worst_slack", label: "Worst slack",
      value: 7.93, unit: "ns", qualifier: "TT (typical)", freshness: "stale", available: true,
    },
    "sim_0002:check.sim.gate": {
      type: "check", run_id: "sim_0002", id: "sim.gate", label: "Gate sim",
      verdict: "pass", detail: 'printed "TEST PASSED"', freshness: "stale", available: true,
    },
    "synth_0001:metrics": {
      type: "metrics", run_id: "synth_0001", freshness: "stale", available: true,
      items: [
        { id: "area", label: "Area", value: 1577.76, unit: "um2", better: "lower" },
        { id: "cells", label: "Cells", value: 171, unit: "", better: "lower" },
      ],
    },
  },
};

export const AGENT_ROW_NOTE: ReportNote = {
  key: "timing-analysis",
  kind: "analysis",
  body: "Hold margin {{synth_0001.sta_0001:check.timing}} is thin at the fast corner; worth a look before tape-out.",
  anchor: "synth_0001.sta_0001:check.timing",
  author: { actor: "agent", model: "claude-opus-5-5", surface: "chat" },
  written_at: "2026-12-05T01:29:00Z",
  outdated: true,
  outdated_reason: "synth_0001.sta_0001 went stale (spi_master.v changed)",
  no_evidence: false,
  evidence: [{ ref: "synth_0001.sta_0001", state_at_write: "current", state_now: "stale" }],
  resolved: {
    "synth_0001.sta_0001:check.timing": {
      type: "check", run_id: "synth_0001.sta_0001", id: "timing", label: "Timing (STA)",
      verdict: "pass", detail: "setup +7.925 ns · hold +0.453 ns", freshness: "stale", available: true,
    },
  },
};

export const USER_NOTE: ReportNote = {
  key: "question-1",
  kind: "question",
  body: "Do we need the 4-wire mode at all? See ![[sim_runs/sim_0001/plot.png]] and the old run {{synth_0000:metric.area}}.",
  anchor: null,
  author: { actor: "user", model: null, surface: "ui" },
  written_at: "2026-12-05T01:31:00Z",
  outdated: false,
  outdated_reason: null,
  no_evidence: false,
  evidence: [],
  resolved: {
    "sim_runs/sim_0001/plot.png": { type: "file", path: "sim_runs/sim_0001/plot.png", available: true },
    "synth_0000:metric.area": {
      type: "metric", run_id: "synth_0000", id: "area", label: "Area",
      value: 0, unit: "um2", freshness: null, available: false,
    },
  },
};

export const USER_SUMMARY: ReportNote = {
  key: "summary",
  kind: "summary",
  body: "My read: fine for the demo board, not for silicon yet.",
  anchor: null,
  author: { actor: "user", model: null, surface: "ui" },
  written_at: "2026-12-05T01:32:00Z",
  outdated: false,
  outdated_reason: null,
  no_evidence: true,
  evidence: [],
  resolved: {},
};

export const ALL_NOTES = [AGENT_SUMMARY, AGENT_ROW_NOTE, USER_NOTE, USER_SUMMARY];
