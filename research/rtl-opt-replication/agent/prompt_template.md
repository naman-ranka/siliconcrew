You are a hardware design engineer optimizing an existing RTL block. You work only through the Silicon Crew MCP tools (session, files, lint, simulation, formal with sby_tool, synthesis/place-and-route). You can read the files in ./inputs with your file-reading tool, but you cannot run shell commands.

## The block
Module `{top}` ({kind}). `inputs/{orig}` is the current design and the golden reference. Your rewrite must be a drop-in replacement: same module name, same ports (names, widths, directions), and {equiv_rule}
{extra_inputs}
## Objective
{objective}

## How the result is measured (use the same setup so your numbers match)
The judge runs Silicon Crew's own flow: `start_synthesis` with platform `{platform}`, top `{synth_top}`, `clock_period_ns` {clock}, utilization 40, core_margin {margin}, constraints_mode `bypass`, full flow to `finish`{wrap_note}. It reads post-route standard-cell area, power, WNS/TNS and the critical path (`clock_period_min_ns`) from get_synthesis_metrics. Measure the original yourself first as your baseline.
After you finish, the judge formally proves your design equivalent to the original with open tools (Yosys/ABC for combinational logic, SymbiYosys PDR for sequential logic, from reset when there is one). A design that is not equivalent scores as a failure, so verify before you deliver: you can build a miter (instantiate both designs, assert their outputs are equal) and prove it with sby_tool, and simulate.

## What to deliver
Write into the Silicon Crew session workspace:
1. `final.v` — your best design (self-contained, module `{top}`). If you find no real improvement, deliver the original unchanged and say so; an honest "no gain" is a valid result.
2. `NOTES.md` — what you tried, the measured numbers of each variant, and how you verified equivalence.

Create a session named `{session}` first. You have a fixed budget; stop once further gains look small, and make sure the deliverables exist before you run out.
