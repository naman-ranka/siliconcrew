# comparator_16bit – RTL-OPT notes

## Flow / caveat
Judge setup (nangate45, top comparator_16bit_reg, 1.0 ns, util 40, core_margin 2, bypass)
**fails at floorplan PDN (PDN-0185: die too narrow for metal4 straps)** for the original
as well as for the rewrite — the block is too small. Both reached synth only there
(synth area: original 248.444 um^2 / 83 cells, shared-lt rewrite 248.444 / 82 cells).
For full-flow PPA numbers I therefore used identical settings except **utilization 10**.

## Variants (full flow, util 10, all else per judge setup; area = synth_stat incl. wrapper flops)
| Variant | Description | Area um^2 | Cells | Power uW | Worst slack ns | Min period ns |
|---|---|---|---|---|---|---|
| original (synth_0003) | `==`, `>`, `<` | 248.444 | 83 | 359 | +0.62 | 0.38 |
| v1 shared (synth_0002, synth only) | eq, gt; lt=~(gt|eq) | 248.444 | 82 | – | – | – |
| v_sub (synth_0004) | 17-bit subtract borrow for lt | 278.236 | 95 | 379 | +0.63 | 0.37 |
| **v_tree (synth_0005) = final.v** | radix-2 (gt,eq) prefix tree, lt=~(gt|eq) | **244.454** | 89 | **358** | +0.62 | 0.38 |
| v_tree2 (synth_0006) | (gt,lt) tree, eq=~(gt|lt) | 281.162 | 140 | 382 | +0.62 | 0.38 |

Result: final.v (v_tree) gives about 1.6% less area (‑3.99 um^2, all of it in the
comparator logic, because the wrapper flops are identical) and slightly lower power. Timing is unchanged (0 WNS/TNS,
0.38 ns critical path). The gain is small: Yosys/ABC already
shares most of the logic between the three original comparators.

## Equivalence
Miter `miter.sv` (original renamed `comparator_16bit_orig` vs candidate, immediate
assert that all three outputs match), proven with SymbiYosys `mode prove`, smtbmc z3:
PASS for final.v (miter.sby), v_tree (miter_tree.sby), v_tree2 (miter_tree2.sby).
The design is purely combinational with 32 inputs, so the SMT proof covers every
input combination. final.v also passes a Verilator lint.
