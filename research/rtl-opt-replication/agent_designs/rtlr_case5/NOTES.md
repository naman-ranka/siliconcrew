# rtlr_case5 — `example` (8b + 8b -> 9b adder): area optimization

## Flow (same as the judge)
start_synthesis, asap7, top `example_reg` (wrap.v), clock 3.0 ns, util 40, core_margin 4,
constraints_mode bypass, full flow to finish. Numbers come from get_synthesis_metrics.
Area includes the 25 wrapper flops, which are the same in every run, so differences are all from the adder logic.

## Results
| Variant | Description | Area um2 | Cells | Crit path ns | dArea | dPath |
|---|---|---|---|---|---|---|
| original (synth_0001) | 128-bit internal reg, a+b | 13.414 | 97 | 0.2057 | - | - |
| v1 (synth_0002) | `assign sum = a + b` | 13.414 | 97 | 0.2057 | 0 | 0 |
| v2 (synth_0003) | explicit ripple-carry (xor/and-or) | 11.839 | 74 | 0.3123 | -11.7% | +52% (too slow) |
| v3 (synth_0004) | 4/4 carry-select | 13.326 | 94 | 0.2225 | -0.7% | +8% |
| v4 (synth_0005) | ripple, majority carry | 11.839 | 74 | 0.3118 | -11.7% | +52% (too slow) |
| v5 (synth_0006) | two chained 4-bit `+` | 11.693 | 78 | 0.2190 | -12.8% | +6.4% |
| v6 (synth_0007) | explicit 8-bit Brent-Kung prefix | 11.999 | 80 | 0.1861 | -10.5% | -9.5% |
| **v7 (synth_0008) = final.v** | low nibble explicit BK prefix -> c4, high nibble 4-bit `+` with cin | **11.474** | 77 | **0.2126** | **-14.5%** | +3.3% |
| v8 (synth_0009) | low nibble `+`, high nibble explicit prefix with cin | 12.174 | 83 | 0.1986 | -9.2% | -3.4% |

Observations: the 128-bit internal width costs nothing, because Yosys already trims it (v1 matches the
original exactly). The gain comes from the adder architecture. Yosys's default `$alu` lookahead
mapping is fast but large. A pure ripple-carry adder is smallest, but its critical path grows by 52%. Hybrids sit
in between. v7 gives the largest area reduction (-1.94 um2, about 30% of the adder logic once the
flops are removed) and keeps the critical path within 10% of the original (+3.3%).
Power also dropped: 23.6 -> 22.5 uW.

## Equivalence verification
- Formal: miter_v2.sv instantiates the original (renamed `example_orig`) and the candidate `example`,
  and asserts `s_ref == s_new` for unconstrained inputs. SBY prove mode (smtbmc z3) passed for
  v1, v2, v5, v6, v7, v8 and final.v (eq_final.sby).
- Simulation: tb_exh.sv checks all 65536 (a,b) combinations against a+b. It passed for v1, v2 and final.v
  (0 errors). Because this test is exhaustive, it covers every stimulus in the provided vectors.dat.
