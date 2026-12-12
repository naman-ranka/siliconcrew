# divider_16bit optimization notes

## Analysis
The original is a non-restoring divider that carries a 16-bit partial remainder
(16 stages of 16-bit add/sub + final 16-bit correction add). The sign test happens
*after* the shift, but for B >= 1 the partial remainder always stays in [-B, B)
(|R| <= 255), so bit 31 after the shift equals the sign of R. That makes it a
textbook non-restoring divider: result = A / B, odd = A % B (always < 256).
B == 0 is a special case: nothing is ever added or subtracted, so
odd = A and result = {15'h7fff, ~A[15]}.

The inefficiency: the remainder datapath is 16 bits wide, but 9 bits are enough.
Synthesis cannot see this because it needs the range invariant above.

## Variants (nangate45, 1.0 ns clock, util 40, core_margin 2, constraints bypass,
## full flow to finish, wrap.v top `divider_16bit_reg`)
| Variant | Run | Area um2 | Power mW | WNS ns | TNS ns | Tmin ns | cells |
|---|---|---|---|---|---|---|---|
| original | synth_0001 | 2871.2 | 6.57 | -5.45 | -125.61 | 6.45 | 2039 |
| v1_restoring.v: 8-bit remainder, 9-bit trial subtract + mux, B==0 override | synth_0002 | 1937.5 | 3.93 | -5.08 | -74.19 | 6.08 | 1297 |
| **v2_nr.v = final.v**: non-restoring, 9-bit signed remainder, 9-bit final correction, B==0 override | synth_0003 | **1733.0** | **3.84** | -5.23 | -76.83 | 6.23 | 1049 |

The area figures include the constant wrapper flops. Compared with the original,
final.v has 39.6% less area (about 1138 um2 saved), 41.6% less power,
WNS that is 0.22 ns better and TNS that is 39% better. v1 has slightly better
timing, but v2 has clearly lower area and power and still beats the baseline on
timing, so v2 is the one delivered.

## Equivalence verification
- Exhaustive simulation (Verilator) of all 2^24 (A, B) input combinations,
  comparing against a renamed copy of the original (`orig_ref.v`, testbench
  `tb_exh.v`): TEST PASSED with 0 mismatches for v1, v2 and the final.v file
  that was delivered (sim_0001, sim_0002, sim_0003). The block is purely
  combinational with 24 input bits, so this is a complete equivalence proof.
- An SBY miter (`miter.v`, `miter.sby`, abc pdr) did not finish within the tool's
  time budget, which is common for divider miters under SAT. The exhaustive
  simulation is the proof relied on.
- Verilator lint is clean apart from one harmless warning: rf[8] is unused.
