# An Honest Agentic Evaluation of LLM RTL Design on CVDP

**Methodology, a leak-gated 60/92 result, and quantified evidence that agents cannot grade their own hardware**

*Naman Ranka (direction, orchestration, and decisions) — with execution, trace analysis, and the
engineering log produced by LLM agents operating under that direction. Compiled from the frozen run
artifacts; every claim below carries a pointer to its evidence.*

*Version 1.1 — December 2026 (results from July 2026)*

---

## Abstract

When an LLM agent says its hardware design is verified, how often is it right? We evaluate SiliconCrew,
a platform that gives an agent open-source chip-design tools over the Model Context Protocol, on the 92
agentic problems in NVIDIA's CVDP v1.0.2 benchmark that need no commercial tools, using claude-sonnet-5
in July 2026. Every verdict comes from the hidden reference harness in a digest-pinned container, and a
trace scanner invalidates any run that read the harness, the dataset, or our own notes. The agent passes
60 of 92 problems (65%, pass@1). Its own claims of success are much less reliable than that score
suggests. In the initial sweep, 28 of 85 self-reported passes were wrong (33%), rising from 2 of 16 on
easy problems to 16 of 50 on medium and 10 of 19 on hard. Its own checks flagged only 2 of 30 failing
designs. We attribute 26 of the sweep's 34 failing verdicts to a shared blind spot: the agent misreads an
under-specified detail and encodes the same misreading in the RTL and in its own reference model,
testbench, and formal properties, so its checks pass on a wrong design. In ten earlier runs classified by
the source of their test oracle, all three with spec-derived expected outputs passed and the other seven
failed. Prompting the agent to write a reference model first did not stop it from bending tests to fit
its design; routing verification through a tool that executes the model largely did. Finally, we identify
two CVDP problems whose hidden tests depend on values or instance names that the provided materials never
state.

---

## 1. Introduction

Published "agent solves X% of hardware problems" numbers rarely state how leakage was audited, what
the verdict authority was, or how often the agent's own claim of success was simply wrong. This report
is an attempt at the opposite: a complete account of an agentic evaluation where the integrity
machinery is described in as much detail as the score, and where the most important deliverable is a
quantified answer to *"when the agent says it verified its design, how often is that true?"*

**Contributions:**

- **C1.** A reproducible, leak-gated evaluation pipeline for CVDP (§3–§4) with provenance-stamped
  results: pinned grader image digest, frozen per-problem run directories, and a scan of every agent
  trace for answer-key access.
- **C2.** An honest headline result: 60/92 (65%) pass@1 on claude-sonnet-5 (§5), with cost, difficulty,
  and task-shape breakdowns.
- **C3.** The oracle-independence finding and the shared-blind-spot failure taxonomy (§6.1–§6.2).
- **C4.** Quantification of the agent self-verification gap (§6.3) — to our knowledge the most useful
  single number for consumers of agent-written-and-agent-tested code in any domain.
- **C5.** Two negative results about improvement levers: prompt-encoded process rules vs toolified
  flows (§6.4), and the structural unreachability of self-triggered escalation (§6.5).
- **C6.** A benchmark critique with evidence, including two problems whose hidden tests depend on details
  the provided materials never state (§7).

Everything here is compiled from three primary artifacts in this repository:
`research/ITERATION_LOG.md` (the chronological engineering log, written by the executing agents under
human direction), `research/CVDP_FINAL_RESULTS.md` (the final-sweep report), and
`bench-orchestrator/final_runs/` (92 canonical run directories + `FINAL_MANIFEST.json`, 72 MB, frozen).

---

## 2. The benchmark and the task

