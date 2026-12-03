# Plugin vs bash: does Silicon Crew beat Claude Code with only a shell?

Status: design only. Nothing here has been run. Task lists: [`cvdp_subset.json`](cvdp_subset.json)
(set A, 30 CVDP problems) and [`layout_tasks.yaml`](layout_tasks.yaml) (set B, 10 layout tasks).

> This folder is under `cvdp-pipeline/research/` because the subset file holds July verdicts.
> `leak_detector.py` only flags a read when a shell read verb (`cat`, `open(`...) sits near the path, so
> a Read/Grep tool call or `head`/`sed` on these files would pass as CLEAN today. The real guard is the
> work-dir isolation in "What has to be built first"; extending the detector is item 5 there.

## The question

Is Claude Code plus the Silicon Crew plugin better than Claude Code with the same EDA tools installed
and only bash? "Better" means more problems solved, or the same number for fewer tokens or less time.

## Is this a good experiment?

Yes, with four fixes to the one-line version ("run the same problems twice and compare").

1. **Separate the plugin's tools from its instructions.** The plugin ships skills and a methodology
   (golden model first, cocotb plus formal). A win could come from that text alone, which costs nothing
   to copy into a CLAUDE.md. So there is a third arm that gets the skills text but no MCP tools.
2. **Give both arms the identical container.** Same image, same binaries (iverilog, verilator, yosys,
   sby, cocotb, OpenROAD, LibreLane). The only difference is the plugin. Otherwise the plugin wins
   because it has tools the bash arm lacks, which is not the claim.
3. **Seal the bash arm.** Today `bench-orchestrator` registers the MCP server at **user scope** in its
   preflight (`runners.py: _preflight_claude`), so a bash-only run on the same machine would silently
   still have the Silicon Crew tools. It also passes `--add-dir <repo root>`, which exposes this repo.
   Both arms must run with `--strict-mcp-config` (empty config for bash, plugin config for plugin) in a
   work dir outside the repo.
4. **Run enough seeds.** One run per problem cannot detect anything smaller than a huge effect (see
   Power). Three seeds on 30 problems detects about a 20-point difference reliably.

Outside evidence says the answer probably depends on the stage. In "Can AI Agents Really Complete
RTL-to-GDS?" (arXiv:2607.17528), plain Claude Code with Sonnet 5 scored 87 and 81 on PicoRV32 while a
structured tool harness scored 96 and 92, and Tcl command mismatches were 31.7% of place-and-route
errors. Adding an EDA skills file to Claude Code made Sonnet 5 worse there (11.67 on both targets). That was one
design and one run per cell, so it is a hint, not a result. For RTL and simulation work there is no
published comparison, which is exactly why set A is worth running.

## Arms

