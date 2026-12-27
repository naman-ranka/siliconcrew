---
name: pd-diagnosis
description: Diagnose and fix physical-design failures — negative slack, congestion, routing DRCs, PDN errors. Classify cell-delay vs. wire-delay walls with run_sta and stage reports before tuning knobs or editing RTL. Load whenever timing is not met or a synthesis run fails in floorplan, placement, CTS, routing or power-grid generation.
license: Apache-2.0
---

# Diagnosing a physical-design failure

Timing and physical failures leave distinct fingerprints. Read the fingerprint
before launching another synthesis run.

## Gather evidence in this order

1. `get_synthesis_status` — which stages completed vs. failed (`floorplan` vs.
   `route` are completely different failures).
2. `run_sta` — **seconds, no re-P&R.** Time `stage="floorplan"` (zero wire
   parasitics) vs. `stage="finish"` (extracted SPEF) to see signed setup/hold
   slack and the exact critical gate path.
3. `read_stage_report` — structured summaries for `cts` (timing/skew), `grt`
   (per-layer usage/overflow/wirelength), and `route` (DRC counts).
4. `get_synthesis_metrics` — signed worst slack and PPA (never trust clamped
   `report_wns = 0`).
5. `run_drc` and `run_lvs` — for a run that finished, on sky130hd or gf180:
   an independent check of the final layout. The flow's own route DRC covers
   only what the router drew; power-grid spacing, shorts and opens show here.
6. `search_logs_tool` — last, for PDN errors or raw ORFS warnings not in the
   structured readers.

## Classify the failure

- **Negative slack already at `floorplan` (`run_sta(stage="floorplan")`).**
  Cell delay alone exceeds the clock period: a process/RTL wall that no physical
  knob can close. Shorten combinational depth, pipeline the critical path, or
  report the achieved Fmax as the honest limit.
- **Positive at `floorplan`, negative only after `cts`/`route`.** Wire
  parasitics or placement congestion. Tune physical knobs (`retry_pd`) rather
  than rewriting RTL.
- **Congestion.** Per-layer overflow in `read_stage_report(stage="grt")` means
  placement cannot be routed as-is: lower utilization or adjust aspect ratio
  (persistent congestion at moderate utilization points to routing-hostile RTL
  such as a wide crossbar/mux tree).
- **`PDN-0185`.** Floorplan too small for the power grid, not a timing issue.
  Read the required die width from the error and compute the maximum fitting
  utilization: `cell_area / required_width²`. Retry there — never drop
  utilization to a token few percent.

## Retry and stop cleanly

Use `retry_pd` to branch a child from the earliest stage that consumes your
knob (see `references/pd_knob_catalog.md`; never invent unvalidated ORFS
variables). Judge every child with `compare_pd_runs` — accept it only if the
target improved with defensible area/power trade-offs.

If 2–3 physical retries do not move the target metric, stop tuning physics: go
back to RTL or report the best measured operating point honestly.
