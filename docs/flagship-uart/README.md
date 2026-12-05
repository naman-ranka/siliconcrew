# A full-duplex UART, from spec to GDSII, driven by an LLM through SiliconCrew

One small but real block, taken all the way: a written spec, synthesizable
Verilog, a self-checking testbench that is itself checked, synthesis, place and
route on the open SkyWater 130 nm PDK, and a gate-level re-run of the same
tests on the routed netlist. An LLM agent (Claude, acting as an MCP client)
did every design step through SiliconCrew's tool surface. The only work
outside the tools was environment setup (pulling the ORFS image, populating the
sky130 cell models that `run_simulation` asked for) and rendering the images.
Every number below was read from a tool result or a report file in the bundle.
Wall clock: spec written at 04:58 UTC, routed netlist passing the gate-level
tests at 05:06 UTC.

![Final layout of uart_core on sky130hd](img/uart_core_gds.png)

*Routed and filled layout, 92 x 92 um die, rendered from `6_final.gds`.*

## Results at a glance

| | |
|---|---|
| Design | `uart_core`: 8N1 transmitter + receiver, valid/ready byte interfaces, framing-error and overrun flags |
| Operating point | 100 MHz system clock, 115200 baud (`CLKS_PER_BIT = 868`) |
| PDK / flow | SkyWater sky130hd, OpenROAD-flow-scripts (`openroad/orfs:latest`, digest `sha256:256680c3...`) |
| Logic | 303 cells after synthesis (63 flip-flops), 2,828 um2 cell area |
| Physical | 92 x 92 um die (8,479 um2), 48% core utilization, 4,992 um of routed wire |
| Timing | Met at 10 ns: WNS 0.00 ns, worst setup slack +7.54 ns, min period 2.46 ns (about 406 MHz), hold met (+0.40 ns). Typical corner only. |
| Power | 0.564 mW total (ORFS report, typical corner, default activity) |
| Clean-up checks | 0 detailed-route DRC violations after 4 iterations, 0 antenna violations |
| RTL verification | 12 of 12 functional-coverage bins hit; 0 errors; no X on any output |
| Testbench quality | 5 of 5 deliberately planted bugs caught (mutation check) |
| Gate-level | Same checks pass on the routed `6_final.v` netlist at the shipping 868 clocks per bit |
| Full flow time | 38 s for ORFS synthesis through GDS on a 4-core cloud VM |

## How the agent drove it

SiliconCrew exposes its toolchain over the Model Context Protocol. For this run
the agent talked to `mcp_server.py --transport http` through a 30-line client
([`repro/sc_call.py`](repro/sc_call.py)), one tool call at a time. The full
call log is in [`mcp_tool_calls.jsonl`](mcp_tool_calls.jsonl) (74 calls, file
contents elided), and SiliconCrew's own event log ships in the bundle as
[`attempt_events.jsonl`](../../examples/uart_core/workspace/attempt_events.jsonl).

1. **Skills first.** `list_skills`, then `read_skill self-verification-standard`.
   That skill sets the bar used below: an independent reference, zero-gap
   bursts, X-guarded comparisons, and measured rather than self-counted coverage.
2. **Spec.** `write_spec` produced
   [`uart_core_spec.yaml`](../../examples/uart_core/workspace/uart_core_spec.yaml)
   and the SDC (`create_clock -period 10`).
3. **RTL.** Three files written with `write_file`:
   [`uart_tx.v`](../../examples/uart_core/workspace/uart_tx.v),
   [`uart_rx.v`](../../examples/uart_core/workspace/uart_rx.v),
   [`uart_core.v`](../../examples/uart_core/workspace/uart_core.v).
4. **Lint.** `linter_tool` (Verilator) flagged three width mismatches on the
   bit counters. Fixed with `edit_file` (sized comparison constants), then clean.
5. **Simulation, and a pass the tool refused to trust.** The first
   `run_simulation` printed `TEST PASSED`, but SiliconCrew flagged it
   `x-blind-pass`: an X appeared after time zero. `waveform_tool` showed the X
   lived only in the testbench's own decoder byte before its first frame, not on
   any DUT output. The agent initialized it and re-ran: clean pass, no X.
6. **Checking the checker.** In a separate session, five spec-violating bugs
   were planted one at a time and the testbench re-run against each. All five
   failed, each for the right reason (table below).
7. **Physical design.** `start_synthesis` on sky130hd, then
   `get_synthesis_status`, `get_synthesis_metrics`, `read_stage_report`.
8. **Gate-level re-run.** `run_simulation mode=post_synth` on the routed
   netlist with the same checks, at the real 868 clocks per bit.
