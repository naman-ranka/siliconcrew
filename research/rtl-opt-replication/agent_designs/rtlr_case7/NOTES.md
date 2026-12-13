# rtlr_case7 — area optimization of `example`

## Flow used (same as the judge)
start_synthesis: platform asap7, top `example_reg` (wrap.v around the module), clock 3.0 ns,
utilization 40, core_margin 4, constraints_mode bypass, full flow to finish.
Area values below are the total, including the 42 wrapper flops. The flop area is
the same in every run. I estimate it at about 12.2 um² (42 × ~0.29 um²) but did not measure it.

## Results (post-route, get_synthesis_metrics)

| Variant | Idea | Area um² | Cells | clock_period_min ns | ΔCP | Power uW | Verdict |
|---|---|---|---|---|---|---|---|
| original (synth_0001) | baseline | **48.012** | 387 | **0.3741** | — | 61.1 | baseline |
| v1 (synth_0002) | one masked 4-operand adder + carry-in shared by ADD/SUB/SEL_SUM | 37.325 | 291 | 0.5197 | +39% | 53.6 | rejected (timing) |
| v2 (synth_0003) | muxed 2-operand add + masked (b+d) term | 42.530 | 329 | 0.5422 | +45% | 55.8 | rejected (timing) |
| **v3 (synth_0004, final synth_0008)** | merge ADD/ADDReverse, sum = (a+c)+(b+d), reuse a+c / b+d for SEL_SUM, opcode[3] → 0 | **45.533** | 365 | **0.4028** | **+7.7%** | 60.6 | **chosen** |
| v4 (synth_0005) | direct a+b+c+d + one muxed SEL_SUM adder | 47.706 | 389 | 0.3789 | +1.3% | 66.4 | too little gain |
| v5 (synth_0006) | v4 + SUB folded into the SEL_SUM adder | 41.670 | 328 | 0.4500 | +20% | 58.6 | rejected (timing) |
| v6 (synth_0007) | v3 + SUB folded into the a+c adder | 44.207 | 350 | 0.5330 | +42% | 56.2 | rejected (timing) |

The final design is v3 (`final.v`). Area goes from 48.012 to 45.533 um² (−2.48 um², −5.2% of the
total). Using the ~12.2 um² flop estimate, that is about −7% of the logic alone. The critical
path is 0.4028 ns against a baseline of 0.3741 ns (+7.7%, inside the 10% budget). Power drops
from 61.1 to 60.6 uW. Timing is met with +2.60 ns slack.
Re-running the flow on the delivered `final.v` (synth_0008) gave the same numbers as v3 (synth_0004).

The deeper sharing variants (v1, v5, v6) cut area further, by up to 22% of the total. But each
one puts muxes or extra operands in front of the 4-operand adder, or chains adders. That
pushes the critical path 20–45% past the baseline, so they break the 10% timing limit.

## Why v3 is correct
- ADD (000) and ADDReverse (111) compute the same 8-bit sum, because addition mod 256 is commutative and associative.
- SEL_SUM picks `a+c` or `b+d`, which are exactly the partial sums used in `(a+c)+(b+d)`.
- `opcode` is 4 bits and the case labels are 3 bits wide, so opcodes 8–15 go to `default`
  and give 0. That is implemented as `if (opcode[3]) result = 0`.

## Equivalence verification
- **Formal:** `miter.sv` instantiates `example_orig` (an unmodified copy of the original, renamed,
  in `original.v`) and the candidate `example`, and asserts that `result` and `zero_flag` are equal for
  all inputs. It is proven with SymbiYosys `mode prove`, engine `abc pdr`, after `prep -flatten`.
  - PASS for v1–v6 and for `final.v` (`eq_final.sby`).
  - Sanity check that the miter catches bugs: `bad.v` ignores opcode[3], and its proof fails
    (`eq_bad.sby`: the engine returned FAIL; only the trace replay errored, because yices is missing).
  - Note: `smtbmc z3` timed out on this adder miter. ABC's bit-level PDR proves it in about 1 s.
- **Simulation:** the provided `tb.sv` fails on the server's simulators **with the original
  design too**. Icarus can't parse it. Verilator 5.020 runs it but reports the same 27
  result=0 mismatches for the original and for `final.v`, so it is a simulator/TB artifact,
  not a design problem. Instead, `tb2.v` (Icarus) replays the first 59 golden vectors from
  `inputs/vectors.dat` and then compares `final.v` with the original on 200,000 random inputs.
  Result: `TB_SUMMARY total=200059 errors=0`, TEST PASSED (sim_0004).
  The full 10,000-line vectors.dat could not be copied into the workspace with the tools
  available. The formal proof covers every input anyway.
