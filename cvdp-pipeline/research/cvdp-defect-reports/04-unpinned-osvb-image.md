# [Draft] Results on dataset ≤ v1.0.4 are no longer reproducible: the default sim image was an unpinned tag, and today's image under that tag cannot import cocotb

**Status:** draft, not filed. Reproduced 2026-12-03 on the Docker Hub mirror of the tag (see "Caveat").

## Summary

Before v1.1.0, `src/config_manager.py` defaulted `OSS_SIM_IMAGE` to the floating tag
`ghcr.io/hdl/sim/osvb` (commit `b0f7c67`, "Initial commit of public release infrastructure").
v1.1.0 (commit `1f8c96b`, 2026-04-15) switched the default to the locally built
`nvidia/cvdp-sim:v1.0.0`, which fixes this going forward. But anyone re-grading v1.0.x results, or
comparing against numbers published on v1.0.x datasets, still resolves the old tag, and the image
currently behind it is broken:

```
$ docker run --rm hdlc/sim:osvb sh -c 'pip3 show cocotb | head -2; ls /usr/local/lib/python3.9/dist-packages/cocotb/libs'
Name: cocotb
Version: 0.0.0
ls: cannot access '/usr/local/lib/python3.9/dist-packages/cocotb/libs': No such file or directory
```

Every cocotb harness then fails at collection
(`OSError: …/cocotb/libs/libgpi.so: cannot open shared object file`), so a correct reference solution
scores 0. Image inspected: `hdlc/sim:osvb`, id `sha256:c9f29397b217…`, created 2026-11-27, Icarus
Verilog 14.0 (devel). Graded with SiliconCrew's `bench.py calibrate` on
`cvdp_v1.1.0_example_agentic_code_generation_no_commercial_with_solutions.jsonl`: golden and
context-only both ERROR (harness never ran).

## Ask

1. In `README.md` / `CHANGELOG.md`, note that v1.0.x results must be re-graded with a digest-pinned
   osvb image, and publish the digest NVIDIA used (for example the one SiliconCrew pinned in July:
   `ghcr.io/hdl/sim/osvb@sha256:6fc999d943f1b8f8c49e7221459ae01e57afd33f7e73c3734b9a65be25e7f434`, if
   NVIDIA can confirm it matches theirs).
2. Going forward, consider recording the image digest (not only the tag) in report provenance; v1.2.0
   already records the runner commit, so this would complete it.

## Caveat (check before filing)

The sandbox this was found in cannot reach `ghcr.io` blob storage, so the broken image was the
**Docker Hub mirror** `hdlc/sim:osvb` published by the same hdl/containers project, not the ghcr image
itself. Before filing, run the one-liner above against `ghcr.io/hdl/sim/osvb` (unpinned). If ghcr is
fine, this becomes a smaller "please pin a digest" request, and the broken mirror is an issue for
[hdl/containers](https://github.com/hdl/containers) rather than NVIDIA.
