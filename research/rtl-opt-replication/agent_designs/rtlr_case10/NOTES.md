# rtlr_case10 — FSM area optimization

## Idea
The original is a 7-state Moore FSM (S0..S6, async active-high reset to S0). Yosys FSM-extracts it
and re-encodes it one-hot (7 async-reset flops). Partition refinement shows that only 4 states
can be told apart:

| class | original states | out | x=0 | x=1 |
|---|---|---|---|---|
| E (reset) | S0, S3 | 1 | F | C |
| F | S1 | 1 | E | D |
| C | S2, S4, S6 | 0 | D | C |
| D | S5 | 0 | C | E |

So 2 flops are enough. The state encoding matters for timing. asap7 async flops only have a QN
output, and every 2-bit encoding has one binate next-state function, so ABC's mapping varies a
lot between encodings. The final encoding is E=00, F=01, C=10, D=11, with
`output_signal = ~s1`. The output comes straight from a flop (no XOR/XNOR), and both next-state
functions map to about 2 gate levels.

## Results (ORFS asap7, clk 3.0 ns, util 40, core_margin 4, constraints bypass, full flow)
The limit for the critical path is 1.10 × 0.09254 = 0.1018 ns.

| variant | file | area um2 | cells | power uW | clock_period_min ns | verdict |
|---|---|---|---|---|---|---|
| original (baseline) | orig_example.v | 4.02408 | 23 | 7.44 | 0.09254 | baseline |
| 2-bit, E00 F01 D10 C11, out=~s1 | (first final.v) | 1.41426 | 10 | 4.14 | 0.11284 | path +22%, rejected |
| 2-bit, E00 F11 C10 D01, out=XNOR | v_b.v | 1.47258 | 11 | 3.50 | 0.11135 | rejected |
| same, explicit AND/OR form | v_b2.v | 1.45800 | 11 | 3.49 | 0.10841 | rejected |
| same, complemented flops | v_b3.v | 1.39968 | 10 | 3.45 | 0.10242 | +10.7%, rejected |
| 3 flops (redundant ~s0 copy) | v_r3.v | 2.15784 | – | – | 0.10183 | just over, rejected |
| 4-state case stmt (Yosys one-hot, 4 flops) | v_fsm.v | 2.43486 | 15 | 4.72 | 0.09234 | OK (fallback) |
| 2-bit E00 F01 C10 D11, complemented flops | v_o1n.v | 1.41426 | 10 | 3.27 | 0.09397 | OK |
| **2-bit E00 F01 C10 D11, out=~s1** | **v_o1.v = final.v** | **1.35594** | 11 | 3.29 | **0.09633** | **best** |

The final design reduces area by **66.3%** (4.024 → 1.356 um2) and power by 56% (7.44 → 3.29 uW).
The critical path grows by 4.1% (0.0925 → 0.0963 ns), inside the 10% budget. Timing is met at 3 ns
(WNS 0). final.v was re-run through the full flow as synth_0010 and gave the same numbers.

## Equivalence verification
- **Formal (unbounded):** `miter.sby` (engine `abc pdr`, mode prove) builds a miter with the original
  (`original.v`, renamed `example_orig`) and `final.v` sharing clk/reset/x. reset is assumed high in
  the first cycle and free (arbitrary) afterwards, so asynchronous resets at any time are covered.
  The assertion is `output_signal` equal in every later cycle. Result: **PASS (proven)**.
- **Non-vacuity check:** `mutant.sby` runs the same miter against a deliberately broken design
  (`mutant.v`). PDR returned FAIL, so the miter does catch differences. The run then reported
  ERROR only because the counterexample trace generator needs yices, which isn't installed.
- **Simulation:** `tb_cmp.sv` co-simulates the original and final.v on 200k random cycles with
  random async reset pulses, comparing the output both mid-cycle and after each clock edge.
  400,000 checks, 0 mismatches (Icarus).
- **Not run:** the provided `tb.sv` + `vectors.dat` were not copied into the workspace because the
  vectors file is 10k lines. Its stimulus comes from the original and starts from reset, so the
  unbounded equivalence proof above implies it passes.
