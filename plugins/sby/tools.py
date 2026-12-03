"""sby_tool — SymbiYosys formal verification, as a SiliconCrew plugin tool.

Moved verbatim from src/tools/wrappers.py: same name, same schema, same
@policy, same output. What changed is where it lives — this plugin owns the
tool, its engine (engine.py, was src/tools/run_sby.py), its image
(Dockerfile, was Dockerfile.sby) and its manifest.
"""
import os

from langchain_core.tools import tool

from src.tools.file_resolver import FileResolutionError, resolve_workspace_file
from src.tools.policy import ALL_SURFACES, policy
from src.utils.workspace import get_workspace_path

from .engine import run_sby


@tool(parse_docstring=True)
@policy(category="verification", protected=True, mutates=True, async_job=False,
        surfaces=ALL_SURFACES, requires_session=True)
def sby_tool(sby_file: str) -> str:
    """
    Run formal verification with SymbiYosys (SBY).
    Proves or disproves assertions/properties about a design by exploring reachable states
    (bounded or unbounded), rather than running specific input vectors. Well suited to checking
    invariants that should hold for all inputs: state-machine legality (one-hot, no illegal states),
    value and occupancy bounds (a counter or FIFO level stays in range), protocol/handshake
    properties (request held until acknowledge, no overflow/underflow), and absence of deadlock or
    combinational loops.
    HOW TO WRITE A WORKING SETUP (these are the common mistakes):
      * Clocks and resets are NORMAL input ports of your design. NEVER drive a clock with $anyseq.
        Use $anyseq / $anyconst only for free DATA inputs you want the solver to range over.
      * Put your `assert property (...)` (and any `assume`) in a thin formal harness module that
        instantiates the DUT — or inline in the DUT under `ifdef FORMAL`.
      * Engine: use `smtbmc z3` (z3 is the installed solver). boolector/yices are NOT available.
      * Open Yosys cannot parse clocked concurrent SVA. The tool rewrites the common subset for
        you (assert/assume/cover property with @(posedge clk), disable iff, |-> / |=> over
        fixed ##N sequences, $rose/$fell/$stable/$changed, default clocking, property blocks
        without ports). Ranged delays ##[m:n], [*n], [->n], throughout, until and
        s_eventually are NOT supported: the reply names the line; use immediate asserts.
      * `[files]` paths are resolved from the workspace root — list them workspace-relative
        (e.g. `rtl/dut.sv`, `verif/dut_formal.sv`). (The tool also auto-resolves/normalizes these.)
    Minimal example — dut_formal.sby:
        [options]
        mode bmc
        depth 20
        [engines]
        smtbmc z3
        [script]
        read -formal dut.sv
        read -formal dut_formal.sv
        prep -top dut_formal
        [files]
        rtl/dut.sv
        verif/dut_formal.sv
    ...with verif/dut_formal.sv:
        module dut_formal(input clk, input rst, input [7:0] data_in);
            wire [3:0] count;
            dut u(.clk(clk), .rst(rst), .data_in(data_in), .count(count));
            always @(posedge clk) assert (count <= 4'd8);   // occupancy bound holds for ALL inputs
        endmodule

    Args:
        sby_file: Name of the .sby configuration file (e.g., 'fifo.sby') describing the design and
            the properties to prove.
    """
    workspace = get_workspace_path()
    try:
        rel_file = resolve_workspace_file(workspace, sby_file, exts=(".sby",))
    except FileResolutionError as exc:
        return f"Error: {exc}"
    abs_file = os.path.join(workspace, rel_file)

    result = run_sby(abs_file, cwd=workspace)
    status = result["status"]
    tail = ((result.get("stdout") or "") + "\n" + (result.get("stderr") or "")).strip()[-600:]
    # The normalizer's notes lead the reply: the 600-char tail cuts them off,
    # and a note saying WHICH SVA construct open Yosys cannot read is the
    # most useful line an ERROR can carry.
    sva_notes = [n for n in (result.get("notes") or []) if "SVA" in n or "Yosys" in n
                 or "property" in n or "sequence" in n]
    if sva_notes:
        tail = "Notes:\n" + "\n".join(f"  - {n}" for n in sva_notes) + "\n" + tail

    if status == "PASS":
        return f"SBY Formal PASSED ✅ — property proven.\nOutput:\n{tail}"
    if status == "FAIL":
        return f"SBY Formal FAILED ❌ — property violated (counterexample found).\nOutput:\n{tail}"
    if status == "TIMEOUT":
        return ("SBY DID NOT FINISH ⏱️ within the time budget — the proof is inconclusive (deepen "
                f"incrementally or simplify the property). Output:\n{tail}")
    if status == "ERROR":
        return ("SBY did not complete ⚠️ — the proof engine errored (NOT a formal-verification dead end; "
                "z3 IS available). Common causes: a clock driven by $anyseq (clocks/resets are normal "
                "input ports — only use $anyseq for free data inputs), invalid Verilog in the formal "
                "harness, or a missing source file in [files]. Use `[engines] smtbmc z3`, fix the harness, "
                f"and retry.\nOutput:\n{tail}")
    return f"SBY Run finished. Status: {status} ⚠️\nOutput:\n{tail}"
