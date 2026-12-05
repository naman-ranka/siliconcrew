# PD Knob Catalog

Validated ORFS Make variables for `retry_pd(..., orfs_overrides_json="...")`.
Always start `retry_pd` at or before the stage that consumes the knob.

## Validated Knobs

| ORFS Variable | Earliest Stage | Example | Observed Effect |
|---|---|---|---|
| `CORE_UTILIZATION` | `floorplan` | `{"CORE_UTILIZATION": 55}` | Changes die size, power-grid fit, and tapcell count; safest floorplan knob |
| `PLACE_DENSITY` | `place` | `{"PLACE_DENSITY": 0.55}` | Controls placement spreading for timing/congestion trade-offs with fixed floorplan |
| `CTS_BUF_DISTANCE` | `cts` | `{"CTS_BUF_DISTANCE": 100}` | Changes clock-tree buffer spacing and clock skew/power |

## Avoid (Tried, No Reliable Effect Here)

- `ROUTING_LAYER_ADJUSTMENT`: observed `Global adjustment: 0%` in ORFS logs; do
  not recommend until a validated invocation exists.

## Rules

- Do not invent unvalidated ORFS variables — unknown overrides pass through
  unchecked and fail obscurely.
- `CORE_ASPECT_RATIO` and `CORE_MARGIN` are typed arguments on `start_synthesis`
  (use `core_margin >= 4` on tiny sub-30-cell blocks to avoid `PDN-0185`).
- After every `retry_pd` completes, call `compare_pd_runs(child_run_id)` to
  verify whether the knob actually helped.
