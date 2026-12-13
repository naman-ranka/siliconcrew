# rtlr_case3 — `example` (y=9x, z=23x, w=81x, 32-bit)

## Final design (final.v)
Shared shift-add, 3 adders total:
- y = x + (x<<3)            (9x)
- w = y + (y<<3)            (81x = 9*9x)
- z = (x<<5) - y            (23x = 32x - 9x)

## Flow (same as judge)
start_synthesis asap7, top example_reg (wrap.v), 3.0 ns, util 40, core_margin 4,
constraints_mode bypass, full flow to finish. Areas include the 128 constant wrapper flops.

| Variant | Description | Area um2 | Cells | clock_period_min ns | Power mW |
|---|---|---|---|---|---|
| original (synth_0001) | 9*x, 23*x, 81*x | 155.96 | 1414 | 0.5075 | 0.291 |
| **final (synth_0002)** | shared: y=x+8x, w=y+8y, z=32x-y | **103.75** | **801** | **0.5565 (+9.7%)** | 0.245 |
| v_b (synth_0003) | y shared for z; w = x+16x+64x separately | 110.55 | 875 | 0.5797 | 0.239 |
| v_c (synth_0004) | all independent shift-add (z=16x+8x-x) | 123.29 (synth) | 968 | – | – |
| v_d (synth_0005) | y=9*x, w=9*y, z=32x-y (let yosys do consts) | 115.25 (synth) | 970 | – | – |
| v_e (synth_0006) | final with hand-trimmed adder widths | 103.75 | 801 | 0.5565 | 0.245 |

Area drops by 52.2 um2 (-33% total, a much larger share of the combinational logic alone,
since the wrapper flops are constant). Cell count drops 1414 -> 801. Power is down 16%.
The critical path (endpoint w[29], the y->w adder chain) grows 0.5075 -> 0.5565 ns = +9.66%,
which is inside the 10% budget. The flow is deterministic: v_e is written differently
but produced identical numbers. The w path needs 2 additions in every
decomposition (81 has 3 CSD terms). The non-chained alternatives (v_b) were both larger
and slower, so the shared form is the best variant I found.

## Equivalence verification
- Formal: miter `formal/miter.sv` instantiates the original (renamed `example_ref`,
  formal/orig_ref.v) and final.v, and asserts y/z/w are equal for an unconstrained x.
  `formal/miter_abc.sby` (abc pdr, mode prove): **PASS** (full proof).
  (The smtbmc/z3 run on the multipliers was too slow and did not finish, so I used abc pdr.)
- Simulation: tb_rand.sv, 200,000 vectors (walking-1s/0s, 0, all-ones, random) comparing
  final vs original: 0 errors, TEST PASSED (sim_0001).
  I could not copy the provided vectors.dat into the workspace (binary file). The formal
  proof covers every input, so the provided tb must also pass.
