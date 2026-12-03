# CVDP calibration results: example_nonagentic

**Grader calibration: 1/1 problems behave correctly** (reference solution PASSES and context-only FAILS).

## Provenance

| | |
|---|---|
| repo commit | `f00ff2fb2d0e643ff81217f06574600f1bd872d8` (dirty) |
| image profile | cvdp-sim-v1 |
| image | `cvdp-sim:siliconcrew-v1` |
| image id | `sha256:6c80d5623cf962f313d412521f53fb5b9e5dcaba8ba359bef074e2c451ad162a` |
| toolchain | iverilog 13.0, yosys 0.40, verilator 5.038, cocotb 2.0.1, pytest 8.3.2 |
| dataset | `cvdp_v1.1.0_example_nonagentic_code_generation_no_commercial_with_solutions.jsonl` sha256 `ab4a25cbc7c9827d…` (match) |
| grader | `cvdp-pipeline/cvdp_bench/grader.py` (timeout 600s, network none) |

Generated 2026-12-03T05:18:30+00:00

## Per problem

| problem | golden | context-only | calibration |
|---|---|---|---|
| lfsr_0001 | PASS 1/1 | FAIL 0/1 | OK |
