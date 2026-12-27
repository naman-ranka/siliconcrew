# layout-checks: Magic DRC and Netgen LVS

Two tools that check a finished synthesis run's layout without trusting the
flow that drew it. They run in local Docker, on **sky130hd** and **gf180**.

| Tool | Question | How |
| --- | --- | --- |
| `run_drc` | Does the layout obey the foundry's design rules? | Magic, full rule set, on `6_final.gds` |
| `run_lvs` | Is the layout the circuit in the final netlist? | Magic extracts transistors and wires, Netgen compares them with the netlist from `6_final.odb` |

```bash
python -m src.plugins build layout-checks
```

## When it refuses

Magic answers "no errors" for a cut-off file, and Netgen exits 0 on a mismatch,
so their silence is never taken as a pass. A check ends in `error`, with no
verdict, when the GDS is incomplete, when it does not place exactly the cells
the DEF places, when a cell is an empty box, when a tool stops early or loads
the wrong process, or when Netgen says something other than a plain match or a
mismatch. The design report then still says the check has not been run.

## What is set aside, and what is edited

Both are listed in every record, so nothing here is hidden.

- **DRC.** Seventeen library cells break a contact-overlap rule in Magic by
  themselves, before any design uses them (`known_drc.json`). Such an error is
  left out of the verdict only where a placed copy of that cell has it. The same
  rule broken anywhere else counts. `python plugins/layout-checks/survey.py`
  rebuilds the list from the library.
- **LVS on gf180.** The cells' well pins are missing from the flow's netlist.
  They are tied to each cell's own supplies.
- **LVS on sky130.** Magic and the library spell the antenna diode differently.
  The extracted line is rewritten in the library's spelling.

## Limits

- Standard cells only for LVS: a memory macro has no transistor netlist here.
- No antenna, density or fill checks, and no asap7 (it has no Magic setup).
- LVS proves the layout is the netlist, not that the netlist is the RTL. That
  is equivalence checking and gate-level simulation.
- Not a foundry sign-off. Magic's rules are the open process kits' own.
- A running check cannot be cancelled. It stops at 60 minutes.

Each check keeps its scripts, logs and extracted netlist in
`synth_runs/<run>/drc/drc_NNNN/` or `synth_runs/<run>/lvs/lvs_NNNN/`.
