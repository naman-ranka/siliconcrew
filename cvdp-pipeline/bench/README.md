# CVDP regression harness

One command to measure SiliconCrew on NVIDIA's CVDP benchmark, reproducibly, and to tell whether a
change actually moved the number. Built on the pieces that produced the July 2026 **60/92 leak-gated**
result (`../run_all.py`, `../regrade_docker.py`, `../leak_detector.py`), with what they lacked:

| | July pipeline | `bench.py` |
|---|---|---|
| Image | digest-pinned osvb | **profiles in `bench.lock.json`**: a from-source rebuild of upstream's current `nvidia/cvdp-sim:v1.0.0` recipe (default), or the July osvb digest to reproduce 60/92 |
| Toolchain check | none | `doctor` probes iverilog / yosys / verilator / cocotb / pytest inside the image and compares to the lock |
| Dataset identity | path only | sha256 recorded in every result; mismatch against the lock fails `doctor` |
| Harness command | hard-coded `pytest /src/test_runner.py` | taken from each problem's own `docker-compose.yml`, as NVIDIA's runner does |
| Sealing | container had network | `--network none` while grading, runs as the calling user, multi-service harnesses run every service with its own `env_file`, pass only if all pass |
| cocotb-1.x shims | retried on any `AttributeError` / `ModuleNotFoundError` | retried only on cocotb-1.x signatures, only if the shims change a file; the unpatched verdict is kept |
| Grader self-test | none | **`calibrate`**: every reference solution must PASS and every context-only tree must FAIL |
| Leak gate | separate audit | applied per problem; only `PASS` + `CLEAN` counts; no transcript means not counted |
| Missing runs | silently skipped | counted as `NO_RUN` in the denominator |
| Logs | stdout | per problem: `grade.log`, `docker_cmd.json`, `staged_manifest.json` (sha256 of every staged file), `junit.xml`, `result.json` |
| Output | `results.json` | `results.json` (schema `siliconcrew.cvdp-bench.results/v1`) + `results.md` |
| Before/after | eyeball | `compare`: fixed / regressed / reason changed, exact McNemar p-value, non-zero exit on regressions |

## Quick start

```bash
# 0. one time: build the pinned image (~30 min on 4 cores) and check the setup
make cvdp-image
python cvdp-pipeline/bench.py doctor --dataset $CVDP_JSONL

# 1. is the grader itself trustworthy on this dataset + image? (needs a dataset with patches)
python cvdp-pipeline/bench.py calibrate --dataset $CVDP_JSONL --jobs 4

# 2a. grade runs you already have, against the July baseline
python cvdp-pipeline/bench.py grade --dataset $CVDP_JSONL --jobs 4 \
    --baseline cvdp-pipeline/bench/baselines/sonnet5_lean_2026-07-03.json

# 2b. or run the agent and grade exactly the runs it produced
python cvdp-pipeline/bench.py run --dataset $CVDP_JSONL --agent claude --model claude-sonnet-5 \
    --baseline cvdp-pipeline/bench/baselines/sonnet5_lean_2026-07-03.json

# 3. compare any two results
python cvdp-pipeline/bench.py compare old/results.json new/results.json --max-regressions 0
```

Outputs land in `bench-orchestrator/runs/bench/<kind>_<name>_<time>/` (git-ignored) unless `--out` is given.
`make cvdp-doctor | cvdp-calibrate | cvdp-grade | cvdp-bench DATASET=… ARGS="…"` wrap the same commands.

To reproduce the July number with the July image instead of the new default, add
`--profile osvb-2026-07` (needs `docker pull` of that digest from ghcr.io).

## What counts

A problem counts toward the headline only if the container verdict is `PASS` **and** the leak gate
says `CLEAN`. `LEAK` (the transcript shows reads of the dataset JSONL, the hidden harness, or
`cvdp-pipeline/research/`) and `UNKNOWN` (no transcript) do not count; `--allow-unknown-leak` relaxes
the second for old runs without logs, and the report says so in its command line.
Verdicts: `PASS`, `FAIL`, `ERROR` (harness never ran: import or collection failure), `TIMEOUT`,
`NO_RESULT`, `NO_RUN`, `NO_WORKSPACE`, `NO_HARNESS`.

## Calibration classes

| class | meaning |
|---|---|
| `OK` | reference PASS, context-only FAIL |
| `GOLDEN_FAIL` | reference solution fails: harness, reference, or toolchain-version defect |
| `EMPTY_PASS` | untouched context passes: the harness does not exercise the patch targets |
| `INVERTED` | reference fails and context passes |
| `GRADER_ERROR` | the harness never ran for either tree: **the image is wrong, no score from it means anything** |

## Files

- `bench.lock.json`: upstream commit, image profiles + expected toolchain, dataset sha256s, grading settings.
- `sim-image/`: Dockerfile + `sources.lock` (tool source SHAs) + `fetch_sources.sh` + `build.sh`.
  Mirrors upstream `docker/Dockerfile.sim`; sources come from the build context so it builds behind a
  proxy, and Python deps install from the hash-locked requirements.
- `baselines/sonnet5_lean_2026-07-03.json`: the July 60/92 imported from `final_runs/FINAL_MANIFEST.json`
  (not re-graded by this harness; `grade --profile osvb-2026-07` over the July run dirs is the check).
- `evidence/`: results from runs done while building this harness.

## Notes and limits

- The CVDP dataset is not in the repo. Get it from NVIDIA's release (Hugging Face
  `nvidia/cvdp-benchmark-dataset`) and pin its sha256 in `bench.lock.json` after the first `doctor`.
- Upstream moved to dataset **v1.1.0** and runner **v1.2.0** on 2026-12-02. The July number is on
  **v1.0.2**; numbers on different dataset versions are not comparable, and `compare` only diffs
  problems present in both.
- `regrade_docker.py` is kept unchanged as the grader of record for the July result. `bench.py` uses
  `cvdp_bench/grader.py`, which differs in the ways in the table above. Re-grading the July run dirs
  with `bench.py grade --profile osvb-2026-07` and comparing to the baseline is the way to confirm the
  two graders agree before trusting new numbers.
