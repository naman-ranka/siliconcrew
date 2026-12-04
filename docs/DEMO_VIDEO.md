# About the demo video

[The video](https://github.com/user-attachments/assets/ebe7512d-36bc-4e70-ab3c-6d78e44918b4) is 3:03 long, at 1920x1080, with narration and burned-in captions. Recorded December 2026.

## What is real

- **One agent run, one prompt, no retries.** Claude Opus 5.5 ran in the Silicon Crew agent view with this prompt: *Design an SPI master for sky130hd at 100 MHz: mode 0, 8-bit transfers MSB first, a CLKS_PER_HALF_BIT parameter for SCLK, one chip-select, and a start/busy/done handshake. Write a short spec, the RTL, and a self-checking testbench with an independent SPI slave model. Lint and simulate until it passes. Then prove the testbench can fail: make 4 deliberate mutants of the RTL and show each one fails. Then run synthesis and place-and-route, and a gate-level simulation of the routed netlist. End with an honest verdict.*
- **Three takes, the median one shown.** We recorded three takes of the same prompt:

  | Take | Time | Model cost (app's estimate) |
  |---|---|---|
  | 1 | 7.4 min | $4.33 |
  | 2 | 10.2 min | $6.54 |
  | 3 | 8.5 min | $4.61 |

  The video shows take 3. In all three takes, the first testbench let the "sample MISO on the wrong edge" mutant pass, and the agent then strengthened the testbench.
- **Tool results.** Every pass, fail and number on screen comes from the tools themselves: Verilator, Icarus Verilog, Yosys and OpenROAD (ORFS, sky130hd). Synthesis and place-and-route took about 30 s for this block.
- **The corner map** is lit from the session's event log (`attempt_events.jsonl`), not on a timer.

## What is edited

- **Time-lapses.** The left-hand clock is real time since the prompt. A TIME-LAPSE badge appears whenever playback is sped up. Zoomed holds freeze one real frame.
- **IDE shots.** The RTL and layout shots were opened in the IDE after the run, in the same workspace, unchanged. They are labelled on screen.
- **The "didn't find out why" zoom.** In the simulation section, this zoom comes from the agent's final summary and is labelled that way.
- **Notes added on screen.** Two notes were added in the editing:
  - The place-and-route numbers, taken from the run's reports.
  - An explanation of a line in the agent's summary. The summary says its timing check "couldn't run (the place-and-route flow isn't installed)". Place-and-route ran inside the OpenROAD Docker image. The separate `run_sta` tool looks for the flow scripts on the host, and this setup didn't have them there.
- **The Claude Code clip** is headless `claude -p` calling the Silicon Crew MCP server against the same workspace.
- **The narration** is text-to-speech from a written script.

## Known issues this recording surfaced

- `run_simulation` given only `sim_top` compiles every `.v` file, including `mutants/`, which causes a duplicate-module failure.
- `run_sta` needs ORFS installed on the host. It doesn't use the Docker image that place-and-route uses.
- The Runs dock shows "+0ns" on the synth row, even though the slack was +8.03 ns.
