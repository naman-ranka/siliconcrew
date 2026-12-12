# gray — RTL optimization notes

## Observation
The original FSM has 16 states in a 4-bit Gray encoding and a one-hot 8-bit output.
The output only depends on a "position" 0..7: S0/S15 -> bit0, S1/S8 -> bit1, ...
S7/S14 -> bit7. In the original encoding, decoding the output takes a 16-entry
lookup.

## Rewrite
Re-encode the state as {g, c[2:0]}. c is the hot output position and g says which
of the two states sharing that position we are in. The output becomes a plain
3->8 decoder of c. The next-state table is the original one mapped onto the new
codes. The flop count stays at 4, and reset still goes to S0 (= 0_000).
- v1 (`gray_idx`): c = binary position.
- v2 (final.v): c = Gray code of the position. Most transitions are p -> p+1, so
  the next-state logic flips a single bit on those transitions.

## Results (nangate45, clk 1.0 ns, bypass constraints, core_margin 2)
The judge setup (utilization 40) fails in floorplan for BOTH the original and the
rewrite with PDN-0185 (the die is too narrow for the metal4 straps, because the
design is tiny). Synthesis area under that setup: original 110.66 um2, v1 104.54 um2.
Full-flow numbers below therefore use utilization 10 (everything else identical):

| variant  | area um2 | cells | power uW | worst slack ns | clk_period_min ns | WNS/TNS |
|----------|---------:|------:|---------:|---------------:|------------------:|---------|
| original | 110.656  | 83    | 163      | 0.63           | 0.37              | 0/0     |
| v1 binary idx | 104.538 | 68 | 159   | 0.66           | 0.34              | 0/0     |
| v2 Gray idx (final) | 96.558 | 66 | 159 | 0.69        | 0.31              | 0/0     |

Compared with the original, final.v has -12.7% area, -2.5% power and a 16% shorter
critical path.

## Equivalence
Miter `miter.sv` instantiates `gray_ref` (ref.v, a copy of the original with the
module renamed) and the new `gray`. It assumes rst_n is low in the first cycle and
asserts that the outputs are equal on every later cycle. `miter.sby` is an
unbounded proof (mode prove, abc pdr, async2sync), and it PASSES for both v1 and
final.v (v2).
