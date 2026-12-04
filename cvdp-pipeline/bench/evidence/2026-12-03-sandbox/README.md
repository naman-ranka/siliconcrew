# Harness validation, 2026-12-03 (cloud sandbox)

What could be run without the full CVDP dataset (Hugging Face is not reachable from the sandbox) and
without an agent: NVIDIA's public example datapoints (`tests/fixtures/cvdp/`), graded by this
harness and by NVIDIA's own runner, in the image built from `../../sim-image`.

## Result

| check | this harness | NVIDIA runner v1.2.0 (same image) |
|---|---|---|
| `fixed_arbiter_0001` (agentic, cid003) reference solution | PASS 1/1 | PASS |
| `fixed_arbiter_0001` context only (`-d`, no patch) | FAIL 0/1 | FAIL |
| `lfsr_0001` (non-agentic, cid003) reference solution | PASS | PASS |
| `lfsr_0001` context only | FAIL | FAIL |

4 of 4 verdicts agree. Upstream runner excerpts are in `upstream_runner_*`; this harness's full output
(results.json, results.md, per-problem logs, docker commands, staged-file hashes) is in
`calibration_example_*`.

`doctor.txt`: the pinned image reports iverilog 13.0, yosys 0.40, verilator 5.038, cocotb 2.0.1,
pytest 8.3.2, matching `bench.lock.json` and upstream's documented `nvidia/cvdp-sim:v1.0.0`.

## Two things this caught while it was being built

1. **Agentic reference patches are diffs, not files.** The first calibration run marked
   `fixed_arbiter_0001` `GOLDEN_FAIL` because the grader staged the unified diff itself as the RTL
   file (`syntax error` on line 1). The harness now rebuilds reference files with NVIDIA's own diff
   applier (vendored in `cvdp_bench/_upstream_diff.py`). Agent runs were never affected: they are
   graded from the files the agent wrote.
2. **The floating osvb tag is broken today.** `calibration_floating_osvb_tag/` grades the same
   problem in `hdlc/sim:osvb` (Docker Hub mirror of the tag CVDP ≤ v1.0.4 defaulted to, built
   2026-11-27): the harness never runs (cocotb 0.0.0, missing `libgpi.so`), so every verdict is
   `ERROR` and the run is flagged `GRADER_ERROR`. A grader without calibration would have reported 0%.
   This is draft defect report 04 in `cvdp-pipeline/research/cvdp-defect-reports/`.

## Not done here

- The 92-problem `cvdp_v1.0.2` split: not downloadable in the sandbox. Run
  `bench.py calibrate` on it locally first, then `bench.py grade --profile osvb-2026-07` over the July
  run dirs to confirm the new grader reproduces 60/92 before trusting new numbers from it.
- Agent runs: need the rtl-codex MCP server and agent credentials.
