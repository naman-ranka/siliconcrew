# [Draft] `dynamic_equalizer_0008`: hidden harness checks a noise LUT and instance names that the spec never states

**Status:** draft, not filed. Evidence from dataset `cvdp_v1.0.2_agentic_code_generation_no_commercial`
(datapoint `cvdp_agentic_dynamic_equalizer_0008`, cid005, hard). Re-check against v1.1.0 before filing.

## Summary

The task asks the solver to write `awgn.sv` and `equalizer_top.sv` (a wire-up of provided submodules
plus an AWGN noise source). The hidden cocotb harness (`test_equalizer_top_harness.py`) passes only if:

1. the AWGN block reproduces a specific **16-entry noise lookup table** (beginning `[2048, -1024, 128, …]`), and
2. the AWGN instances are named exactly **`uu_awgn_real`** and **`uu_awgn_imag`**, because the harness
   probes `dut.uu_awgn_real.signal_out` hierarchically.

Neither the table values nor the instance names appear in the prompt, `docs/`, or any provided context
file (as of our July 2026 check). A solver that follows the specification exactly cannot pass, except
by reading the harness. In our runs, the sibling problem `dynamic_equalizer_0001` only ever passed in a
run where the agent had read the hidden harness, which our leak detector later invalidated.

## Evidence

- Sealed-harness inspection after grading (no agent involved), recorded in
  `cvdp-pipeline/research/ITERATION_LOG.md` (b33 lean probe, `dynamic_equalizer_0008` row).
- The agent's own, independently invented LUT (`[0, 8192, …]`) had no overlap with the harness table,
  as expected when the values are not derivable.
- Failure persists across agents (Codex, Claude) and prompts; 0 leak-clean passes over all attempts.

## Expected

Either the specification lists the LUT values and the required instance names, or the harness checks
the AWGN behaviour through ports and statistical properties a spec-faithful design can meet.

## Suggested fix

Add the 16 LUT values and the `uu_awgn_real` / `uu_awgn_imag` instance names to the task's
`docs/` specification (or the prompt), or replace the hierarchical probe with a port-level check.

## To fill in before filing

- [ ] Confirm the problem still exists in dataset v1.1.0.
- [ ] Paste the exact LUT line and the probe line from `src/test_equalizer_top_harness.py` (cite line numbers).
- [ ] Grep the prompt + every `context` file for any LUT value and for `uu_awgn`; state "0 matches".
      Snippet:
      ```bash
      python - <<'EOF'
      import json, sys
      row = next(json.loads(l) for l in open(sys.argv[1]) if 'dynamic_equalizer_0008' in l)
      text = row['prompt'] + ''.join(row['context'].values())
      for needle in ('uu_awgn', '2048', '-1024'):
          print(needle, text.count(needle))
      EOF
      ```
- [ ] Run `bench.py calibrate --ids dynamic_equalizer_0008` and confirm the reference solution passes
      (so the report is about specification, not a broken harness).
