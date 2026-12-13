# mul_subexpression PPA optimization

Flow (same as judge): nangate45, top `mul_subexpression_reg` (wrap.v), 1.0 ns clock,
util 40, core_margin 2, constraints_mode bypass, full flow to finish.
Area is the total reported by get_synthesis_metrics (includes the 32 wrapper flops, which are the same in every variant).

| Variant | Description | Area (um^2) | Power (uW) | Worst slack (ns) | Min period (ns) | Run |
|---|---|---|---|---|---|---|
| original | chain of 7 16-bit adders | 548.49 | 650 | +0.09 | 0.91 | synth_0001 |
| a*b (first final.v) | single `*` operator | 580.15 | 677 | +0.06 | 0.94 | synth_0002 |
| v2 | one 8-term sum expression | 554.88 | 658 | +0.08 | 0.92 | synth_0003 |
| v3 | 7-level carry-save array + final add | 480.93 | 602 | **-0.05** (fails) | 1.05 | synth_0004 |
| v4 | Wallace-style 4-level CSA tree + final add | 541.58 | 647 | +0.09 | 0.91 | synth_0005 |
| **v5 (final.v)** | two 4-row CSA arrays in parallel, 2 merge levels, final add | **533.06** | **632** | +0.09 | 0.91 | synth_0006 |

Final design = v5: area -2.8%, power -2.8%, WNS/TNS unchanged (0/0, slack +0.09 ns).

Observations
- In the original, each of the seven adds propagates carries across the full width. Rewriting it as carry-save
  3:2 compression with a single carry-propagate adder at the end saves logic.
- The fully serial CSA array (v3) is the smallest: it finishes one LSB per row, so its final adder is only
  ~8 bits wide. But its depth is too long for 1.0 ns. v5 splits the array into two parallel 4-row halves,
  which keeps part of that saving while matching baseline timing.
- `a*b` (Yosys's built-in multiplier mapping) was worse than the original in this flow.

Verification
- miter.sv instantiates the original (renamed `mul_ref` in orig_ref.v) and final.v, with
  `assert (p_ref == p_new)` for all 8-bit inputs. miter.sby, `abc pdr` prove: PASS (formal-33c933ed).
  The same miter also passed for the earlier `a*b` version.
- Verilator lint is clean on final.v. Same module name and ports as the original.
