# mul_const optimization notes

## Design
Original: s1 = a*4, s2 = b*5, s3 = c*9 (8-bit, truncated).
- a*4 is pure wiring: {a[5:0],2'b00}.
- b*5 = b + (b<<2): the low 2 bits pass through; only s2[7:2] = b[7:2] + b[5:0] (a 6-bit add) is needed.
- c*9 = c + (c<<3): the low 3 bits pass through; only s3[7:3] = c[7:3] + c[4:0] (a 5-bit add) is needed.

## Variants (nangate45, top mul_const_reg, 1.0 ns, bypass, core_margin 2)
NOTE: with utilization 40 (the judge setting) BOTH the original and my variants
fail at floorplan PDN-0185 (die too narrow for the metal4 straps; the design is tiny).
So the post-route comparison below uses utilization 20; everything else is the same.
Area is the standard-cell area (wrapper's 48 DFFs included, about 217 um2).

| Variant | Area um2 | Cells | Power uW | Worst slack ns | WNS/TNS | Crit path ns |
|---|---|---|---|---|---|---|
| original (synth_0003)                           | 281.96 | 86 | 441 | +0.61 | 0/0 | 0.39 |
| v1: narrow adders with `+` (synth_0004)         | 276.91 | 94 | 448 | +0.61 | 0/0 | 0.39 |
| v2: narrow explicit ripple-carry adders (synth_0005) = **final.v** | **246.85** | 60 | **410** | +0.47 | 0/0 | 0.53 |

Combinational logic area (minus the flops): about 64.9 -> 29.8 um2 (-54%). Total power -7%.
v1 (narrowing the adder only) gained little: Yosys/ABC already trims the constant-zero
LSBs, and the ORFS adder mapping still builds a fast parallel-prefix adder.
v2 writes the 6-bit and 5-bit adders as explicit full-adder ripple chains, so
synthesis keeps a minimal XOR/majority structure.

Timing tradeoff: the critical path grows from 0.39 to 0.53 ns. Timing is still met
with +0.47 ns slack at the 1.0 ns clock, and WNS/TNS stay at 0/0 (unchanged).

## Equivalence
miter.v instantiates a renamed copy of the original (mul_const_gold) and final.v's
mul_const on the same free inputs a, b, c, and asserts s1/s2/s3 are equal.
miter.sby (SymbiYosys, smtbmc z3, mode prove) PASSED for both v1 and the final v2
(the proof is combinational, so it covers all 2^24 input combinations).
