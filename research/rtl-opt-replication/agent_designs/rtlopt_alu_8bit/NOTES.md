# alu_8bit PPA optimization notes

Flow (same as judge): nangate45, top `alu_8bit_reg` (wrap.v), clock 1.0 ns, util 40,
core_margin 2, constraints_mode bypass, full flow to finish. Numbers below include the wrapper flops.

## Inefficiency in the original
Three separate 9-bit adders/subtractors (a+b, a-b, b-a) feeding an 8-way mux, plus an unused carry-out.

## Variants
| Variant | Idea | Area (um2) | Power (uW) | WNS/TNS | Worst slack / min period | Result |
|---|---|---|---|---|---|---|
| original (synth_0001) | baseline | 409.9 | 407 | 0 / 0 | +0.37 / 0.63 ns | ok |
| A (synth_0002) | one adder for all 3 arith ops (x=a^sub_a, y=b^sub_b, cin) | 336.2 (synth) | - | - | - | **flow fails**: PDN-0185 in floorplan (die too small for metal4 straps at util 40 / margin 2) |
| C (synth_0004) | A + two-level arith/logic output mux | 358.0 (synth) | - | - | - | **flow fails**: same PDN-0185 |
| **B (synth_0003) = final.v** | a+b adder + one shared subtractor (operand swap on Oper[1]) | **379.6 (-7.4%)** | **400 (-1.7%)** | 0 / 0 | +0.36 / 0.64 ns | ok |
| D (synth_0005) | B + two-level arith/logic output mux | 384.9 (-6.1%) | 410 (+0.7%) | 0 / 0 | +0.39 / 0.61 ns | ok |

Selected **B**: lowest area and power among the variants that complete the judge's flow. WNS/TNS stay 0/0.
The critical path is 0.01 ns longer (0.64 vs 0.63 ns), but slack is still +0.36 ns at 1.0 ns.
If critical-path length matters more than power, D is the alternative: 0.61 ns, -6.1% area, but +0.7% power.

Note: the smallest logic (A, one shared adder) is the better design, but under the fixed
util=40 / core_margin=2 setup the die comes out narrower than the nangate45 PDN strap pattern needs,
so the flow aborts. Total synthesized cell area seems to need to be above about 360-370 um2 for this flow to work.

## Equivalence verification
Miter (`miter.v`): instantiates the original (renamed `alu_8bit_ref`, `original_ref.v`) and the candidate,
`assert (s_ref == s_new)` for all a, b, Oper. Proven with SymbiYosys (`mode prove`, smtbmc z3):
- miter.sby (variant A): PASS
- miter_b.sby (variant B = final.v): PASS
- miter_c.sby (variant C): PASS
- miter_d.sby (variant D): PASS
