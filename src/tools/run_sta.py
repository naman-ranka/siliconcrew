"""Standalone static timing analysis (OpenSTA) on a finished synthesis run.

Why a separate tool: timing used to be visible only as a by-product of a full
ORFS flow (the finish report's WNS/TNS). Asking "does this run close at 8 ns
instead of 10?" or "what is the worst path right now?" meant another full
place-and-route. STA on an existing result takes seconds.

What it does: loads ONE stage result of a run (``1_synth`` ... ``6_final``)
the way ORFS itself does — through the flow's own ``load_design`` (liberty,
LEFs, the stage's SDC, derates, layer RC) — optionally re-creates every clock
at a new period, loads the parasitics that stage is timed with, and reports
setup/hold worst slack, TNS, the minimum clock period and the top paths.

Execution goes through the same ToolEngine seam as sby/cocotb/xls:
  * docker (local default): the ORFS image, with the run directory mounted at
    ``/workspace``; ORFS's own ``make run RUN_SCRIPT=...`` sets up the
    platform environment, so liberty/corner selection is ORFS's, not ours.
  * native: the same command, when the ORFS flow is installed on this host
    (``ORFS_FLOW_HOME``, default ``/OpenROAD-flow-scripts/flow``). When it is
    not, STA follows synthesis: with ``orfs_engine=local_docker`` it runs in
    the ORFS image even though simulation is native; otherwise (the hosted API
    server, whose synthesis runs in a Cloud Run job) the tool says so instead
    of guessing at liberty files.

Every STA run leaves a record next to the run it timed:
``<run_dir>/sta/sta_NNNN/{sta.tcl, sta.log, sta.json}``. Nothing in the run's
own ORFS results is modified.

Units: report times are in the platform's liberty unit (ps on asap7);
everything returned with an ``_ns`` suffix is converted (pdk_units).
"""
from __future__ import annotations

import json
import os
import re
import shlex
from typing import Any, Dict, List, Optional

from src.platform_engines.tool_engine import DockerToolEngine, get_tool_engine, local_image_exists
from src.tools.pdk_units import ns_to_platform_time, platform_time_unit, time_unit_to_ns

DEFAULT_TIMEOUT = 110          # under codex's ~120s MCP tool-call limit
DEFAULT_FLOW_HOME = "/OpenROAD-flow-scripts/flow"

# Stage name -> ORFS result stem, in flow order. "auto" picks the LATEST stage
# whose result exists.
STAGE_RESULTS = [
    ("synth", "1_synth"),
    ("floorplan", "2_floorplan"),
    ("place", "3_place"),
    ("cts", "4_cts"),
    ("grt", "5_1_grt"),
    ("route", "5_route"),
    ("finish", "6_final"),
]
STAGES = tuple(s for s, _ in STAGE_RESULTS)

_MAX_PATHS = 20

# Markers the Tcl prints so the parser never depends on OpenSTA's report text
# layout (which changes between versions). Each is one line: "SC_STA <key> <value>".
_MARK = "SC_STA"


def flow_home() -> str:
    return os.environ.get("ORFS_FLOW_HOME", DEFAULT_FLOW_HOME)


def _orfs_image() -> str:
    try:
        from src.platform_engines.settings import get_settings

        return get_settings().orfs_image
    except Exception:
        return "openroad/orfs:latest"


def _sta_engine(home: str):
    """The engine STA runs on: the one that has the ORFS flow.

    ``SIM_ENGINE=native`` says iverilog/verilator are on PATH; it says nothing
    about ORFS. With local docker synthesis the flow lives in the ORFS image,
    so STA goes there too unless a native flow is actually installed.
    """
    engine = get_tool_engine()
    if getattr(engine, "mode", "") != "native" or os.path.isfile(os.path.join(home, "Makefile")):
        return engine
    from src.platform_engines.settings import get_settings

    return DockerToolEngine() if get_settings().orfs_engine == "local_docker" else engine


