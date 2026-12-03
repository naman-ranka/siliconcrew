# SiliconCrew make targets.
#
# fetch-bundles: download the heavy example binaries (GDS/DEF/SPEF/RTLIL/webp)
# that live outside git, from the public templates bucket. Stdlib only, no cloud
# SDK. Source designs + run evidence already ship in the clone; this fills in the
# regenerable OpenROAD output. Idempotent — skips bundles already present.
.PHONY: fetch-bundles
fetch-bundles:
	python -m scripts.fetch_examples $(ARGS)

# CVDP regression harness (see cvdp-pipeline/bench/README.md). Grading needs Docker.
#   make cvdp-image                                    build the pinned sim image (one time, ~30 min)
#   make cvdp-doctor   DATASET=path/to/cvdp.jsonl      check image, toolchain, dataset hash against the lock
#   make cvdp-calibrate DATASET=...                    reference solutions must PASS, context-only must FAIL
#   make cvdp-grade    DATASET=... ARGS="--baseline cvdp-pipeline/bench/baselines/sonnet5_lean_2026-07-03.json"
#   make cvdp-bench    DATASET=... ARGS="--agent claude --model claude-sonnet-5"   full run + grade
.PHONY: cvdp-image cvdp-doctor cvdp-calibrate cvdp-grade cvdp-bench
cvdp-image:
	cvdp-pipeline/bench/sim-image/build.sh
cvdp-doctor:
	python cvdp-pipeline/bench.py doctor $(if $(DATASET),--dataset $(DATASET)) $(ARGS)
cvdp-calibrate:
	python cvdp-pipeline/bench.py calibrate --dataset $(DATASET) $(ARGS)
cvdp-grade:
	python cvdp-pipeline/bench.py grade --dataset $(DATASET) $(ARGS)
cvdp-bench:
	python cvdp-pipeline/bench.py run --dataset $(DATASET) $(ARGS)
