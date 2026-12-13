# rtlr_case11 — `example` optimization notes

## Analysis
- Outer `if (x)`: inner `if (x | sel)` is always true when x=1 -> `result = a & b`; `sel` is functionally unused.
- Else branch (x=0): inner `if (x)` is always false -> `result = a | b`. The arithmetic path
  (`sum_result + diff_result + alu_result`, plus the adder/subtractor/alu instances) is dead logic
  (`sum_result` is even an undeclared 1-bit implicit net from a typo).
- So `result = x ? (a & b) : (a | b)`, i.e. per bit the majority function `maj(a, b, ~x)`.

## Variants (asap7, top example_reg via wrap.v, 3.0 ns clock, util 40, core_margin 4, bypass, full flow to finish)
| Run | Variant | Area (um^2, total incl. wrapper) | Cells | Power | clock_period_min_ns | Worst slack |
|---|---|---|---|---|---|---|
| synth_0001 | original.v (baseline) | 9.53532 | 58 | 19.9 uW | 0.09331 | +2.90669 |
| synth_0002 | final.v: `(a&b) \| ({8{~x}} & (a\|b))` | 9.53532 | 58 | 19.9 uW | 0.08949 | +2.91051 |
| synth_0003 | v_mux.v: `x ? a&b : a\|b` | 9.53532 | 58 | 19.9 uW | 0.08949 | +2.91051 |
| synth_0004 | v_inv.v: inverted-input form | 9.53532 | 58 | 19.9 uW | 0.09825 | +2.90175 |

Cell breakdown (same for all): 25 x DFFHQNx1 (wrapper: 8 a + 8 b + 1 x + 8 result; the sel flop is
removed because sel is unused) = 7.290 um^2, 24 x INVx1 (the QN-output inversions for the wrapper
flops) = 1.050, 8 x MAJx2 = 1.050, 1 x BUFx6f = 0.146.
Logic left after subtracting the wrapper flops: 2.245 um^2 for both the original and the rewrite.

## Result
**Area: no gain.** Yosys/ABC already removes the dead arithmetic and `sel` from the original, so the
original already maps to the minimal 8-MAJ structure. The rewrite gives the same area and power. Its
critical path is about 4% shorter (0.0895 vs 0.0933 ns), within placement noise. I deliver `final.v`
(the majority form) because it is clean source with the same area and a slightly shorter critical path.
It is not an area improvement. The published Yosys cell-count reduction only applies when you count
pre-optimization cells; after the ORFS flow there is nothing left to remove.

## Equivalence verification
- Formal: `formal/miter.sby` (SymbiYosys, smtbmc z3, mode prove) puts the original (renamed
  `example_ref`, in `formal/ref.v`) and `final.v` in a miter with `assert (r_ref == r_new)` over
  unconstrained x, sel, a, b. Result: PASS (k-induction proof). The design is combinational, so this
  covers every input combination.
- Simulation: the provided tb.sv does not compile in Icarus 12 (string methods), and under Verilator it
  reports act_result=0 for both the original and final.v, which is a TB/simulator scheduling artifact.
  `tb_iv.v` is an Icarus-compatible port of the same checks (same vectors.dat format). It ran on the
  first 39 vectors of inputs/vectors.dat: original PASS (sim_0006), final.v PASS (sim_0005), 0 errors.