# ---------------------------------------------------------------------------
# Tcl
# ---------------------------------------------------------------------------

# Loading, version-tolerant. ORFS has had both `load_design <odb> <sdc>` and
# `load_design <odb>` (SDC derived); the arity is asked, not assumed.
# load_design takes file NAMES relative to RESULTS_DIR (the make call points
# RESULTS_DIR at the stage's directory), never absolute paths.
_ORFS_PRELUDE = r"""
source $::env(SCRIPTS_DIR)/load.tcl
if {[llength [info args load_design]] >= 2} {
  load_design [file tail $sc_design_file] [file tail $sc_sdc_file]
} else {
  load_design [file tail $sc_design_file]
}
"""

# The analysis proper: plain OpenSTA commands, plus OpenROAD parasitics when
# present. Kept separate from the prelude so it runs unchanged under a bare
# `sta` binary (tests).
_BODY = r"""
proc sc_mark {key value} { puts "SC_STA $key $value" }

# --- clock what-if ----------------------------------------------------------
set sc_clocks [all_clocks]
sc_mark clock_count [llength $sc_clocks]
foreach clk $sc_clocks {
  sc_mark clock_before "[get_name $clk] [get_property $clk period]"
}
if {$sc_new_period ne ""} {
  foreach clk $sc_clocks {
    set name [get_name $clk]
    set srcs [get_property $clk sources]
    # Post-CTS the SDC/flow marks clocks propagated; a redefinition must not
    # quietly fall back to ideal clocks (some OpenSTA versions reset it).
    set was_prop 0
    catch {set was_prop [get_property $clk is_propagated]}
    if {[llength $srcs] == 0} {
      create_clock -name $name -period $sc_new_period
    } else {
      create_clock -name $name -period $sc_new_period $srcs
    }
    set now_prop 0
    catch {set now_prop [get_property [get_clocks $name] is_propagated]}
    if {$was_prop && !$now_prop} {
      set_propagated_clock [get_clocks $name]
    }
  }
  foreach clk [all_clocks] {
    sc_mark clock_after "[get_name $clk] [get_property $clk period]"
  }
}
foreach clk [all_clocks] {
  set p 0
  catch {set p [get_property $clk is_propagated]}
  sc_mark clock_propagated "[get_name $clk] $p"
}

# --- parasitics --------------------------------------------------------------
set sc_par none
if {[info procs orfs_load_parasitics] ne ""} {
  if {[catch {set sc_par [orfs_load_parasitics $sc_step]} err]} {
    sc_mark warning "orfs_load_parasitics failed: $err"
    set sc_par none
  }
} elseif {$sc_step eq "6_final" && [file exists $sc_spef]} {
  read_spef $sc_spef
  set sc_par spef
} elseif {[info commands estimate_parasitics] ne "" && $sc_placed} {
  # Routed stages are timed from global routing, as ORFS times them; a
  # placement estimate there would understate wire load. Fall back (and say
  # so) only when the result carries no global route.
  if {$sc_routed && ![catch {estimate_parasitics -global_routing}]} {
    set sc_par global_routing
  } elseif {![catch {estimate_parasitics -placement}]} {
    set sc_par placement
    if {$sc_routed} {
      sc_mark warning "no global route in this result: parasitics estimated from placement"
    }
  } elseif {![catch {estimate_parasitics}]} {
    set sc_par estimated
  }
}
sc_mark parasitics $sc_par

# --- numbers -----------------------------------------------------------------
if {[llength $sc_clocks] == 0} {
  sc_mark warning "no clocks are defined: only unconstrained paths exist"
}
# Internal values are SI seconds; format_time prints them in the user time
# unit (the first liberty's), which is what the SDC and the reports use.
sc_mark wns_setup [sta::format_time [sta::worst_slack_cmd max] 4]
sc_mark wns_hold [sta::format_time [sta::worst_slack_cmd min] 4]
sc_mark tns_setup [sta::format_time [sta::total_negative_slack_cmd max] 4]
sc_mark tns_hold [sta::format_time [sta::total_negative_slack_cmd min] 4]
foreach clk [all_clocks] {
  if {![catch {set mp [sta::find_clk_min_period $clk 0]}]} {
    sc_mark min_period "[get_name $clk] [sta::format_time $mp 4]"
  }
}

puts "SC_STA_BEGIN_PATHS"
report_checks -path_delay max -group_path_count $sc_paths -fields {slew cap fanout} -digits 3
report_checks -path_delay min -group_path_count 1 -digits 3
puts "SC_STA_END_PATHS"
"""


