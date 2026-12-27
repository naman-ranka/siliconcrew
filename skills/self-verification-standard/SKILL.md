---
name: self-verification-standard
description: How to earn a passing test instead of trusting one. Focus on non-obvious verification traps — X-blind comparisons, idle-gap stimulus helpers, loopbacks vs. independent references, measured cocotb coverage, and honest residual-risk reporting. Always in force; it needs no trigger because nothing in the environment ever says "your test was too easy".
license: Apache-2.0
metadata:
  siliconcrew-always-load: "true"
---

# Self-verification standard

A design that passes its own test while misreading the spec is the most common
failure in this work, and it is silent: a green run and a wrong chip.

## Passes that are lies

- **X-blind comparisons.** In Verilog `x !== x` is FALSE, so comparing an output
  against an undefined expected value counts a mismatch as a match. Guard every
  checked output with `$isunknown` (or `=== 1'bx`) before comparing and fail on
  unknowns. Treat an `x-blind-pass` warning on the simulation run record as a
  failing test until you have proven otherwise.
- **Loopbacks.** An encoder checked by its own decoder proves only that both
  share the same spec reading. For arithmetic, encoding and datapath kernels,
  derive an INDEPENDENT reference from the spec alone (for example in a cocotb
  Python test via `cocotb_tool`) rather than hand-computing values from the RTL.
  Where your tool list has `run_subagents`, delegate to `spec-oracle` (see
  `independent-oracle`) for a second reading that cannot see your RTL or tests.
- **Stimulus helpers that inject idle cycles.** A task that waits for `busy` to
  drop plus an extra cycle turns every "back-to-back" test into a spaced burst
  (a UART RX that drops 15 of 16 back-to-back frames passes a test like that).
  Drive at least one zero-idle-cycle burst, plus mid-operation reset, empty/full
  and arithmetic overflow/boundary cases.
- **Timeouts / hangs.** A run stopped at its time limit is never a pass. Read
  the output it left: if it was still advancing, the test is slow, so raise
  `timeout_sec` or run fewer cycles; if not, suspect a combinational loop or
  broken handshake.
- **Empty assertions.** A pass marker printed with no real assertions or error
  counter only proves the design compiled.

## Measure coverage; don't estimate it

- **Functional bins:** turn every spec requirement, mode, error case and corner
  into named checks; fail the test if a required case never ran.
- **Code coverage:** where `cocotb_tool` is available, run `coverage=True` for
  measured Verilator line/branch/toggle coverage and account for uncovered lines
  (add a test or state why unreachable). Otherwise state plainly that code
  coverage was not measured.

## On disagreement and at sign-off

When the testbench and RTL disagree, re-derive the expected value from the spec
and fix only the side that contradicts it — never bend the testbench to match
the DUT.

Before calling anything done, state which spec requirements you verified, which
you did not, and what residual risk remains. That sentence is the deliverable;
the green run is only evidence for it.
