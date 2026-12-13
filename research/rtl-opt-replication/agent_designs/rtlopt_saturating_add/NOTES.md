# saturating_add — RTL-OPT rewrite

## Observation
`sum = a + b` is 9 bits with both signed operands sign-extended, so
`sum[8] = a7 ^ b7 ^ carry_out7`. When a7=b7=0, carry_out7=0, so sum[8]=0 and
`overflow` is always 0. When a7=b7=1, carry_out7=1, so sum[8]=1 and `underflow` is
always 0. The two flag registers and the saturation muxes therefore do nothing,
but synthesis keeps them: the flags are computed through the adder, and ABC runs
only after the constant-flop removal pass. Note also that the original uses the
flags registered one cycle earlier.

## Rewrite (final.v)
`always @(posedge clk) z <= a + b;` uses the same ports and the same 1-cycle latency.

## Equivalence
- `miter.sv` + `miter.sby` instantiate the original (renamed `saturating_add_orig`,
  in `original.v`) and `final.v`, with free inputs and uninitialised registers.
  They assert `z_o == z_n` once 2 clock edges have passed (pipeline fill: on the
  first edge the original's flags still hold power-up garbage).
  SymbiYosys `abc pdr`, mode prove: **PASS** (unbounded proof).
- Caveat: the original has no reset, so on the very first cycle after power-up
  its z can be saturated by random initial flag values. The rewrite matches
  from then on.

## Results (nangate45, 1.0 ns clock, bypass constraints)
The judge's setup (utilization 40, core_margin 2) fails for **both** the original
and the rewrite at floorplan with PDN-0185: the die is too small for the metal4
power straps. That run still gave synthesis area. For post-route numbers both
designs were run with utilization 8 and core_margin 4:

| Variant | Std-cell area (um2) | Cells | Power (uW) | WNS/TNS | Worst slack / min period |
|---|---|---|---|---|---|
| original (synth_0003) | 146.566 | 89 | 191 | 0 / 0 | 0.64 ns / 0.36 ns |
| final (synth_0004)    | 97.622  | 47 | 150 | 0 / 0 | no reg-to-reg path left (INF) |

Area is down 33% and power down 21%. Timing does not get worse: the only
reg-to-reg path (flag -> z) is gone, and I/O paths are unconstrained in bypass
mode.
