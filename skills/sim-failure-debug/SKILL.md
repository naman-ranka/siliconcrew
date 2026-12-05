---
name: sim-failure-debug
description: Debug a failing, hanging or post-synthesis-only simulation with SiliconCrew's waveform and run-record tooling — targeted VCD windows, hierarchical signal paths, staged data files, and gate-level X causes. Load when a simulation fails, times out, or fails only after synthesis.
license: Apache-2.0
---

# Debugging a failing simulation

## Use the run record and `waveform_tool` efficiently

1. **Start at `firstFailureLine`**, not time zero. Open `waveform_tool` on a
   narrow window around the first failing timestamp and trace backwards to the
   root cause — dumping from `t=0` wastes tool budget.
2. **Use full hierarchical signal paths** (e.g. `tb.dut.count`). Short names
   that match both the testbench and DUT error as ambiguous.
3. **Check `stagedDataFiles` on the run record** before debugging `$readmem`
   zeros or Xs — a missing runtime data file produces silent zeros/unknowns.
4. **Hangs are failures:** jump to the last timestamp where any signal toggled
   to locate the deadlock or combinational loop.

## RTL passed, `post_synth` gate-level failed

SiliconCrew's `run_simulation(mode="post_synth")` automatically resolves the
synthesized netlist and standard-cell models from the run's contract, so a
gate-level failure is almost never a wiring/setup error. The dominant cause is
that **gate flip-flops power up `X`** (unlike RTL `initial` blocks):

1. **Reset coverage:** every state-holding register the design depends on must
   be explicitly reset (never rely on `initial` blocks or power-up values).
2. **Reset duration and polarity:** gate netlists often need reset held across
   more clock edges than behavioral RTL.
3. **Floating boundary inputs:** tie every testbench input cleanly from `t=0`.

Fix the side that contradicts the spec — never add delays, widen windows, or
relax assertions to hide the mismatch.