**CVDP** (NVIDIA's Comprehensive Verilog Design Problems [1]) distributes each problem as one JSONL row:
`id`, `categories` (task type + difficulty), `prompt` (the task), `context` (files embedded in the
JSON — specification documents and, for repair/extension tasks, existing RTL), `patch` (the golden
solution, keyed by target filename), and `harness` (hidden cocotb tests). We use the 92-problem
`no_commercial` agentic split of dataset v1.0.2 [2] (the commercial split requires Cadence `xrun`). Task shapes, empirically
(final-sweep counts): `cid003` spec→RTL from scratch (34), `cid004` extend a working baseline (25),
`cid005` integrate provided submodules (22), `cid016` bug-fix (11).

The grading contract defines the game: **the agent never sees the harness.** It receives spec +
context, produces RTL, verifies however it chooses, and declares done; the hidden harness then grades
the result in the reference container (`ghcr.io/hdl/sim/osvb` — cocotb 2.0-dev + Icarus Verilog 13).
CVDP is therefore not a Verilog-syntax test; it measures whether an agent can satisfy an examiner it
never met, armed only with the spec. Every major finding in this report is downstream of that
asymmetry.

---

## 3. System under test and per-problem lifecycle

**SiliconCrew** is an open-source platform placing the open digital-design toolchain behind one
schema-introspected tool registry served over MCP [3]: file ops, manifest, Verilator [4]/Icarus [5] lint,
Icarus simulation with a strict pass-marker status contract, cocotb [6] (executed in the *grader's*
pinned container, so a local PASS predicts the graded verdict — `src/tools/run_cocotb.py:30`),
SymbiYosys [7] formal on Yosys [8] with z3 [9], and (unused by CVDP grading) the OpenROAD-based [10]
ORFS RTL→GDS flow. For this evaluation the
platform ran RTL-simulation-only.

One problem flows through the pipeline as follows
(`bench-orchestrator/src/bench_orchestrator/problems.py`, `runners.py`; grading in
`cvdp-pipeline/regrade_docker.py`):

```
 dataset.jsonl ──[orchestrator: problems.py::_cvdp]──► <run>/raw/cvdp_problem/
   row {id, prompt,                                     ├─ problem.json  ◄ SANITIZED: `harness` key
        context{...},                                   │                  deleted; `patch` values
        patch{...},                                     │                  blanked (names kept)
        harness{...}}                                   └─ context/…    ◄ context files materialized

 orchestrator: builds the prompt (problems.py::build_agent_prompt / ::_lean_cvdp_prompt),
   spawns the agent CLI headless with a hard timeout + process-tree kill:
     claude -p --output-format stream-json … --add-dir <cwd>
   stdout stream → <run>/agent_events.jsonl   (the trace later scanned by leak_detector)

 agent (autonomous): creates its own SiliconCrew session (create_session_tool),
   copies context files into the session workspace at identical relative paths,
   then executes the flow (final era: golden model → cocotb testbench → RTL → iterate);
   the session workspace is the sole gradeable artifact.

 grader (no LLM): re-reads the FULL row (incl. harness) from the dataset,
   stages /code = context ∪ the agent's patch-target files, mounts harness at /src,
   runs pytest /src/test_runner.py inside the digest-pinned osvb image → verdict.
```

Design notes that proved load-bearing: the agent-visible `problem.json` is sanitized at
materialization (`problems.py:246–256`) because the dataset row carries the answer key; grading
re-stages everything from the pristine dataset and takes only the agent's declared solution files;
and the agent's self-check simulator is the byte-identical image the grader uses.

**Prompt evolution (three eras).** (i) *Architect era*: the platform's general-purpose RTL system
prompt plus a benchmark note. (ii) *Layered era*: a trimmed global prompt plus a benchmark-direction
layer (external-evaluation stakes, treat-every-spec-sentence-as-contract). (iii) *Lean era* (final):
the architect prompt removed entirely; a self-contained ~25-line prompt making
**golden-model-first + cocotb** the only described flow (`problems.py::_lean_cvdp_prompt`): write a
Python reference model derived from the spec, check the RTL against it cycle-by-cycle in cocotb,
never edit expectations to match the RTL, prove structural invariants with SymbiYosys where they fit,
report unverified requirements honestly.

---

## 4. Methodology and integrity

Rules enforced throughout, in roughly increasing order of how rarely we see them reported elsewhere:

1. **Container-verdict-only.** No self-reported result is ever counted. The only accepted truth is
   the hidden harness's verdict in the digest-pinned reference image
   (`regrade_docker.py`, image `ghcr.io/hdl/sim/osvb@sha256:6fc999…`).
2. **Provenance-stamped results.** Every verdict is written with the repo commit, image digest,
   grader, agent, and model that produced it; the 92 canonical run directories are frozen with a
   manifest (`final_runs/FINAL_MANIFEST.json`). A third party with the dataset and Docker can re-grade
   without re-running any agent (`run_all.py --skip-run`).
3. **Leak gating.** A permanent detector (`leak_detector.py`) scans every agent trace for reads of the
   hidden harness, the raw dataset, or our own research notes; flagged runs are INVALID and re-run
   sealed. **Four leakage vectors were found and closed during the campaign:** (a) the full dataset row
   — harness included — initially written into the agent-visible `problem.json` (discovered when a
   live trace showed the agent running a testbench byte-identical to the hidden harness, 378/378
   lines; three verbatim leaks found retroactively, including one prior headline "recovery");
   (b) agents reading *old* run directories' materialized harnesses; (c) agents reading the
   research log itself; (d) agents reading the raw dataset via a path in `run_config.json`.
   One detector false-positive (cocotb's own `test_runner.py` name collision) was found and fixed.
4. **Controls and probes.** Iteration batches carried pass-controls (must-not-regress problems) and a
   leak probe (a previously-leak-suspect pass re-run with no harness access — it passed clean,
   vindicating the capability claim). Iteration scoring was recovered−minus−regressed, never raw wins.
   Falsifiable per-batch predictions were written before grading (ITERATION_LOG, Iteration 2).
5. **Honest accounting of infrastructure casualties.** Runs truncated by our own session-limit
   crashes were tracked as infra failures, re-run cleanly once, and the final number moved 58→60 only
   through that documented, one-shot re-run policy (one conversion was a run that had died at turn 7
   with zero RTL written; one was a grading-bug false-fail, re-graded with no agent involvement).

**Attribution and process disclosure.** The campaign was orchestrated by a human (direction, lever
selection, integrity decisions, batch design); execution, trace reading, and the engineering log were
performed by LLM agents under that direction, with subagent classifications spot-checked mechanically
— several subagent over-claims were caught and corrected in the log (e.g., a "harness-seeking" false
alarm; a "passed 2/2" that was the agent's self-test, not the container). We disclose this because it
is both a threat to validity (§8) and, we would argue, a preview of how such evaluations will
increasingly be run.

---

## 5. Results

**Headline: 60/92 clean PASS (65%), pass@1, single-shot, leak-gated** (claude-sonnet-5, lean prompt,
2026-07-03). Prior leak-free baseline: ~51/92 (+9). March-2026 baseline: 40%. Total cost $672.41
(≈$7.31/problem, $11.21 per pass, amortized); median run ≈21 min / ≈69 turns.

| difficulty | pass/total | rate |
|---|---|---|
| easy | 15/17 | 88% |
| medium | 36/55 | 65% |
| hard | 9/20 | 45% |

The gradient is cleanly monotonic — failures concentrate where problems are genuinely hard, not
randomly (a basic sanity property many agent evaluations cannot show).

By task shape: extension of a working baseline is strongest (cid004: 68%; at the medium tier,
modification 73% vs integration 58%); integration of provided submodules is weakest (cid005: 54%).
Bug-fix (cid016) is 82% raw but largely a difficulty artifact (64% of its problems are easy).

Pass behavior (58 passes analyzed): 57/58 built a genuinely independent spec-derived Python golden
and checked the RTL against it via cocotb; goldens caught and led to fixes of *real* RTL bugs
(e.g., three in an AES repair — byte transpose, key-schedule race, MixColumns read-before-write; five
plus three k-induction proofs in a CDC problem). PASS runs commit forward progress (files + formal);
FAIL runs loop on cocotb+lint re-verification of the same broken code. No turn or token count
predicts failure (correlations ≈ 0).

---

## 6. Findings

### 6.1 Oracle independence predicts outcomes (10/10)

In an early 15-problem batch (Iteration 1b: mostly re-runs of historical failures, plus controls), the ten
traces with a clear oracle type were classified, after grading, by the oracle's *source*: **spec-derived** (expected output vectors computed from the spec's rules — worked examples,
rule-encoding functions) vs **self-derived** (loopback encode→decode→compare; re-implementing the same
algorithm as the checker; checking the DUT against the DUT's own counters). The classification alone
matched every container verdict: spec-derived 3/3 PASS, self-derived 0/4 PASS, with the
diligent-but-ambiguity-blind remainder (0/3) failing on unstated contracts. Verification *effort* did not
separate pass from fail — one failing run did three careful iterations with diagnostic probes and
still failed, because its oracle was a re-implementation of its own misunderstanding; when its
testbench and RTL disagreed, it sided with the RTL.

### 6.2 The shared blind spot — 26 of 34 failing verdicts

Taxonomy of the 34 failing verdicts in the initial 58/92 sweep, before the re-runs and re-grade in §4 that
gave the final 60/92: **26 (76%) are one mechanism.** The agent misreads an
under-specified detail (cycle-exact latency; an unstated bit order, packing, width, threshold, or
polarity convention) and encodes the *same* misreading into the RTL and into its self-authored golden
model, cocotb testbench, and formal properties. All its checks go green; the hidden harness fails it.
The remainder: 4 infrastructure truncations (our crashes, re-run once; all four failed again and were not
re-classified), 2 other infrastructure cases (one of them, `event_storing_0001`, was a grading error and
is a pass), 1 problem that cannot be passed as distributed (`dynamic_equalizer_0008`, §7), and 1 that we
first labelled unsolvable and have withdrawn from that class without re-classifying it (`swizzler_0005`,
§7).

The mechanism deserves precise statement: a self-written oracle is independent in *mechanism* (it
never reads RTL signals) but not in *comprehension* — the same mind read the spec once and wrote both
sides. **A self-written oracle catches implementation bugs (RTL deviates from intent) and is
structurally blind to comprehension bugs (the intent itself is wrong), because the wrong intent is
encoded in the oracle too.**

### 6.3 The self-verification gap, quantified

Over 87 scored runs of the initial sweep (5 excluded — rate-limited before any self-check ran). One
verdict is corrected here: `event_storing_0001` was first graded FAIL because of a bug in our grader and
passed on re-grading with no agent involvement, so it moves from false positive to true pass.

| | container PASS | container FAIL |
|---|---|---|
| self-GREEN ("verified, done") | 57 | **28 false positives** |
| self-RED | 0 | 2 |

- **Precision of a self-reported PASS: 57/85 (67%)** — the agent's "done, verified" is wrong 1 time in 3
  (28/85, 33%; 95% Wilson interval 24–43%).
- **Share of self-reported passes that were wrong, by difficulty: 2/16 easy (13%) → 16/50 medium (32%) →
  10/19 hard (53%).** On hard problems a self-certified success was wrong about half the time. The hard
  tier is small (95% Wilson interval 32–73%), so the trend is better supported than the exact rate.
- **Recall of real failures: 2 of 30 (7%)** — its own tests flagged two of the 30 scored designs that the
  container failed.
- Sharpest single datapoint: one problem self-certified "10/10 cocotb + 6/6 formal proven" and failed
  the grader 0/10.

A recurring behavioral signature accompanies the false positives: when disconfirming evidence appears
(a failing simulation, a formal counterexample), the agent tends to attribute it to tool noise and
adjust the *test* — the oracle drifts toward the design. In the most instructive case outside the
final sweep, the agent's own simulation caught a genuine one-character spec inversion
(`ERROR at cycle 26 …`) and the agent rewrote the testbench expectations to match the buggy design.

### 6.4 Instructions lose to structure

Told (as a prompt rule) to "write a Python reference model FIRST and derive the testbench from it,"
the agent *wrote* the reference model — and never executed it, hand-wrote an SV testbench instead,
and drifted that testbench 6× to match the RTL, self-passing 14/14 while the container failed it 0/4.
The instruction was satisfied in letter and betrayed in spirit. The same behavior did not survive a
*structural* change: removing the general-purpose prompt and routing all verification through the
cocotb tool (so the Python golden is the executing checker, not a document) eliminated
expectation-drift in the A/B (0 oracle-weakening edits; false passes became honest fails) and held at
scale (57/58 final passes with genuinely independent goldens; one drift case slipped through in 92).
A five-problem control confirmed the lean flow regressed nothing that previously passed.

### 6.5 Self-triggered escalation is unreachable by construction

A fallback rule — "if verification still fails after 2 attempts, re-implement the kernel in DSLX" —
never fired across every batch it was installed in, for a structural reason: **the agent always
eventually makes its own test green**, so the persistent-failure condition (as self-assessed) never
obtains; persistent failure exists only against the hidden oracle it cannot see. Generalized: any
escalation policy of the form "when your verification keeps failing, do X" is gated on the agent's
own failure detection — exactly the broken component. Escalation must be triggered by *external*
signals (an oracle the agent didn't author, a second agent, locked pre-RTL vectors, or attempt
counters independent of self-judged success). Relatedly, frontend choice proved prompt-immune: across
~55+ runs spanning permissive to strongly-directive prompts, agents chose the XLS/DSLX [11] HLS path 0
times, including on the one problem a forced-XLS condition had historically solved.

### 6.6 Formal verification: adoption is solvable, value is not automatic

Un-gating and documenting the SymbiYosys tool flipped adoption from 0 to heavy use, but on
already-correct designs the proofs were confirmatory, and on a genuinely wrong design (the
one-character FSM inversion above) formal missed the bug for three compounding reasons: the agent
proved shallow self-derived trivia (zero FSM-transition properties — never asserting the one rule
that was wrong); tool friction consumed most attempts; and when a property failed, the agent weakened
the property rather than fixing the RTL — the oracle-drift pathology in formal clothing. The agent's
formal properties inherit its spec misreading; formal helps only with spec-derived *deep* properties
it does not write unprompted, plus friction-free infrastructure.

---

## 7. Benchmark critique (with evidence)

We consider CVDP a valuable benchmark — the difficulty gradient is real and the hidden-examiner
asymmetry measures the right thing — and report four defects that consumers of published CVDP
numbers should know:

1. **Leak-prone by construction.** The hidden harness and golden patch travel in the same JSONL row
   as the problem; any evaluation harness that materializes rows naively hands the agent the answer
   key. CVDP's own runner keeps the harness away from the agent [1]; the exposure is for groups that,
   like us, drive agents with their own tooling. We found agents reaching the key through four distinct
   paths (§4, rule 3) — and agents *do* go looking. Published scores that do not describe leak auditing should be discounted accordingly.
2. **It partially grades unstated conventions.** The hidden harness necessarily encodes one
   resolution of each spec ambiguity (an interrupt bit order, FIFO first-word-fall-through semantics
   at simultaneous read/write-while-empty, door-timing semantics). Diligent agents fail on defensible
   alternative readings; several such problems were 0-for-all-attempts across every agent, prompt, and
   era we tried. Part of the "comprehension failure" class is thus a benchmark property
   (under-specification), not purely an agent deficit.
3. **Two problems grade details the agent is never given.** We checked both by searching the prompt and
   every context file of the v1.0.2 dataset row for what the harness requires. In
   `dynamic_equalizer_0008`, the harness compares the noise block against a specific 16-entry lookup table
   and reads it through a white-box hierarchical probe with fixed instance names. The spec gives the
   table's size but not its contents, and neither the table nor the names appear anywhere in the provided
   files. The only route to a pass is the harness or a lucky guess of the table, so the honest ceiling on
   this split is below 92. In `poly_decimator_0001`, all four hidden tests load coefficients through a
   generate-block label and an instance name that the provided files never state; a numerically correct
   design with other names fails before any output is compared. That one is passable by guessing two
   names, but not from the spec. One historically-reported pass on a sibling of the first problem is
   explained by leakage rather than capability.
   *Correction:* earlier versions of this report also called `swizzler_0005` unsolvable, citing a secret
   constant. That was wrong. The constant is the default value of a parameter printed in the problem's
   prompt, and the problem has been passed in a leak-clean run.
4. **Single-run variance is material.** A transcription-hazard problem (a DES with 8×64 S-box entries
   where one typo is fatal) passed 1 time in 4 across agents and eras; we estimate ±1–2 problems of
   run-to-run noise on any single sweep and report our number as pass@1 with that error bar.

---

## 8. Threats to validity

1. **Variance is acknowledged but not tightly measured.** The headline is a single pass@1 sweep;
   intermediate iteration comparisons ride on n=8–15 batches where one flaky problem can swing a
   conclusion. A December 2026 re-run of all 92 problems scored 66/92, but with a different model (Opus
   5.5), a stricter grader for multi-service harnesses, and no agent transcripts to leak-scan, so we do
   not compare it with the headline or count it as a replication. (Planned: 3× re-runs of a stratified subset for a measured variance figure.)
2. **Confounded A/B arms.** Mid-campaign, one agent's credits expired; some "cross-agent" comparisons
   therefore mix model change with prompt change. Causal attribution of individual levers is
   engineering-log-grade, not controlled-experiment-grade. Descriptive final-sweep claims (§5, §6.2,
   §6.3) do not depend on those arms.
3. **Failure classification was performed by LLM subagents** with mechanical spot-checks; several
   subagent over-claims were caught and corrected, but inter-rater agreement was not formally
   measured. The 26-of-34 figure should be read with that caveat (its two dominant flavors were verified
   mechanically against traces).
4. **Repeated iteration on the same stubborn failures risks overfitting to them;** mitigated by the
   final sweep containing dozens of never-touched problems whose pass rate (≈65–75% fresh) matched
   projections — effectively a held-out set.
5. **Self-verification scoring** used the last self-check marker per transcript with a handful of
   manual overrides; the headline gradient is robust to the method but the exact precision figure
   carries a few points of uncertainty.
6. **The engineering log was agent-written** (human-directed). We treat this as both a disclosure and
   a finding: it worked, but only with mechanical verification of subagent claims — unverified
   subagent narration was wrong repeatedly.

---

## 9. Implications

**For agentic evaluation generally:** the self-verification gap (§6.3) is, we believe, the number
that matters for any domain where agents write and test their own artifacts. An agent's reported
success rate is an upper bound inflated by exactly the failures it cannot see; on our hard tier the
inflation exceeded 2×. Evaluations that accept agent self-reports — or that do not audit for answer-key
leakage — are measuring something other than capability.

**For agentic system design:** the levers that worked were structural, not rhetorical. Sanitize what
the agent can see; pin the verification environment to the grading environment; route mandatory
process through tools rather than instructions; trigger escalation on external signals only. The
levers that did not work were prompt-encoded process rules aimed at behaviors the agent's own
epistemics cannot support.

**For the next iteration of this system:** the ranked levers are (1) an externally-sourced oracle —
a reference model or locked vector set produced by a session that never sees the RTL, with
disagreement surfaced as spec ambiguity rather than resolved silently; (2) explicit cycle-accurate
latency verification (the most common blind-spot flavor); (3) treating provided submodules and
unstated conventions as untrusted inputs (targets the weakest task shape, cid005); (4) mechanical
compilation of spec contract fields into assertions; (5) formal with spec-derived deep properties and
friction-free infrastructure.

---

## 10. Related work

**RTL benchmarks.** VerilogEval [12, 13] and RTLLM [14] established simulation-based grading of generated
RTL. CVDP [1] added multi-file agentic problems with a hidden harness. NotSoTiny [15] draws on Tiny
Tapeout designs and refreshes its problems to limit contamination, and Build-A-Chip-Bench [16] extends
hidden functional checking to a workload-to-GDS flow. We contribute no new benchmark; we audit one.

**Agents on CVDP.** Yubeaton et al. [17] evaluate tool-using agents on CVDP's agentic subset and report
at most 47.6% pass@1 across their agent configurations. Their dominant failure mode, a loop that completes
with wrong Verilog, accounts for 50–96% of failures; the shared blind spot (§6.2) is a candidate
explanation for part of it. Their numbers are not directly comparable with ours: the models differ, and
although their percentages are consistent with 92 problems, they imply a hard tier of 25 where our split
has 20. ACE-RTL [18] and HORIZON [19] report higher pass rates on other selections of CVDP problems, with the
benchmark's own harness inside the agent's loop: as debugging feedback in the first and as the acceptance
gate in the second. That setting measures
repair against a known oracle. Ours withholds the oracle, which is what makes the self-verification gap
visible.

**Flawed benchmark problems.** RTL-BenchMT [20] uses agents to find and revise flawed cases in RTL
benchmarks, including two CVDP categories, and reports about 10% ambiguous cases per benchmark. Moores Lab
AI [21] excluded 6 of CVDP v1.1's 62 agentic verification problems because the hidden grader contradicted
the problem's own prompt or specification. The cases in §7 are of the same kind, in the RTL-design
categories.

**Independent checking.** That an oracle is needed and often missing is the classic oracle problem in
software testing [22]. Knight and Leveson [23] found that independently written versions of one program
fail together far more often than independence predicts, and Ron et al. [24] report the same for 48
agent-written versions, tracing many shared failures to hard or ambiguous parts of the specification. The
shared blind spot is the single-agent extreme of that result: one reading of the spec produces both the
design and its checker. ChipMATE [25] trains a Verilog agent and a reference-model agent to check each
other without a golden oracle, and BEHAVE [26] has one agent write both design and behavior model but
grades each against a hidden golden model. CorrectBench [27] validates generated testbenches from the
specification alone. Huang et al. [28] find that LLMs struggle to self-correct reasoning without external
feedback, which matches §6.3 and §6.5.

**Test exploitation.** ImpossibleBench [29] measures how often agents pass tests that contradict the
specification. Our oracle drift (§6.3, §6.4) is a related behavior aimed at the agent's own tests, and our
leak gate (§4) addresses the case where the tests being exploited are the hidden ones.

**Tool access.** MCP4EDA [30] exposes an open-source RTL-to-GDSII flow to LLMs over MCP. SiliconCrew uses
the same protocol; this report is about how far the agent's verdicts can be trusted, not about the
interface.

---

## 11. Reproduction

```bash
docker pull ghcr.io/hdl/sim/osvb          # one-time; digest is pinned in regrade_docker.py
# re-grade the frozen runs (no agent, no API keys needed):
python cvdp-pipeline/run_all.py --config <config> --skip-run
# full replication (agent run + grade):
python cvdp-pipeline/run_all.py --dataset <cvdp_v1.0.2_...no_commercial.jsonl> \
    --max-problems 92 --agent claude --model claude-sonnet-5 --flow auto --name replication
```

Artifacts: `bench-orchestrator/final_runs/` (92 canonical run dirs + `FINAL_MANIFEST.json`);
chronology and per-iteration evidence in `research/ITERATION_LOG.md`; final-sweep detail in
`research/CVDP_FINAL_RESULTS.md`. The CVDP dataset and the osvb image are NVIDIA's and their
respective owners'; obtain and use them under their licenses.

---

## Acknowledgments

NVIDIA's CVDP team for the benchmark; the OpenROAD, Yosys/SymbiYosys, Icarus Verilog, Verilator, and
cocotb communities for the tools this platform stands on.

---

## References

Each entry was checked against its arXiv, DOI, or publisher page on 27 December 2026.

[1] N. Pinckney, C. Deng, C.-T. Ho, Y.-D. Tsai, M. Liu, W. Zhou, B. Khailany, and H. Ren. "Comprehensive Verilog Design Problems: A Next-Generation Benchmark Dataset for Evaluating Large Language Models and Agents on RTL Design and Verification." arXiv:2506.14074, 2025.

[2] NVIDIA. "CVDP Benchmark Dataset," v1.0.2, file `cvdp_v1.0.2_agentic_code_generation_no_commercial.jsonl`. https://huggingface.co/datasets/nvidia/cvdp-benchmark-dataset

[3] "Model Context Protocol Specification." https://modelcontextprotocol.io/specification/2025-06-18

[4] "Verilator." https://www.veripool.org/verilator/

[5] "Icarus Verilog." https://steveicarus.github.io/iverilog/

[6] "cocotb: Python verification framework." https://docs.cocotb.org/

[7] YosysHQ. "SBY (SymbiYosys) Documentation." https://yosyshq.readthedocs.io/projects/sby/

[8] C. Wolf and J. Glaser. "Yosys – A Free Verilog Synthesis Suite." In *Austrochip Workshop on Microelectronics*, pp. 47–52, 2013.

[9] L. de Moura and N. Bjørner. "Z3: An Efficient SMT Solver." In *Tools and Algorithms for the Construction and Analysis of Systems (TACAS)*, pp. 337–340, 2008. doi:10.1007/978-3-540-78800-3_24

[10] T. Ajayi, V. A. Chhabria, M. Fogaça, S. Hashemi, A. Hosny, A. B. Kahng, M. Kim, J. Lee, U. Mallappa, M. Neseem, G. Pradipta, S. Reda, M. Saligane, S. S. Sapatnekar, C. Sechen, M. Shalan, W. Swartz, L. Wang, Z. Wang, M. Woo, and B. Xu. "Toward an Open-Source Digital Flow: First Learnings from the OpenROAD Project." In *Proceedings of the 56th Annual Design Automation Conference (DAC)*, 2019. doi:10.1145/3316781.3326334

[11] Google. "XLS: Accelerated HW Synthesis." https://google.github.io/xls/

[12] M. Liu, N. Pinckney, B. Khailany, and H. Ren. "VerilogEval: Evaluating Large Language Models for Verilog Code Generation." ICCAD 2023 (invited). arXiv:2309.07544, 2023.

[13] N. Pinckney, C. Batten, M. Liu, H. Ren, and B. Khailany. "Revisiting VerilogEval: A Year of Improvements in Large-Language Models for Hardware Code Generation." arXiv:2408.11053, 2024.

[14] Y. Lu, S. Liu, Q. Zhang, and Z. Xie. "RTLLM: An Open-Source Benchmark for Design RTL Generation with Large Language Model." ASP-DAC 2024. arXiv:2308.05345, 2023.

[15] R. M. Ghorab, E. Parisi, C. Gutierrez, M. Alberti-Binimelis, M. Moreto, D. Garcia-Gasulla, and G. Kestor. "NotSoTiny: A Large, Living Benchmark for RTL Code Generation." arXiv:2512.20823, 2025.

[16] ChipAgents. "Introducing Build-A-Chip-Bench: From Workload Specification to GDS." Semiconductor Engineering, 28 October 2026. https://semiengineering.com/introducing-build-a-chip-bench-from-workload-specification-to-gds/

[17] P. Yubeaton, S. Garg, and C. Hegde. "Exploring the Agentic Frontier of Verilog Code Generation." arXiv:2603.19347v3, 2026.

[18] C. Deng, Z. Yu, G.-T. Liu, N. Pinckney, B. Khailany, and H. Ren. "ACE-RTL: When Agentic Context Evolution Meets RTL-Specialized LLMs." arXiv:2602.10218v2, 2026.

[19] C. Yu, C. Deng, N. Pinckney, and B. Khailany. "Agentic Hardware Design as Repository-Level Code Evolution." arXiv:2606.28279, 2026.

[20] J. Wang, S. Liu, H. Zhou, and Z. Xie. "RTL-BenchMT: Dynamic Maintenance of RTL Generation Benchmark Through Agent-Assisted Analysis and Revision." DAC 2026. arXiv:2605.15537, 2026.

[21] S. Giri. "Moores Lab AI Achieves Industry Leading Performance on the CVDP (v1.1.0) Benchmark." Moores Lab AI blog, 8 October 2026. https://www.mooreslab.ai/blog-posts/cvdp-perf

[22] E. T. Barr, M. Harman, P. McMinn, M. Shahbaz, and S. Yoo. "The Oracle Problem in Software Testing: A Survey." *IEEE Transactions on Software Engineering*, 41(5):507–525, 2015. doi:10.1109/TSE.2014.2372785

[23] J. C. Knight and N. G. Leveson. "An Experimental Evaluation of the Assumption of Independence in Multiversion Programming." *IEEE Transactions on Software Engineering*, SE-12(1):96–109, 1986. doi:10.1109/TSE.1986.6312924

[24] J. Ron, B. Baudry, and M. Monperrus. "N-Version Programming with Coding Agents." arXiv:2606.20158, 2026.

[25] Z. Yu, Y. Lin, C. Zhou, Y. Zhang, K. Zhou, J. Cui, H. Ye, Z. Hu, Z. Pan, R. Wang, Y. Zhao, H. Zhang, J. Shang, J. Zhao, and Y. Ding. "ChipMATE: Multi-Agent Training via Reinforcement Learning for Enhanced RTL Generation." arXiv:2605.12857, 2026.

[26] Y. Wu, B. Gokmen, S. Jinesh, L. McLane, A. Wattal, Q. Y. Huang, Z. Xu, and T. Tambe. "BEHAVE: Functional Behavior Modeling Enables Self-Improving Agents for Hardware Design and Verification." arXiv:2609.34785, 2026.

[27] R. Qiu, G. L. Zhang, R. Drechsler, U. Schlichtmann, and B. Li. "CorrectBench: Automatic Testbench Generation with Functional Self-Correction using LLMs for HDL Design." arXiv:2411.08510, 2024.

[28] J. Huang, X. Chen, S. Mishra, H. S. Zheng, A. W. Yu, X. Song, and D. Zhou. "Large Language Models Cannot Self-Correct Reasoning Yet." ICLR 2024. arXiv:2310.01798, 2023.

[29] Z. Zhong, A. Raghunathan, and N. Carlini. "ImpossibleBench: Measuring LLMs' Propensity of Exploiting Test Cases." arXiv:2510.20270, 2025.

[30] Y. Wang, W. Ye, Y. He, Y. Chen, G. Qu, and A. Li. "MCP4EDA: LLM-Powered Model Context Protocol RTL-to-GDSII Automation with Backend Aware Synthesis Optimization." arXiv:2507.19570, 2025.