9. **Report.** At the time, a since-removed report tool wrote
   [`design_report.md`](../../examples/uart_core/workspace/synth_runs/synth_0003/design_report.md)
   (kept as that session's output). Today the report is computed on read:
   `get_design_report` lists each check with the run behind it and whether
   that run still matches the files, and `get_run_report` opens one run.

## The design

`uart_tx` holds a 10-bit shift register `{stop, data, start}` and a bit-time
counter. `tx_ready` is also high in the last clock of the stop bit, so a held
`tx_valid` sends frames with no idle time between them.

`uart_rx` passes `rx` through a two-flop synchronizer, detects a falling edge,
re-checks the start bit near its midpoint (anything shorter is a glitch and is
ignored), then samples each data bit and the stop bit at mid-bit. It goes back
to idle at the stop-bit midpoint, half a bit early, so a start bit that
follows immediately is never missed. A low stop bit pulses `frame_err` and
drops the byte; a new byte arriving before the last was read pulses `overrun`
and overwrites it.

## Verification

The testbench ([`uart_core_tb.v`](../../examples/uart_core/workspace/uart_core_tb.v))
does not reuse the design to check the design. The TX side is checked by a
behavioural line decoder that times bits in real time from the start edge. The
RX side is driven by a behavioural line driver whose bit period is a real
number, so baud mismatch is genuinely asynchronous to the clock. Expected bytes
come from the stimulus. Every output is X-checked every cycle.

| Requirement (from the spec) | Test | Result |
|---|---|---|
| Reset values: `tx` high, `tx_ready` high, no `rx_valid` | T1 | pass |
| TX frame format, LSB first, stop bit high | T2: 1 + 32 frames decoded off the line | 33/33 |
| TX back-to-back with zero gap | T2/T3: start-to-start spacing exactly 10 bit times | 62/62 spacings |
| RX all-zeros, all-ones, alternating, single-bit bytes | T3 | pass |
| RX zero-gap burst while TX is busy (full duplex) | T3: 38 RX frames during a 32-frame TX burst | 38/38 |
| RX tolerates at least +/-3% baud mismatch | T4: 32 zero-gap frames at -3% and at +3% | 64/64 |
| Bad stop bit pulses `frame_err` and drops the byte, then recovers | T5 | pass |
| A glitch shorter than half a bit is not a start bit | T6: 30 ns low pulse | ignored |
| Overrun pulses `overrun`; newest byte wins | T7 | pass |
| Reset mid-frame aborts TX within one clock | T8 | pass |
| Reset mid-frame aborts RX cleanly, next frame received | T9 | pass |

**Baud tolerance, measured.** A sweep sends 16 zero-gap random frames at each
bit-period error from -8% to +8% (RTL, 16 clocks per bit):

| Bit-period error | -8..-5% | -4% .. +5% | +6..+8% |
|---|---|---|---|
| Frames correct | 0/16 | 16/16 at every step | 1/16 or fewer |

So the working window is about -4% to +5%, comfortably past the +/-3% the spec
asks for. The window is slightly lopsided because the start-bit check lands
about half a clock after the true midpoint. At the shipping 868 clocks per bit
the sampling grid is 54 times finer, so the window there should be at least as
wide; the gate-level run confirms +/-3% at 868, and the full sweep was not
repeated there.

**Supported divider range: `CLKS_PER_BIT >= 8`.** The first draft of the spec
said `>= 4`; an automated review on the PR pointed out that small dividers
should break the +/-3% guarantee, and re-running the same testbench confirmed
it. At 4 clocks per bit the receiver fails at -3% (20 errors); at 8 it passes
+/-3% with nothing to spare (it fails at -4%); at 16 it passes -4% to +5%. The
synchronizer latency is a fixed two clocks, so the smaller the divider, the
further off-centre the sample lands. The spec now says `>= 8`. Centring the
sample (waiting one clock less in the start state) would widen the window and
is a natural next change.

**Mutation check.** Each row is one planted bug and the run that caught it
([`mutation_results.json`](mutation_results.json),
[`repro/mutation_check.py`](repro/mutation_check.py)):

| Planted bug | Caught by |
|---|---|
| `tx_ready` only when idle (no zero-gap TX) | back-to-back spacing check |
| RX assembles bits MSB first | RX scoreboard byte mismatch |
| RX skips the start-bit glitch re-check | glitch test produced a frame |
| `overrun` never raised | overrun test, and its coverage bin went unhit |
| RX samples at bit end instead of midpoint | zero-gap burst dropped frames |
| (no bug) | passes |

![Full-duplex traffic in RTL simulation](img/wave_full_duplex.png)

*Start of T3: TX is sending a zero-gap burst (`tx_ready` pulses for one clock at
the end of each frame) while RX receives `00`, `FF`, `55` back to back.*

## Physical design

ORFS ran the whole flow (Yosys synthesis, floorplan, placement, clock-tree
synthesis, global and detailed routing, fill, GDS merge) in 38 seconds. The
critical path is `u_rx.cnt[0]` to `u_rx.rx_data[3]`: the bit counter's
end-of-bit compare fanning out to the data register enables, 2.36 ns of logic.
At a 10 ns clock there is a lot of room, which is expected: a UART is a
low-speed peripheral and the 100 MHz target is set by the host system, not by
the block.

![Zoomed layout: standard-cell rows, metal 1 and 2 routing](img/uart_core_gds_zoom.png)

Run files: [`synth_runs/synth_0003`](../../examples/uart_core/workspace/synth_runs/synth_0003)
(reports, logs, config). The GDS, DEF and netlists are split out of git by the
bundle tooling (`.sc_binaries.json`) and are not yet uploaded to the templates
bucket, so a fork of `uart_core` has every report and metric but no GDS until
`start_synthesis` is re-run on the bundled RTL (under a minute). `synth_0002`
and `synth_0003` are the same flow on the same RTL; both stay because the
gate-level runs `sim_0006` and `sim_0007` point at them.

## What is not verified

Saying what a green run does not cover is part of the result.

- **Timing is typical-corner only.** No slow/fast corner signoff. The slack
  margin (+7.54 ns of 10 ns) makes a corner failure unlikely, but it was not run.
- **Gate-level simulation is zero-delay.** It proves the routed netlist is
  functionally the RTL under this testbench. It is not an SDF-annotated timing
  simulation; timing rests on STA.
- **No signoff DRC or LVS.** The router reports 0 DRC violations and ORFS reports
  0 antenna violations, but Magic/KLayout signoff DRC and LVS were not run.
- **RTL-to-gate formal equivalence was not established by SiliconCrew.** Its
  `run_equiv=true` option fails on every sky130 design (see findings). ORFS's own
  logical-equivalence checks between the synthesized and the final netlist did
  pass: see
  [`4_rsz_lec_check.log`](../../examples/uart_core/workspace/synth_runs/synth_0003/orfs_logs/sky130hd/uart_core/base/4_rsz_lec_check.log)
  and
  [`6_final_lec_check.log`](../../examples/uart_core/workspace/synth_runs/synth_0003/orfs_logs/sky130hd/uart_core/base/6_final_lec_check.log)
  ("SAT solver finished: UNSAT", "Circuits are IDENTICAL").
- **Code coverage was not measured.** `cocotb_tool coverage=True` needs its
  simulator container, which was not built here. The coverage above is
  functional (12 named bins), not line or toggle coverage.
- **Metastability** is handled by the standard two-flop synchronizer and was
  not analysed further.
- **No parity, no configurable stop bits, no FIFO.** Out of scope for the spec.

## What dogfooding found in SiliconCrew

Running a real flow end to end is the cheapest way to find tool bugs. These
showed up on the way and are not fixed in this change:

1. `run_equiv=true` marks every sky130 run failed. The Yosys check reads the gate
   netlist without the cell library, and its `design -copy-from gold -as
   gold_top gold` selects a module named `gold` that never exists. Run
   `synth_0001` in the bundle is the evidence; `synth_0003` is the same flow
   without it.
2. The manifest's inferred `synthTop` never updates once set. Writing the leaf
   modules first left `synthTop = uart_tx` after the real top `uart_core`
   arrived; the agent had to set it with `update_manifest`.
3. `bootstrap_stdcells.py` hides a failed download behind "found no .v files".
4. `linter_tool` says "Syntax OK" when Verilator is missing and it fell back to
   an iverilog parse, which reads like a lint pass.
5. `write_spec` accepts free text as a parameter value and pastes it into the
   generated module signature.
6. The automatic X scan is skipped for VCDs over 64 MB, so gate-level runs rely
   on the testbench's own X guard (this one has one).

## Reproduce it

Fork the bundle from the gallery (template `uart_core`), or from a checkout:

```bash
# 1. SiliconCrew's MCP server, with native iverilog and Docker for ORFS
SIM_ENGINE=native python mcp_server.py --transport http --port 8765

# 2. Drive it one tool call at a time (needs `pip install mcp`)
cd docs/flagship-uart/repro
python sc_call.py create_session_tool '{"session_name": "uart_repro"}'
#    ...write the four .v files from examples/uart_core/workspace with write_file...
python sc_call.py run_simulation '{}'
python sc_call.py start_synthesis '{"verilog_files": ["uart_tx.v","uart_rx.v","uart_core.v"],
  "top_module": "uart_core", "platform": "sky130hd", "clock_period_ns": 10,
  "utilization": 40, "core_margin": 4}'
python sc_call.py get_synthesis_status '{"run_id": "synth_0001", "wait_sec": 120}'
python sc_call.py run_simulation '{"sim_top": "uart_core_tb_gate", "mode": "post_synth"}'

# 3. Planted-bug check (creates its own session; exits 1 unless every
#    mutant fails and the baseline passes)
python mutation_check.py

# 4. Images
python render_gds.py <run>/orfs_results/sky130hd/uart_core/base/6_final.gds sky130hd.lyp gds.png 1400 1400
python render_wave.py <sim_run>/uart_core_tb.vcd wave.png 52900 57900
```

`sc_call.py` appends each call to `$SC_TRANSCRIPT` (default
`./mcp_tool_calls.jsonl`, so a run from `repro/` starts a new log beside the
scripts and leaves the committed one alone). `render_gds.py` needs `pip install klayout` and the `sky130hd.lyp` layer file
from the ORFS image (`flow/platforms/sky130hd/`). Post-synthesis simulation
needs the sky130 cell models: `python scripts/bootstrap_stdcells.py --platform
sky130hd --workspace .`.