| Arm | Tools | Instructions | Runs |
|---|---|---|---|
| A, bash | Claude Code built-ins only (Bash, Read, Edit...), MCP disabled | task prompt only | all |
| B, plugin | A + Silicon Crew plugin (PR #113 export) | task prompt + the plugin's own skills | all |
| C, skills only | A, MCP disabled | task prompt + the plugin's skills text pasted as CLAUDE.md | the 15 problems in `arm_c_half` |

Held fixed across arms: model, effort, max turns, timeout, container image, task prompt, seed count.
Interleave arms per problem and seed (A B B A ...) so API-side drift spreads evenly.

Model: Claude Sonnet 5.5 for the main run (same price as Sonnet 5, $2/$10 per million tokens).
Second pass: Claude Haiku 5.5 ($0.10/$0.50, about 20x cheaper). The hypothesis that structured tools
help weaker models more (TicTacBench saw its skill lift MiniMax by 13 points and GPT-5.4 by 3) is
worth testing, and Haiku makes the 5-seed grid affordable.

## Task sets

**Set A, 30 CVDP problems** from the same v1.0.2 no_commercial agentic file as the July 60/92 run, so
`bench.py` grades them unchanged. Stratified to match the full set: cid003 11, cid004 8, cid005 7,
cid016 4; easy 5, medium 16, hard 9. 18 of 30 passed in July (60%, close to the full set's 65%), so
both arms have room to win and to lose. Each pick has a one-line reason in `cvdp_subset.json`.

Left out, with reasons in the file: the five problems with defect drafts or 0-for-3+ histories
(dynamic_equalizer_0008, poly_decimator_0001, queue_0001, csr_using_apb_interface_0001,
swizzler_0005), hdbn_codec_0001 (a no-RTL pathology), runs with broken logs, and the trivial easy
problems both arms will pass. Floors and ceilings add cost and no signal.

Pilot (10 of the 30, listed in the file): 4 cid004, 3 cid005, 2 cid003, 1 cid016; 6 July passes.
Arm C's 15 (`arm_c_half`, fixed by a rule in the file): cid 6/4/3/2, easy/medium/hard 3/8/4, 9 July passes.

**Selection bias.** The July runs used the Silicon Crew tools, so the subset was stratified on plugin
results: the 60% pass rate is plugin-conditioned and the five excluded floor problems were plugin
fails. That can tilt the set toward the plugin. Report it as a limitation; if the plugin wins narrowly,
re-run both arms on the five excluded problems as a check.

**Set B, 10 layout tasks** in three tiers (details in `layout_tasks.yaml`):

| Tier | Tasks | Source | Grader |
|---|---|---|---|
| 1 timing repair | accu, alu, fsm_encode, multi_16bit | TicTacBench (arXiv:2609.23363) | TicTacBench's own: equivalence + latency guard + LibreLane post-PnR |
| 2 spec to GDS | asyn_fifo, radix2_div, float_multi | RTLLM v2.1 specs, hidden RTLLM testbench | hidden TB + LibreLane signoff at 0.85x the reference clock |
| 3 flow driving | gcd, picorv32, aes (optional) | ORFS sky130hd designs | ORFS image pinned to CLOSER-Bench's tag, config/SDC changes only |

Tier 1 tasks were picked from TicTacBench's per-task table: each was closed by 2 to 5 of the paper's
8 agents, so none is saturated or impossible. Tier 1 uses a grader nobody on this project wrote, which
matters if the result goes in a write-up.

Budget per layout run (CLOSER-Bench's "medium"): at most 8 full PnR runs, 25 synthesis/STA runs,
2 h wall clock (4 h for tier 3).

**The grader owns the clock.** Tiers 2 and 3 grade with the grader's own SDC: it injects the target
`create_clock` period and rejects any delivered SDC that changes the period, clock uncertainty, or adds
false/multicycle paths on the datapath (tier 2's asyn_fifo may declare the two clocks asynchronous, and
the grader checks that this is the only exception). Otherwise an agent passes by relaxing the clock.

## Metrics

Recorded per run from the stream-json log and the grader:

- **Pass** (primary): container verdict PASS and leak gate CLEAN (set A); all signoff checks pass (set B).
- **Tokens**: input, output, cache read, cache write. **Cost** in dollars at list price.
- **Wall time**, **turns**, **tool calls by kind**, and for set B the **number of PnR runs** used.
- **False-pass claims**: the agent says it is done and verified, the grader says FAIL. Score with the
  calibration script from PR #107. July's rate was about 1 in 3; a tool that lowers it is valuable even
  at equal pass rate.
- Set B only: WNS, area, power against the reference.

## Analysis and decision rule (fix these before the first run)

- Unit of analysis is the problem: average each arm's pass rate over seeds, take B minus A per problem,
  test with a paired Wilcoxon signed-rank test (ties split with `zero_method="zsplit"`, not dropped,
  since many problems will tie at 3 seeds) and a bootstrap CI over problems at the level the look uses (below). `bench.py compare`
  gives the per-seed McNemar view as a cross-check.
- Cost and time are compared per problem as the mean over **all** runs of that problem, failures
  included, plus cost per pass as a secondary number. Same paired test and bootstrap CI.
- What the design can resolve: at 30 x 3 the smallest effect detected reliably is about 20 points
  (Power). A true 10-point effect will usually read as "no clear difference". That is a property of
  the budget, so the rule says so instead of pretending otherwise.
- **Two looks, pre-registered.** Look 1 at 30 x 3; look 2 (two more seeds, 30 x 5) only if look 1
  is not decisive and its point estimate is between +5 and +15. Both looks use Pocock's two-look
  boundary: test at alpha 0.0294 and report 97.06% CIs, which keeps the overall false-win rate at 5%
  across the two looks. No further looks.
- Outcomes are checked in this order and the first match wins, so they cannot overlap:
  1. **Plugin loses** if the pass-rate CI is entirely below 0.
  2. **Plugin wins on pass rate** if the pass-rate CI excludes 0 and the point estimate is at least +10.
  3. **Plugin wins on efficiency** only if it is non-inferior on pass rate (the CI's lower bound is
     above -5 points) and mean cost or time is at least 25% lower with its CI excluding 0.
  4. Otherwise, at look 1 apply the look-2 trigger above; at look 2, "no clear difference".
- Whatever the verdict, break the results down by category and by tool
  family to see where the plugin helps (expected: formal, multi-clock, PnR) and where it does not.
- Arm C answers "tools or text?": if C is close to B, the value is in the instructions.

## Power

From `power_sim.py` (Wilcoxon with ties split, alpha 0.05, problem difficulty logit-normal around 55%
with sd 1.5, 2,000 simulations per cell), probability of detecting a true pass-rate difference:

| Problems x seeds | +10 pts | +15 pts | +20 pts |
|---|---|---|---|
| 30 x 1 | 7% | 14% | 25% |
| 30 x 3 | 32% | 59% | 82% |
| 30 x 5 | 46% | 80% | 96% |
| 40 x 3 | 41% | 72% | 92% |

So 30 x 3 reliably detects about 20 points. The second look (Analysis) adds two seeds to the same 30
problems rather than more problems. The table is at alpha 0.05; at the two-look alpha of 0.0294 power
is a few points lower. Set B, with 10 tasks, is for direction
and for the write-up story, not for significance.

## Cost and time estimates

Set A per-run cost is taken from July (Sonnet 5, same price as Sonnet 5.5): the 30 picked problems
averaged **$8.79 and a median of 86 turns per run**. The bash arm's cost is unknown; the range below
assumes it lands anywhere from 0.6x to 1.5x of that. Haiku 5.5 is assumed to use 1.5x the tokens at
1/20 the price. Set B uses the PicoRV32 figure from arXiv:2607.17528 (Claude Code plus Sonnet 5:
$20.52 and 284 min for one run) for tier 3 and rough guesses for tiers 1 and 2.

| Step | Runs | Est. cost | Est. wall time (4 runs in parallel) |
|---|---|---|---|
| 0. Dress rehearsal on Haiku 5.5: pilot 10 x 1 x 2 arms | 20 | ~$15 | ~2 h |
| 1. Pilot on Sonnet 5.5: 10 x 1 x 2 arms, plus gcd and accu | 24 | ~$210 | ~3 h |
| 2. Main set A on Sonnet 5.5: 30 x 3 x 2 arms | 180 | ~$1,600 (range $1,250 to $2,000) | ~19 h |
| 3. Haiku 5.5 grid: 30 x 5 x 2 arms | 300 | ~$200 | ~25 h |
| 4. Arm C: 15 x 3 on Sonnet 5.5 | 45 | ~$400 | ~5 h |
| 5. Set B on Sonnet 5.5: 10 x 3 x 2 arms | 60 | ~$600 | 1 to 2 days (PnR bound) |
| **Full plan** | 629 | **~$3,000** | ~4 days of machine time |
| Lean plan: steps 0, 1, 3 and set A at 1 seed on Sonnet 5.5 | 404 | ~$950 | ~2 days; directional only |

On a Claude subscription instead of an API key, these become usage-limit hours rather than dollars;
July's run hit 4 to 5 session-limit crashes, so pace it as nightly batches. With an API key, cap each
run (`CVDP_CLAUDE_MAX_BUDGET_USD=25`) so a thrashing run cannot eat the budget.

## Where to run

- **Set A on Ranka's machine.** It needs the CVDP v1.0.2 dataset (Hugging Face is blocked in cloud
  sandboxes) and Docker for `bench.py grade`.
- **Set B can run in a cloud container** (the flagship UART demo ran ORFS there via the
  `mirror.gcr.io/openroad/orfs` image), or on the same machine.
- CVDP v1.1.0 (June 2026) ships an official Claude Code agent image
  (`examples/claude-code-agent` in NVlabs/cvdp_benchmark). It is a credible third-party "bash arm" for
  a later re-run on v1.1.0, but its problem IDs and harnesses may differ from v1.0.2, so the July
  stratification would need redoing. Stay on v1.0.2 for this experiment.

## What has to be built first (small)

1. `bench-orchestrator`: an `--arm {bash,plugin,skills}` option on the Claude runner that sets
   `--strict-mcp-config` with the right MCP config, writes CLAUDE.md for arm C, and runs from a temp
   work dir instead of `--add-dir <repo>`. Record the arm in each run's provenance.
2. A token/cost extractor from the stream-json logs into `results.json` (cost exists today; tokens and
   tool-call counts do not).
3. Set B grading scripts: one per tier, each taking the agent's out/ dir and printing a JSON verdict.
   Tier 1 reuses TicTacBench's harness as-is.
4. Calibrate the tier 2 clock targets by running each RTLLM reference through the grading flow once.
5. Make `leak_detector.py` flag tool-call reads (Read/Grep `file_path`, `head`, `sed`, `grep -r`) of
   `cvdp-pipeline/research/`, with a test using a Read-tool log line.
6. Confirm the 30 IDs exist in the local v1.0.2 file (`bench.py doctor`).

## Sources

- CVDP v1.1.0 summary: https://si2.org/summary-and-key-improvements-in-cvdp1-1-0/ and
  https://github.com/NVlabs/cvdp_benchmark (README, examples/claude-code-agent)
- TicTacBench: https://github.com/observerw/TicTacBench, arXiv:2609.23363 (per-task table II)
- Can AI Agents Really Complete RTL-to-GDS?: https://arxiv.org/abs/2607.17528
- CLOSER-Bench: https://arxiv.org/abs/2607.16632 (budgets, ORFS image tag, PicoRV32 fmax pilot)
- RTLLM v2.1: https://github.com/hkust-zhiyao/RTLLM
- OpenROAD-flow-scripts designs: https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts
- July baseline: `cvdp-pipeline/bench/baselines/sonnet5_lean_2026-07-03.json`, `CVDP_FINAL_RESULTS.md`
