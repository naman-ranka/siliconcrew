# Draft CVDP defect reports (not filed)

Drafts of issues for NVIDIA's CVDP benchmark ([NVlabs/cvdp_benchmark](https://github.com/NVlabs/cvdp_benchmark)),
written from SiliconCrew's July 2026 no_commercial agentic campaign (60/92, leak-gated) and from the
grader calibration added in `cvdp-pipeline/bench.py`. **Nothing here has been filed or posted.**

> These files describe hidden-harness contents. `leak_detector.py` flags any agent transcript that reads
> `cvdp-pipeline/research/`, so an agent that opens them during a benchmark run is marked INVALID.

## Before filing anything

1. Re-check against the **current** dataset: CVDP moved to dataset v1.1.0 and runner v1.2.0 (2026-12-02).
   Our evidence is from `cvdp_v1.0.2`. A problem may already be fixed.
2. Run the grader calibration on the problem. A real "harness checks something the spec never states"
   defect shows up as the reference solution passing while a spec-faithful alternative fails, so
   calibration alone does not prove it, but it rules out a broken environment:
   ```bash
   python cvdp-pipeline/bench.py calibrate --dataset <cvdp jsonl with patches> --ids <problem>
   ```
3. Quote the spec and the harness lines side by side in the issue. CVDP's own repo accepts issues and
   PRs; check `CONTRIBUTING.md` for their preferred format and whether they want harness text pasted
   publicly (it is part of the public dataset, but they may prefer a reference by datapoint id).
4. Keep the tone factual: these are reports from a user who values the benchmark.

## Index

| # | Draft | Problem(s) | Evidence | Recommend filing? |
|---|---|---|---|---|
| 1 | [Harness checks a noise LUT and instance names absent from the spec](01-dynamic-equalizer-0008-hidden-lut.md) | `dynamic_equalizer_0008` | Harness inspected post-hoc in July; values quoted in `ITERATION_LOG.md` | **Yes**, after step 1–3 |
| 2 | [Hidden structural contract: build parameters and hierarchy names](02-poly-decimator-0001-hidden-structure.md) | `poly_decimator_0001` | Harness inspected post-hoc; spec wording not yet quoted | Maybe; needs the spec quote |
| 3 | [Under-specified conventions graded as hard requirements](03-underspecified-conventions.md) | `queue_0001`, `csr_using_apb_interface_0001` | 0-for-3 across agents; harness choice inferred, not quoted | Only as a question / doc request |
| 4 | [Pre-v1.1 default image tag is unpinned and now broken](04-unpinned-osvb-image.md) | all v1.0.x harnesses | Reproduced 2026-12-03 on the Docker Hub mirror of the tag | **Yes**, low effort, high value |
| 5 | [Document the isolation an agentic harness needs](05-agent-isolation-guidance.md) | benchmark design | 4 leak paths observed in July | Yes, as an enhancement request |

## Not drafted, on purpose

- **`swizzler_0005`.** `CVDP_FINAL_RESULTS.md` and the whitepaper call it unsolvable (a secret `0xA5`
  and undocumented supervisor behaviour), but `ITERATION_LOG.md` (2026-06-10, "DIAGNOSTIC RUN —
  CONCLUSION") records a leak-clean **PASS** on it. Until that conflict is resolved, do not file it,
  and the whitepaper's "at least two problems are provably unsolvable" claim should be re-checked.
- **`event_storing_0001`** ("possible patch-apply artifact"): it was our grading bug (dataset-path
  redaction), fixed and re-graded to PASS. Not a CVDP defect.
- **Golden solutions that fail in the reference image.** NVIDIA's own v1.1.0 migration commit
  (`1f8c96b`) reports 295/302 non-commercial nonagentic references passing, with 7 lint-strictness
  differences under Verilator 5.038. Known upstream; run `bench.py calibrate` before claiming new ones.
