# mux_dead optimization notes

## Function
Original: `result = x ? (a & b) : (a | b)`. It builds separate AND and OR modules and then an 8-bit 2:1 mux. `sel` is unused.

## Rewrite (final.v)
Per bit, `x ? a&b : a|b` equals `maj(a, b, ~x)`, which is `(a&b) | (~x & (a|b))`.
`final.v` is one flat expression with no mux and no intermediate datapaths:
`assign result = (a & b) | ({8{~x}} & (a | b));`
The ports are the same. `result` is now a wire instead of a `reg` driven by `always @(*)`, which does not change the interface. `sel` is still unused.

## Equivalence
- Miter `miter.v` instantiates the original (renamed `mux_dead_orig` in `original.v`) and `final.v`, with `assert(r1 == r2)` on all inputs.
- `sby_tool miter.sby` (mode prove, smtbmc z3): **PASS** (k-induction; the logic is purely combinational, so this is a full proof over all 2^18 input combinations).

## PPA (nangate45, top mux_dead_reg with wrap.v, 1.0 ns clock, bypass constraints)
With the prescribed util=40 and core_margin=2, **both** the original and the rewrite fail in floorplan
with PDN-0185 (the die is too small for the metal4 straps). This is a property of the tiny wrapper design, not of the rewrite.
Only synthesis area is available from those runs (synth_0001 / synth_0002).
For post-route numbers I re-ran both with util=10 and core_margin=4 (synth_0003 / synth_0004).

| Variant | Std-cell area (um², incl. 26 wrapper DFFs) | Logic area (minus 26×4.522) | Power | Worst slack | Min period |
|---|---|---|---|---|---|
| original (synth_0003) | 153.482 | ~35.9 | 235 uW | +0.68 ns | 0.32 ns |
| final (synth_0004)    | 143.640 | ~26.1 | 227 uW | +0.76 ns | 0.24 ns |

Logic area is about 27% lower, total power about 3.4% lower, and the critical path is 25% shorter. WNS and TNS stay at 0 (no degradation).
The util=40 synthesis-only runs give the same synthesis areas (153.482 vs 143.640).
