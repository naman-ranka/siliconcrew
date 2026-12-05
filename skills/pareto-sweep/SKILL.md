---
name: pareto-sweep
description: Characterise a verified design's power/performance/area frontier — find the timing cliff fast with run_sta, dispatch targeted parallel P&R points, judge architectural variants against the critical path, and report marginal points honestly. Load when asked to explore Fmax, operating points, or power/area trade-offs for a design that already passes verification.
license: Apache-2.0
---

# Sweeping the PPA frontier

Only sweep a design that **already passes verification**. Every reported number
must come from a tool report — never present an estimate as a measurement.

## Find the cliff fast, then dispatch targeted P&R points

1. **Run one clean baseline `start_synthesis`**, then use `run_sta` with
   what-if `clock_period_ns` values (~2 seconds per point, no re-P&R) to locate
   the exact `min_period_ns` cliff and inspect the worst paths.
2. **Dispatch targeted P&R points in parallel** around the real cliff (relaxed
   ~1.5x–2x for the power/area floor, tight points near `min_period_ns` where
   re-synthesis/sizing can still close timing). Start all runs before polling —
   synthesis runs asynchronously server-side.
3. **Sweep utilization** via `retry_pd(start_stage="floorplan", ...)` to find
   the highest routable utilization rather than settling for a loose default. If
   `PDN-0185` fires, use `pd-diagnosis`'s back-calculation (`cell_area /
   required_width²`).

## Architecture variants earn their place

Before writing a variant, read the critical path from `run_sta` so the change
breaks the actual bottleneck (e.g. pipelining a multiplier-accumulator path).
Keep a variant only if it sits on the Pareto frontier (better Fmax OR lower area
at equal or lower power); record and exclude dominated variants.

## Frontier honesty rules

- **Marginal slack:** flag tiny positive slack as `MARGINAL`, not a robust
  operating point.
- **Area definitions:** keep synthesis cell area and post-place/die area
  separate, each tied to its `run_id`. On small blocks area is often flat across
  the sweep — say so instead of narrating noise.
- **Failed runs are data:** include them in the table with their failure class.
- **Stop at walls:** negative slack at `run_sta(stage="floorplan")` is a
  process/RTL wall; `PDN-0185` at the recalculated utilization is a physical
  wall. Name the wall and stop sweeping.

## Deliverable

Write the sweep table to a workspace file with every `run_id`, settings,
measured PPA (including failures), the Pareto frontier, what actually limits the
design, and the operating range you would defend.
