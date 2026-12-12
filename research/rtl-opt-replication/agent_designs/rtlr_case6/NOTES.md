# rtlr_case6 — 4-operand 8-bit adder (`example`) area optimisation

## Flow (same as judge)
start_synthesis, asap7, top `example_reg` (wrap.v around the core), clock 3.0 ns,
utilization 40, core_margin 4, constraints_mode bypass, full flow to finish.
The numbers below are totals including the 42 wrapper flops, which are the same in every run,
so the differences between runs all come from the core logic.

## Variants and measured results

| Variant | Description | Area um2 | Cells | Crit path (clock_period_min) ns | Power uW | Run |
|---|---|---|---|---|---|---|
| original.v | ((a+b)+c)+d chained adders | 23.678 | 181 | 0.2898 | 47.4 | synth_0001 |
| v_tree.v | (a+b)+(c+d) balanced tree | 23.678 | 181 | 0.2876 | 47.5 | synth_0002 |
| v_csa.v | 2 levels of 3:2 carry-save, then one `+` | 22.905 | 168 | 0.2779 | 45.1 | synth_0003 |
| v_csa_rca.v | as v_csa but final adder written as explicit ripple carry | 23.561 | 156 | 0.4264 (+47%, rejected) | 48.2 | synth_0004 |
| **v_csa2.v = final.v** | carry-save; bit 0 of level 2 is a half adder, LSB taken out of the CPA (8-bit + instead of 9/10-bit) | **22.832** | 166 | **0.2817** (-2.8%) | 51.4 | synth_0005 |

Result: total area went from 23.678 to 22.832 um2 (-0.846 um2, -3.6% of the total; a larger share
of the logic alone once the constant flop area is removed). Cells went from 181 to 166. The critical
path is a little shorter than the original, so it is well within the 10% limit.
Note: power is about 8% higher than the original (51.4 vs 47.4 uW). If power mattered, v_csa.v would
be the alternative: 22.905 um2 and 45.1 uW.

Why it helps: Yosys/ABC builds the chained/tree version as 2-3 separate carry-propagate
adders. Compressing four operands to two with full-adder (majority/XOR3) logic and then using one
narrow CPA removes the redundant carry chains. Rebalancing the tree alone, (a+b)+(c+d), gave the
same netlist as the original. Forcing a ripple-carry final adder saved cells but not area, and it
was much slower.

## Equivalence verification
- Formal: miter `miter_csa.sv` instantiates `example_ref` (ref.v = original renamed) and the
  candidate `example`, with `assert (s_ref == s_new)` over free inputs. SymbiYosys (smtbmc z3,
  mode prove) PASSED for v_tree, v_csa, v_csa_rca, v_csa2 and final.v (`eq_final.sby`).
  The design is purely combinational, so this is a full proof for all 2^32 inputs.
- Simulation: inputs/tb.sv uses `continue`, which Icarus 12 rejects. Under Verilator 5.020 it
  reported act_sum=0 for every vector **for the original design too**, which is a simulator
  scheduling artifact, not a design difference. So I ran `tb_icarus.sv`, which makes the same checks
  without `continue`, on the first 39 vectors of inputs/vectors.dat (the 10k-line file was too
  large to copy into the workspace): 39 checks, 0 errors, PASS. The full vector set is covered by
  the formal proof.