def build_tcl(
    *,
    design_file: str,
    sdc_file: str,
    step: str,
    new_period: Optional[float],
    paths: int,
    spef: str = "",
    placed: bool = False,
    routed: bool = False,
    prelude: str = _ORFS_PRELUDE,
) -> str:
    """The full STA script. ``prelude`` loads the design (ORFS's by default)."""
    def q(s: str) -> str:
        # A braced Tcl word cannot carry an unbalanced brace or a trailing
        # backslash safely; run paths never need either, so refuse them.
        if any(ch in s for ch in "{}\\"):
            raise ValueError(f"Unsupported character in path for STA: {s!r}")
        return "{" + s + "}"

    head = (
        f"set sc_design_file {q(design_file)}\n"
        f"set sc_sdc_file {q(sdc_file)}\n"
        f"set sc_step {q(step)}\n"
        f"set sc_new_period {q('' if new_period is None else repr(float(new_period)))}\n"
        f"set sc_paths {int(paths)}\n"
        f"set sc_spef {q(spef)}\n"
        f"set sc_placed {1 if placed else 0}\n"
        f"set sc_routed {1 if routed else 0}\n"
    )
    return head + prelude + _BODY


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _num(text: str) -> Optional[float]:
    t = (text or "").strip()
    if not t or t.upper() in {"INF", "-INF", "NAN"}:
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    # OpenSTA's "no paths" sentinel is ~1e30.
    if abs(v) >= 1e29:
        return None
    return v


def parse_output(text: str, time_unit: str) -> Dict[str, Any]:
    """Pull the SC_STA markers and the path reports out of the tool's stdout."""
    out: Dict[str, Any] = {
        "clocks": [],
        "warnings": [],
        "parasitics": None,
        "min_period_ns": {},
    }
    before: Dict[str, Optional[float]] = {}
    after: Dict[str, Optional[float]] = {}
    propagated: Dict[str, bool] = {}
    for line in (text or "").splitlines():
        if not line.startswith(_MARK + " "):
            continue
        parts = line.split(" ", 2)
        if len(parts) < 3:
            continue
        key, value = parts[1], parts[2].strip()
        if key in ("wns_setup", "wns_hold", "tns_setup", "tns_hold"):
            out[f"{key}_ns"] = time_unit_to_ns(_num(value), time_unit)
        elif key in ("clock_before", "clock_after"):
            name, _, per = value.rpartition(" ")
            (before if key == "clock_before" else after)[name] = time_unit_to_ns(_num(per), time_unit)
        elif key == "clock_propagated":
            name, _, flag = value.rpartition(" ")
            propagated[name] = flag.strip() in ("1", "true")
        elif key == "min_period":
            name, _, per = value.rpartition(" ")
            out["min_period_ns"][name] = time_unit_to_ns(_num(per), time_unit)
        elif key == "parasitics":
            out["parasitics"] = value
        elif key == "warning":
            out["warnings"].append(value)
        elif key == "clock_count":
            out["clock_count"] = int(value) if value.isdigit() else None
    for name, per in before.items():
        entry = {"name": name, "period_ns": per}
        if name in after:
            entry["analyzed_period_ns"] = after[name]
        if name in propagated:
            entry["propagated"] = propagated[name]
        out["clocks"].append(entry)
    m = re.search(r"SC_STA_BEGIN_PATHS\n(.*?)SC_STA_END_PATHS", text or "", re.S)
    out["paths_report"] = m.group(1).strip() if m else ""
    return out


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def _find_result(run_dir: str, stem: str) -> Dict[str, str]:
    """Locate <stem>.odb (or .v) and its .sdc under the run's orfs_results."""
    root = os.path.join(run_dir, "orfs_results")
    found: Dict[str, str] = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if f == f"{stem}.odb":
                found["design"] = os.path.join(dirpath, f)
            elif f == f"{stem}.v" and "design" not in found:
                found["design"] = os.path.join(dirpath, f)
            elif f == f"{stem}.sdc":
                found["sdc"] = os.path.join(dirpath, f)
            elif f == f"{stem}.spef":
                found["spef"] = os.path.join(dirpath, f)
    return found


