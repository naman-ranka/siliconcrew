"""run_drc and run_lvs: second opinions on a finished layout."""
import json
import os

from langchain_core.tools import tool

from src.tools import layout_records
from src.tools import manifest as manifest_mod
from src.tools.policy import ALL_SURFACES, policy
from src.utils.actor_context import current_actor
from src.utils.workspace import get_workspace_path

from . import engine

# Small designs finish inside this; a longer check goes on without the caller.
# Below the ~120 s limit MCP clients put on one call.
WAIT_SEC = 90


def _run(kind: str, run_id: str | None) -> str:
    from src.tools.synthesis_manager import _read_run_meta, get_run_dir

    def error(message: str) -> str:
        return json.dumps({"status": "error", "message": message}, indent=2)

    workspace = get_workspace_path()
    if run_id and not layout_records.is_run_id(run_id):
        return error(f"Invalid run_id '{run_id}'. Give a synthesis run, e.g. 'synth_0001'.")
    run_dir = get_run_dir(workspace, run_id)
    if not run_dir:
        return error(f"Run '{run_id}' not found." if run_id else "No synthesis run yet. Run start_synthesis first.")
    meta = _read_run_meta(run_dir)
    name = os.path.basename(run_dir)
    if str(meta.get("status", "")).lower() in ("queued", "running"):
        return error(f"Run '{name}' is still {meta['status']}. Wait for it with get_synthesis_status, then check it.")
    platform = str(meta.get("platform") or manifest_mod.read_manifest(workspace).platform or "")
    if platform not in layout_records.PLATFORMS:
        return error(f"Layout checks are not set up for {platform or 'an unknown platform'}; "
                     f"they cover {' and '.join(layout_records.PLATFORMS)}.")
    top = meta.get("top_module")
    if not top:
        return error(f"Run '{name}' does not record its top module.")
    reason = engine.unavailable()
    if reason:
        return error(reason)

    check = engine.run_drc if kind == "drc" else engine.run_lvs
    # The web UI never sits on a call: it gets the id and sees the result land.
    wait = 0 if current_actor().actor == "user" else WAIT_SEC
    record_id = layout_records.start(workspace, run_dir, kind, {"platform": platform, "top": top},
                                     lambda record_dir: check(run_dir, record_dir, platform, top))
    return json.dumps(layout_records.status(workspace, record_id, wait_sec=wait), indent=2)


@tool(parse_docstring=True)
@policy(category="synthesis", protected=True, mutates=True, async_job=True,
        surfaces=ALL_SURFACES, requires_session=True)
def run_drc(run_id: str = None) -> str:
    """
    Check the finished layout of a synthesis run against the foundry design
    rules with Magic. The flow's own DRC covers only what its router drew; this
    reads the final GDS, standard cells and power grid included, with a tool
    that had no part in making it. Platforms: sky130hd and gf180.
    Returns JSON: status ("completed" means the check ran), verdict pass/fail,
    violations, rules (each with its count and first places in microns), and
    library: errors Magic also reports on the untouched library cell alone.
    Those are set aside from the verdict but always listed. A "drc" row appears
    in the design report.
    Seconds for a small block, minutes for tens of thousands of cells. After 90
    seconds it answers "running" with an id such as synth_0001.drc_0001: poll
    that with get_synthesis_status(id, wait_sec=120).
    status "error" means the check could not be done. It is not a clean result.

    Args:
        run_id: Synthesis run to check, e.g. 'synth_0001'. Omit for the most recent.
    """
    return _run("drc", run_id)


@tool(parse_docstring=True)
@policy(category="synthesis", protected=True, mutates=True, async_job=True,
        surfaces=ALL_SURFACES, requires_session=True)
def run_lvs(run_id: str = None) -> str:
    """
    Check that the finished layout of a synthesis run is the circuit in its
    final netlist (LVS): Magic extracts the transistors and wires from the GDS
    and Netgen compares them with the netlist, down to transistor sizes. Finds
    shorts, opens, wrong or missing cells and unconnected wells, which DRC does
    not. It does not check that the netlist does what the RTL says. Platforms:
    sky130hd and gf180, standard cells only (no memory macros).
    Returns JSON: status ("completed" means the check ran), verdict pass/fail,
    cells and nets on each side as [layout, netlist], and on a mismatch the
    reason with the names that differ. normalised lists the edits made to line
    up the two sides. An "lvs" row appears in the design report.
    Takes seconds to minutes. After 90 seconds it answers "running" with an id
    such as synth_0001.lvs_0001: poll that with
    get_synthesis_status(id, wait_sec=120).
    status "error" means the check could not be done. It is not a match.

    Args:
        run_id: Synthesis run to check, e.g. 'synth_0001'. Omit for the most recent.
    """
    return _run("lvs", run_id)
