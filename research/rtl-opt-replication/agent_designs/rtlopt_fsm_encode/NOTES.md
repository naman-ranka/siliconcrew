# fsm_encode — PPA optimization notes

## Changes (final.v)
1. **ADD/SUB cancel each other.** ADD sets reg1 = r1+r2 and SUB then sets reg1 = (r1+r2)-r2 = r1 (exact mod 2^8). So at STORE1, reg1 is always `data_in@LOAD1 << 1`. This removes the adder, the subtractor and the 4-way reg1 mux. Only 7 bits of reg1 are stored, and out_reg gets `{r1[6:0],1'b0}`.
2. **State encoding:** the 8-bit one-hot state is now a 3-bit binary counter (IDLE=0 … STORE2=7). It increments when `start || st!=0`.
3. **done:** done can only be 1 in the cycle after STORE2, and IDLE clears it. So `done <= (st==7)`.
4. **No reset on reg1/reg2:** their reset values can never be observed, because each is always loaded (LOAD1/LOAD2) before it is used. They are plain DFFs instead of DFFRs. The state, out_reg and done keep the async active-low reset.

## Results (nangate45, clk 1.0 ns, core_margin 2, bypass, full flow)
| Variant | util | Area (µm²) | Cells | Power (mW) | Worst slack (ns) | Min period (ns) | Flow |
|---|---|---|---|---|---|---|---|
| original.v | 40 | 390.49 | 196 | 0.671 | +0.37 | 0.63 | completed (synth_0001) |
| final.v | 40 | 239.67 | 100 | – | – | – | **FAILED at floorplan PDN-0185** (synth_0002) |
| final.v | 25 | 239.67 | 100 | 0.496 | +0.61 | 0.39 | completed (synth_0003) |

The design is about 39% smaller, uses about 26% less power, and the critical path is 0.39 ns vs 0.63 ns. WNS/TNS are 0 in both.

**Flow caveat:** at utilization 40 the die for a ~240 µm² design is only 24.3 µm wide. The nangate45 PDN script needs about 30.5 µm for its metal4 straps, so floorplan aborts with PDN-0185. This is a floorplan-size limit of the platform's grid strategy, not a problem in the RTL. Any design below roughly 370 µm² of cell area hits it at util 40. At utilization 25 (or with a larger die) the full flow completes cleanly. I did not pad the design with dummy logic to get past this.

## Equivalence verification
- `miter.sv` instantiates the reference (`fsm_ref.v`, the original renamed to `fsm_ref`) and `final.v`. Reset is asserted in the first cycle, and after that `rst_n`, `start` and `data_in` are completely free, so reset can be re-asserted at any time. The miter asserts that `data_out` and `done` are equal on every cycle.
- `miter.sby`: `prove` task (abc pdr, unbounded) **PASS**; `bmc` task (smtbmc z3, depth 40) **PASS**.
- In the formal model, the unreset reg1/reg2 start at arbitrary values. The proof therefore also confirms that their reset values cannot be observed.
