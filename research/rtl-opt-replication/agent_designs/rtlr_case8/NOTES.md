# rtlr_case8 — inefficient_multiplier area optimization

## Flow (same as judge)
`start_synthesis`, platform asap7, top `inefficient_multiplier_reg` (wrap.v), clock 3.0 ns,
utilization 40, core_margin 4, constraints_mode bypass, full flow to `finish`.
Area below = total stdcell area reported (includes the 49 wrapper DFFs = 14.288 um^2, a constant);
"logic" = total − 14.288.

## Results
| Variant | Description | Area um^2 (logic) | Cells | Crit path ns (clock_period_min) | Power uW | Run |
|---|---|---|---|---|---|---|
| original | golden reference | 48.901 (34.613) | 435 | 0.5757 | 72.4 | synth_0001 |
| v1 | mux operands, `a*b` (16-bit) | 48.901 (34.613) | 435 | 0.5757 | 72.4 | synth_0002 |
| v2 | AND-array + `+` adder tree | 54.967 (40.678) | 465 | 0.6478 | 77.6 | synth_0003 |
| v3 | carry-save array, explicit ripple CPA | 42.063 (27.775) | 347 | 0.7209 (+25%, rejected) | 62.1 | synth_0004 |
| v4 | Wallace CSA tree (4 lvls), ripple CPA | 43.609 (29.320) | 366 | 0.7046 (+22%, rejected) | 60.8 | synth_0005 |
| v5 | Wallace CSA tree, `+` CPA | 45.694 (31.405) | 390 | 0.5170 (−10%) | 69.4 | synth_0006 |
| **v6 = final** | **7-row carry-save array, `+` CPA** | **42.967 (28.679)** | **358** | **0.6023 (+4.6%)** | **66.4** | synth_0007 |
| v7 | two 4-row arrays + 4:2 merge, `+` CPA | 47.706 (33.417) | 422 | 0.5813 | 69.7 | synth_0008 |

**Final (v6): total area −12.1% (48.90 → 42.97 um^2), logic area −17.1% (34.61 → 28.68),
cells 435 → 358, power −8%, critical path +4.6% (within the 10% budget).** Timing met at 3 ns in all runs.

## Observations
- The original's 32-bit widening is already removed by Yosys (v1 is identical in area to the original),
  so the "obvious" cleanup gives nothing. The gain comes from the multiplier architecture.
- Yosys' default `$mul` mapping produced 36 FA + 36 HA plus extra glue. Writing the product as an
  explicit bit-level carry-save array (XOR3 / majority, which Yosys `extract_fa` maps to FAx1/HAxp5)
  gives the textbook 48 FA + 8 HA, with partial-product ANDs merged with the operand mux (AO32).
- A pure array with a ripple CPA (v3) is smallest but 25% slower. Keeping the CSA rows and using `+`
  for the final carry-propagate adder (v6) recovers most of the speed for ~0.9 um^2.
- Trees (v4/v5/v7) cost more half adders and glue logic, so they are bigger than the array.

## Equivalence verification
- Miter `miter.sv` instantiates the golden design (renamed `orig_ref`, `orig_ref.v`) and the candidate,
  and asserts `p_ref == p_new` for all inputs. Proven with SymbiYosys `mode prove`, engine `abc pdr`:
  - `eq_final.sby` (final.v): PASS. `eq_v6.sby`, `eq_v3.sby`: PASS. `eq_v1.sby` (smtbmc z3, k-induction): PASS.
  - Sanity check: a mutant (`bug.v`, one AND turned into OR) was reported FAIL by the same setup
    (`eq_bug.sby`), so the miter catches real mismatches.
- Simulation (Icarus, `tb_cmp.v`): exhaustive over all 65,536 (x,y) operand pairs on both sel=1 and sel=0
  paths (unselected operands randomized), compared against both the original and x*y, plus the
  first 79 vectors of inputs/vectors.dat: 131,151 checks, 0 errors.
- Note: the provided `tb.sv` doesn't compile on Icarus 12 (`continue`), and under Verilator 5.020 it
  reports act_product=0 for the *original* design too, so on this server the failure is in the
  testbench/simulator setup, not the RTL. The design is purely combinational with the same port
  list, so it is a drop-in replacement for that testbench.
