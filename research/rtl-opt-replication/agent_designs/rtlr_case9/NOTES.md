# rtlr_case9 — area optimization of `example` (6-state Moore FSM)

## Result
`final.v` — **post-route stdcell area 2.464 um² vs 4.797 um² (−48.6%)**, cells 19 vs 32,
critical path (clock_period_min) 0.1083 ns vs 0.1058 ns (+2.4%, within the 10% budget),
power 5.08 uW vs 6.32 uW. Timing met at 3.0 ns, no DRV violations.

Flow (same as judge): start_synthesis, asap7, top `example`, 3.0 ns, util 40, core_margin 4,
constraints_mode bypass, full flow to finish.

## Key observations
1. **FSM minimization.** The 6 states split by output into {S0,S2,S4} (out=1) and {S1,S3,S5} (out=0).
   Partition refinement shows S0≡S4 and S3≡S5 (identical transitions into identical blocks for every input),
   so the machine minimizes to 4 states: P={S0,S4}, Q=S2, R=S1, T={S3,S5}.
   ```
   state | 00 01 10 11 | out
   P     | P  R  Q  T  | 1
   Q     | R  T  Q  P  | 1
   R     | P  T  R  T  | 0
   T     | R  P  P  T  | 0
   ```
2. Yosys' FSM pass re-encodes the original as **one-hot, 6 flops** (6× DFFASRHQNx1 = 2.27 um², 47% of the area).
   That is also why the original's critical path is short.
3. In this flow, inputs/outputs are unconstrained (bypass, io_delay 0), so only reg→reg paths count.
   Every next-state bit of a 2-bit encoding is a full 4:1 function of the state, and the state flop QN
   nets end up with high fanout. As a result, all 2-flop encodings came out at ≈+20–40% critical path.
4. The best tradeoff is a 3-flop "one-hot minus one": flops Q, R, T with P implicit (P = none set).
   The reset state P is then all-zeros (no set-type reset needed), and out = ~(R|T).

## Variants measured (all formally proven equivalent to the original)
| variant | description | area um² | cells | clk_min ns | Δpath | verdict |
|---|---|---|---|---|---|---|
| original | 6-state, yosys → 6-flop one-hot | 4.797 | 32 | 0.1058 | — | baseline |
| A | 4-state binary P00 Q01 R10 T11, case table | 2.697 | 22 | 0.1412 | +33% | too slow |
| B | 4-state binary P00 Q01 T10 R11, case table | 2.654 | 22 | 0.1469 | +39% | too slow |
| C | 4-state one-hot, 4 flops | 3.470 | 25 | 0.1050 | −1% | OK, bigger |
| D | enc. A, explicit state-select muxes | 2.420 | 21 | 0.1275 | +20% | too slow |
| E | 3 flops P,Q,R (T implicit) | 2.887 | 23 | 0.1106 | +4.5% | OK |
| F | enc. B, explicit muxes | 2.304 | 19 | 0.1280 | +21% | too slow (smallest area) |
| G | P00 R01 T10 Q11, out=XNOR, explicit muxes | 2.712 | 24 | 0.1269 | +20% | too slow |
| **H = final** | **3 flops Q,R,T (P implicit, reset = 000)** | **2.464** | **19** | **0.1083** | **+2.4%** | **chosen** |
| I | 3 flops P,R,T (Q implicit) | 3.222 | 27 | 0.1200 | +13% | too slow |

(F is 0.16 um² smaller than H but breaks the 10% timing limit, so it was rejected.)
Runs: original synth_0001, A 0002, B 0003, C 0004, D 0005, E 0006, F 0007, G 0008, H 0009, I 0010, final.v 0011
(final.v reproduces H exactly).

## Equivalence verification
- `ref.v` is the original renamed to `example_ref`. `miter.sv` instantiates both and drives them from shared
  clk/reset/input_signal. It forces `reset` high in the first cycle, then leaves reset free
  (so asynchronous reset can be asserted at any time). It asserts `o_ref == o_new` in every cycle after the first.
- SymbiYosys `mode prove`, engine `abc pdr`, with `async2sync` (`miter_final.sby`): **PASS (unbounded proof)**
  for final.v. Every candidate A–I was also proven with the same harness (`miter_<x>.sby`).
- Sanity check: a deliberately broken mutant (`mut.v`, one term changed) makes PDR return FAIL, so the miter is not vacuous.
- Simulation: the provided `tb.sv` (unchanged) passes with Verilator on both original.v and final.v
  (`TB_SUMMARY total=149 errors=0`). Icarus rejects the tb's `continue` statements, so Verilator was used.
  Caveat: only the first 149 vectors of `inputs/vectors.dat` (10,000 lines) were copied into the workspace.
  The full stimulus coverage is subsumed by the unbounded formal proof.

## Interface
Same module name and ports (`clk`, `reset`, `input_signal[1:0]`, `output_signal`). The output is now a `wire`
driven by `assign` rather than `output reg`, which is identical at the port level. Asynchronous active-high
reset is kept.
