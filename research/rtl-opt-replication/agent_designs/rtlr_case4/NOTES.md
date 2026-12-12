# rtlr_case4 — `example` (y=13x, z=25x, w=63x, 32-bit)

## Flow (same as judge)
start_synthesis, asap7, top `example_reg` (wrap.v), clock 3.0 ns, util 40, core_margin 4,
constraints_mode bypass, full flow to finish. Areas below are total post-route stdcell area
including the constant 128 wrapper flops (the flops are identical in every run, so the deltas are pure logic).

| Variant | Description | Area (um2) | Cells | Crit. path clock_period_min (ns) | Power (mW) | Verdict |
|---|---|---|---|---|---|---|
| original (synth_0001) | `13*x`, `25*x`, `63*x` | 162.26 | 1440 | 0.496 | 0.307 | baseline |
| v1 (synth_0002) | shared 5x: t5=x+4x; y=t5+8x; z=t5+4*t5; w=64x-x (width-trimmed) | 120.42 | 934 | 0.632 (+27%) | 0.259 | rejected: timing > +10% |
| **v2 (synth_0003)** | y=x+4x+8x, z=x+8x+16x, w=(x<<6)-x | **121.76** | 981 | **0.446 (-10%)** | 0.235 | **chosen → final.v** |
| v3 (synth_0004) | as v2 but explicit 3:2 CSA row + CPA per output | 124.09 | 1007 | 0.439 | 0.237 | slightly larger |

final.v matches v2 apart from comments. Result: total area **-40.5 um2 (-25%)** vs. the original, critical path
improved by 10%, power -23%.

Why it works: Yosys maps the generic constant `*` through its multiplier path, which costs much more than a
direct shift-add. With 3-term shift-add sums, Yosys builds one carry-save row plus one fast adder per output, and
63x becomes a single subtractor. Sharing the 5x term (v1) is about 1.3 um2 smaller still, but it chains two
carry-propagate adders, which made the critical path 27% longer, so it was rejected.

## Equivalence verification
- Formal: `miter.sv` instantiates `example_gold` (gold.v = original renamed) and the candidate, and asserts
  y/z/w are equal for a free 32-bit x. SymbiYosys `mode prove`, engine `abc pdr`: **PASS** for v1, v2, v3 and
  final.v (eq_final.sby). Negative control: bad.v, which deliberately differs from the original, gives an engine
  FAIL, so the miter does detect mismatches.
- Simulation: the provided tb.sv does not compile on Icarus (`continue`), and on Verilator 5.020 it reports all
  outputs as 0 **even for the unmodified original** (the `$sscanf` write to x does not update the combinational
  logic), so this is a simulator/TB artefact. tb_ivl.sv is the same check rewritten for Icarus. With a small
  hand-computed vectors.dat (0, 1, 3, 100000, 2^32-1), it passes on both original.v and final.v. The full
  10k-vector file was not copied into the workspace. The formal proof covers all 2^32 inputs.
