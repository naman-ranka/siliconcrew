# Replicating agent-driven RTL optimization on Silicon Crew's open flow

December 11, 2026. Everything here runs on open tools: Yosys, OpenROAD/ORFS, ABC, SymbiYosys, Icarus and Verilator. The agent is Claude Opus 5.5 driving Silicon Crew's MCP tools.

## What this answers

Published agent results on RTL optimization (RTLScout, RTL-OPT, Dr. RTL) each use their own flow, library and metric. This work asks three questions:

1. Do their published rewrites still help after full place-and-route on Silicon Crew's ORFS flow?
2. Are the rewrites actually equivalent to the originals, checked with open tools?
3. With nothing but Silicon Crew's tools, how does one Claude agent compare, and at what model cost?

Throughout, results are **percentage changes against the same original run on the same flow**, never raw numbers across different flows.

## Headline results

- **FP16 multiplier (RTLScout's flagship benchmark).**
  - The Silicon Crew agent produced two designs in one run, for $8.84:
    - An area-first design with **40% less area** after place-and-route (185.3 → 110.5 µm², ASAP7).
    - A delay-first design with a **50% shorter critical path** (1.83 → 0.92 ns).
  - RTLScout publishes one optimized design (`design_v21`). On our flow it gives +1% area and −16% delay.
  - Both agent designs are proven equivalent over all 2^32 input pairs by exhaustive simulation.
  - **On RTLScout's own evaluation flow**, run in their own Docker image:
    - Agent area design: −28% area.
    - Agent delay design: −40% delay.
    - RTLScout's design_v21 in the same flow: −4% area, −29% delay.
  - RTLScout's paper reports −34% area and −38% delay for its best results. Those come from its full search ($65 per pipeline run, 313 core-hours), and the matching designs are not all published.
- **RTLRewriter benchmark (14 cases), after place-and-route at the same clock:**

  | Flow | Mean area change | Mean critical-path change | Cases more than 10% slower |
  |---|---|---|---|
  | Silicon Crew agent | −20.6% | −2.9% | 0 |
  | RTLScout, Spire rewrites | −20.2% | +41.8% | 9 |
  | RTLScout, Verilog rewrites | −12.7% | +21.2% | 5 |
  | RTLRewriter | −7.8% | −1.2% | 0 |

  - Published gains measured in Yosys cell counts mostly survive place-and-route as area gains. Delay often gets much worse, which a cell count cannot show.
  - Agent cost was $17.0 for all 14 cases ($0.42–$2.82 each).
- **RTL-OPT (Nangate45).**
  - **The paper's human-optimized references mostly do not reproduce under open synthesis.**
    - Clock-independent gate count (Yosys + ABC) over 38 designs: the references average **−4%**. Only 18 of 38 are smaller than the originals.
    - RTL-OPT's repository also ships Yosys reports for the same designs, and those give −9% (25 of 38 smaller).
    - Its Design Compiler reports give −22%, and the paper's headline is −27.6%.
    - So most of the published gain shows up under the commercial tool, not under open synthesis.
    - With ORFS's timing-driven flow at 1 ns, some references grow a lot: the dividers by +150% to +200%. The gains depend on the synthesis tool and the clock.
  - The agent ran on 10 designs, chosen up front to span the categories, for $5.0 in total. All 10 are proven equivalent.
  - By gate count, the agent averages **−16%** where the human references on the same designs average +1%. It is smaller than or equal to the reference on 8 of 10.
- **Equivalence of published work.**
  - Two of RTLScout's Spire rewrites (RTLRewriter case9 and case10) **are not equivalent**: they turn an asynchronous reset into a synchronous one. They match only if reset is never asserted mid-run.
  - Four of RTL-OPT's "human-optimized" divider references differ from the originals on **divide-by-zero**. They are proven equal for every other input.
  - Six RTL-OPT references contain undriven or x bits, so Yosys rejects the plain check. They are proven equivalent for *any* value those bits take.
- **Dr. RTL:** the agent's uart run was cut off when the API key hit its usage limit, and it gave no timing gain (WNS −0.086 → −0.090 ns at a 0.35 ns clock). The controller run was cut off before it produced a design. Dr. RTL itself reports −10.5% WNS and −13% area on uart.

## Method

### Flow (the judge)
- Every design is run through Silicon Crew's own `start_synthesis` tool:
  - ORFS in Docker, full flow to `finish`.
  - `constraints_mode=bypass`.
  - Results read from ORFS's `6_report.json`.
- Libraries: ASAP7 for RTLScout cases (as in the paper), Nangate45 for RTL-OPT and Dr. RTL. Those papers used Design Compiler on Nangate45; we use the open Nangate45 with ORFS.
- **Combinational designs are wrapped in a register on every input and output.** Silicon Crew leaves a combinational top unconstrained, so it would report no timing at all. The wrapper flops are subtracted from the area. "Delay" is the critical path from ORFS's fmax at a relaxed clock; WNS/TNS come from tight-clock runs.
- Area numbers:
  - Combinational designs: standard-cell logic area, without taps, clock tree or wrapper flops.
  - Sequential designs: all non-tap cell area.
- Identical reruns gave identical numbers (FP16 multiplier base, run twice).
- Tiny Nangate45 designs fail ORFS's power grid ("PDN-0185 insufficient width"). Those were rerun at 2% utilization, which makes a bigger die and does not change cell area.

### Equivalence (the referee)

`scripts/equiv.py` picks the check by design type:

| Design type | Check | Proof kind |
|---|---|---|
| Combinational | Yosys miter → AIG → ABC `iprove` (SAT sweeping) | Complete proof over all inputs |
| Sequential | SymbiYosys miter, `abc pdr`, from reset (or from any state after an N-cycle flush when there is no reset) | Unbounded proof |
| Sequential fallback | `smtbmc z3` | Bounded (N cycles) |

**Every "equivalent" verdict must pass two extra gates:**
1. **Planted-bug check.** A copy of the rewrite with one output bit inverted must be *refuted* by the same check. Otherwise the verdict becomes "vacuous".
2. **Self-check.** For sequential designs, a counterexample counts only if the original proves equivalent *to itself*. This catches designs whose latches make the formal model nondeterministic.

The planted-bug gate exists because of a real bug in an earlier version of this harness. `miter -ignore_gold_x` silently made the FP32 adder miter constant-true, and every check passed. All verdicts were rerun after the fix.

Special cases:
- **x / undriven bits.**
  - `--ignore-gold-x`: an x in the original is a don't-care. The original is elaborated twice (x→0 and x→1), and outputs are compared only where the two agree.
  - `--x-free`: stricter. Every x or undriven bit on either side becomes a free input, so the result holds for any value.
- **Divide-by-zero.** Both dividers are wrapped so that B==0 masks the outputs. That proof holds for every B≠0.
- **Where SAT cannot close:**
  - RTLRewriter case2/case12: 32-bit multiplier algebra, which bit-level SAT cannot close.
  - The latch-based Dr. RTL uart.

  These fall back to random co-simulation (Icarus). It is marked "~" and is **not a proof**.
- **FP16 multiplier:** all 2^32 inputs are simulated with Verilator in about 2 minutes. That is exhaustive, so it is a proof.

### The agent
- Setup:
  - `claude -p` with Opus 5.5, sandboxed with bwrap.
  - Only Silicon Crew's MCP tools: no shell, no web.
  - A dollar cap per run.
- What it was given:
  - The original RTL.
  - A self-checking testbench with captured vectors.
  - The exact judge settings.
  - An objective: minimize area (or delay) without letting the other metric grow more than 10%.
- It measured its own baseline and candidates with the same Silicon Crew tools the judge uses, and checked equivalence with `sby_tool` miters.
- Cost is `total_cost_usd` from the run's result record (list price).

**This comparison is not symmetric.**
- The agent optimizes against the judge's own place-and-route numbers, and it was told about the +10% delay guard.
- RTLScout and RTLRewriter optimized Yosys cell count, with no place-and-route feedback.
- So the RTLRewriter table measures how well each method's *output* holds up on a real flow, not which search is smarter.

## Caveats
- One agent run per design (n=1). No variance is measured.
- ASAP7 in Silicon Crew defaults to the BC corner. RTLScout reports TT. That is one reason raw numbers differ while the percentages are comparable.
- RTL-OPT and Dr. RTL baselines use open Nangate45 with ORFS, not Design Compiler.
- RTL-OPT runs at 1 ns, which is infeasible for the big designs. RTL-OPT's own DC flow used 0.1 ns. Post-route area there includes timing repair, so the clock-free gate count is the cleaner area comparison. divider_32bit was dropped from place-and-route after 50+ minutes per run.
- The agent ran on only 10 RTL-OPT designs and 2 Dr. RTL designs, because of the $50 budget. The API key then reached its usage limit.
- RTL-OPT's `mux_encode` is excluded because open Yosys cannot parse its unpacked-array ports. Dr. RTL's `ticket` fails ORFS's power grid even at 20% utilization.

## Silicon Crew product findings (from running this)
1. **No RTL-vs-RTL equivalence tool.**
   - The agent has to hand-build sby miters, and an SMT miter on the FP16 multiplier never finished.
   - An `equiv` tool built on ABC `iprove`, plus a planted-bug sanity check, would close this. `scripts/equiv.py` is a working prototype.
2. **Combinational tops get no timing constraint** (no virtual clock), so timing reads as "no constrained paths". Single-register designs show the same thing. `bypass` mode also only constrains a port literally named `clk`.
3. **`get_synthesis_metrics.area_um2` is the synthesis area, not post-route area.** An agent that reads it optimizes the wrong number.
4. **`orfs_overrides` cannot set `DIE_AREA`/`CORE_AREA`.** Silicon Crew always exports `CORE_UTILIZATION`, and ORFS rejects both together ("Floorplan initialization methods are mutually exclusive"). Tiny Nangate45 designs then die in the power grid, and the only workaround is a very low utilization.
5. **No way to import a large file into a session.** The agent could read the 1 MB vectors file but could not copy it into the workspace.

## Full results

Legend: ✓ proven equivalent (and a planted bug was caught by the same check); ✓x proven with x/undriven bits handled (see report); ✓÷ proven for every input except divide-by-zero; ~ random co-simulation only, no proof; ≈b bounded check passed (no counterexample within N cycles, not a proof); ✗ counterexample found; ? checker could not decide.

### FP16 multiplier (ASAP7, register-wrapped, wrapper flops excluded)

| design | area um2 @3 ns | min period ns @3 ns | area um2 @1 ns | WNS / TNS ns @1 ns | equivalence |
|---|---|---|---|---|---|
| original (RTLScout benchmark) | 185.3 (+0%) | 1.829 (+0%) | 224.4 | -0.280 / -4.109 | reference |
| RTLScout published design_v21 | 187.2 (+1%) | 1.536 (-16%) | 201.5 | 0.000 / 0.000 | ✓ exhaustive 2^32 sim; ✓ SAT |
| Silicon Crew agent, area-first | 110.5 (-40%) | 1.365 (-25%) | 132.7 | -0.002 / -0.002 | ✓ exhaustive 2^32 sim; SAT timed out |
| Silicon Crew agent, delay-first | 140.6 (-24%) | 0.921 (-50%) | 141.2 | 0.000 / 0.000 | ✓ exhaustive 2^32 sim; SAT timed out |

Same four designs scored by **RTLScout's own evaluation flow** (their Docker image, synthesis + STA, area um2 / arrival ps; best of their 500 and 1200 ps targets):

| design | area | delay | Δarea | Δdelay |
|---|---|---|---|---|
| base | 119.7 | 1614 | +0% | +0% |
| rtlscout_v21 | 114.4 | 1148 | -4% | -29% |
| sc_agent_area | 86.1 | 1261 | -28% | -22% |
| sc_agent_delay | 93.0 | 975 | -22% | -40% |

### FP32 adder (ASAP7 @3 ns, register-wrapped)

| design | area um2 | min period ns | equivalence |
|---|---|---|---|
| base | 263.6 (+0%) | 2.097 (+0%) | reference |
| sc_a1 | 189.1 (-28%) | 2.200 (+5%) | ✓x |
| sc_a8 | 187.8 (-29%) | 2.178 (+4%) | ✓x |
| sc_d2 | 289.3 (+10%) | 1.343 (-36%) | ✓ |
| sc_d3 | 323.7 (+23%) | 1.101 (-47%) | ✓ |

### RTLRewriter 14 cases (ASAP7 @3 ns): change in post-route area / critical-path delay vs the original

| case | original area / delay | RTLRewriter (pub.) | RTLScout Verilog (pub.) | RTLScout Spire (pub.) | Silicon Crew agent | agent $ |
|---|---|---|---|---|---|---|
| case1 | 5.2 / 0.123 | -22% / -14% ✓ | -44% / -58% ✓ | -44% / -58% ✓ | -44% / -58% ✓ | 0.80 |
| case2 | 903.6 / 1.782 | -2% / -5% ~ | -5% / -3% ~ | -7% / +29% ~ | -3% / -1% ~ | 1.60 |
| case3 | 129.5 / 0.507 | -18% / -9% ✓ | -41% / +18% ✓ | -56% / +319% ✓ | -40% / +10% ✓ | 0.75 |
| case4 | 136.0 / 0.496 | -12% / +10% ✓ | -36% / +36% ✓ | -47% / +122% ✓ | -30% / -10% ✓ | 0.84 |
| case5 | 8.3 / 0.206 | +0% / +0% ✓ | +3% / -16% ✓ | -19% / +51% ✓ | -23% / +3% ✓ | 0.81 |
| case6 | 15.1 / 0.290 | +0% / -1% ✓ | +3% / +209% ✓ | +12% / +47% ✓ | -6% / -3% ✓ | 0.82 |
| case7 | 37.9 / 0.374 | -7% / +1% ✓x | -10% / +84% ✓x | -26% / +24% ✓x | -7% / +8% ✓x | 1.35 |
| case8 | 37.4 / 0.576 | +0% / +0% ✓ | +0% / +0% ✓ | +28% / +19% ✓ | -18% / +5% ✓ | 1.54 |
| case9 | 5.4 / 0.106 | -26% / -4% ✓ | -7% / +1% ✓ | -53% / +13% ✗ (reset) | -46% / +2% ✓ | 2.03 |
| case10 | 4.5 / 0.092 | -13% / +1% ✓ | -39% / +23% ✓ | -65% / +6% ✗ (reset) | -63% / +4% ✓ | 1.65 |
| case11 | 4.3 / 0.093 | n/a | +0% / -4% ✓x | +0% / -3% ✓x | +0% / -4% ✓x | 0.73 |
| case12 | 1109.0 / 1.789 | -1% / +2% ~ | -3% / +5% ~ | -5% / +15% ~ | -9% / +4% ~ | 2.82 |
| case13 | 0.5 / 0.061 | +0% / +3% ✓ | +0% / +3% ✓ | +0% / +3% ✓ | +0% / +0% ✓ | 0.42 |
| case14 | 1.2 / 0.091 | +0% / +1% ✓ | +0% / +0% ✓ | +0% / +0% ✓ | +0% / +0% ✓ | 0.73 |

| flow | designs | mean Δarea | median Δarea | mean Δdelay | designs with delay worse by >10% | all proven/checked equivalent? |
|---|---|---|---|---|---|---|
| RTLRewriter (pub.) | 13 | -7.8% | -2.5% | -1.2% | 0 | 11 ✓, 2 ~, 0 ✗ |
| RTLScout Verilog (pub.) | 14 | -12.7% | -3.8% | +21.2% | 5 | 12 ✓, 2 ~, 0 ✗ |
| RTLScout Spire (pub.) | 14 | -20.2% | -13.0% | +41.8% | 9 | 10 ✓, 2 ~, 2 ✗ |
| Silicon Crew agent | 14 | -20.6% | -13.2% | -2.9% | 0 | 12 ✓, 2 ~, 0 ✗ |

### RTL-OPT (Nangate45 @1 ns): human reference and Silicon Crew agent vs the suboptimal original

| design | original area um2 | human ref: paper DC Δarea | human ref: gate-count Δ (Yosys+ABC, no clock) | human ref: ORFS synth Δarea @1 ns | human ref: our post-route Δarea | ref equiv. | agent gate-count Δ | agent Δarea (post-route) | agent Δdelay | agent equiv. | agent $ |
|---|---|---|---|---|---|---|---|---|---|---|---|
| add_sub | 269.5 | -20% | +40% | +17% | +30% | ✓ |  |  |  |  |  |
| adder | 733.6 | -7% | -17% | -10% | -9% | ✓ | -40% | -13% | -35% | ✓ | 0.26 |
| adder_carry | 54.8 | -45% | +21% | +0% | +0% | ✓ |  |  |  |  |  |
| adder_select | 903.3 | -36% | -38% | -18% | -29% | ✓ |  |  |  |  |  |
| addr_calcu | 239.7 | -45% | +0% | +0% | +0% | ✓ |  |  |  |  |  |
| alu_64bit | 3246.3 | -42% | -21% | -24% | -36% | ✓ |  |  |  |  |  |
| alu_8bit | 296.9 | -34% | -14% | -15% | -20% | ✓ | -13% | -11% | +2% | ✓ | 0.64 |
| calculation | 1871.8 | -24% | -26% | -16% | -10% | ✓ |  |  |  |  |  |
| comparator | 80.1 | -18% | +0% | +1% | +3% | ✓x |  |  |  |  |  |
| comparator_16bit | 118.1 | -31% | +26% | +23% | +49% | ✓ | +1% | -3% | -3% | ✓ | 0.52 |
| comparator_2bit | 20.5 | -9% | +18% | -2% | -4% | ✓ |  |  |  |  |  |
| comparator_4bit | 41.2 | -10% | -17% | -14% | -28% | ✓ |  |  |  |  |  |
| comparator_8bit | 81.9 | -6% | -21% | -16% | -29% | ✓ |  |  |  |  |  |
| decoder_6bit | 235.7 | -49% | -26% | -5% | -19% | ✓ |  |  |  |  |  |
| decoder_8bit | 516.6 | -56% | -40% | +43% | +63% | ✓ |  |  |  |  |  |
| divider_16bit | 3701.9 | -52% | +13% | +177% | +196% | ✓÷ | -5% | -43% | -3% | ✓ | 0.67 |
| divider_32bit | n/a |||||||||
| divider_4bit | 121.6 | -34% | -20% | +124% | +309% | ✓÷ |  |  |  |  |  |
| divider_8bit | 792.1 | -27% | -13% | +153% | +176% | ✓÷ |  |  |  |  |  |
| fsm | 151.4 | -33% | +0% | +0% | +0% | ✓ |  |  |  |  |  |
| fsm_encode | 392.4 | -13% | +0% | +0% | +0% | ✓ | -67% |  |  |  |  |
| gray | 111.5 | -13% | +6% | +9% | +5% | ✓ | -16% | -13% | -16% | ✓ | 0.62 |
| mac | 934.2 | -20% | -2% | -20% | -19% | ? |  |  |  |  |  |
| mul | 513.4 | -6% | +1% | +11% | +9% | ✓ |  |  |  |  |  |
| mul_const | 117.0 | -7% | -15% | -2% | -5% | ✓ | -19% | -30% | +39% | ✓ | 0.46 |
| mul_subexpression | 404.6 | -3% | +0% | +20% | +48% | ✓ | +7% | -4% | -0% | ✓ | 0.68 |
| mult_if | 25.8 | -7% | +0% | -5% | -14% | ✓x |  |  |  |  |  |
| mux_4to1_16bit | 147.1 | -5% | +0% | +2% | +6% | ✓x |  |  |  |  |  |
| mux_4to1_64bit | 591.6 | -1% | +0% | +1% | +6% | ✓x |  |  |  |  |  |
| mux_dead | 56.9 | -17% | +9% | +0% | +0% | ✓x | -6% | -21% | -17% | ✓ | 0.33 |
| mux_encode | n/a |||||||||
| mux_large | 222.4 | -35% | +20% | +10% | +25% | ✓x |  |  |  |  |  |
| register | 9916.2 | -2% | -0% | -0% | +1% | ✓ |  |  |  |  |  |
| saturating_add | 160.7 | -20% | +0% | -6% | -7% | ✓ | +0% | -29% | -14% | ✓ | 0.37 |
| selector | 65.4 | -12% | -15% | -20% | -25% | ✓ |  |  |  |  |  |
| sub_16bit | 198.4 | -15% | +13% | -24% | -38% | ✓ |  |  |  |  |  |
| sub_32bit | 234.1 | -10% | -10% | +51% | +114% | ✓ |  |  |  |  |  |
| sub_4bit | 30.1 | -19% | -9% | +14% | +37% | ✓ |  |  |  |  |  |
| sub_8bit | 58.8 | -9% | -12% | +24% | +59% | ✓ |  |  |  |  |  |
| ticket_machine | 55.6 | -31% | +0% | +1% | +2% | ✓ |  |  |  |  |  |

Human references, our flow: mean Δarea +22.3% over 38 designs (Yosys synthesis area: +12.7%; paper's DC numbers for the same designs: -21.6%). Median post-route: +0.2%.
Gate count (clock-independent), human references: mean -4.0% over 38 designs vs paper DC -21.6% on the same designs; 18 of 38 references are smaller.
Agent vs human reference by gate count on the agent's 10 designs: agent -15.8%, human +0.8%; agent smaller or equal on 8: adder -40/-17, alu_8bit -13/-14, comparator_16bit +1/+26, divider_16bit -5/+13, fsm_encode -67/+0, gray -16/+6, mul_const -19/-15, mul_subexpression +7/+0, mux_dead -6/+9, saturating_add +0/+0
Agent on its 9 designs: mean Δarea -18.5% vs human reference +28.6% on the same designs; agent beats or ties the human reference on 8.

### Dr. RTL (Nangate45)

| design | clock | area um2 (non-tap) | WNS / TNS ns | min period ns |
|---|---|---|---|---|
| drrtl/controller/base@relax | 2.0 | 287.3 | 0.0 / 0.0 | 0.5159 |
| drrtl/cpu_pipe/base@relax | 2.0 | 6313.0 | 0.0 / 0.0 | 1.6101 |
| drrtl/pcie/base@relax | 2.0 | 1460.1 | 0.0 / 0.0 | 0.7127 |
| drrtl/spi2/base@relax | 2.0 | 2066.0 | 0.0 / 0.0 | 0.6139 |
| drrtl/uart/base@relax | 2.0 | 1051.5 | 0.0 / 0.0 | 0.4909 |
| drrtl/uart/base@tight | 0.35 | 1236.4 | -0.0859 / -2.7513 | 0.4359 |
| drrtl/uart/sc_agent@tight | 0.35 | 1222.5 | -0.0899 / -2.8116 | 0.4399 |

### Model cost (Opus 5.5 via claude -p, list price)

Logged agent runs: 26 runs, $23.86. Plus FP16 multiplier run $8.84 and FP32 adder run ≈$8 (stopped by the budget watchdog).


## Reproducing
- `scripts/`: scdrive.py (drives the MCP judge), equiv.py, cosim_comb.py, exhaustive2x16.py, make_tables.py.
- `agent/`: the sandboxed runner and prompt template.
- `results/`: raw jsonl/json.
- Paper and benchmark sources: github.com/huawei-csl/rtlscout, github.com/hkust-zhiyao/RTL-OPT, github.com/hkust-zhiyao/DR_RTL. The anonymous RTL-OPT link in the brief has expired.
