Legend: ✓ proven equivalent (and a planted bug was caught by the same check); ✓x proven with x/undriven bits handled (see report); ✓÷ proven for every input except divide-by-zero; ~ random co-simulation only, no proof; ≈b bounded check passed (no counterexample within N cycles, not a proof); ✗ counterexample found; ? checker could not decide.

## FP16 multiplier (ASAP7, register-wrapped, wrapper flops excluded)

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

## FP32 adder (ASAP7 @3 ns, register-wrapped)

| design | area um2 | min period ns | equivalence |
|---|---|---|---|
| base | 263.6 (+0%) | 2.097 (+0%) | reference |
| sc_a1 | 189.1 (-28%) | 2.200 (+5%) | ✓x |
| sc_a8 | 187.8 (-29%) | 2.178 (+4%) | ✓x |
| sc_d2 | 289.3 (+10%) | 1.343 (-36%) | ✓ |
| sc_d3 | 323.7 (+23%) | 1.101 (-47%) | ✓ |

## RTLRewriter 14 cases (ASAP7 @3 ns): change in post-route area / critical-path delay vs the original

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

## RTL-OPT (Nangate45 @1 ns): human reference and Silicon Crew agent vs the suboptimal original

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

## Dr. RTL (Nangate45)

| design | clock | area um2 (non-tap) | WNS / TNS ns | min period ns |
|---|---|---|---|---|
| drrtl/controller/base@relax | 2.0 | 287.3 | 0.0 / 0.0 | 0.5159 |
| drrtl/cpu_pipe/base@relax | 2.0 | 6313.0 | 0.0 / 0.0 | 1.6101 |
| drrtl/pcie/base@relax | 2.0 | 1460.1 | 0.0 / 0.0 | 0.7127 |
| drrtl/spi2/base@relax | 2.0 | 2066.0 | 0.0 / 0.0 | 0.6139 |
| drrtl/uart/base@relax | 2.0 | 1051.5 | 0.0 / 0.0 | 0.4909 |
| drrtl/uart/base@tight | 0.35 | 1236.4 | -0.0859 / -2.7513 | 0.4359 |
| drrtl/uart/sc_agent@tight | 0.35 | 1222.5 | -0.0899 / -2.8116 | 0.4399 |

## Model cost (Opus 5.5 via claude -p, list price)

Logged agent runs: 26 runs, $23.86. Plus FP16 multiplier run $8.84 and FP32 adder run ≈$8 (stopped by the budget watchdog).
