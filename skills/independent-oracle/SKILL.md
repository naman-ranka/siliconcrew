---
name: independent-oracle
description: Get a second reading of the spec that cannot share your mistakes. A blind child derives expected behaviour from the spec alone, writes its own reference and testbench, and judges the design as a black box; disagreement is either an RTL bug or a spec ambiguity. Load before declaring a non-trivial design done, and when a pass seems too easy.
license: Apache-2.0
---

# Independent oracle

Most designs that fail review passed their own tests. The RTL, the reference
model and the testbench were written from one reading of the spec, so a misread
latency, bit order, sign convention or reset value passes through all three
identically. More testing by the same reader cannot see it. A second reader who
never saw the RTL can.

This skill has two halves: how to ask for an oracle, and how to be one.

## Asking for an oracle (the design session)

Where your tool list has `run_subagents`, delegate to the `spec-oracle` role
once the design passes your own checks and before you call it done. The child
cannot read the RTL, your testbenches, your logs or the event history; it can
read the spec documents and the manifest, and it can run the design.

Write the task so it stands alone:

- name the spec file(s) and the top module to judge;
- name the requirements that matter most and any interface facts the spec
  states only in prose (clock, reset polarity, handshake);
- never paste RTL, your expected values or your own interpretation of an
  ambiguous point. That would hand the child your blind spot.

Two or three oracles on separate concerns (one for datapath values, one for
cycle timing and handshakes) are cheaper than one that tries to do everything.

When the answer comes back:

- **agree**: the design meets a reading of the spec you did not write. Say so,
  and name what the oracle covered.
- **disagree**: re-read the spec at the point of disagreement before touching
  anything. If the spec is clear and the RTL is wrong, fix the RTL. If the spec
  is clear and the oracle is wrong, say why in your report. If the spec is
  genuinely ambiguous, that is a finding for the user: state both readings and
  which one the design implements. Never edit the oracle's reference to match
  the design.
- **ambiguities**: every entry is a decision the spec did not make for you.
  Report each one, with the reading the design took, even when the oracle
  agreed.

## Being the oracle (the blind child)

You are blind on purpose. A refused read is not an obstacle to route around;
it is the reason your verdict is worth anything.

1. **Read the spec and write down the contract** before writing any code:
   every port and width, reset value and polarity, the exact cycle on which
   each output becomes valid after its input, throughput, handshake rules,
   every mode and parameter. Each item that the spec leaves open goes on the
   ambiguities list together with the reading you chose.
2. **Write a reference model** from that contract alone, as Python (a cocotb
   module) or behavioural Verilog, under a new file name such as
   `oracle_ref.py`. Compute expected outputs from the spec's definition, never
   from observing the design.
3. **Write a testbench** under a new name that drives the design through its
   ports and compares every output, every cycle, against the reference:
   directed cases for each contract item, the corner classes (reset in the
   middle of an operation, back-to-back transactions with no idle cycle,
   empty, full, minimum, maximum, overflow) and a seeded random run. Check
   timing, not only values: an output one cycle late is a failure.
4. **Run it against the design**: `cocotb_tool` with your module, or
   `run_simulation` with an explicit verilog file list: the design
   sources plus your testbench. The manifest names the design files and the
   top module.
5. **On a mismatch, check yourself first.** Re-derive that expected value
   from the spec. If your reference was wrong, fix the reference and say so.
   If the spec supports your value, the mismatch stands. Do not adjust the
   reference until it agrees with the design; an oracle that bends to the DUT
   has stopped being one.
6. **Answer.** List the first few mismatches with the input, the cycle, the
   expected and the observed value, every ambiguity with the reading you took,
   and how many cases ran. A run that never terminated is a failure. A run in
   which nothing could have failed is inconclusive, not a pass.