def pick_stage(run_dir: str, stage: str) -> Dict[str, Any]:
    """Resolve ``stage`` ("auto" or a stage name) to existing result files."""
    stage = (stage or "auto").strip().lower()
    if stage != "auto" and stage not in STAGES:
        return {"error": f"Unknown stage '{stage}'. Choose auto or one of: {', '.join(STAGES)}."}
    candidates = STAGE_RESULTS[::-1] if stage == "auto" else [x for x in STAGE_RESULTS if x[0] == stage]
    for name, stem in candidates:
        found = _find_result(run_dir, stem)
        if found.get("design") and found.get("sdc"):
            return {"stage": name, "stem": stem, **found}
    if stage == "auto":
        return {"error": "This run has no stage result to time yet (no 1_synth.odb/.sdc). "
                         "Wait for synthesis to finish, then retry."}
    return {"error": f"Stage '{stage}' has no result in this run (need {dict(STAGE_RESULTS)[stage]}.odb and .sdc)."}


def _allocate_sta_dir(run_dir: str) -> str:
    base = os.path.join(run_dir, "sta")
    os.makedirs(base, exist_ok=True)
    n = 1
    while True:
        path = os.path.join(base, f"sta_{n:04d}")
        try:
            os.makedirs(path)
            return path
        except FileExistsError:
            n += 1


