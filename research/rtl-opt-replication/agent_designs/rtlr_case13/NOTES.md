# rtlr_case13 — mux_tree

## Result: no gain — final.v is the original, unchanged

`mux_tree` computes `y = sel ? 1 : a`, which is `y = sel | a`. Yosys/ABC already reduces the
original to one 2-input OR, so no RTL rewrite can lower the area further.

## Measured (asap7, top mux_tree_reg with wrap.v, 3.0 ns, util 40, core_margin 4, bypass, full flow to finish)

| Variant | run | area_um2 (incl. 3 wrapper DFFs) | cells | power | clock_period_min_ns | worst slack |
|---|---|---|---|---|---|---|
| original (mux2to1 instance) | synth_0001 | 1.06434 | 5 | 4.22 uW | 0.06081 | +2.939 ns |
| rewrite `assign y = sel \| a;` | synth_0002 | 1.06434 | 5 | 4.25 uW | 0.06237 | +2.938 ns |

The area is identical. The ~2.6% timing difference and the power difference are place-and-route
noise. Since the rewrite brings no gain, the original is delivered unchanged.

## Verification
- Formal: `miter.sby` (SymbiYosys, mode prove, smtbmc z3) asserts that the original and the
  `sel | a` rewrite give the same output for all inputs. Result: PASS (k-induction).
- Simulation: `tb_cmp.v` (Icarus) checks all 4 input combinations against both designs. Result: TEST PASSED.
- The supplied `tb.sv` could not run here. Icarus 12 rejects its `continue` statements. Under
  Verilator 5.020 it reports `act_y=0` for every vector, and it does so for the **original** design
  too, so this is a testbench/simulator problem, not a design problem.
  Only a 15-vector subset of vectors.dat was copied into the workspace (the full file has 10k lines);
  that subset covers all 4 input combinations.
- final.v is byte-for-byte the original, so it is equivalent by construction.
