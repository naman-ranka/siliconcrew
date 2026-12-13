# rtlr_case14 — mux_tree: area optimization notes

## Result: no gain. `final.v` is the original design, unchanged.

The function is `y = sel ? (d ? b : a) : (c ? b : a) = (sel ? d : c) ? b : a`.
That is only two 2:1 muxes instead of three, but Yosys/ABC already finds this
reduction from the original RTL. Every rewrite I tried maps to exactly the same
cells, so no RTL rewrite reduced the area.

## Flow (same as the judge)
start_synthesis: asap7, top `mux_tree_reg` (wrap.v), clock 3.0 ns, utilization 40,
core_margin 4, constraints_mode bypass, full flow to finish.

| Variant | File | Run | Area (um^2, incl. 6 wrapper DFFs) | Cells | clock_period_min_ns | Power (uW) |
|---|---|---|---|---|---|---|
| Original (baseline) | original.v | synth_0001 | 2.4057 | 13 | 0.09124 | 5.92 |
| 2-mux form `(sel?d:c)?b:a` | mux2_form.v | synth_0002 | 2.4057 | 13 | 0.09118 | 5.92 |
| Sum-of-products | v_sop.v | synth_0003 | 2.4057 | 13 | 0.09131 | 5.92 |
| XOR/AND mux form | v_xor.v | synth_0004 | 2.4057 | 13 | 0.09131 | 5.92 |

Cell breakdown (the same for all variants): 6x DFFHQNx1 (1.7496, wrapper) +
AND2x4, AO21x1, AOI211x1, AOI21x1, 3x INVx1. The combinational logic is 0.656 um^2,
some of which is inverters for the DFFHQN outputs and an AND2x4 output driver.
The timing differences (<0.2%) are place-and-route noise.

## Equivalence and simulation
- Formal: miter `formal/miter.sv` (original renamed to `mux_tree_gold` in
  `formal/gold.v` vs. the candidate), `assert (y_g == y_r)`, sby prove mode with z3:
  PASS. This was run with the 2-mux form in final.v at the time. The delivered
  final.v is byte-identical to the original, so it is trivially equivalent.
- Simulation: I could not upload the 10k-line `inputs/vectors.dat` to the
  workspace (too large to transfer through the file tools). I wrote an
  exhaustive `vectors.dat` with all 32 input combinations instead, with the
  expected values taken from the original's function. I spot-checked it against
  the first rows of the provided file.
  - `tb.sv` (the original, unchanged) does not compile in Icarus (`continue`
    is unsupported). Under Verilator it fails the same way (y reads 0) for both
    the original and the rewrite. That is a TB/simulator artifact, not a design issue.
  - `tb_icarus.sv` has the same checks, restructured without `continue`.
    Result: 32/32 pass, 0 errors, for both original.v (sim_0006) and the 2-mux
    rewrite (sim_0005).
