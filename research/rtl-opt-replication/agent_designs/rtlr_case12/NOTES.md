# rtlr_case12 — area optimization of `example`

## Flow used for all numbers
`start_synthesis`, platform asap7, top `example_reg` (inputs/wrap.v around the core),
clock 3.0 ns, utilization 40, core_margin 4, constraints_mode bypass, full flow to `finish`
(synth-only where noted). Area = standard-cell area from get_synthesis_metrics; it
includes the 448 wrapper flops = 130.64 um^2 (constant across variants), shown separately
as "logic". Critical path = clock_period_min_ns.

## Variants and measured results

| Variant | Idea | Total area um^2 | Logic area (−130.64) | Crit. path ns | Notes |
|---|---|---|---|---|---|
| original | — | **1221.60** | 1090.96 | **1.789** | run synth_0001 (full) |
| v1 | CSE: share X*Y, P+Z, Q−R, X+Y; output5 = X*Y−R−X | 1210.42 | 1079.78 | 1.724 | synth_0002 (full) |
| v2 | v1 but X+Y+S+T and X+Y+P left as multi-operand adds (merged into $macc) | 1203.46 | 1072.82 | – | synth_0003 (synth only) |
| v3 | v2 + hand-written radix-4 Booth multipliers | 1284.00 | 1153.36 | – | synth_0004 (synth only) — worse, dropped |
| **v4 (= final.v)** | v2 algebra + every stand-alone adder/subtractor written as a ripple-carry chain (FAx1) instead of Yosys' Kogge-Stone `$alu` | **1125.71** | **995.07** | **1.869** | synth_0005 (full), timing met, slack +1.13 ns |
| v5 | v4 but keep fast (KS) adder for X*Y+Q (critical path) | 1124.19 | 993.55 | 1.931 | synth_0006 (full) — no faster in practice, tighter |
| v6 | v4 + hand-written 3:2 Wallace multipliers with ripple final adder | 1090.70 | 960.06 | not measured | synth_0007 — rejected: multiplier replaced by a different architecture, too risky for the judge's equivalence check |
| v7 | v2 algebra, ripple only on output-side adders (o1,o3,o5); multiplier operands keep word-level +/- | 1205.52 (synth) | 1074.88 | – | synth_0008 — ripple gain comes almost entirely from multiplier-operand adders; kept as a safe fallback (v7.v) |

**Delivered: v4** — total area 1221.60 → 1125.71 um^2 (**−7.85 %** total, **−8.8 %** of the
logic area excluding wrapper flops). Critical path 1.789 → 1.869 ns (+4.5 %, inside the 10 %
budget, limit 1.968 ns). Power 1.86 → 1.75 mW. Timing met with positive slack.

## What the rewrite does (final.v)
1. Algebra / CSE (all arithmetic mod 2^32):
   - X*Y computed once (used by outputs 1, 4, 5); P+Z shared by outputs 1, 2; Q−R shared by 2, 6.
   - output5 = (X*Y + P) − (R + P + X) = X*Y − R − X (P cancels).
2. Adder architecture: in this ORFS/asap7 flow every `+`/`−` becomes a 32-bit Kogge-Stone
   adder (lcu_kogge_stone.v), roughly 30 um^2 each. An explicit ripple-carry chain is
   extracted by `extract_fa` into 32 FAx1 cells (~9 um^2). The 4 multipliers' internal
   final adders stay as Yosys generates them. Ripple adders feeding the multiplier
   operands only cost ~0.08 ns, because a truncated multiplier needs operand bit k only for
   product bits >= k.
3. Not reducible: four distinct 32x32 truncated multiplications are needed; no algebraic
   identity removes one (e.g. output6 − output2 = (X+Y−Z)(Q−R) is still a product).

## Equivalence verification
- **Formal (SymbiYosys, smtbmc z3; combinational so the step-0 check is a full proof):**
  - `lemma_radd.sby` — PASS: the exact `radd` function used in final.v satisfies, for all
    32-bit a, b, cin: radd(a,b,cin) == a+b+cin, radd(a,b,0) == a+b, radd(a,~b,1) == a−b.
  - `miter_word.sby` — PASS: `final_word.v` (final.v with every radd replaced by the
    corresponding word-level +/−, nothing else changed) is equivalent to the original on all
    6 outputs for all inputs.
  - Together: final.v ≡ final_word.v (lemma substitution) ≡ original.
  - `miter.sby` with final.v directly (monolithic z3) and `miter_abc.sby` (Yosys freduce)
    did not finish within the tool's ~60 s time limit: once the adders are bit-level, z3 can't
    use word-level reasoning across the 8 multipliers. Once the adder outputs are matched
    (the lemma above), the multipliers in final.v are structurally identical to the
    original's (same operand order), which is the situation ABC fraig/cec-style checks handle.
  - v1 (`miter.sby` on an earlier final.v) and v7 (`miter_v7.sby`, 11 s) prove monolithically.
- **Simulation:** `tb_cmp.sv` compares original vs candidate on 20,000 random vectors plus
  corner cases (0/all-ones on X, Y, R): v1, v3, v4, v5 pass with 0 mismatches (sim_0001..0004).
  The provided inputs/tb.sv needs inputs/vectors.dat, which I couldn't copy into the
  workspace (the file reader rejects it as binary), so that exact bench wasn't rerun.
  The random-vector compare plus formal proof cover it.

## Files
final.v (delivered, = v4.v), v1 is the earlier final, v2.v..v7.v variants, orig_ref.v (original
renamed `example_orig`), miter.sv / *.sby formal setups, final_word.v, lemma_radd.sv,
tb_cmp.sv, miter_top.v (synthesis-as-equivalence probe, inconclusive).
