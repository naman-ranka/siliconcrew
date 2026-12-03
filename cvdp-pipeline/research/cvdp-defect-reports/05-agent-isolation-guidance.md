# [Draft] Enhancement: document the isolation an agentic CVDP harness needs (answer key travels with the problem)

**Status:** draft enhancement request, not filed.

## Summary

Each agentic JSONL row carries the hidden harness and the reference `patch` next to the prompt and
context. CVDP's own agent flow mounts only the workspace into the agent container, which is safe. But
many groups (ours included) drive agents through their own tooling and materialize rows themselves,
and the README does not say what must stay out of the agent's reach. In July 2026 we found agents
reaching the answer key through four separate paths, all of them our tooling's fault, all caught by a
transcript-scanning leak detector and excluded from our numbers:

1. reading a previous run's materialized `harness/` directory next to its `context/`,
2. reading the raw dataset JSONL via a path recorded in a run's config file,
3. running the hidden harness in place to see failing assertions,
4. reading the evaluator's own notes that described per-problem harness behaviour.

Agents do go looking for the grader when stuck, so published agentic scores depend on this isolation.

## Ask

1. A short "running your own agent" section in `README_AGENTIC.md`: never give the agent the JSONL, the
   `harness` field, or the `patch` field; give each problem a fresh workspace; grade outside the agent's
   filesystem.
2. Optionally, a leak-audit hook: the runner already keeps agent logs, so a check that flags reads of
   the dataset path or `harness` files would let published results state "leak-audited". We can
   contribute ours (`cvdp-pipeline/leak_detector.py` in SiliconCrew, MIT).

## Evidence

`cvdp-pipeline/research/CVDP_FINAL_RESULTS.md` §7 and `ITERATION_LOG.md`; detector at
`cvdp-pipeline/leak_detector.py`.
