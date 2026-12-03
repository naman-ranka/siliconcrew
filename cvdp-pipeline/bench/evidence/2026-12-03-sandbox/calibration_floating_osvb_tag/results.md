# CVDP calibration results: floating_osvb_tag

**Grader calibration: 0/1 problems behave correctly** (reference solution PASSES and context-only FAILS).

**The harness never ran for 1 problem(s)** in this image (fixed_arbiter_0001). That is an environment failure, not a benchmark defect: no score graded in this image is meaningful.

## Provenance

| | |
|---|---|
| repo commit | `c8a410e519271b00088a337b89690c8bcf584167` |
| image profile | cvdp-sim-v1+image-override |
| image | `hdlc/sim:osvb` |
| image id | `sha256:c9f29397b217fb165c7c5a45309da6e2760b9db24058b401f9531a7894c6fe46` |
| toolchain | iverilog 14.0, verilator 5.053, cocotb 0.0.0, pytest 8.4.2 |
| dataset | `cvdp_v1.1.0_example_agentic_code_generation_no_commercial_with_solutions.jsonl` sha256 `ce6bf1a298e751aa…` (match) |
| grader | `cvdp-pipeline/cvdp_bench/grader.py` (timeout 600s, network none) |

Generated 2026-12-03T05:14:24+00:00

## Per problem

| problem | golden | context-only | calibration |
|---|---|---|---|
| fixed_arbiter_0001 | ERROR 0/1 | ERROR 0/1 | GRADER_ERROR |
