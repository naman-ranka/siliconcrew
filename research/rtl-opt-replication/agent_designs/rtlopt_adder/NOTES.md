# adder — RTL-OPT rewrite

## Analysis
Original: AS = SEL_0 | ~SEL_1 gates both adder operands, then two 32-bit output muxes:
`out = SEL_1 ? D2 : (SEL_0 ? (iso_D1+iso_D2) : D1)`. When SEL_0=1, AS=1 always, so the isolation logic is redundant.
Function reduces to:
- SEL_1=1           -> D2      = 0  + D2
- SEL_1=0, SEL_0=1  -> D1 + D2
- SEL_1=0, SEL_0=0  -> D1      = D1 + 0

## Rewrite (final.v)
One adder with AND-gated operands and no output muxes:
`reg_0 <= (D1 & {N{~SEL_1}}) + (D2 & {N{SEL_1|SEL_0}})`. Latency is the same (1 register stage) and the ports are unchanged.

## Results (nangate45, 1.0 ns, util 40, core_margin 2, bypass, full flow)
| Variant | Area (um^2) | Cells | Power (uW) | WNS/TNS |
|---|---|---|---|---|
| original (synth_0001) | 688.94 | 449 | 689 | 0 / 0 (no constrained reg-to-reg paths) |
| final (synth_0002)    | 585.47 | 379 | 618 | 0 / 0 (no constrained reg-to-reg paths) |

That is about 15.0% less area and 10.3% less power, with no timing degradation. In both designs every path is either input-to-register or register-to-output, and I/O delays are unconstrained, so the report shows no timed paths.

## Equivalence
`ref_copy.v` holds the original renamed to `adder_ref` plus a `miter` that instantiates both designs with shared inputs. It asserts `o_ref == o_new` from the second cycle onward, because the registers are uninitialised (there is no reset). `miter.sby` runs mode prove with abc pdr and the result was PASS (unbounded proof).