def run_sta(
    run_dir: str,
    *,
    platform: str,
    stage: str = "auto",
    clock_period_ns: Optional[float] = None,
    paths: int = 5,
    timeout: int = DEFAULT_TIMEOUT,
    image: Optional[str] = None,
) -> Dict[str, Any]:
    """Time one stage result of the synthesis run in ``run_dir``.

    Returns ``{"status": "ok"|"error", ...}``. On ok: ``stage``, ``clocks``,
    ``wns_setup_ns``, ``tns_setup_ns``, ``wns_hold_ns``, ``tns_hold_ns``,
    ``min_period_ns``, ``parasitics``, ``paths_report``, ``record``.
    """
    if clock_period_ns is not None and not (clock_period_ns > 0):
        return {"status": "error", "message": "clock_period_ns must be a positive number of nanoseconds."}
    paths = max(1, min(int(paths or 1), _MAX_PATHS))
    if not os.path.isdir(os.path.join(run_dir, "orfs_results")):
        return {"status": "error", "message": "This run has no ORFS results staged back yet."}
    if not os.path.isfile(os.path.join(run_dir, "config.mk")):
        return {"status": "error", "message": "This run has no config.mk, so its platform setup cannot be replayed."}

    picked = pick_stage(run_dir, stage)
    if "error" in picked:
        return {"status": "error", "message": picked["error"]}

    home = flow_home()
    engine = _sta_engine(home)
    mode = getattr(engine, "mode", "")
    image = image or _orfs_image()
    if mode == "docker":
        if local_image_exists(image) is False:
            return {"status": "error", "message": f"ORFS image '{image}' is not available on this server."}
        root = "/workspace"
        home = DEFAULT_FLOW_HOME
    else:
        if not os.path.isfile(os.path.join(home, "Makefile")):
            return {
                "status": "error",
                "message": (
                    "STA needs the ORFS flow (liberty, LEFs and load scripts), which is not "
                    f"installed on this server (looked for {home}/Makefile; set ORFS_FLOW_HOME). "
                    "Timing from the run's own reports is still available via get_synthesis_metrics."
                ),
            }
        root = os.path.abspath(run_dir)

    def inside(path: str) -> str:
        rel = os.path.relpath(path, run_dir).replace(os.sep, "/")
        return f"{root}/{rel}"

    unit = platform_time_unit(platform)
    period_unit = None if clock_period_ns is None else ns_to_platform_time(clock_period_ns, platform)
    placed = picked["stage"] not in ("synth", "floorplan")
    routed = picked["stage"] in ("grt", "route", "finish")
    try:
        tcl = build_tcl(
            design_file=inside(picked["design"]),
            sdc_file=inside(picked["sdc"]),
            step=picked["stem"],
            new_period=period_unit,
            paths=paths,
            spef=inside(picked["spef"]) if picked.get("spef") else "",
            placed=placed,
            routed=routed,
        )
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    sta_dir = _allocate_sta_dir(run_dir)
    tcl_path = os.path.join(sta_dir, "sta.tcl")
    with open(tcl_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(tcl)

    results_dir = os.path.dirname(picked["design"])
    logs_dir = os.path.join(sta_dir, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    make_vars = {
        "DESIGN_CONFIG": f"{root}/config.mk",
        "RESULTS_DIR": inside(results_dir),
        "LOG_DIR": inside(logs_dir),
        "REPORTS_DIR": inside(logs_dir),
        "OBJECTS_DIR": inside(os.path.join(sta_dir, "objects")),
        "RUN_SCRIPT": inside(tcl_path),
        "RUN_LOG_NAME_STEM": "sta",
    }
    command = "make --no-print-directory -C " + shlex.quote(home) + " " + " ".join(
        f"{k}={shlex.quote(v)}" for k, v in make_vars.items()
    ) + " run"

    res = engine.run(image=image, command=command, cwd=os.path.abspath(run_dir),
                     timeout=timeout, name_prefix="sc_sta")
    stdout = res.get("stdout", "") or ""
    stderr = res.get("stderr", "") or ""
    with open(os.path.join(sta_dir, "sta.log"), "w", encoding="utf-8") as f:
        f.write(stdout + ("\n--- stderr ---\n" + stderr if stderr else ""))

    record = os.path.relpath(sta_dir, run_dir).replace(os.sep, "/")
    if res.get("timed_out"):
        return {"status": "error", "message": f"STA timed out after {timeout}s.", "record": record}
    parsed = parse_output(stdout, unit)
    if "wns_setup_ns" not in parsed:
        tail = " | ".join([ln for ln in (stdout + "\n" + stderr).splitlines() if ln.strip()][-8:])
        return {"status": "error", "message": f"STA did not complete: {tail or '(no output)'}",
                "record": record, "command": command}

    result = {
        "status": "ok",
        "stage": picked["stage"],
        "time_unit": unit,
        "requested_period_ns": clock_period_ns,
        **parsed,
        "record": record,
    }
    if picked["stage"] == "synth":
        result["warnings"].append(
            "synth stage: no placement, so no wire parasitics; slack is optimistic."
        )
    if clock_period_ns is not None:
        result["warnings"].append(
            "What-if period: clocks were re-created at the new period; input/output "
            "delays from the SDC were kept as absolute values, not rescaled."
        )
    with open(os.path.join(sta_dir, "sta.json"), "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in result.items() if k != "paths_report"}, f, indent=2)
    return result
