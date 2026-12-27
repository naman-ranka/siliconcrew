import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.tools import pin_constraints
from src.tools.pdk_units import platform_time_unit, ns_to_platform_time, time_unit_to_ns
from src.tools.run_docker import run_docker_command
from src.tools.spec_manager import load_yaml_file
from src.tools.stdcells import stdcell_root
from src.platform_engines.orfs_runner import OrfsRequest, get_orfs_runner
from src.platform_engines.provenance import collect_provenance


def _pinned_num_cores() -> int:
    """Pinned ORFS P&R core count (determinism). From platform settings."""
    try:
        from src.platform_engines.settings import get_settings

        return max(1, int(get_settings().num_cores))
    except Exception:
        return 4


def _lec_check_export() -> Optional[str]:
    """ORFS ``config.mk`` line disabling the logical-equivalence (LEC) check, or
    None to leave the ORFS default (LEC on).

    On the HOSTED deployment the OpenROAD LEC child step SIGILLs: the Cloud Run
    CPU pool is heterogeneous and lacks ISA extensions the shipped OpenROAD build
    uses, so the equivalence check exec'd from ``cts.tcl`` dies with "illegal
    instruction" AFTER CTS metrics compute cleanly — blocking every hosted run
    from reaching routing/GDS (reports/explore-mcp.md F1). Skipping LEC on hosted
    lets the flow finish; self-host runs on the user's own CPU and keeps the real
    formal equivalence check. The deployed-CPU/build mismatch itself is out of
    scope (owner-directed) — this is the sanctioned workaround.
    """
    try:
        from src.platform_engines.settings import get_settings

        if get_settings().hosted:
            return "export LEC_CHECK = 0"
    except Exception:
        pass
    return None


def _configured_orfs_backend() -> str:
    """The execution backend the ORFS runner is configured for, without running.

    Used to label a job as remote/local in its status payload while it is still
    in flight. Falls back to "local_docker" if the runner cannot be resolved.
    """
    try:
        return getattr(get_orfs_runner(), "backend", "local_docker") or "local_docker"
    except Exception:
        return "local_docker"


def _run_orfs_via_runner(
    run_dir: str,
    command: str,
    volumes: List[str],
    timeout: int,
) -> Dict[str, Any]:
    """Execute one ORFS invocation through the swappable OrfsRunner seam.

    Returns the same dict shape the synthesis manager has always consumed
    (``success``/``stdout``/``stderr``/``command``) so run management is
    unchanged regardless of whether the local Docker or cloud Job backend runs.

    The deterministic ``run_handle`` (<session_id>/<run_id>) keys the cloud
    backend's staged objects; local/remote backends ignore it (harmless).
    """
    runner = get_orfs_runner()
    if _cancel_requested(run_dir):
        return {
            "success": False, "stdout": "", "stderr": "Cancelled before ORFS started.",
            "command": command, "backend": getattr(runner, "backend", None),
        }
    with _enforce_cancel(runner, run_dir):
        result = runner.run(
            OrfsRequest(
                run_dir=run_dir,
                command=command,
                volumes=list(volumes),
                timeout=timeout,
                run_handle=_compute_run_handle(run_dir),
            )
        )
    return {
        "success": result.success,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "command": result.command,
        "backend": result.backend,
    }

RUNS_DIRNAME = "synth_runs"
INDEX_FILENAME = "index.json"
LATEST_FILENAME = "LATEST"
RUN_META_FILENAME = "run_meta.json"
# Key the post-synth sim contract is stored under on each run_meta.json. The
# schema/reader live in src/tools/sim_contract.py (see _attach_sim_contract).
SIM_CONTRACT_KEY = "sim_contract"

PD_STAGE_SEQUENCE = ["constraints", "synth", "floorplan", "place", "cts", "grt", "route", "finish"]
PD_RETRYABLE_STAGES = ["floorplan", "place", "cts", "grt", "route", "finish"]
# Snapshot of the `make` targets the pinned ORFS image actually provides. Used
# to guard our stage->target maps against image drift (the image renamed the
# synth do-target: there is NO `do-synth`, only `do-yosys-canonicalize` +
# `do-yosys`, which is what broke every hosted synth-only run — see
# plans/hosted-orfs-reliability.md). Derived by running against the pinned image:
#
#   docker run --rm openroad/orfs:latest bash -lc \
#     "grep -oE '^(do-[a-z0-9-]+|[a-z]+):' \
#      /OpenROAD-flow-scripts/flow/Makefile | sort -u"
#
# Refresh this set (and the maps below) whenever ORFS_IMAGE is re-pinned.
KNOWN_IMAGE_TARGETS = frozenset({
    "all", "bash", "clean", "cts", "do-cts", "do-final", "do-finish",
    "do-floorplan", "do-gds-merged", "do-gds", "do-grt", "do-klayout",
    "do-place", "do-route", "do-synth-report", "do-yosys-canonicalize",
    "do-yosys", "drc", "elapsed", "final", "finish", "floorplan",
    "globalroute", "grt", "klayout", "lvs", "memory", "nuke", "place",
    "route", "run", "synth", "yosys",
})

# PD retries redo one stage inside an EXISTING run dir (checkpoints already
# staged in), so they drive ORFS by its per-stage ``do-*`` targets. synth is not
# retry-able (PD_RETRYABLE_STAGES) but is mapped for completeness/validation: the
# image has no ``do-synth`` — the two yosys steps are the synth do-targets, run
# as one make invocation.
PD_STAGE_TARGETS = {
    "synth": "do-yosys-canonicalize do-yosys",
    "floorplan": "do-floorplan",
    "place": "do-place",
    "cts": "do-cts",
    "grt": "do-grt",
    "route": "do-route",
    "finish": "do-finish",
}

# First runs start from an EMPTY run dir, so they use the dependency-tracked
# phony stage targets: ``make <stage>`` builds every prerequisite up to that
# stage via make's own dependency graph — the standard, version-stable way to
# run "everything up to stage X" without hand-building a ``do-*`` chain (the old
# chain led with the now-nonexistent ``do-synth``). Each value is verified
# present in KNOWN_IMAGE_TARGETS; the phony name equals the stage name.
FIRST_RUN_STAGE_TARGETS = {
    "synth": "synth",
    "floorplan": "floorplan",
    "place": "place",
    "cts": "cts",
    "grt": "grt",
    "route": "route",
    "finish": "finish",
}
PD_PREREQ_FILES = {
    "floorplan": [("1_synth.odb", "1_synth.odb"), ("1_synth.sdc", "1_synth.sdc")],
    "place": [("2_floorplan.odb", "2_floorplan.odb"), ("2_floorplan.sdc", "2_floorplan.sdc")],
    "cts": [("3_place.odb", "3_place.odb"), ("3_place.sdc", "3_place.sdc")],
    "grt": [("4_cts.odb", "4_cts.odb"), ("4_cts.sdc", "4_cts.sdc")],
    # ORFS do-route invokes 5_1_grt first, so it needs the CTS checkpoint.
    "route": [("4_cts.odb", "4_cts.odb"), ("4_cts.sdc", "4_cts.sdc")],
    "finish": [("5_route.odb", "5_route.odb"), ("5_route.sdc", "5_route.sdc")],
}

# Parent artifacts a child needs later in its flow but that no start stage
# produces. ORFS's final report runs an equivalence check of 1_synth_lec.v (the
# synthesized netlist) against 6_final_lec.v; a child that starts after synth
# never writes the former, so without the parent's copy every retry that
# reaches finish failed in 6_report with "1_synth_lec.v does not exist".
# Optional: an older parent or an ORFS build without LEC has none.
PD_CARRY_FORWARD_FILES = ("1_synth_lec.v",)

# Per-stage completion markers for runs bounded by max_stage. Each entry lists
# (scope, filename) candidates; ANY present artifact proves the stage actually
# completed. Chosen per stage:
#   synth     -> the 1_synth.odb checkpoint in orfs_results. Not synth_stat.txt:
#                yosys writes it before synth_odb.tcl reads the netlist back, so
#                a synth stage that fails at that read still has one.
#   floorplan -> orfs_results/2_floorplan.odb checkpoint, else the
#                2_floorplan_final.rpt report.
#   place     -> orfs_results/3_place.odb checkpoint.
#   cts       -> orfs_results/4_cts.odb checkpoint, else 4_cts_final.rpt.
#   grt       -> orfs_results/5_1_grt.odb checkpoint, else congestion.rpt.
#   route     -> orfs_results/5_route.odb or 5_route.sdc (matches
#                _stage_artifacts_indicate_completion: the DRC report alone can
#                exist for an incomplete route).
#   finish    -> orfs_reports/6_finish.rpt (the historical full-flow proof).
_STAGE_COMPLETION_MARKERS: Dict[str, List[tuple]] = {
    "synth": [("orfs_results", "1_synth.odb")],
    "floorplan": [("orfs_results", "2_floorplan.odb"), ("orfs_reports", "2_floorplan_final.rpt")],
    "place": [("orfs_results", "3_place.odb")],
    "cts": [("orfs_results", "4_cts.odb"), ("orfs_reports", "4_cts_final.rpt")],
    "grt": [("orfs_results", "5_1_grt.odb"), ("orfs_reports", "congestion.rpt")],
    "route": [("orfs_results", "5_route.odb"), ("orfs_results", "5_route.sdc")],
    "finish": [("orfs_reports", "6_finish.rpt")],
}


def _run_stage_bound(meta: Dict[str, Any]) -> str:
    """The last stage a run was asked to execute ("finish" = full flow).

    First runs persist ``max_stage``; PD retries persist ``retry_max_stage``.
    Unknown/absent values fall back to "finish" (legacy full-flow runs).
    """
    bound = str(meta.get("max_stage") or meta.get("retry_max_stage") or "finish").strip().lower()
    return bound if bound in PD_STAGE_SEQUENCE else "finish"


def _next_stage_after(stage: str) -> Optional[str]:
    try:
        idx = PD_STAGE_SEQUENCE.index(stage)
    except ValueError:
        return None
    return PD_STAGE_SEQUENCE[idx + 1] if idx + 1 < len(PD_STAGE_SEQUENCE) else None


def _find_stage_completion_marker(run_dir: str, stage: str) -> Optional[str]:
    """Path of the artifact proving ``stage`` completed in this run, else None."""
    if stage == "constraints":
        path = os.path.join(run_dir, "constraints.sdc")
        return path if os.path.exists(path) else None
    if stage == "finish":
        # Kept on _find_report_file so full-flow reconciliation semantics (and
        # their tests) are byte-for-byte unchanged.
        return _find_report_file(run_dir, "6_finish.rpt")
    for scope, name in _STAGE_COMPLETION_MARKERS.get(stage, []):
        found = _find_artifact_file(run_dir, scope, name)
        if found:
            return found
    return None

_JOB_LOCK = threading.Lock()
_INDEX_LOCK = threading.Lock()
# Default single-tenant executor (local / self-host). In hosted mode this is
# replaced via set_job_executor() with a per-user queue so one tenant's backlog
# cannot starve others and per-user synth concurrency is enforced. Any object
# with a ``.submit(fn, *args)`` returning a concurrent.futures.Future works.
#
# Self-host has two lanes. A run that stops at synthesis takes about a minute and
# a layout takes 8-40, so in one shared line the short run waits out the long
# ones. With a lane each, neither kind can hold up the other.
LANE_SLOTS = 2
_EXECUTOR = ThreadPoolExecutor(max_workers=LANE_SLOTS)
_QUICK_EXECUTOR = ThreadPoolExecutor(max_workers=LANE_SLOTS)
_ACTIVE_EXECUTOR: Any = None


def set_job_executor(executor: Any) -> None:
    """Override the synth job executor (hosted per-user queue). None resets to default."""
    global _ACTIVE_EXECUTOR
    _ACTIVE_EXECUTOR = executor


def _is_quick(max_stage: Optional[str]) -> bool:
    """True for a run that stops at synthesis: no place-and-route."""
    return str(max_stage or "finish").strip().lower() in ("constraints", "synth")


def _job_executor(quick: bool = False) -> Any:
    if _ACTIVE_EXECUTOR is not None:
        return _ACTIVE_EXECUTOR
    return _QUICK_EXECUTOR if quick else _EXECUTOR


def _queue_line(quick: bool) -> tuple:
    """Which line a dispatch joins. Self-host: its lane. Hosted: the caller's
    own per-user queue, so a position never counts another tenant's runs."""
    if _ACTIVE_EXECUTOR is not None:
        return ("user", _quota_identity()[0])
    return ("lane", "quick" if quick else "layout")


def _queue_position(key: str) -> Optional[int]:
    """1 = next to start; None = not waiting behind another run (or not ours).

    Each line is first in, first out, so the unfinished runs dispatched before
    this one are exactly those running or ahead of it. Call WITHOUT _JOB_LOCK.
    """
    slots = LANE_SLOTS if _ACTIVE_EXECUTOR is None else getattr(_ACTIVE_EXECUTOR, "slots", 1)
    with _JOB_LOCK:
        mine = _JOBS.get(key)
        if not mine or mine["future"].done() or mine["future"].running():
            return None
        earlier = 0
        for other_key, job in _JOBS.items():
            if other_key == key:
                break
            if job.get("line") != mine.get("line") or job["future"].done():
                continue
            # Cancelled from another process: its turn will pass in an instant.
            if not job["future"].running() and _cancel_requested(job["run_dir"]):
                continue
            earlier += 1
    position = earlier - slots + 1
    return position if position > 0 else None


def _queue_note(position: Optional[int]) -> str:
    if position is None:
        return "Queued."
    ahead = position - 1
    return (
        "Queued: next to start, once a running job finishes." if ahead == 0
        else f"Queued: {ahead} other run{'s' if ahead > 1 else ''} will start first."
    )


# Quota enforcement around synthesis. None (default) = self-host, no enforcement.
# In hosted mode settings.apply_platform_wiring installs a shared QuotaManager so
# per-user concurrency / daily-run / monthly-compute caps are enforced fleet-wide.
_QUOTA_MANAGER: Any = None


def set_quota_manager(manager: Any) -> None:
    """Install the quota manager enforced around synth submissions (None disables)."""
    global _QUOTA_MANAGER
    _QUOTA_MANAGER = manager


def _quota_identity() -> tuple:
    """(user_id, tier) for the current request, from the session context."""
    try:
        from src.utils.session_context import get_current_session

        ctx = get_current_session()
        if ctx:
            return (ctx.user_id or ctx.session_id, ctx.tier or "user")
    except Exception:
        pass
    return ("local", "user")


def _reserve_synth_quota():
    """Reserve a synth slot for the current user, or return an error envelope.

    Returns ``(reservation, None)`` on success, or ``(None, error_dict)`` when a
    cap is hit. ``reservation`` is None when no quota manager is installed
    (self-host) — synthesis proceeds unchanged.
    """
    if _QUOTA_MANAGER is None:
        return None, None
    from src.platform_engines.quotas import QuotaExceeded

    user_id, tier = _quota_identity()
    try:
        return _QUOTA_MANAGER.reserve_synth_run(user_id, tier), None
    except QuotaExceeded as exc:
        env = exc.to_envelope()
        return None, {
            "status": "rejected",
            "ok": False,
            "error": env["error"],
            "check_notes": exc.message,
            "next_action": "Wait for your in-flight run / quota window, or add capacity.",
        }


def _sync_current_session_workspace(ctx, provider) -> None:
    if ctx is None or provider is None:
        return
    sync = getattr(provider, "sync", None)
    if callable(sync):
        sync(ctx.session_id)


def _submit_with_quota_release(reservation, fn, *fn_args, quick: bool = False):
    """Submit ``fn`` to the active executor, releasing the reservation when done."""
    try:
        from src.utils.session_context import get_current_session

        ctx = get_current_session()
    except Exception:
        ctx = None
    try:
        from src.platform_engines.workspace_provider import get_workspace_provider

        provider = get_workspace_provider()
    except Exception:
        provider = None
    # The dispatching request already resolved what is driving this turn
    # (prompt, skills, tool set — A3-H4). Capture it here, in scope.
    try:
        from src.platform_engines.provenance import current_agent_provenance

        agent_prov = current_agent_provenance()
    except Exception:
        agent_prov = None

    def runner():
        # Rebind the dispatching request's session context and provenance stamp
        # inside the worker thread: the completion event (and hosted sync) need
        # session identity, the run record must name the prompt and skills the
        # DISPATCHER was running, and contextvars do not cross thread submission
        # on their own.
        #
        # Both bind UNCONDITIONALLY and both reset in the finally below. This
        # pool reuses threads, so a binding left in place outlives its job: the
        # next job on that worker, if it carries nothing of its own, would read
        # the previous job's session and stamp. Binding None is what makes
        # "nothing of my own" read as nothing instead of as somebody else's —
        # and once skills are populated, somebody else's is owner data.
        session_token = None
        prov_token = None
        try:
            from src.utils.session_context import set_current_session

            session_token = set_current_session(ctx)
        except Exception:
            session_token = None
        try:
            from src.platform_engines.provenance import set_agent_provenance

            prov_token = set_agent_provenance(agent_prov)
        except Exception:
            prov_token = None
        try:
            result = fn(*fn_args)
            # One announcement per terminal transition (both workers end by
            # returning their final run_meta). fn_args = (workspace, run_dir,
            # args) for both worker functions.
            try:
                if isinstance(result, dict) and result.get("status") in _TERMINAL_SYNTH_STATES:
                    _emit_completion_event(
                        fn_args[0], fn_args[1], result.get("run_id") or "", result
                    )
            except Exception:
                pass
            return result
        finally:
            try:
                _sync_current_session_workspace(ctx, provider)
            except Exception:
                pass
            # Unbind before this worker is handed to the next job.
            if prov_token is not None:
                try:
                    from src.platform_engines.provenance import reset_agent_provenance

                    reset_agent_provenance(prov_token)
                except Exception:
                    pass
            if session_token is not None:
                try:
                    from src.utils.session_context import reset_current_session

                    reset_current_session(session_token)
                except Exception:
                    pass
            if reservation is not None and _QUOTA_MANAGER is not None:
                try:
                    _QUOTA_MANAGER.release_synth_run(reservation)
                except Exception:
                    pass

    future = _job_executor(quick).submit(runner)
    if reservation is not None and _QUOTA_MANAGER is not None:
        # A run cancelled while queued never reaches runner()'s finally.
        quota = _QUOTA_MANAGER
        future.add_done_callback(
            lambda f: quota.release_synth_run(reservation) if f.cancelled() else None
        )
    return future


_JOBS: Dict[str, Dict[str, Any]] = {}
_POLL_CACHE: Dict[str, Dict[str, Any]] = {}


def _job_key(workspace: Optional[str], run_id: str) -> str:
    """Workspace-scoped key for the in-memory bookkeeping maps.

    run_ids (synth_NNNN) are unique per WORKSPACE, not globally: on a hosted
    instance two tenants' synth_0001 must never share a _JOBS/_POLL_CACHE
    slot. Callers without a workspace fall back to the bare run_id (which
    then simply never matches a scoped entry).
    """
    if not workspace:
        return run_id
    return f"{os.path.abspath(workspace)}::{run_id}"


def _workspace_from_run_dir(run_dir: str) -> str:
    """Workspace root for a run dir (<workspace>/synth_runs/<run_id>)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(run_dir)))
_ORFS_OVERRIDE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

# ORFS reads many make variables as FILE PATHS or PROGRAMS, and several as Tcl
# hook scripts it `source`s (PRE_*_TCL, POST_*_TCL, FOOTPRINT_TCL, PDN_TCL...).
# An override like {"SDC_FILE": "/workspace/inputs/x.v"} — x.v being a
# "Verilog" file whose content is Tcl — runs arbitrary Tcl, and so `exec`, in
# the ORFS job, whose service account can read/write every tenant's workspace
# bucket. Overrides are tuning KNOBS (numbers, corners, flags); none of these
# keys is one, so they are refused, and values are limited to knob syntax.
_ORFS_OVERRIDE_DENIED_SUFFIX_RE = re.compile(
    r"_(TCL|FILE|FILES|DIR|DIRS|PATH|HOME|EXE|CMD|BIN|SCRIPT|SCRIPTS|LEF|LEFS|LIB|LIBS|"
    r"GDS|GDSII|OAS|SDC|V|CONFIG|MK|PY|JSON|DEF|ODB|SPEF)$"
)
_ORFS_OVERRIDE_DENIED_KEYS = frozenset({
    "SHELL", "MAKE", "MAKEFLAGS", "MAKEFILES", "MAKEOVERRIDES", "MFLAGS", "PATH", "DESIGN_CONFIG",
    "DESIGN_NAME", "DESIGN_NICKNAME", "PLATFORM", "VERILOG_FILES", "SDC_FILE", "FLOW_HOME",
    "WORK_HOME", "SCRIPTS_DIR", "UTILS_DIR", "PLATFORM_DIR", "RESULTS_DIR", "LOG_DIR",
    "REPORTS_DIR", "OBJECTS_DIR", "YOSYS_EXE", "OPENROAD_EXE", "KLAYOUT_CMD", "OPENSTA_EXE",
    "PYTHON_EXE", "TIME_CMD", "SYNTH_SCRIPT", "SYNTH_HIERARCHICAL_SCRIPT",
    "TCLLIBPATH", "TCL_LIBRARY", "TERM",
    # A Tcl file floorplan.tcl sources. Pin constraints go through the
    # pin_constraints_file argument, which validates and stages the file.
    "IO_CONSTRAINTS",
})
_ORFS_OVERRIDE_VALUE_RE = re.compile(r"^[A-Za-z0-9_.,:=+\- ]*$")


# Tokens interpolated into config.mk (make) and yosys -p scripts. A top module
# like "top\nexport PRE_GLOBAL_ROUTE_TCL = ..." or "top; exec -- sh ..." would
# inject a make variable / yosys command, so each is held to its plain shape.
# No '$' (legal in Verilog identifiers, but make/bash would expand it).
_SAFE_TOP_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Paths spliced into a `yosys -p` script: anything but a command separator,
# quote, comment, expansion or whitespace (which would split the token anyway).
_UNSAFE_YOSYS_PATH_RE = re.compile(r"[;\s\"'`$#{}\[\]]")
_SAFE_PLATFORM_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SAFE_FILE_RE = re.compile(r"^[A-Za-z0-9._/+\-]+$")


def _check_flow_tokens(top_module: Any, platform: Any = None, files: Optional[List[str]] = None) -> None:
    """Raise ValueError unless every token is safe to put in config.mk / a yosys script."""
    if not isinstance(top_module, str) or not _SAFE_TOP_RE.match(top_module):
        raise ValueError(f"Invalid top module name {top_module!r}: use a Verilog identifier.")
    if platform is not None and (not isinstance(platform, str) or not _SAFE_PLATFORM_RE.match(platform)):
        raise ValueError(f"Invalid platform {platform!r}: use an ORFS platform name such as sky130hd or asap7.")
    for f in files or ():
        name = str(f).replace("\\", "/")
        if not _SAFE_FILE_RE.match(name):
            raise ValueError(
                f"Unsupported characters in file name {f!r}: synthesis inputs may use letters, digits "
                "and . _ / + - only (no spaces, quotes or ';')."
            )


def _check_orfs_override(key: str, value: Any) -> None:
    """Raise ValueError unless ``key=value`` is a plain ORFS tuning knob."""
    if not _ORFS_OVERRIDE_KEY_RE.match(key):
        raise ValueError(f"Invalid ORFS override key '{key}'. Keys must match ^[A-Z][A-Z0-9_]*$.")
    if key == "IO_CONSTRAINTS":
        raise ValueError(
            "ORFS override 'IO_CONSTRAINTS' is not allowed as an override: write the pin "
            "constraints (set_io_pin_constraint / place_pin lines) to a workspace file and pass "
            "it as start_synthesis(pin_constraints_file=...). That validates the file and stages "
            "it into the run."
        )
    if (key in _ORFS_OVERRIDE_DENIED_KEYS or _ORFS_OVERRIDE_DENIED_SUFFIX_RE.search(key)
            or key.startswith(("LD_", "PYTHON", "GIT_"))):
        raise ValueError(
            f"ORFS override '{key}' is not allowed: it names a file, program, directory or Tcl hook, "
            "not a tuning knob. Overrides are for knobs like CORE_UTILIZATION, PLACE_DENSITY, "
            "CTS_BUF_DISTANCE, GLOBAL_ROUTE_ARGS, CORNER."
        )
    if value is None or isinstance(value, (dict, list)):
        raise ValueError(f"Invalid ORFS override value for '{key}'. Use a scalar string/number/bool.")
    if not _ORFS_OVERRIDE_VALUE_RE.match(str(value)):
        raise ValueError(
            f"Invalid ORFS override value for '{key}': {str(value)!r}. Values may contain letters, "
            "digits, spaces and . , : = + - _ only (no paths, quotes, brackets, '$' or backticks)."
        )

# Prevent aggressive status polling loops from burning recursion/context.
POLL_MIN_INTERVAL_SEC = 1.0
POLL_BACKOFF_START_SEC = 30
POLL_BACKOFF_MAX_SEC = 600
# Recommended polling cadence as a function of how long the run has been going:
# (elapsed_below_sec, poll_after_sec), first match wins, POLL_BACKOFF_LATE_SEC
# beyond the last step. A full ORFS flow is legitimately 8-40 min, so early
# polling stays responsive and late polling stays calm — and because the answer
# depends only on the run's own clock, two callers (or two hosted instances)
# looking at the same run at the same moment get the same number.
POLL_BACKOFF_STEPS = ((120, POLL_BACKOFF_START_SEC), (480, 60), (1200, 120))
POLL_BACKOFF_LATE_SEC = 300

# Stage-aware run ceilings replace the old flat 1200s cap, which killed healthy
# full-flow runs at 20 min even though RTL->GDS for a few-thousand-cell design
# needs longer (root cause 1, plans/hosted-orfs-reliability.md). Defaults back
# the settings knobs (ORFS_TIMEOUT_SYNTH_SEC / ORFS_TIMEOUT_FULL_SEC) so a build
# without settings still has sane bounds. The chosen ceiling is persisted per run
# as timeout_sec; every reconciling read judges a run by the value it was
# DISPATCHED with (invariant #5), never by a newer default.
DEFAULT_TIMEOUT_SYNTH_SEC = 900
DEFAULT_TIMEOUT_FULL_SEC = 3600
MIN_TIMEOUT_SEC = 60


def _timeout_budgets() -> tuple:
    """(synth_budget, full_budget) in seconds, from settings (with fallbacks)."""
    try:
        from src.platform_engines.settings import get_settings

        s = get_settings()
        return int(s.orfs_timeout_synth_sec), int(s.orfs_timeout_full_sec)
    except Exception:
        return DEFAULT_TIMEOUT_SYNTH_SEC, DEFAULT_TIMEOUT_FULL_SEC


def _stage_ceiling_sec(max_stage: Optional[str]) -> int:
    """Run ceiling for a bound at ``max_stage``.

    constraints/synth are the fast synth-only path (short budget); floorplan and
    later — including the full RTL->GDS flow (max_stage="finish") — pay
    place-and-route and get the long budget.
    """
    synth_sec, full_sec = _timeout_budgets()
    stage = (max_stage or "finish").strip().lower()
    if stage in PD_STAGE_SEQUENCE and PD_STAGE_SEQUENCE.index(stage) <= PD_STAGE_SEQUENCE.index("synth"):
        return max(MIN_TIMEOUT_SEC, synth_sec)
    return max(MIN_TIMEOUT_SEC, full_sec)


def _resolve_timeout_sec(max_stage: Optional[str], requested: Optional[int]) -> int:
    """Dispatch-time ceiling: the stage budget, optionally lowered (never raised)
    by an explicit caller ``requested`` value. ``None``/non-positive = use the
    stage budget as-is."""
    ceiling = _stage_ceiling_sec(max_stage)
    if requested is None or int(requested) <= 0:
        return max(MIN_TIMEOUT_SEC, ceiling)
    return max(MIN_TIMEOUT_SEC, min(int(requested), ceiling))


@dataclass
class GuardrailSummary:
    constraints: str = "skip"
    signoff: str = "skip"
    equiv: str = "skip"
    # Setup-slack sign + the setup/hold violation counts (sc#64). Deliberately
    # NOT part of final_ok: a run that produced its GDS completed, and missing
    # timing is a design verdict, not a flow failure. See _FINAL_OK_CHECKS.
    timing: str = "skip"


# The checks that decide whether a run is "completed" — and, therefore, the only
# ones a rollup may blame when it is not. Explicit rather than an asdict() sweep
# so a new advisory check (timing) can never leak into failure attribution.
_FINAL_OK_CHECKS = ("constraints", "signoff", "equiv")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def _runs_root(workspace: str) -> str:
    return _ensure_dir(os.path.join(workspace, RUNS_DIRNAME))


def _index_path(workspace: str) -> str:
    return os.path.join(_runs_root(workspace), INDEX_FILENAME)


def _latest_path(workspace: str) -> str:
    return os.path.join(_runs_root(workspace), LATEST_FILENAME)


def _load_index(workspace: str) -> Dict[str, Any]:
    path = _index_path(workspace)
    if not os.path.exists(path):
        return {"runs": [], "jobs": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("runs", [])
            data.setdefault("jobs", [])
            return data
    except Exception:
        return {"runs": [], "jobs": []}


def _save_index(workspace: str, data: Dict[str, Any]) -> None:
    with open(_index_path(workspace), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def _next_run_id(workspace: str) -> str:
    root = _runs_root(workspace)
    existing = [d for d in os.listdir(root) if re.match(r"synth_\d{4}$", d)]
    if not existing:
        return "synth_0001"
    max_id = max(int(x.split("_")[1]) for x in existing)
    return f"synth_{max_id + 1:04d}"


def _allocate_run_dir(workspace: str) -> tuple[str, str]:
    with _JOB_LOCK:
        while True:
            run_id = _next_run_id(workspace)
            run_dir = os.path.join(_runs_root(workspace), run_id)
            try:
                os.makedirs(run_dir, exist_ok=False)
                return run_id, run_dir
            except FileExistsError:
                continue


def _write_json(path: str, data: Dict[str, Any]) -> None:
    # Atomic write: serialize to a temp file in the same dir, then os.replace()
    # (atomic on POSIX). Reads self-heal run_meta.json (reconcile / PPA re-finalize)
    # and can now run concurrently — hydration + workspace reads moved off the
    # event loop (F6) — so a plain truncate-then-write would let a concurrent
    # reader see a half-written / empty JSON. os.replace swaps the whole file in.
    tmp = f"{path}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _read_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _input_snapshot(workspace: str, sources: List[str], copies: List[str],
                    spec_copy: Optional[str] = None) -> Optional[List[Dict[str, Any]]]:
    """``[{path, role, sha256}]`` for a run's sources. None when it cannot be
    built — the report then says "unverified" instead of guessing.

    ``spec_copy``: the run's copy of the spec YAML the constraints guardrail
    read (its clock target and clock port). It is an input like the RTL:
    editing the clock target must make this run's timing stale, naming the
    file. Workspace ``.sdc`` files never reach synthesis (constraints flow
    through the spec; ``compile_sources`` drops them), so there is no other
    constraints file to record. A clock period passed as an explicit override
    is recorded in ``inputs.params`` only: it has no file, so there is nothing
    to compare it against on read (documented limit).
    """
    try:
        from src.reports.inputs import _rel, manifest_roles, sha256_file

        roles = manifest_roles(workspace)
        out = []
        for src, copy in zip(sources, copies):
            rel = _rel(workspace, src)
            if rel:
                out.append({"path": rel, "role": roles.get(rel), "sha256": sha256_file(copy)})
        if spec_copy:
            # _find_latest_spec only looks at the workspace root.
            out.append({"path": os.path.basename(spec_copy), "role": "spec",
                        "sha256": sha256_file(spec_copy)})
        return out
    except Exception:
        return None


def _copy_inputs(verilog_files: List[str], input_dir: str) -> List[str]:
    copied = []
    for src in verilog_files:
        name = os.path.basename(src)
        dst = os.path.join(input_dir, name)
        shutil.copy2(src, dst)
        copied.append(dst)
    return copied


INCLUDES_DIRNAME = "includes"
_INCLUDE_RE = re.compile(r'^\s*`include\s+"([^"\n]+)"', re.MULTILINE)
_MAX_INCLUDE_DEPTH = 8


def _has_staged_includes(run_dir: str) -> bool:
    inc = os.path.join(run_dir, INCLUDES_DIRNAME)
    return os.path.isdir(inc) and any(files for _, _, files in os.walk(inc))


def _strip_verilog_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", text)


def _stage_included_files(
    workspace: str, source_files: List[str], run_dir: str
) -> tuple[List[str], List[str]]:
    """Copy files the sources `include into <run_dir>/includes/.

    ORFS only sees what is staged into the run dir, so a design whose RTL does
    `include "defs.vh"` (or the classic `include "timescale.v"`) failed at
    yosys with "Can't open include file" unless the caller also listed the
    header as a source — and listing it compiles it as its own unit, which
    breaks headers holding bare macros or parameters. Headers are resolved
    next to the including file first, then at the workspace root, and only
    ever from inside the workspace; nested includes are followed. Returns the
    workspace-relative paths staged (unresolvable includes are left for yosys
    to report, unchanged) and the conflicts: two different files reached by
    the same include string. They share one staged path, so only the first is
    staged; the others are named so the caller can say so. Includes inside
    comments are ignored; `ifdef'd-out ones are still staged (harmless: the
    header is only read if the branch is taken). Only the quoted form
    `include "x" is handled.

    Example: a.v and b.v both doing `include "defs.vh" from different dirs
    stage only the first defs.vh, and the second is returned as a conflict."""
    ws = os.path.realpath(workspace)
    inc_root = os.path.join(run_dir, INCLUDES_DIRNAME)
    staged: List[str] = []
    conflicts: List[str] = []
    seen: set = set()
    queue = [(os.path.realpath(f), 0) for f in source_files]
    while queue:
        path, depth = queue.pop(0)
        if path in seen or depth > _MAX_INCLUDE_DEPTH:
            continue
        seen.add(path)
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                text = fh.read()
        except OSError:
            continue
        for name in _INCLUDE_RE.findall(_strip_verilog_comments(text)):
            name = name.strip().replace("\\", "/")
            if not name or os.path.isabs(name) or ".." in name.split("/"):
                continue
            for base in (os.path.dirname(path), ws):
                cand = os.path.realpath(os.path.join(base, name))
                if not (cand == ws or cand.startswith(ws + os.sep)) or not os.path.isfile(cand):
                    continue
                dst = os.path.join(inc_root, name)
                rel = os.path.relpath(cand, ws)
                if not os.path.exists(dst):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(cand, dst)
                    staged.append(rel)
                elif rel not in staged and rel not in conflicts:
                    with open(cand, "rb") as a, open(dst, "rb") as b:
                        if a.read() != b.read():
                            conflicts.append(rel)
                queue.append((cand, depth + 1))
                break
    return staged, conflicts


def _find_latest_spec(workspace: str) -> Optional[str]:
    specs = [x for x in os.listdir(workspace) if x.endswith("_spec.yaml")]
    if not specs:
        return None
    specs.sort(key=lambda x: os.path.getmtime(os.path.join(workspace, x)), reverse=True)
    return os.path.join(workspace, specs[0])


def _copy_active_spec(workspace: str, run_dir: str) -> Optional[str]:
    spec_path = _find_latest_spec(workspace)
    if not spec_path or not os.path.exists(spec_path):
        return None
    dst = os.path.join(run_dir, os.path.basename(spec_path))
    shutil.copy2(spec_path, dst)
    return dst


def _stage_run_sources(workspace: str, run_dir: str, verilog_files: List[str]) -> Dict[str, Any]:
    """Copy everything this run will read from the workspace into ``run_dir``.

    Called AT DISPATCH, not when a worker frees up: a run can wait in the
    queue for many minutes, and an agent that keeps editing meanwhile would
    otherwise have its LATER edit synthesized under the earlier run_id.
    """
    copied = _copy_inputs(verilog_files, _ensure_dir(os.path.join(run_dir, "inputs")))
    includes, conflicts = _stage_included_files(workspace, verilog_files, run_dir)
    return {
        "inputs": copied,
        "includes": includes,
        "include_conflicts": conflicts,
        "spec": _copy_active_spec(workspace, run_dir),
    }


def _write_default_sdc(
    sdc_path: str,
    clock_period_ns: float,
    clock_port: str = "clk",
    platform: Optional[str] = None,
    io_delay_pct: Optional[float] = None,
) -> float:
    """Write the per-run SDC, converting the canonical ns period into the
    platform's SDC time unit (asap7 liberty is ps — issue #63). Returns the
    period value actually written.

    ``io_delay_pct`` > 0 also constrains the I/O: every non-clock input gets a
    set_input_delay and every output a set_output_delay of that percentage of
    the period, relative to the same clock — the usual "the outside world uses
    this much of the cycle" budget. Without it, ports are unconstrained and
    input-to-register / register-to-output paths are not timed at all."""
    unit = platform_time_unit(platform)
    period = ns_to_platform_time(clock_period_ns, platform)
    header = f"# {clock_period_ns} ns expressed in the platform SDC time unit ({unit}).\n" if unit != "ns" else ""
    io_lines = ""
    if io_delay_pct and float(io_delay_pct) > 0:
        io_delay = round(ns_to_platform_time(clock_period_ns * float(io_delay_pct) / 100.0, platform), 6)
        io_lines = (
            f"  set _sc_clk [get_clocks {{{clock_port}}}]\n"
            f"  set_input_delay {io_delay} -clock $_sc_clk [all_inputs -no_clocks]\n"
            f"  set_output_delay {io_delay} -clock $_sc_clk [all_outputs]\n"
        )
    # Guarded SDC so missing ports do not hard-fail synthesis scripts.
    content = (
        f"{header}"
        f"set _sc_clk_ports [get_ports {{{clock_port}}}]\n"
        f"if {{[llength $_sc_clk_ports] > 0}} {{\n"
        f"  create_clock -period {period} $_sc_clk_ports\n"
        f"{io_lines}"
        "}\n"
    )
    with open(sdc_path, "w", encoding="utf-8") as f:
        f.write(content)
    return period


# Clock sources whose port was guessed, never checked against the netlist.
# _write_default_sdc guards create_clock behind [llength], so a wrong guess is
# a silently unconstrained run — every reader of these runs' timing must see
# the constraints note (finalization appends it to check_notes via
# _carry_unverified_clock_note).
#
# The two *_fallback_port sources are the WORSE half: they do not guess the
# conventional "clk", they take input_ports[0] from a spec that names no clock
# at all — often a reset. That port usually DOES exist in the netlist, so
# create_clock fires and the design is constrained on the wrong net. Wrong is
# not better than absent, and both belong here.
_UNVERIFIED_CLOCK_SOURCES = {
    "bypass_default",
    "default_module_mismatch",
    "spec_fallback_port",
    "requested_period_fallback_port",
    # No spec at all + explicit period: the port is the guessed literal "clk",
    # exactly bypass_default's situation with a user-supplied period.
    "requested_period_default_port",
}


def _carry_unverified_clock_note(run_meta: Dict[str, Any], note: str) -> str:
    """Append this run's constraints warning to a terminal rollup, when earned.

    ONE copy of the rule "an unverified clock's warning survives finalization".
    It lived as three verbatim if-statements (full flow, partial flow, PD retry)
    and was therefore already missing from the partial-flow FAILED leg and the
    constraints-only leg. Every terminal check_notes write goes through here so
    it cannot go missing per-site again. Idempotent: a note that already carries
    the warning (an adopted run's dispatch-time check_notes) is returned as-is.
    """
    constraints_note = (run_meta or {}).get("constraints_note")
    if not constraints_note:
        return note
    if run_meta.get("clock_source") not in _UNVERIFIED_CLOCK_SOURCES:
        return note
    if constraints_note in (note or ""):
        return note
    return f"{note} | {constraints_note}" if note else str(constraints_note)


def _constraints_guardrail(
    workspace: str,
    run_dir: str,
    top_module: str,
    fallback_clock_period_ns: Optional[float],
    constraints_mode: str = "auto",
    platform: Optional[str] = None,
    io_delay_pct: Optional[float] = None,
) -> Dict[str, Any]:
    result = {
        "status": "fail",
        "note": "No specification file found.",
        "sdc_path": None,
        "requested_clock_period_ns": fallback_clock_period_ns,
        "effective_clock_period_ns": fallback_clock_period_ns,
        "clock_period_ns": fallback_clock_period_ns,
        "clock_source": "requested" if fallback_clock_period_ns and fallback_clock_period_ns > 0 else None,
        # Unit the SDC period (and hence this run's STA reports) is expressed
        # in. Persisted to run_meta as the marker that gates read-side
        # normalization — runs without it predate per-platform unit handling.
        "sdc_time_unit": platform_time_unit(platform),
    }
    constraints_mode = (constraints_mode or "auto").lower().strip()
    if constraints_mode not in {"auto", "strict", "bypass"}:
        constraints_mode = "auto"

    if constraints_mode == "bypass":
        # "bypass" means do not consult the spec at all — so this branch reads
        # neither its ports nor its period. The port is the conventional "clk"
        # because _write_default_sdc guards create_clock behind
        # [llength $_sc_clk_ports] > 0: a port name this code cannot verify
        # against the netlist silently produces NO clock, i.e. an unconstrained
        # run that still reports "completed". The note says so.
        period = fallback_clock_period_ns if fallback_clock_period_ns and fallback_clock_period_ns > 0 else 10.0
        sdc_path = os.path.join(run_dir, "constraints.sdc")
        _write_default_sdc(sdc_path=sdc_path, clock_period_ns=period, clock_port="clk",
                           platform=platform, io_delay_pct=io_delay_pct)
        result.update({
            "status": "pass",
            "note": (
                f"constraints_mode='bypass': spec not read; default constraints on port 'clk' "
                f"at {period} ns. The clock port was NOT verified against the netlist — if this "
                "design's clock is named differently the run is unconstrained."
            ),
            "sdc_path": sdc_path,
            "effective_clock_period_ns": period,
            "clock_period_ns": period,
            "clock_source": "bypass_default",
        })
        return result

    spec_path = _find_latest_spec(workspace)
    if not spec_path:
        if fallback_clock_period_ns is None or fallback_clock_period_ns <= 0:
            result["note"] = "No spec file and no valid clock period provided."
            return result
        sdc_path = os.path.join(run_dir, "constraints.sdc")
        _write_default_sdc(
            sdc_path=sdc_path, clock_period_ns=fallback_clock_period_ns, clock_port="clk", platform=platform,
            io_delay_pct=io_delay_pct,
        )
        # Same guess as bypass_default: the port is the literal "clk", never
        # verified against the netlist, and _write_default_sdc guards
        # create_clock behind the port existing — a differently-named clock
        # yields NO clock at all. The period was requested; the PORT was not,
        # so the source must be in _UNVERIFIED_CLOCK_SOURCES and the note must
        # say what happens when the guess is wrong.
        result.update({
            "status": "pass",
            "note": (
                "No spec found; generated fallback constraints.sdc from the explicit "
                "clock period on port 'clk'. The clock port was NOT verified against "
                "the netlist — if this design's clock is named differently the run is "
                "unconstrained."
            ),
            "sdc_path": sdc_path,
            "effective_clock_period_ns": fallback_clock_period_ns,
            "clock_source": "requested_period_default_port",
        })
        return result

    try:
        spec = load_yaml_file(spec_path)
    except Exception as exc:
        result["note"] = f"Failed to parse spec: {exc}"
        return result

    if spec.module_name != top_module:
        mismatch = f"Spec module '{spec.module_name}' does not match top module '{top_module}'."
        if constraints_mode == "strict":
            result["note"] = (
                f"{mismatch} Rerun start_synthesis with constraints_mode='auto' or 'bypass' "
                "to synthesize a different top with default constraints."
            )
            return result
        # A synthesis-only top (GCN_synth wrapping GCN) is a normal design
        # choice, not a dispatch error. The spec describes a DIFFERENT module,
        # so its ports say nothing about this netlist — constraining a port
        # borrowed from it would silently produce no clock at all (the
        # create_clock guard in _write_default_sdc). Only the period is
        # reusable; the port falls back to the conventional "clk", unverified.
        period = fallback_clock_period_ns if fallback_clock_period_ns and fallback_clock_period_ns > 0 else (
            spec.clock_period_ns if spec.clock_period_ns > 0 else 10.0
        )
        sdc_path = os.path.join(run_dir, "constraints.sdc")
        _write_default_sdc(sdc_path=sdc_path, clock_period_ns=period, clock_port="clk",
                           platform=platform, io_delay_pct=io_delay_pct)
        result.update({
            "status": "pass",
            "note": (
                f"{mismatch} Using default clock constraints on port 'clk' at {period} ns; spec "
                "port constraints skipped. The clock port was NOT verified against the netlist — "
                "if this design's clock is named differently the run is unconstrained."
            ),
            "sdc_path": sdc_path,
            "effective_clock_period_ns": period,
            "clock_period_ns": period,
            "clock_source": "default_module_mismatch",
        })
        return result

    clock_ports = [p.name for p in spec.ports if p.direction == "input" and p.name.lower() in {"clk", "clock", "clk_i"}]
    input_ports = [p.name for p in spec.ports if p.direction == "input"]
    if not clock_ports:
        if constraints_mode == "strict":
            result["note"] = (
                "Spec is missing a recognized clock input (clk/clock/clk_i). "
                "Rerun start_synthesis with constraints_mode='auto' or 'bypass' to allow default-clock fallback."
            )
            return result
        # The spec names NO clock, so the port is the spec's first input — an
        # arbitrary choice that is very often a reset. Unlike the other fallback
        # branches (which use the literal "clk" and are usually a silent no-op),
        # this port generally DOES exist in the netlist, so create_clock fires
        # and the design is constrained on the WRONG net: every timing number
        # from the run is then confidently wrong rather than merely absent. Both
        # sources below are in _UNVERIFIED_CLOCK_SOURCES for that reason, and
        # the note has to say it out loud.
        fallback_port = input_ports[0] if input_ports else "clk"
        requested_clock = fallback_clock_period_ns if fallback_clock_period_ns and fallback_clock_period_ns > 0 else None
        period = requested_clock if requested_clock is not None else (
            spec.clock_period_ns if spec.clock_period_ns > 0 else 10.0
        )
        sdc_path = os.path.join(run_dir, "constraints.sdc")
        _write_default_sdc(sdc_path=sdc_path, clock_period_ns=period, clock_port=fallback_port,
                           platform=platform, io_delay_pct=io_delay_pct)
        period_note = (
            f"Applied the explicit requested clock ({period} ns)"
            if requested_clock is not None
            else f"Applied the default clock fallback ({period} ns)"
        )
        result.update({
            "status": "pass",
            "note": (
                f"No explicit clock in spec (no clk/clock/clk_i input). {period_note} on "
                f"port '{fallback_port}', the spec's FIRST input port. That port was NOT "
                "verified to be this design's clock — if it is not (a reset, an enable), "
                "the design is constrained on the wrong net and its timing is invalid."
            ),
            "sdc_path": sdc_path,
            "effective_clock_period_ns": period,
            "clock_period_ns": period,
            # The PERIOD was requested; the PORT was still guessed. Recording a
            # bare "requested" here made clock_source and constraints_note
            # disagree about what had actually been verified — "requested" is
            # kept only for the branches where the port itself is named.
            "clock_source": "requested_period_fallback_port" if requested_clock is not None else "spec_fallback_port",
        })
        return result

    if spec.clock_period_ns <= 0:
        result["note"] = "Spec clock period must be > 0."
        return result

    sdc_path = os.path.join(run_dir, "constraints.sdc")
    requested_clock = fallback_clock_period_ns if fallback_clock_period_ns and fallback_clock_period_ns > 0 else None
    if requested_clock is not None:
        clock_port = clock_ports[0]
        _write_default_sdc(sdc_path=sdc_path, clock_period_ns=requested_clock, clock_port=clock_port,
                           platform=platform, io_delay_pct=io_delay_pct)
        result.update({
            "status": "pass",
            "note": f"Explicit requested clock override applied on spec clock port '{clock_port}'.",
            "sdc_path": sdc_path,
            "effective_clock_period_ns": requested_clock,
            "clock_period_ns": requested_clock,
            "clock_source": "requested",
        })
        return result

    # Spec-driven period goes through the same single SDC writer as every
    # other branch — the one place canonical ns is converted to the platform
    # SDC unit (spec.generate_sdc would write the raw ns value; issue #63).
    _write_default_sdc(
        sdc_path=sdc_path,
        clock_period_ns=spec.clock_period_ns,
        clock_port=clock_ports[0],
        platform=platform,
        io_delay_pct=io_delay_pct,
    )

    result.update({
        "status": "pass",
        "note": "Spec-driven constraints validated.",
        "sdc_path": sdc_path,
        "effective_clock_period_ns": spec.clock_period_ns,
        "clock_period_ns": spec.clock_period_ns,
        "clock_source": "spec",
    })
    return result


def _infer_stage(lines: List[str]) -> str:
    text = "\n".join(lines).lower()
    if any(k in text for k in ["global route", "detailed route", "route"]):
        return "route"
    if any(k in text for k in ["clock tree", "cts"]):
        return "cts"
    if "place" in text:
        return "place"
    if "floorplan" in text:
        return "floorplan"
    if "yosys" in text or "synth" in text:
        return "synth"
    if "finish" in text or "final" in text:
        return "final"
    return "unknown"


def _tail_lines(path: str, max_lines: int = 40) -> List[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().splitlines()[-max_lines:]
    except Exception:
        return []


def _tail_from_logs_root(logs_root: str, max_lines: int = 40) -> List[str]:
    if not os.path.exists(logs_root):
        return []
    candidates = []
    for root, _, files in os.walk(logs_root):
        for name in files:
            if name.endswith((".log", ".rpt", ".txt")):
                path = os.path.join(root, name)
                candidates.append((os.path.getmtime(path), path))
    if not candidates:
        return []
    _, latest = sorted(candidates, key=lambda x: x[0], reverse=True)[0]
    return _tail_lines(latest, max_lines=max_lines)


def _collect_log_tail(run_dir: str, max_lines: int = 40) -> List[str]:
    return _tail_from_logs_root(os.path.join(run_dir, "orfs_logs"), max_lines=max_lines)


def _collect_artifacts(run_dir: str) -> Dict[str, int]:
    counts = {"gds": 0, "def": 0, "odb": 0, "reports": 0, "netlists": 0}
    for root, _, files in os.walk(run_dir):
        for name in files:
            lower = name.lower()
            if lower.endswith(".gds"):
                counts["gds"] += 1
            elif lower.endswith(".def"):
                counts["def"] += 1
            elif lower.endswith(".odb"):
                counts["odb"] += 1
            elif lower.endswith(".rpt"):
                counts["reports"] += 1
            elif lower.endswith(".v"):
                counts["netlists"] += 1
    return counts


def _init_stage_metadata() -> Dict[str, Any]:
    return {
        stage: {
            "status": "pending",
            "artifacts": {},
        }
        for stage in PD_STAGE_SEQUENCE
    }


def _find_stage_artifacts(run_dir: str) -> Dict[str, Dict[str, str]]:
    found: Dict[str, Dict[str, str]] = {stage: {} for stage in PD_STAGE_SEQUENCE}

    checks = {
        "synth": [
            ("odb", "orfs_results", "1_synth.odb"),
            ("sdc", "orfs_results", "1_synth.sdc"),
            ("stat_report", "orfs_reports", "synth_stat.txt"),
        ],
        "floorplan": [
            ("report", "orfs_reports", "2_floorplan_final.rpt"),
            ("odb", "orfs_results", "2_floorplan.odb"),
            ("sdc", "orfs_results", "2_floorplan.sdc"),
        ],
        "place": [
            ("log", "orfs_logs", "3_3_place_gp.json"),
            ("odb", "orfs_results", "3_place.odb"),
            ("sdc", "orfs_results", "3_place.sdc"),
        ],
        "cts": [
            ("report", "orfs_reports", "4_cts_final.rpt"),
            ("odb", "orfs_results", "4_cts.odb"),
            ("sdc", "orfs_results", "4_cts.sdc"),
        ],
        "grt": [
            ("report", "orfs_reports", "congestion.rpt"),
            ("log", "orfs_logs", "5_1_grt.log"),
            ("odb", "orfs_results", "5_1_grt.odb"),
            ("sdc", "orfs_results", "5_1_grt.sdc"),
        ],
        "route": [
            ("report", "orfs_reports", "5_route_drc.rpt"),
            ("odb", "orfs_results", "5_route.odb"),
            ("sdc", "orfs_results", "5_route.sdc"),
        ],
        "finish": [
            ("report", "orfs_reports", "6_finish.rpt"),
            ("odb", "orfs_results", "6_final.odb"),
            ("sdc", "orfs_results", "6_final.sdc"),
            ("netlist", "orfs_results", "6_final.v"),
            ("gds", "orfs_results", "6_final.gds"),
        ],
    }

    for stage, candidates in checks.items():
        for artifact_key, scope, filename in candidates:
            path = _find_artifact_file(run_dir, scope, filename)
            if path:
                found[stage][artifact_key] = path
    return found


def _route_drc_guardrail(run_dir: str) -> Dict[str, str]:
    """What the detailed router's own report says about its last iteration.

    ORFS stops on unrouted nets but not on DRC violations left after the last
    routing iteration: it writes them to 5_route_drc.rpt and carries on to a
    GDS. An empty report is clean; ``skip`` means there is no report to read.
    """
    path = _find_artifact_file(run_dir, "orfs_reports", "5_route_drc.rpt")
    if not path:
        return {"status": "skip", "note": "no route DRC report was found"}
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            lines = [line.strip() for line in f if line.strip()]
    except OSError:
        return {"status": "fail", "note": "final route DRC report could not be read"}
    if not lines:
        return {"status": "pass", "note": "route DRC clean"}
    count = sum(1 for line in lines if line.lower().startswith("violation type:"))
    found = f": {count} violation{'s' if count != 1 else ''}" if count else ""
    return {"status": "fail", "note": f"final route DRC report is not empty{found} (5_route_drc.rpt)"}


def _orfs_final_artifacts_are_clean(run_dir: str, top_module: str) -> Dict[str, str]:
    finish_report = _find_report_file(run_dir, "6_finish.rpt")
    if not finish_report:
        return {"status": "fail", "note": "6_finish.rpt not found"}

    netlist = _find_netlist(run_dir, top_module)
    if not netlist:
        return {"status": "fail", "note": "6_final.v netlist not found"}

    gds = _find_artifact_file(run_dir, "orfs_results", "6_final.gds")
    if not gds:
        return {"status": "fail", "note": "6_final.gds not found"}

    finish_data = _parse_finish_report(finish_report)
    wns = finish_data.get("wns_ns")
    tns = finish_data.get("tns_ns")
    if wns is None or tns is None:
        return {"status": "fail", "note": "final timing metrics could not be parsed"}
    if wns < 0 or tns != 0:
        return {"status": "fail", "note": f"final timing is not clean: WNS={wns}, TNS={tns}"}

    violations = finish_data.get("violations", {})
    for key in ("setup", "hold", "max_slew", "max_cap", "max_fanout"):
        value = violations.get(key)
        if value not in (None, 0):
            return {"status": "fail", "note": f"final {key} violation count is {value}"}

    route_drc = _route_drc_guardrail(run_dir)
    if route_drc["status"] == "fail":
        return route_drc

    report_json = _find_artifact_file(run_dir, "orfs_logs", "6_report.json")
    if report_json:
        try:
            data = _read_json(report_json)
            errors = data.get("finish__flow__errors__count")
            if errors not in (None, 0):
                return {"status": "fail", "note": f"finish flow errors count is {errors}"}
        except Exception:
            return {"status": "fail", "note": "6_report.json could not be parsed"}

    return {"status": "pass", "note": "final artifacts, timing, and route DRC are clean"}


def _stage_artifacts_indicate_completion(stage: str, artifacts: Dict[str, str]) -> bool:
    if not artifacts:
        return False
    if stage == "route":
        return "odb" in artifacts or "sdc" in artifacts
    if stage == "synth":
        # Same rule as _STAGE_COMPLETION_MARKERS: the stat report and the sdc
        # predate the netlist read that can still fail.
        return "odb" in artifacts
    return True


def _refresh_stage_metadata(run_dir: str, run_meta: Dict[str, Any], terminal_status: Optional[str] = None) -> Dict[str, Any]:
    stages = run_meta.get("stages")
    if not isinstance(stages, dict):
        stages = _init_stage_metadata()

    discovered = _find_stage_artifacts(run_dir)
    for stage in PD_STAGE_SEQUENCE:
        stage_meta = stages.get(stage, {"status": "pending", "artifacts": {}})
        stage_meta.setdefault("artifacts", {})
        if stage == "constraints":
            constraints_ok = run_meta.get("auto_checks", {}).get("constraints")
            if constraints_ok == "pass":
                stage_meta["status"] = "completed"
            elif constraints_ok == "fail":
                stage_meta["status"] = "failed"
        else:
            artifacts = discovered.get(stage, {})
            if artifacts:
                stage_meta["artifacts"] = artifacts
            if _stage_artifacts_indicate_completion(stage, artifacts):
                stage_meta["status"] = "completed"
            elif terminal_status == "failed" and run_meta.get("current_stage") == stage:
                stage_meta["status"] = "failed"
        stages[stage] = stage_meta

    # If a later stage completed, earlier stages necessarily completed too, even
    # when intermediate artifacts were not preserved in the mounted run dir.
    for idx, stage in enumerate(PD_RETRYABLE_STAGES):
        if any(stages.get(later, {}).get("status") == "completed" for later in PD_RETRYABLE_STAGES[idx + 1 :]):
            stages[stage]["status"] = "completed"

    downstream_completed = any(stages.get(stage, {}).get("status") == "completed" for stage in PD_RETRYABLE_STAGES)
    if downstream_completed and stages["synth"].get("status") != "completed":
        stages["synth"]["status"] = "completed"

    bound = _run_stage_bound(run_meta)
    if terminal_status == "completed":
        # A completed run ends at the stage it was bounded to — "finish" for the
        # full flow, the run's max_stage for a partial (e.g. synth-only) run.
        run_meta["current_stage"] = bound
    elif terminal_status == "failed":
        failed_stage = run_meta.get("current_stage") or _infer_stage(_collect_log_tail(run_dir))
        run_meta["current_stage"] = failed_stage
        if failed_stage in stages and stages[failed_stage].get("status") != "completed":
            stages[failed_stage]["status"] = "failed"

    # Stages beyond the run's bound were never going to execute: mark them
    # "skipped" (honest terminal state) instead of leaving them "pending".
    if terminal_status in {"completed", "failed"} and bound != "finish":
        for stage in PD_STAGE_SEQUENCE[PD_STAGE_SEQUENCE.index(bound) + 1:]:
            if stages.get(stage, {}).get("status") in {None, "pending"}:
                stages[stage]["status"] = "skipped"

    run_meta["stages"] = stages
    return run_meta


def stage_progress_from_files(run_dir: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Live stage truth from the deterministic ORFS file trail — a refactor
    over the existing marker tables, replacing log-text guessing.

    A stage is *completed* when its completion marker exists
    (_STAGE_COMPLETION_MARKERS; mtime = end time), *running* when it is the
    first unfinished stage of an active run, *pending*/"skipped" otherwise.
    ``dispatched_at`` is the mtime floor: retry runs copy parent checkpoints
    with their ORIGINAL mtimes (shutil.copy2), so anything older than this
    run's dispatch renders as "inherited", never as this run's progress.

    Timings honesty: end timestamps come from marker mtimes — reliable for
    local_docker (bind-mounted, written live); hosted staging clobbers
    mtimes, so history there proves PRESENCE, not timing (plan round-2 #3).
    """
    bound = _run_stage_bound(meta)
    plan = PD_STAGE_SEQUENCE[: PD_STAGE_SEQUENCE.index(bound) + 1]
    floor_ts: Optional[float] = None
    dispatched = meta.get("dispatched_at") or meta.get("created_at")
    if dispatched:
        try:
            dt = datetime.fromisoformat(dispatched)
            # Naive timestamps are assumed UTC (same rule as
            # _reconcile_stale_status). Never call .timestamp() on a NAIVE
            # datetime — that interprets the wall time in the HOST timezone,
            # skewing the floor by the UTC offset on non-UTC hosts.
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            floor_ts = dt.timestamp()
        except Exception:
            floor_ts = None

    # PD retries execute only from retry_start_stage onward: earlier stages
    # belong to the parent (their checkpoints are copied in, sometimes with
    # clobbered mtimes). They render "inherited" unless a demonstrably fresh
    # marker exists, and are never picked as this run's `current` stage.
    retry_start = meta.get("retry_start_stage")
    retry_start_idx = (
        PD_STAGE_SEQUENCE.index(retry_start) if retry_start in PD_STAGE_SEQUENCE else None
    )

    # Pass 1: what each stage's own marker proves (None = no marker).
    history: List[Optional[Dict[str, Any]]] = []
    for idx, stage in enumerate(PD_STAGE_SEQUENCE):
        if stage not in plan:
            history.append({"stage": stage, "status": "skipped"})
            continue
        inherited_slot = retry_start_idx is not None and idx < retry_start_idx
        marker = _find_stage_completion_marker(run_dir, stage)
        if marker:
            try:
                mtime = os.path.getmtime(marker)
            except OSError:
                mtime = None
            if floor_ts is not None and mtime is not None and mtime < floor_ts - 1.0:
                # Pre-dispatch artifact: a parent checkpoint copied in for a
                # retry — evidence of the PARENT's work, not this run's.
                history.append({"stage": stage, "status": "inherited"})
                continue
            if inherited_slot and (floor_ts is None or mtime is None):
                # A pre-retry_start stage without a provably-fresh marker is
                # the parent's work.
                history.append({"stage": stage, "status": "inherited"})
                continue
            ended = (
                datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
                if mtime is not None
                else None
            )
            history.append({"stage": stage, "status": "completed", "ended_at": ended})
            continue
        if inherited_slot:
            # No marker at all for a stage this retry never runs: implicit
            # parent state — not "running", never `current`.
            history.append({"stage": stage, "status": "inherited"})
            continue
        history.append(None)

    # Pass 2: the flow is sequential, so a later stage's completion proves the
    # earlier ones finished even when their own checkpoint is gone (bundles
    # prune .odb files). No later proof, no inference: a synth that failed at
    # its netlist read still has nothing after it.
    later: Optional[str] = None
    for idx in range(len(history) - 1, -1, -1):
        entry = history[idx]
        if entry is None:
            if later is not None:
                history[idx] = {"stage": PD_STAGE_SEQUENCE[idx], "status": later,
                                "ended_at": None, "inferred": True}
        elif entry["status"] in ("completed", "inherited"):
            later = entry["status"]

    current: Optional[str] = None
    for idx, entry in enumerate(history):
        if entry is not None:
            continue
        stage = PD_STAGE_SEQUENCE[idx]
        if current is None:
            current = stage
            # C1 coherence: for a run whose persisted status is terminal
            # FAILED, the first unfinished in-plan stage is where it died —
            # "failed", never "running", so stage / current_stage /
            # stage_history / stages all tell one story.
            first_status = "failed" if meta.get("status") == "failed" else "running"
            history[idx] = {"stage": stage, "status": first_status}
        else:
            history[idx] = {"stage": stage, "status": "pending"}

    # Everything complete up to the bound → the run sits at its bound.
    return {"stage_history": history, "current_stage": current or bound}


def _load_run_meta_with_inferred_stages(run_dir: str) -> Dict[str, Any]:
    run_meta = _read_run_meta(run_dir)
    stages = run_meta.get("stages")
    if isinstance(stages, dict) and stages:
        return run_meta

    terminal_status = run_meta.get("status")
    if terminal_status not in {"completed", "failed"}:
        terminal_status = None
    return _refresh_stage_metadata(run_dir, run_meta, terminal_status=terminal_status)


def _pd_number(value: Any) -> Any:
    number = float(value)
    return int(number) if number.is_integer() else number


# ORFS variable -> run_meta pd_parameters key, and how to read its value.
_PD_PARAMETER_KEYS = [
    ("CORE_UTILIZATION", "utilization", _pd_number),
    ("CORE_ASPECT_RATIO", "aspect_ratio", float),
    ("CORE_MARGIN", "core_margin", float),
]


def _read_config_mk_pd_parameters(run_dir: str) -> Dict[str, Any]:
    config_path = os.path.join(run_dir, "config.mk")
    if not os.path.exists(config_path):
        return {}
    try:
        with open(config_path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return {}

    values: Dict[str, Any] = {}
    for key, out_key, cast in _PD_PARAMETER_KEYS:
        # A retry's config.mk exports the parent's value, then the override;
        # make uses the last one, so read the last one.
        matches = re.findall(rf"^\s*export\s+{key}\s*=\s*([^\s#]+)", text, re.MULTILINE)
        if not matches:
            continue
        try:
            values[out_key] = cast(matches[-1])
        except Exception:
            pass
    return values


def _pd_parameters_from_run(run_dir: str, run_meta: Dict[str, Any]) -> Dict[str, Any]:
    config_values = _read_config_mk_pd_parameters(run_dir)
    nested = run_meta.get("pd_parameters") if isinstance(run_meta.get("pd_parameters"), dict) else {}

    def _pick(name: str, default: Any, cast: Any) -> Any:
        for source in (run_meta, nested, config_values):
            value = source.get(name)
            if value is None:
                continue
            try:
                return cast(value)
            except Exception:
                continue
        return default

    # READ-SIDE reconstruction — deliberately still 5, not the 40 that
    # start_synthesis_job now defaults to. A parent run whose config.mk and
    # run_meta carry no utilization is an OLD run, and old runs really did
    # floorplan at 5; re-running one at 40 would silently change the
    # experiment the retry is supposed to reproduce.
    utilization = _pick("utilization", 5, _pd_number)
    return {
        "utilization": max(1, min(100, utilization)),
        "aspect_ratio": _pick("aspect_ratio", 1.0, float),
        "core_margin": _pick("core_margin", 2.0, float),
    }


def _find_netlist(run_dir: str, top_module: str) -> Optional[str]:
    # ONLY the ORFS output tree holds a gate-level netlist. ``inputs/`` is the
    # pre-synthesis RTL source and must never be picked as "the netlist" — doing
    # so was the netlist-vs-RTL trap (post-synth then compiled the RTL, declaring
    # the design module twice). Return None if orfs_results has none; the caller
    # errors cleanly rather than falling back to RTL.
    roots = [os.path.join(run_dir, "orfs_results")]
    ranked = []
    for base in roots:
        if not os.path.exists(base):
            continue
        for root, _, files in os.walk(base):
            for name in files:
                if not name.endswith(".v"):
                    continue
                path = os.path.join(root, name)
                score = 0
                lname = name.lower()
                if "final" in lname:
                    score += 4
                if "yosys" in lname:
                    score += 3
                if top_module.lower() in lname:
                    score += 2
                score += int(os.path.getmtime(path) / 1000)
                ranked.append((score, path))
    if not ranked:
        return None
    return sorted(ranked, key=lambda x: x[0], reverse=True)[0][1]


def _parse_orfs_lec_log(run_dir: str) -> Optional[Dict[str, str]]:
    """Read ORFS's own final logical-equivalence log (``6_final_lec_check.log``)
    when present.

    Note: ORFS's ``6_final_lec_check.log`` compares ``1_synth_lec.v`` against
    ``6_final_lec.v`` (post-synth to post-route), NOT RTL against the gate
    netlist. Therefore a passing ORFS LEC log NEVER promotes RTL-to-netlist
    ``equiv`` to ``"pass"`` (it keeps ``"skip"`` with an informative note),
    while a failing ORFS LEC log DOES report ``"fail"``.
    """
    lec_log = _find_artifact_file(run_dir, "orfs_logs", "6_final_lec_check.log")
    if not lec_log:
        return None
    try:
        with open(lec_log, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
    except OSError:
        return None
    if re.search(r"Circuits are IDENTICAL|Equivalence successfully proven", text, re.IGNORECASE):
        return {
            "status": "skip",
            "note": (
                "RTL-to-netlist equivalence not checked; ORFS post-synth-to-final LEC passed "
                "(6_final_lec_check.log: 1_synth_lec.v vs 6_final_lec.v IDENTICAL)"
            ),
        }
    if re.search(r"Circuits are NOT identical|Circuits differ|SAT solver finished:\s*SAT\b|ERROR:", text, re.IGNORECASE):
        return {
            "status": "fail",
            "note": "ORFS post-synth-to-final LEC reported non-equivalence or error (see 6_final_lec_check.log)",
        }
    return None


def _merge_orfs_lec_fallback(equiv: Dict[str, str], run_dir: str) -> Dict[str, str]:
    """Augment a skipped RTL-to-netlist equivalence result with ORFS's
    post-synth-to-final LEC log without falsely marking RTL equivalence as pass."""
    if equiv.get("status") != "skip":
        return equiv
    orfs_lec = _parse_orfs_lec_log(run_dir)
    if orfs_lec is None:
        return equiv
    if orfs_lec["status"] == "fail":
        return orfs_lec
    base_note = (equiv.get("note") or "").strip()
    note = f"{base_note}; {orfs_lec['note']}" if base_note else orfs_lec["note"]
    return {"status": "skip", "note": note}


def _run_equiv_check(golden_files: List[str], gate_file: str, top_module: str, timeout_sec: int = 300) -> Dict[str, str]:
    if not shutil.which("yosys"):
        return {"status": "skip", "note": "yosys not available"}
    # Every token below is spliced into a `yosys -p` script, where ';' starts
    # a new command (and yosys has `exec`). Not run is "skip", never "fail".
    try:
        _check_flow_tokens(top_module)
    except ValueError as exc:
        return {"status": "skip", "note": f"equivalence check not run: {exc}"}
    bad = [p for p in list(golden_files) + [gate_file] if _UNSAFE_YOSYS_PATH_RE.search(str(p))]
    if bad:
        return {"status": "skip",
                "note": f"equivalence check not run: path(s) with spaces, quotes or ';' can't be passed to yosys: {bad}"}

    script = [
        "read_verilog " + " ".join(golden_files),
        f"prep -top {top_module}",
        "design -stash gold",
        f"read_verilog {gate_file}",
        f"prep -top {top_module}",
        "design -stash gate",
        # `-copy-from <stash> -as <new> <MODULE>`: the last argument selects a
        # module inside the stash, and both stashes hold `top_module` — there
        # is no module named "gold"/"gate", which made this check fail on
        # every design, equivalent or not.
        f"design -copy-from gold -as gold_top {top_module}",
        f"design -copy-from gate -as gate_top {top_module}",
        "equiv_make gold_top gate_top equiv",
        "hierarchy -top equiv",
        # -seq/equiv_induct: without them every register output stays an
        # unproven $equiv cell, so any sequential design "fails".
        "equiv_simple -seq 5",
        "equiv_induct -seq 5",
        "equiv_status -assert",
    ]
    cmd = ["yosys", "-q", "-p", "; ".join(script)]
    from src.platform_engines.sandbox import SandboxUnavailable, untrusted_env, wrap_argv

    # yosys parses user RTL (`include can name any path) and its errors come
    # back in the note: run it confined to the run dir, with a scrubbed env.
    try:
        run_dir = os.path.commonpath([os.path.abspath(p) for p in list(golden_files) + [gate_file]])
    except ValueError:
        run_dir = os.path.dirname(os.path.abspath(gate_file))
    if not os.path.isdir(run_dir):
        run_dir = os.path.dirname(run_dir)
    try:
        argv = wrap_argv(cmd, run_dir)
    except SandboxUnavailable as exc:
        return {"status": "skip", "note": f"equivalence check not run: {exc}"}
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_sec,
                              stdin=subprocess.DEVNULL, env=untrusted_env(run_dir))
    except subprocess.TimeoutExpired:
        return {"status": "fail", "note": "equivalence timed out"}
    except Exception as exc:
        return {"status": "fail", "note": f"equivalence execution error: {exc}"}

    if proc.returncode == 0:
        return {"status": "pass", "note": "yosys equivalence passed"}
    out = proc.stderr or proc.stdout or ""
    missing = _EQUIV_MISSING_CELL_RE.search(out)
    if missing and _golden_references(golden_files, missing.group(1)):
        # The RTL itself instantiates a module that wasn't handed in: an input
        # error, not an unmodellable PDK cell, so it stays a failure.
        return {
            "status": "fail",
            "note": (
                f"yosys equivalence failed: the RTL instantiates module "
                f"'{missing.group(1)}', which is not in the files checked"
            ),
        }
    if missing:
        # A PDK gate netlist instantiates standard cells yosys has no
        # functional model for here. That is not a verdict on the design, and
        # reporting it as "fail" told the agent its synthesis was wrong.
        return {
            "status": "skip",
            "note": (
                f"equivalence not checked: the gate netlist uses standard cell "
                f"'{missing.group(1)}', which this yosys check cannot model. ORFS's "
                "own LEC step (LEC_CHECK, on by default on self-host) checks the "
                "gate-level netlist."
            ),
        }
    return {"status": "fail", "note": f"yosys equivalence failed: {out[-400:]}"}


_EQUIV_MISSING_CELL_RE = re.compile(r"Module `\\?([^']+)' referenced in module .* is not part of the design")


def _golden_references(golden_files: List[str], module: str) -> bool:
    """True when the golden RTL names ``module``: the missing module is then
    the RTL's own (a file left out), not a standard cell from the netlist."""
    pattern = re.compile(r"(?<![\w$])" + re.escape(module) + r"(?![\w$])")
    for path in golden_files:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as fh:
                if pattern.search(fh.read()):
                    return True
        except OSError:
            continue
    return False


def _restage_pin_constraints(run_dir: str) -> bool:
    """Re-validate the run's staged pin file at the sink; True when present.

    The file was validated at dispatch, but the run dir sits in the
    user-writable workspace and ORFS *sources* it, so it is parsed again and
    rewritten from its tokens right before the flow reads it (the same rule
    overrides follow). A file that no longer parses raises ValueError.
    """
    path = os.path.join(run_dir, pin_constraints.PIN_CONSTRAINTS_FILENAME)
    if not os.path.isfile(path) or os.path.islink(path):
        return False
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    # Limits apply to the commands, not to the provenance header this code
    # added (a file at the dispatch limit must not fail here). A comment line
    # ending in a backslash is still refused by the validator.
    body = "\n".join(
        ln for ln in text.splitlines()
        if not (ln.strip().startswith("#") and not ln.rstrip().endswith("\\"))
    )
    try:
        canonical = pin_constraints.validate_pin_constraints(body)
    except pin_constraints.PinConstraintsError as exc:
        raise ValueError(f"Staged pin constraints no longer validate: {exc}") from exc
    # Keep the dispatch-time provenance line only if it is exactly the shape
    # render_staged_file writes (a stray trailing backslash would continue a
    # Tcl comment onto the first command and silently drop it).
    first = text.splitlines()[0] if text else ""
    header = first if re.match(r"^# Pin constraints staged by Silicon Crew from [A-Za-z0-9_./+\-]+$", first) \
        else "# Pin constraints (re-validated at flow start)"
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + "\n" + canonical)
    return True


def _staged_pin_record(run_dir: str, inherited: Any) -> Optional[Dict[str, Any]]:
    """What a retry records: None when no pin file was staged, else the
    parent's record with staged_sha256 recomputed from the staged commands."""
    path = os.path.join(run_dir, pin_constraints.PIN_CONSTRAINTS_FILENAME)
    if not os.path.isfile(path) or os.path.islink(path):
        return None
    record = dict(inherited) if isinstance(inherited, dict) else {"source": "inherited from parent run"}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            canonical = pin_constraints.validate_pin_constraints(f.read())
        record["staged_sha256"] = pin_constraints.sha256_text(canonical)
        record["commands"] = canonical.count("\n")
    except (OSError, pin_constraints.PinConstraintsError):
        record["staged_sha256"] = None  # the sink will refuse it and fail the run
    return record


def _stage_pin_constraints(run_dir: str, staged_text: str) -> None:
    with open(os.path.join(run_dir, pin_constraints.PIN_CONSTRAINTS_FILENAME), "w", encoding="utf-8") as f:
        f.write(staged_text)


def _load_pin_constraints(workspace: str, value: str) -> Dict[str, Any]:
    """Resolve, read and validate a workspace pin file. Raises ValueError."""
    from src.tools.file_resolver import FileResolutionError, resolve_workspace_file

    try:
        rel = resolve_workspace_file(workspace, str(value), exts=(".tcl",))
    except FileResolutionError as exc:
        raise ValueError(f"pin_constraints_file: {exc}") from exc
    if not rel.lower().endswith(".tcl"):
        raise ValueError(f"pin_constraints_file '{rel}' must be a .tcl file.")
    path = os.path.join(workspace, rel)
    if os.path.getsize(path) > pin_constraints.MAX_BYTES:
        raise ValueError(
            f"pin_constraints_file '{rel}' is larger than {pin_constraints.MAX_BYTES // 1024} KB."
        )
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    try:
        canonical = pin_constraints.validate_pin_constraints(text)
    except pin_constraints.PinConstraintsError as exc:
        raise ValueError(f"pin_constraints_file '{rel}': {exc}") from exc
    return {
        "source": rel,
        # sha256 of the workspace file as read; staged_sha256 of the commands
        # the run sources (comments dropped, re-rendered).
        "sha256": pin_constraints.sha256_text(text),
        "staged_sha256": pin_constraints.sha256_text(canonical),
        "commands": canonical.count("\n"),
        "staged_text": pin_constraints.render_staged_file(canonical, rel),
    }


def _run_orfs(
    run_dir: str,
    top_module: str,
    platform: str,
    input_files: List[str],
    clock_period_ns: float,
    utilization: int,
    aspect_ratio: float,
    core_margin: float,
    timeout: int,
    orfs_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    results_dir = _ensure_dir(os.path.join(run_dir, "orfs_results"))
    logs_dir = _ensure_dir(os.path.join(run_dir, "orfs_logs"))
    reports_dir = _ensure_dir(os.path.join(run_dir, "orfs_reports"))

    # One config writer for every flow entry point (full run, bounded first
    # run, PD retry), so a first run takes ORFS overrides exactly as a retry
    # does — same validation, same sink re-check, same LEC-last ordering.
    _write_orfs_config(
        run_dir=run_dir,
        top_module=top_module,
        platform=platform,
        input_files=input_files,
        utilization=utilization,
        aspect_ratio=aspect_ratio,
        core_margin=core_margin,
        orfs_overrides=orfs_overrides,
    )

    volumes = [
        f"{results_dir}:/OpenROAD-flow-scripts/flow/results",
        f"{logs_dir}:/OpenROAD-flow-scripts/flow/logs",
        f"{reports_dir}:/OpenROAD-flow-scripts/flow/reports",
    ]

    return _run_orfs_via_runner(
        run_dir=run_dir,
        command="make -B DESIGN_CONFIG=/workspace/config.mk",
        volumes=volumes,
        timeout=timeout,
    )


# gf180's stock power grid breaks its own metal spacing rule: it cuts each
# strap-to-rail via stack into 0.52 um Metal3 pads every 0.56 um (one track),
# 0.04 um apart where the rule is 0.28 (M3.2a). Two tracks is the closest pitch
# that is legal. This reads the platform's own file and changes only that
# number, so it does nothing once ORFS ships a fixed one.
GF180_PDN_FILENAME = "gf180_pdn.tcl"
_GF180_PDN_TCL = """\
# Written by Silicon Crew: the stock gf180 power grid, with Metal3 via pads two
# tracks apart instead of one (0.04 um gaps break the 0.28 um rule, M3.2a).
set sc_file [open $::env(PLATFORM_DIR)/openROAD/pdn/pdn_grid_strategy_$::env(TRACK_OPTION)_6M.cfg]
set sc_grid [read $sc_file]
close $sc_file
eval [string map {"-split_cuts {Metal3 0.56}" "-split_cuts {Metal3 1.12}"} $sc_grid]
"""


def _write_orfs_config(
    run_dir: str,
    top_module: str,
    platform: str,
    input_files: List[str],
    utilization: int,
    aspect_ratio: float,
    core_margin: float,
    orfs_overrides: Optional[Dict[str, Any]] = None,
) -> str:
    rel_files = [f"/workspace/inputs/{os.path.basename(x)}" for x in input_files]
    # Sink check: top_module/platform also come from a parent run's
    # run_meta.json on retry, which sits in the user-writable workspace.
    _check_flow_tokens(top_module, platform, rel_files)
    config_mk = os.path.join(run_dir, "config.mk")
    lines = [
        f"export DESIGN_NAME = {top_module}",
        f"export PLATFORM = {platform}",
        f"export VERILOG_FILES = {' '.join(rel_files)}",
        "export SDC_FILE = /workspace/constraints.sdc",
        f"export CORE_UTILIZATION = {utilization}",
        f"export CORE_ASPECT_RATIO = {aspect_ratio}",
        f"export CORE_MARGIN = {core_margin}",
        # Determinism: pin NUM_CORES (see _run_orfs). Overrides below may still
        # set a different value explicitly if a retry intentionally varies it.
        f"export NUM_CORES = {_pinned_num_cores()}",
    ]
    if _has_staged_includes(run_dir):
        # Headers pulled in by `include (see _stage_included_files) live in
        # their own dir so they are never compiled as VERILOG_FILES.
        lines.append(f"export VERILOG_INCLUDE_DIRS = /workspace/{INCLUDES_DIRNAME}")
    for key, value in (orfs_overrides or {}).items():
        # Re-checked at the sink: overrides also arrive from a parent run's
        # run_meta.json (retry), which lives in the user-writable workspace.
        _check_orfs_override(str(key), value)
        lines.append(f"export {key} = {value}")
    if platform == "gf180":
        with open(os.path.join(run_dir, GF180_PDN_FILENAME), "w", encoding="utf-8") as f:
            f.write(_GF180_PDN_TCL)
        lines.append(f"export PDN_TCL = /workspace/{GF180_PDN_FILENAME}")
    if _restage_pin_constraints(run_dir):
        # After the overrides, which can never name IO_CONSTRAINTS anyway.
        lines.append(f"export IO_CONSTRAINTS = {pin_constraints.PIN_CONSTRAINTS_CONTAINER_PATH}")
    # Append LEC disable LAST on hosted so the crash workaround can't be
    # re-enabled by an override (see _lec_check_export). Self-host: no-op.
    lec = _lec_check_export()
    if lec:
        lines.append(lec)
    with open(config_mk, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return config_mk


def _run_orfs_targets(
    run_dir: str,
    top_module: str,
    platform: str,
    input_files: List[str],
    utilization: int,
    aspect_ratio: float,
    core_margin: float,
    targets: List[str],
    timeout: int,
    orfs_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    results_dir = _ensure_dir(os.path.join(run_dir, "orfs_results"))
    logs_dir = _ensure_dir(os.path.join(run_dir, "orfs_logs"))
    reports_dir = _ensure_dir(os.path.join(run_dir, "orfs_reports"))

    _write_orfs_config(
        run_dir=run_dir,
        top_module=top_module,
        platform=platform,
        input_files=input_files,
        utilization=utilization,
        aspect_ratio=aspect_ratio,
        core_margin=core_margin,
        orfs_overrides=orfs_overrides,
    )

    volumes = [
        f"{results_dir}:/OpenROAD-flow-scripts/flow/results",
        f"{logs_dir}:/OpenROAD-flow-scripts/flow/logs",
        f"{reports_dir}:/OpenROAD-flow-scripts/flow/reports",
    ]
    target_cmds = [f"make DESIGN_CONFIG=/workspace/config.mk {target}" for target in targets]
    return _run_orfs_via_runner(
        run_dir=run_dir,
        command="set -e; " + "; ".join(target_cmds),
        volumes=volumes,
        timeout=timeout,
    )


def _stage_range(start_stage: str, max_stage: str) -> List[str]:
    start_idx = PD_RETRYABLE_STAGES.index(start_stage)
    end_idx = PD_RETRYABLE_STAGES.index(max_stage)
    return PD_RETRYABLE_STAGES[start_idx : end_idx + 1]


def _first_run_targets(max_stage: str) -> List[str]:
    """ORFS make target(s) for a first run bounded at ``max_stage`` (< finish).

    A first run has an EMPTY run dir, so it drives ORFS by the single
    dependency-tracked phony target for the bound (``make cts`` builds
    synth->floorplan->place->cts through make's own dependency graph). This
    replaces the old hand-built ``do-*`` chain, whose lead target ``do-synth``
    does not exist in the current image (the yosys steps were renamed) — the
    bug that made every hosted synth-only run fail with "No rule to make target
    'do-synth'". The unbounded first run keeps the full-flow ``make -B`` command
    in _run_orfs, unchanged.
    """
    # constraints is handled before ORFS ever runs; finish uses _run_orfs. The
    # phony name equals the stage name for every ORFS stage (verified against
    # KNOWN_IMAGE_TARGETS), so the fallback is a safe identity.
    return [FIRST_RUN_STAGE_TARGETS.get(max_stage, max_stage)]


def _parse_orfs_overrides(orfs_overrides_json: Optional[str]) -> Dict[str, Any]:
    raw = (orfs_overrides_json or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception as exc:
        raise ValueError(f"Invalid orfs_overrides_json: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("orfs_overrides_json must decode to a JSON object.")

    normalized: Dict[str, Any] = {}
    for raw_key, value in parsed.items():
        key = str(raw_key)
        _check_orfs_override(key, value)
        normalized[key] = value
    return normalized


def _copy_retry_inputs(parent_run_dir: str, child_run_dir: str, parent_meta: Optional[Dict[str, Any]] = None) -> tuple[List[str], Optional[str]]:
    parent_inputs = os.path.join(parent_run_dir, "inputs")
    child_inputs = _ensure_dir(os.path.join(child_run_dir, "inputs"))
    copied_inputs: List[str] = []
    if os.path.exists(parent_inputs):
        for name in os.listdir(parent_inputs):
            src = os.path.join(parent_inputs, name)
            if os.path.isfile(src):
                dst = os.path.join(child_inputs, name)
                shutil.copy2(src, dst)
                copied_inputs.append(dst)

    parent_includes = os.path.join(parent_run_dir, INCLUDES_DIRNAME)
    if os.path.isdir(parent_includes):
        child_includes = os.path.join(child_run_dir, INCLUDES_DIRNAME)
        if not os.path.exists(child_includes):
            shutil.copytree(parent_includes, child_includes)

    copied_spec = None
    parent_spec = os.path.join(parent_run_dir, "spec")
    child_spec = _ensure_dir(os.path.join(child_run_dir, "spec"))
    if os.path.exists(parent_spec):
        for name in os.listdir(parent_spec):
            src = os.path.join(parent_spec, name)
            if os.path.isfile(src):
                dst = os.path.join(child_spec, name)
                shutil.copy2(src, dst)
                if copied_spec is None:
                    copied_spec = dst

    # Older/full-flow runs may store the active spec at the run root instead of run_dir/spec/.
    if copied_spec is None:
        spec_name = None
        if parent_meta:
            spec_name = parent_meta.get("spec_file")
        candidate_specs = []
        if spec_name:
            candidate_specs.append(os.path.join(parent_run_dir, spec_name))
        candidate_specs.extend(
            os.path.join(parent_run_dir, name)
            for name in os.listdir(parent_run_dir)
            if name.endswith("_spec.yaml")
        )
        seen = set()
        for src in candidate_specs:
            if src in seen:
                continue
            seen.add(src)
            if os.path.isfile(src):
                dst = os.path.join(child_spec, os.path.basename(src))
                shutil.copy2(src, dst)
                copied_spec = dst
                break
    return copied_inputs, copied_spec


def _copy_retry_constraints(parent_run_dir: str, child_run_dir: str) -> None:
    parent_constraints = os.path.join(parent_run_dir, "constraints.sdc")
    if os.path.exists(parent_constraints):
        shutil.copy2(parent_constraints, os.path.join(child_run_dir, "constraints.sdc"))
    # The parent's staged pin file travels with it: a retry from floorplan
    # re-sources it, and later stages keep the pins the parent placed. It is
    # re-validated at the sink like everything else read from a parent.
    parent_pins = os.path.join(parent_run_dir, pin_constraints.PIN_CONSTRAINTS_FILENAME)
    if os.path.isfile(parent_pins) and not os.path.islink(parent_pins):
        shutil.copyfile(parent_pins, os.path.join(child_run_dir, pin_constraints.PIN_CONSTRAINTS_FILENAME))


def _validate_retry_prerequisites(parent_run_dir: str, start_stage: str) -> Dict[str, str]:
    found: Dict[str, str] = {}
    missing: List[str] = []

    for filename, artifact_key in PD_PREREQ_FILES[start_stage]:
        src = _find_artifact_file(parent_run_dir, "orfs_results", filename)
        if not src:
            missing.append(filename)
            continue
        found[artifact_key] = src

    if missing:
        raise FileNotFoundError(
            f"Missing prerequisite artifacts for retry stage '{start_stage}': {', '.join(missing)}"
        )
    return found


def _first_incomplete_stage(run_dir: str, stages: List[str]) -> str:
    """Where a failed retry stopped: the first stage in its range without a
    completion marker, else the last one (it failed after writing its marker,
    e.g. in finish's report/equivalence step). Reporting the start stage instead
    sent the agent to tune placement for a failure in the final report."""
    for stage in stages:
        if not _find_stage_completion_marker(run_dir, stage):
            return stage
    return stages[-1]


def _copy_retry_prerequisites(parent_run_dir: str, child_run_dir: str, start_stage: str) -> Dict[str, str]:
    parent_results = os.path.join(parent_run_dir, "orfs_results")
    child_results = _ensure_dir(os.path.join(child_run_dir, "orfs_results"))
    copied: Dict[str, str] = {}

    for artifact_key, src in _validate_retry_prerequisites(parent_run_dir, start_stage).items():
        rel = os.path.relpath(src, parent_results)
        dst = os.path.join(child_results, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        copied[artifact_key] = dst

    for filename in PD_CARRY_FORWARD_FILES:
        src = _find_artifact_file(parent_run_dir, "orfs_results", filename)
        if not src:
            continue
        dst = os.path.join(child_results, os.path.relpath(src, parent_results))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        copied[filename] = dst

    return copied


def _retry_pd_worker(workspace: str, run_dir: str, args: Dict[str, Any]) -> Dict[str, Any]:
    start = time.time()
    if _cancel_requested(run_dir):
        return _mark_cancelled(workspace, run_dir, args["run_id"], _read_run_meta(run_dir))
    parent_run_id = args["source_run_id"]
    parent_run_dir = get_run_dir(workspace, parent_run_id)
    if not parent_run_dir:
        return {
            "run_id": args["run_id"],
            "status": "failed",
            "current_stage": args["start_stage"],
            "check_notes": f"Source run '{parent_run_id}' not found.",
        }

    parent_meta = _read_run_meta(parent_run_dir)
    copied_inputs, copied_spec = _copy_retry_inputs(parent_run_dir, run_dir, parent_meta=parent_meta)
    _copy_retry_constraints(parent_run_dir, run_dir)
    copied_prereqs = _copy_retry_prerequisites(parent_run_dir, run_dir, args["start_stage"])
    # Retries start at floorplan or later and reuse the parent's synthesized
    # netlist, so its synth report (area, cells) is this run's too.
    parent_stat = _find_report_file(parent_run_dir, "synth_stat.txt")
    if parent_stat:
        rel = os.path.relpath(parent_stat, os.path.join(parent_run_dir, "orfs_reports"))
        stat_dst = os.path.join(run_dir, "orfs_reports", rel)
        os.makedirs(os.path.dirname(stat_dst), exist_ok=True)
        shutil.copy2(parent_stat, stat_dst)

    auto_checks = GuardrailSummary(
        constraints=parent_meta.get("auto_checks", {}).get("constraints", "pass"),
        signoff="skip",
        equiv="skip",
    )
    stages = _init_stage_metadata()
    for stage in PD_STAGE_SEQUENCE:
        if stage == "constraints":
            stages[stage]["status"] = "completed"
        elif stage in PD_RETRYABLE_STAGES and PD_RETRYABLE_STAGES.index(stage) < PD_RETRYABLE_STAGES.index(args["start_stage"]):
            stages[stage]["status"] = "completed"

    run_meta: Dict[str, Any] = {
        "run_id": args["run_id"],
        **_dispatch_fields(run_dir),
        "created_at": _now_iso(),
        "status": "running",
        "mode": "pd_retry",
        "parent_run_id": parent_run_id,
        "source_run_id": parent_run_id,
        "retry_start_stage": args["start_stage"],
        "retry_max_stage": args["max_stage"],
        "orfs_overrides": args["orfs_overrides"],
        "current_stage": args["start_stage"],
        "platform": args["platform"],
        "top_module": args["top_module"],
        "input_files": [os.path.basename(x) for x in copied_inputs],
        "spec_file": os.path.basename(copied_spec) if copied_spec else None,
        # A retry re-runs physical design on the parent's netlist: its sources
        # are the parent's sources.
        **({"input_snapshot": parent_meta["input_snapshot"]} if "input_snapshot" in parent_meta else {}),
        "requested_clock_period_ns": parent_meta.get("requested_clock_period_ns"),
        "effective_clock_period_ns": parent_meta.get("effective_clock_period_ns"),
        "clock_period_ns": parent_meta.get("clock_period_ns"),
        "clock_source": parent_meta.get("clock_source"),
        "constraints_note": parent_meta.get("constraints_note"),
        # A retry reuses the parent's constraints.sdc verbatim, so it inherits
        # the parent's SDC time unit (legacy parent -> no marker, by design).
        "sdc_time_unit": parent_meta.get("sdc_time_unit"),
        "constraints_mode": parent_meta.get("constraints_mode", "auto"),
        # The SDC (I/O delays included) and staged headers are the parent's.
        "io_delay_pct": parent_meta.get("io_delay_pct") or 0,
        # Recorded from the file actually staged, not just the parent's claim.
        "pin_constraints": _staged_pin_record(run_dir, parent_meta.get("pin_constraints")),
        "staged_includes": parent_meta.get("staged_includes") or [],
        "utilization": args["utilization"],
        "aspect_ratio": args["aspect_ratio"],
        "core_margin": args["core_margin"],
        "pd_parameters": {
            "utilization": args["utilization"],
            "aspect_ratio": args["aspect_ratio"],
            "core_margin": args["core_margin"],
        },
        "auto_checks": asdict(auto_checks),
        "check_notes": f"Retrying from stage '{args['start_stage']}' through '{args['max_stage']}'.",
        "stages": stages,
        "retry_prerequisites": copied_prereqs,
        "provenance": collect_provenance(
            pdk=args["platform"], num_cores=_pinned_num_cores()
        ).as_dict(),
    }
    run_meta["stages"][args["start_stage"]]["status"] = "running"
    _persist_run_meta_durable(run_dir, run_meta)

    targets = [PD_STAGE_TARGETS[stage] for stage in _stage_range(args["start_stage"], args["max_stage"])]
    docker_result = _run_orfs_targets(
        run_dir=run_dir,
        top_module=args["top_module"],
        platform=args["platform"],
        input_files=copied_inputs,
        utilization=args["utilization"],
        aspect_ratio=args["aspect_ratio"],
        core_margin=args["core_margin"],
        targets=targets,
        timeout=args["timeout"],
        orfs_overrides=args["orfs_overrides"],
    )

    run_meta["docker_command"] = docker_result.get("command")
    run_meta["docker_success"] = docker_result.get("success", False)
    run_meta["docker_stdout_tail"] = (docker_result.get("stdout") or "")[-1200:]
    run_meta["docker_stderr_tail"] = (docker_result.get("stderr") or "")[-1200:]
    if _cancel_requested(run_dir) and not docker_result.get("success"):
        return _mark_cancelled(workspace, run_dir, args["run_id"], run_meta)

    signoff = _signoff_guardrail(run_dir, args["top_module"], docker_result)
    auto_checks.signoff = signoff["status"]
    run_meta["auto_checks"] = asdict(auto_checks)
    retry_netlist = _find_netlist(run_dir, args["top_module"])
    run_meta["netlist_path"] = retry_netlist
    _attach_sim_contract(run_meta, workspace, retry_netlist, args.get("platform"), args["top_module"])
    # Same shared finalization parser as the full-flow worker (see _job_worker).
    run_meta["summary_metrics"] = _compute_summary_metrics(run_dir, run_meta)
    # ...and the same timing term (B3): a retry that reaches finish has exactly
    # the same timing evidence on disk as a first run.
    retry_timing = _timing_guardrail(run_dir, run_meta)
    auto_checks.timing = retry_timing["status"]
    run_meta["auto_checks"] = asdict(auto_checks)
    # Mirror the primary worker's gate (sc#75). Terminal status came from
    # signoff alone, so a retry of a run whose constraints never validated
    # still reported "PD retry completed". equiv is STRUCTURALLY out of scope
    # here — _retry_pd_worker builds equiv="skip" and no path in a retry ever
    # assigns it (the check runs on the finish-stage netlist of a first run), so
    # it is neither gated on nor blamed.
    # ``constraints`` is three-valued and INHERITED here: a parent adopted by
    # _finalize_completed legitimately carries "skip" (its worker died before
    # the check ran — not "the check failed"). Gate on an explicit failure, the
    # same idiom the full-flow worker uses for equiv, or a retry that produced
    # its GDS, passed signoff and MET timing gets declared failed.
    final_ok = auto_checks.signoff == "pass" and auto_checks.constraints != "fail"
    run_meta["status"] = "completed" if final_ok else "failed"
    retry_completed_note = (
        signoff["note"]
        if signoff["note"].startswith("ORFS command returned nonzero")
        else "PD retry completed"
    )
    check_notes = signoff["note"] if auto_checks.signoff != "pass" else retry_completed_note
    if auto_checks.signoff == "pass" and not final_ok:
        check_notes += " | run failed on: constraints (inherited from the source run)"
    if retry_timing["note"]:
        check_notes += f" | {retry_timing['note']}"
    # The retry reuses the parent's constraints.sdc verbatim, so an unverified
    # default clock is an INHERITED fact: every timing number above is only as
    # real as that guessed port, and the rollup must say so here too.
    run_meta["check_notes"] = _carry_unverified_clock_note(run_meta, check_notes)
    run_meta["next_action"] = (
        "Inspect stage summaries and continue tuning." if run_meta["status"] == "completed"
        else "Inspect retry stage logs and adjust parameters."
    )
    run_meta["finished_at"] = _now_iso()
    run_meta["elapsed_sec"] = round(time.time() - start, 2)
    run_meta["current_stage"] = (
        args["max_stage"] if run_meta["status"] == "completed"
        else _first_incomplete_stage(run_dir, _stage_range(args["start_stage"], args["max_stage"]))
    )
    run_meta = _refresh_stage_metadata(run_dir, run_meta, terminal_status=run_meta["status"])

    _persist_run_meta_durable(run_dir, run_meta)
    _append_index(workspace, args["run_id"], run_meta["status"])
    return run_meta


# OpenROAD tools print "[ERROR PDN-0185] ..."; yosys prints "ERROR: ...".
_ORFS_ERROR_LINE = re.compile(r"^\s*(\[ERROR [A-Z0-9]+-\d+\].*|ERROR: .*)$")


def _first_orfs_error(run_dir: str) -> Optional[Dict[str, str]]:
    """The first error line ORFS logged, in stage order, and the log it came from.

    ORFS stage logs are numbered (1_2_yosys.log ... 2_4_floorplan_pdn.log), so
    a lexical sort is stage order and the first hit is the cause, not a
    downstream symptom like "6_finish.rpt not found"."""
    logs = sorted(glob.glob(os.path.join(run_dir, "orfs_logs", "**", "*.log"), recursive=True),
                  key=os.path.basename)
    for path in logs:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = _ORFS_ERROR_LINE.match(line)
                    if m:
                        return {"log": os.path.basename(path), "line": m.group(1).strip()[:300]}
        except OSError:
            continue
    return None


def _last_error_line(stderr: str) -> str:
    """The last non-blank stderr line, trimmed (that is where docker says why)."""
    for raw in reversed(stderr.splitlines()):
        line = raw.strip()
        if line:
            return line[:300]
    return ""


def _signoff_guardrail(run_dir: str, top_module: str, docker_result: Dict[str, Any]) -> Dict[str, str]:
    artifacts = _collect_artifacts(run_dir)
    if artifacts["reports"] == 0:
        # A run that died before writing any report (RTL read, early yosys)
        # still logged why; say that rather than only what is missing.
        first = _first_orfs_error(run_dir) if not docker_result.get("success") else None
        if first:
            return {"status": "fail", "note": f"ORFS failed in {first['log']}: {first['line']}"}
        # ORFS never ran at all (Docker down, image missing): the only honest
        # reason is the runner's own error. "No ORFS reports found" alone read
        # as a design failure while run_meta held the real cause.
        if not docker_result.get("success"):
            line = _last_error_line(docker_result.get("stderr") or "")
            if line:
                return {"status": "fail", "note": f"ORFS did not run: {line}"}
        return {"status": "fail", "note": "No ORFS reports found"}

    recovered = False
    if not docker_result.get("success"):
        recovery = _orfs_final_artifacts_are_clean(run_dir, top_module)
        if recovery["status"] != "pass":
            first = _first_orfs_error(run_dir)
            if first:
                return {"status": "fail",
                        "note": f"ORFS failed in {first['log']}: {first['line']}"}
            return {"status": "fail", "note": f"ORFS command failed; {recovery['note']}"}
        recovered = True

    log_tail = "\n".join(_collect_log_tail(run_dir, max_lines=120)).lower()
    fatal_patterns = ["error:", "fatal", "failed"]
    if any(p in log_tail for p in fatal_patterns):
        return {"status": "fail", "note": "Fatal pattern detected in synthesis logs"}

    if artifacts["netlists"] == 0:
        return {"status": "fail", "note": "No netlist artifact found"}

    # A zero exit does not mean the router finished clean, so its report is
    # read here too, not only when recovering from a nonzero exit.
    route_drc = _route_drc_guardrail(run_dir)
    if route_drc["status"] == "fail":
        return route_drc

    if recovered:
        return {"status": "pass", "note": "ORFS command returned nonzero, but final artifacts and reports are clean"}

    return {"status": "pass", "note": "Signoff artifact/log checks passed"}


def _timing_guardrail(run_dir: str, run_meta: Dict[str, Any]) -> Dict[str, str]:
    """Did this run's design actually close timing? (sc#64)

    Reads the ONE authoritative artifact (6_finish.rpt) so every finalization
    path — full flow, partial flow, PD retry, and the adoption path in
    _finalize_completed — gets the same verdict from the same evidence:

    * ``fail``  — real worst slack < 0, or setup/hold violations were counted;
    * ``pass``  — real worst slack >= 0 and both counts are 0;
    * ``skip``  — no slack data (partial flow, or a report with no constrained
      paths). ORFS's clamped ``wns max 0.00`` is NOT slack data: it is exactly
      what "positive slack" looks like after clamping, so it can never prove
      timing met. A NEGATIVE wns is unclamped and does count.

    ``note`` names the failing MODE, or the margin when timing was met; it is
    empty when the check is skipped, so callers can tell "not evaluated" apart
    from "evaluated and fine".
    """
    finish_path = _find_report_file(run_dir, "6_finish.rpt")
    if not finish_path:
        return {"status": "skip", "note": ""}
    data = _parse_finish_report(finish_path)
    unconstrained = bool(data.get("timing_unconstrained"))

    slack = None
    if not unconstrained:
        slack = _normalize_report_time_ns(data.get("worst_slack_ns"), run_meta)
        if slack is None:
            wns = _normalize_report_time_ns(data.get("wns_ns"), run_meta)
            if wns is not None and wns < 0:
                slack = wns
    violations = data.get("violations") or {}
    setup_count = violations.get("setup") or 0
    hold_count = violations.get("hold") or 0

    # Violation counts are checked BEFORE any skip: ORFS counted them, so they
    # are evidence in their own right — an "unconstrained" or slack-less report
    # that nonetheless reports violations must never be summarized as "no
    # timing data".
    reasons: List[str] = []
    if slack is not None and slack < 0:
        reasons.append(f"setup slack {slack:.2f} ns")
    if setup_count > 0:
        reasons.append(f"{setup_count} setup violations")
    if hold_count > 0:
        reasons.append(f"{hold_count} hold violations")
    if reasons:
        return {"status": "fail", "note": f"timing NOT met: {', '.join(reasons)}"}
    if unconstrained:
        return {
            "status": "skip",
            "note": "timing not evaluated: the design has no constrained timing paths",
        }
    if slack is not None:
        return {"status": "pass", "note": f"timing met (worst slack {slack:+.2f} ns)"}
    return {"status": "skip", "note": ""}


def _persist_run_meta(run_dir: str, meta: Dict[str, Any]) -> None:
    _write_json(os.path.join(run_dir, RUN_META_FILENAME), meta)


# ---------------------------------------------------------------------------
# Hosted durability (Wave 9, Item 4): deterministic run handle + durable
# run_meta pushes + orphan-output adoption. All best-effort, no-ops locally.
# ---------------------------------------------------------------------------

# Test/wiring override for the durable run store. None → derive from settings
# (cloud mode builds the shared "orfs-runs" store; local mode has no store).
_DURABLE_RUN_STORE: Any = None


def set_durable_run_store(store: Any) -> None:
    """Override the durable run store (tests / explicit wiring). None resets
    to settings-derived behavior."""
    global _DURABLE_RUN_STORE
    _DURABLE_RUN_STORE = store


def _durable_run_store() -> Any:
    """The object store holding staged runs, or None outside cloud mode."""
    if _DURABLE_RUN_STORE is not None:
        return _DURABLE_RUN_STORE
    try:
        from src.platform_engines.settings import get_settings

        settings = get_settings()
        if not (settings.is_cloud_orfs or settings.is_cloud_workspace):
            return None
        from src.platform_engines.workspace_provider import build_run_store

        return build_run_store(settings)
    except Exception:
        return None


def _compute_run_handle(run_dir: str) -> str:
    """Deterministic object-storage handle for a run: ``<session_id>/<run_id>``.

    The run store's ``orfs-runs`` prefix supplies the outer path segment (the
    Cloud Run Job entrypoint hardcodes ``gs://<bucket>/orfs-runs/<handle>``),
    so the full object prefix is ``orfs-runs/<session_id>/<run_id>`` — Item
    4's contract. Reconstructable by ANY instance from the current session
    context + the run dir basename alone; nothing is persisted in run_meta.
    Empty string when no session context is bound (the cloud runner then
    falls back to minting a unique key).
    """
    try:
        from src.utils.session_context import get_current_session

        ctx = get_current_session()
        session_id = ctx.session_id if ctx else None
    except Exception:
        session_id = None
    if not session_id:
        return ""
    return f"{session_id}/{os.path.basename(run_dir.rstrip('/'))}"


def _push_durable_run_meta(run_dir: str, meta: Dict[str, Any]) -> None:
    """Best-effort durable copy of run_meta.json (+ a bounded log tail) to the
    run's object-storage prefix (``<handle>/meta/…``), cloud mode only.

    This is the hosted liveness/adoption signal: any instance reading the run
    later can see the last persisted milestone even if this instance's scratch
    is gone. Round-2 amendment #1: reconciler tombstone writes ALSO go through
    here so terminal truth never depends on the mutates-tarball sync. Never
    raises; single small-object puts.
    """
    try:
        store = _durable_run_store()
        if store is None:
            return
        put_file = getattr(store, "put_file", None)
        if not callable(put_file):
            return
        handle = _compute_run_handle(run_dir)
        if not handle:
            return
        meta_path = os.path.join(run_dir, RUN_META_FILENAME)
        if os.path.exists(meta_path):
            put_file(f"{handle}/meta/{RUN_META_FILENAME}", meta_path)
        tail = _collect_log_tail(run_dir, max_lines=80)
        if tail:
            import tempfile

            fd, tmp_name = tempfile.mkstemp(suffix=".log", text=True)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                    tf.write("\n".join(tail) + "\n")
                put_file(f"{handle}/meta/log_tail.txt", tmp_name)
            finally:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
    except Exception:
        pass


def _pull_durable_run_meta(run_dir: str) -> Optional[Dict[str, Any]]:
    """Best-effort read-back of the durable run_meta copy pushed by
    _push_durable_run_meta (``<handle>/meta/run_meta.json``), cloud mode only.

    C2: the durable meta was write-only — an instance that never dispatched
    the run (or lost its scratch) could not see the announcing instance's
    terminal milestone. Mirrors put_file's key scheme exactly. Returns the
    parsed dict, or None (no store / no handle / object absent / parse error).
    """
    try:
        store = _durable_run_store()
        if store is None:
            return None
        get_file = getattr(store, "get_file", None)
        if not callable(get_file):
            return None
        handle = _compute_run_handle(run_dir)
        if not handle:
            return None
        import tempfile

        fd, tmp_name = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            if not get_file(f"{handle}/meta/{RUN_META_FILENAME}", tmp_name):
                return None
            with open(tmp_name, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) and data else None
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except Exception:
        return None


# Monotonic run-status ordering. The durable meta is the cross-instance truth
# (invariant #9); a reader must move a run only FORWARD along this order, never
# backward (a stale local "queued" must not shadow a durable "running", and no
# read ever regresses "running" back to "queued"). queued < running < terminal.
_RUN_STATUS_RANK = {"queued": 0, "running": 1, "completed": 2, "failed": 2}


def _status_rank(status: Optional[str]) -> int:
    return _RUN_STATUS_RANK.get((status or "").strip().lower(), 0)


def _maybe_adopt_remote_run_meta(
    run_dir: str, meta: Dict[str, Any], workspace: Optional[str], run_id: str
) -> Dict[str, Any]:
    """C2 precedence rule: adopt the durable remote meta whenever it is strictly
    MORE ADVANCED than the local one (missing/queued < running < terminal).

    The durable copy is the cross-instance truth (invariant #9). The old rule
    adopted ONLY a terminal remote, so a reader on another instance whose local
    scratch held the dispatch-time "queued" snapshot kept serving "queued" long
    after the dispatching instance pushed a "running" milestone — status
    regressed backward AND the dead run was then handed the queued double-grace
    in the ceiling check, so it read as alive for ~2x its timeout (invariant #5
    violated). Adopting the fresher "running" meta gives the reconciler the real
    created_at + status, so a past-ceiling run is declared failed on this read.

    A TERMINAL adoption is a terminal-transition write: persist it locally and
    announce the completion (the announcing instance's own event may have died
    with its scratch; the O_EXCL marker dedupes locally and the deterministic
    tool_call_id "completion:<run_id>" dedupes cross-instance at read time). A
    non-terminal ("running") adoption is handed to the reconciler WITHOUT a local
    write — it persists the terminal verdict itself if the run is past ceiling.
    Callers must have already established there is NO live local future.
    """
    remote = _pull_durable_run_meta(run_dir)
    if not remote:
        return meta
    # Never adopt a remote that is the same or less advanced than local — that is
    # the no-regress guard (and keeps a fresher local milestone authoritative).
    local_rank = _status_rank(meta.get("status")) if meta else -1
    if _status_rank(remote.get("status")) <= local_rank:
        return meta
    if remote.get("status") in _TERMINAL_SYNTH_STATES:
        try:
            _persist_run_meta(run_dir, remote)
        except Exception:
            pass
        _emit_completion_event(workspace, run_dir, run_id, remote)
    return remote


def _persist_run_meta_durable(run_dir: str, meta: Dict[str, Any]) -> None:
    """Milestone persist: local scratch + best-effort durable copy under the
    run's object-storage handle. Workers and the reconciler's terminal writes
    go through this wrapper (readers still never write)."""
    _persist_run_meta(run_dir, meta)
    _push_durable_run_meta(run_dir, meta)


def _try_adopt_cloud_outputs(run_dir: str, meta: Dict[str, Any]) -> bool:
    """Adoption (Item 4): pull ``<handle>/out`` into the run dir if the cloud
    Job uploaded outputs that no worker ever staged out (instance recycled
    between execute and stage_out).

    ``store.exists`` is the explicit presence check — ``get_tree`` silently
    materializes an empty dir for absent blobs, which must NOT count as
    adoption. Idempotent (pure tar-extract), best-effort, no-op in local mode.
    """
    try:
        store = _durable_run_store()
        if store is None:
            return False
        handle = _compute_run_handle(run_dir)
        if not handle:
            return False
        if not store.exists(f"{handle}/out"):
            return False
        from src.platform_engines.workspace_provider import make_run_stager

        _stage_in, stage_out = make_run_stager(store)
        stage_out(run_dir, handle)
        return True
    except Exception:
        return False


PARTIAL_LOGS_DIRNAME = "orfs_logs_partial"


def _partial_logs_dir(run_dir: str) -> str:
    return os.path.join(run_dir, PARTIAL_LOGS_DIRNAME)


def stage_partial_logs_for_read(run_dir: str) -> Optional[float]:
    """Best-effort pull of a live/killed hosted run's partial ORFS logs.

    The Cloud Run Job periodically snapshots its ``logs/`` tree to
    ``<handle>/logs_partial`` (see deploy/orfs_job/entrypoint.sh) so a run is
    inspectable BEFORE — or entirely without — a final ``out.tar.gz``: a job
    killed by the task timeout used to leave zero platform-visible logs. This
    stages that snapshot into ``<run_dir>/orfs_logs_partial`` for the log
    readers.

    Prefers final logs: if the run already has staged-back logs under
    ``orfs_logs`` there is nothing to fall back to, so this is a no-op. Cloud
    mode only (no durable store → None). Returns the age in seconds of the
    freshest partial log line — a staleness hint for honest labeling — or None
    when nothing was staged. Never raises.
    """
    try:
        # Final logs win: never shadow a completed run's real logs with partial.
        if _tail_from_logs_root(os.path.join(run_dir, "orfs_logs"), max_lines=1):
            return None
        store = _durable_run_store()
        if store is None:
            return None
        handle = _compute_run_handle(run_dir)
        if not handle:
            return None
        if not store.exists(f"{handle}/logs_partial"):
            return None
        dest = _partial_logs_dir(run_dir)
        store.get_tree(f"{handle}/logs_partial", dest)
        newest = _latest_file_activity_ts(dest)
        if newest is None:
            return None
        return max(0.0, time.time() - newest)
    except Exception:
        return None


def _append_index(workspace: str, run_id: str, status: str) -> None:
    # One key: run_id. The legacy "jobs" mapping is no longer written (old
    # dirs may still carry it; readers key by run_id and never need it).
    with _INDEX_LOCK:
        index = _load_index(workspace)
        index["runs"] = [x for x in index["runs"] if x.get("run_id") != run_id]
        now = _now_iso()
        index["runs"].append({"run_id": run_id, "status": status, "updated_at": now})
        _save_index(workspace, index)
        with open(_latest_path(workspace), "w", encoding="utf-8") as f:
            f.write(run_id)


def _write_dispatch_meta(run_dir: str, run_id: str, args: Dict[str, Any], timeout_sec: int) -> None:
    """Queued run_meta written synchronously AT DISPATCH, before submit.

    Makes a just-dispatched run visible (and tombstone-able) to any
    out-of-process reader keyed by run_id alone. The worker preserves
    ``dispatched_at``/``timeout_sec`` when it takes over the meta.
    """
    meta: Dict[str, Any] = {
        "run_id": run_id,
        "status": "queued",
        "dispatched_at": _now_iso(),
        "timeout_sec": timeout_sec,
        "backend": _configured_orfs_backend(),
        "top_module": args.get("top_module"),
        "platform": args.get("platform"),
        "max_stage": args.get("max_stage"),
        "current_stage": "constraints",
        "stages": _init_stage_metadata(),
    }
    if args.get("source_run_id"):
        meta["mode"] = "pd_retry"
        meta["source_run_id"] = args["source_run_id"]
        meta["retry_start_stage"] = args.get("start_stage")
        meta["retry_max_stage"] = args.get("max_stage")
    # Dispatch is the first durable milestone: a hosted reader on another
    # instance can see the queued run as soon as it exists at all.
    _persist_run_meta_durable(run_dir, meta)


def _dispatch_fields(run_dir: str) -> Dict[str, Any]:
    """dispatched_at/timeout_sec from the dispatch-time meta — the worker
    rebuilds run_meta from scratch and must carry these forward."""
    existing = _read_run_meta(run_dir)
    return {
        k: existing[k]
        for k in ("dispatched_at", "timeout_sec")
        if existing.get(k) is not None
    }


def _load_stdcell_manifest(platform: str) -> Dict[str, Any]:
    """The manifest of the PDK models a post-synth sim will actually load.

    Read from the install root (``stdcell_root``), the same place
    ``run_simulation`` resolves models from — NOT from a session workspace
    (issue #59). Taking a workspace here was the last caller reaching the PDK
    through a workspace-shaped pointer: the models are install-global, the
    session workspace never held them, so this silently recorded an empty
    provenance set on every run record.
    """
    manifest = os.path.join(stdcell_root(), "_stdcells", platform, "sim", "manifest.json")
    if not os.path.exists(manifest):
        return {}
    try:
        return _read_json(manifest)
    except Exception:
        return {}


def _attach_sim_contract(
    run_meta: Dict[str, Any],
    workspace: str,
    netlist_abs: Optional[str],
    platform: Optional[str],
    top_module: Optional[str],
) -> None:
    """Stamp the post-synth *sim contract* onto the run record.

    Synthesis is the authority on what a post-synth sim needs; this records the
    gate netlist (workspace-relative), platform, top, and stdcell set into
    run_meta so simulation can READ the contract instead of re-discovering state
    (issue #52). Imported locally to avoid an import cycle: sim_contract reads
    ``get_run_dir`` from this module.
    """
    from src.tools.sim_contract import build_sim_contract

    manifest = _load_stdcell_manifest(platform) if platform else {}
    run_meta[SIM_CONTRACT_KEY] = build_sim_contract(
        workspace,
        netlist_abs=netlist_abs,
        platform=platform,
        top=top_module,
        stdcell_manifest_version=(manifest.get("updated_at") if manifest else None),
    )


def _job_worker(workspace: str, run_dir: str, args: Dict[str, Any]) -> Dict[str, Any]:
    start = time.time()
    run_id = args["run_id"]
    top_module = args["top_module"]
    platform = args["platform"]
    max_stage = str(args.get("max_stage") or "finish").strip().lower()
    if max_stage not in PD_STAGE_SEQUENCE:
        max_stage = "finish"
    if _cancel_requested(run_dir):
        return _mark_cancelled(workspace, run_dir, run_id, _read_run_meta(run_dir))

    if args.get("staging_error"):
        raise args["staging_error"]
    staged = args.get("staged_sources") or _stage_run_sources(workspace, run_dir, args["verilog_files"])
    copied_inputs = staged["inputs"]
    staged_includes, include_conflicts = staged["includes"], staged["include_conflicts"]
    copied_spec = staged["spec"]
    orfs_overrides = args.get("orfs_overrides") or {}

    constraints = _constraints_guardrail(
        run_dir,  # the spec copy staged at dispatch, not the live workspace one
        run_dir,
        top_module,
        args.get("clock_period_ns"),
        constraints_mode=args.get("constraints_mode", "auto"),
        platform=platform,
        io_delay_pct=args.get("io_delay_pct"),
    )
    if include_conflicts:
        # Two different headers reached by one include string would share one
        # staged path, so one module would silently synthesize against the
        # other's header. Refuse before ORFS rather than pick one.
        constraints = {**constraints, "status": "fail", "note": (
            f"`include name collision: {', '.join(include_conflicts)} differ from the "
            f"header already staged under the same include path ({', '.join(staged_includes)}). "
            "Rename one header or give the includes distinct paths, then rerun."
        )}
    auto_checks = GuardrailSummary(constraints=constraints["status"], signoff="skip", equiv="skip")

    run_meta: Dict[str, Any] = {
        "run_id": run_id,
        # Dispatch-time fields (dispatched_at/timeout_sec) survive the worker
        # rebuilding the meta from scratch — the tombstone ceiling needs them.
        **_dispatch_fields(run_dir),
        "created_at": _now_iso(),
        # Record the configured execution backend up-front so the job-status
        # payload can communicate where this run is executing (e.g. the "remote"
        # VM) while it is still running, not only after artifacts return.
        "backend": _configured_orfs_backend(),
        "status": "running",
        "current_stage": "constraints",
        # Last stage this run will execute ("finish" = full RTL->GDS flow).
        "max_stage": max_stage,
        "platform": platform,
        "top_module": top_module,
        "input_files": [os.path.basename(x) for x in copied_inputs],
        # Workspace-relative path + sha256 of each source AS COPIED (hashing the
        # copy, not the workspace file, so an edit racing the dispatch cannot
        # make the record describe bytes this run never saw). Read by
        # src/reports to say whether this run still describes the design.
        "input_snapshot": _input_snapshot(
            workspace, args["verilog_files"], copied_inputs,
            # "bypass" never reads the spec, so editing it says nothing about this run.
            spec_copy=copied_spec if args.get("constraints_mode", "auto") != "bypass" else None,
        ),
        "spec_file": os.path.basename(copied_spec) if copied_spec else None,
        "requested_clock_period_ns": args.get("clock_period_ns"),
        "effective_clock_period_ns": constraints.get("effective_clock_period_ns"),
        "clock_period_ns": constraints.get("clock_period_ns"),
        "clock_source": constraints.get("clock_source"),  # see _UNVERIFIED_CLOCK_SOURCES
        # Marker: the SDC/report time unit for THIS run. Gates read-side
        # normalization of report times back to ns; absent on legacy runs.
        "sdc_time_unit": constraints.get("sdc_time_unit"),
        "constraints_mode": args.get("constraints_mode", "auto"),
        # Every SDC-writing branch of the guardrail applies it; a failed
        # guardrail writes none, so record 0 rather than a delay never applied.
        "io_delay_pct": (args.get("io_delay_pct") or 0) if constraints["status"] == "pass" else 0,
        "orfs_overrides": orfs_overrides,
        # Source path + sha256 of the workspace pin file this run staged as
        # io_constraints.tcl (None: ORFS placed pins freely).
        "pin_constraints": args.get("pin_constraints"),
        "staged_includes": staged_includes,
        "include_conflicts": include_conflicts,
        "utilization": args["utilization"],
        "aspect_ratio": args["aspect_ratio"],
        "core_margin": args["core_margin"],
        "pd_parameters": {
            "utilization": args["utilization"],
            "aspect_ratio": args["aspect_ratio"],
            "core_margin": args["core_margin"],
        },
        "auto_checks": asdict(auto_checks),
        "check_notes": constraints["note"],
        # check_notes is rewritten at finalization; the constraints verdict must
        # survive the run that produced it (an unverified default clock changes
        # how every timing number should be read).
        "constraints_note": constraints["note"],
        "stages": _init_stage_metadata(),
        # Reproducibility stamp: repo commit, pinned ORFS image digest, PDK,
        # iverilog version, the pinned NUM_CORES used for this run, plus what
        # DROVE it — prompt version + content hash, skills, tool set (B9). The
        # driving half is read from the request scope that dispatched this job,
        # never recomposed here (A3-H4).
        "provenance": collect_provenance(
            pdk=platform, num_cores=_pinned_num_cores()
        ).as_dict(),
    }
    run_meta["stages"]["constraints"]["status"] = "running"
    _persist_run_meta_durable(run_dir, run_meta)

    if constraints["status"] != "pass":
        run_meta["status"] = "failed"
        run_meta["current_stage"] = "constraints"
        run_meta["finished_at"] = _now_iso()
        run_meta["elapsed_sec"] = round(time.time() - start, 2)
        run_meta["next_action"] = "Fix spec/clock constraints and rerun synthesis."
        run_meta = _refresh_stage_metadata(run_dir, run_meta, terminal_status="failed")
        _persist_run_meta_durable(run_dir, run_meta)
        _append_index(workspace, run_id, "failed")
        return run_meta

    run_meta["stages"]["constraints"]["status"] = "completed"

    if max_stage == "constraints":
        # Constraints-only dry run: validate the SDC guardrail and stop before
        # any ORFS execution. Everything downstream is honestly "skipped".
        run_meta["status"] = "completed"
        run_meta["current_stage"] = "constraints"
        run_meta["auto_checks"] = asdict(auto_checks)  # signoff/equiv stay "skip"
        run_meta["check_notes"] = _carry_unverified_clock_note(
            run_meta,
            "Constraints validated; partial flow (max_stage=constraints): ORFS stages skipped.",
        )
        run_meta["next_action"] = (
            "Rerun start_synthesis with a later max_stage (e.g. 'synth') to execute the flow."
        )
        run_meta["finished_at"] = _now_iso()
        run_meta["elapsed_sec"] = round(time.time() - start, 2)
        run_meta = _refresh_stage_metadata(run_dir, run_meta, terminal_status="completed")
        _persist_run_meta_durable(run_dir, run_meta)
        _append_index(workspace, run_id, "completed")
        return run_meta

    run_meta["current_stage"] = "synth"
    run_meta["stages"]["synth"]["status"] = "running"
    _persist_run_meta_durable(run_dir, run_meta)

    if max_stage == "finish":
        docker_result = _run_orfs(
            run_dir=run_dir,
            top_module=top_module,
            platform=platform,
            input_files=copied_inputs,
            clock_period_ns=constraints["clock_period_ns"],
            utilization=args["utilization"],
            aspect_ratio=args["aspect_ratio"],
            core_margin=args["core_margin"],
            timeout=args["timeout"],
            orfs_overrides=orfs_overrides,
        )
    else:
        # Bounded first run: reuse the retry path's target-based runner so the
        # flow stops after max_stage instead of paying the full RTL->GDS flow.
        docker_result = _run_orfs_targets(
            run_dir=run_dir,
            top_module=top_module,
            platform=platform,
            input_files=copied_inputs,
            utilization=args["utilization"],
            aspect_ratio=args["aspect_ratio"],
            core_margin=args["core_margin"],
            targets=_first_run_targets(max_stage),
            timeout=args["timeout"],
            orfs_overrides=orfs_overrides,
        )

    run_meta["docker_command"] = docker_result.get("command")
    run_meta["docker_success"] = docker_result.get("success", False)
    run_meta["docker_stdout_tail"] = (docker_result.get("stdout") or "")[-1200:]
    run_meta["docker_stderr_tail"] = (docker_result.get("stderr") or "")[-1200:]
    if _cancel_requested(run_dir) and not docker_result.get("success"):
        return _mark_cancelled(workspace, run_dir, args["run_id"], run_meta)

    if max_stage != "finish":
        # Partial-flow finalization: signoff/equiv guardrails need finish
        # artifacts (6_finish.rpt / 6_final.*), which a bounded run never
        # produces — record them as skipped instead of failing. The run is
        # completed exactly when the TARGET stage's completion artifact exists.
        bounded_netlist = _find_netlist(run_dir, top_module)
        run_meta["netlist_path"] = bounded_netlist
        _attach_sim_contract(run_meta, workspace, bounded_netlist, platform, top_module)
        run_meta["auto_checks"] = asdict(auto_checks)  # signoff/equiv stay "skip"
        if args.get("run_equiv"):
            run_meta["equiv_note"] = (
                f"partial flow (max_stage={max_stage}): equivalence check skipped "
                "(it runs on the finish-stage netlist)"
            )
        manifest = _load_stdcell_manifest(platform)
        run_meta["stdcell_manifest_version"] = manifest.get("updated_at") if manifest else None
        run_meta["stdcell_files_used"] = manifest.get("files", []) if manifest else []
        run_meta["summary_metrics"] = _compute_summary_metrics(run_dir, run_meta)
        # A bounded run produces no 6_finish.rpt, so timing normally reads
        # "skip" here — but the term must be PRESENT either way (B3), and a
        # bound that does reach finish artifacts gets a real verdict.
        partial_timing = _timing_guardrail(run_dir, run_meta)
        auto_checks.timing = partial_timing["status"]
        run_meta["auto_checks"] = asdict(auto_checks)

        target_marker = _find_stage_completion_marker(run_dir, max_stage)
        if target_marker:
            run_meta["status"] = "completed"
            run_meta["current_stage"] = max_stage
            run_meta["check_notes"] = (
                f"Partial flow completed through '{max_stage}'; signoff/equiv checks "
                f"skipped: partial flow (max_stage={max_stage})."
            )
            if partial_timing["note"]:
                run_meta["check_notes"] += f" | {partial_timing['note']}"
            next_stage = _next_stage_after(max_stage)
            if next_stage in PD_RETRYABLE_STAGES:
                run_meta["next_action"] = (
                    f"Continue toward GDS with retry_pd(run_id='{run_id}', "
                    f"start_stage='{next_stage}')."
                )
            else:
                run_meta["next_action"] = (
                    "Rerun start_synthesis with a later max_stage to continue the flow."
                )
        else:
            run_meta["status"] = "failed"
            run_meta["current_stage"] = _infer_stage(_collect_log_tail(run_dir))
            run_meta["check_notes"] = (
                f"Partial flow failed: target stage '{max_stage}' produced no "
                "completion artifact."
            )
            run_meta["next_action"] = (
                "Use search_logs_tool with error/timing queries and fix RTL/constraints."
            )
        # BOTH partial legs, one rule (the failed leg used to drop the warning):
        # an unverified clock changes how any timing read from this run must be
        # interpreted, and "why did this stage fail" is not a reason to hide that
        # the design may have been constrained on the wrong net.
        run_meta["check_notes"] = _carry_unverified_clock_note(run_meta, run_meta["check_notes"])
        run_meta["finished_at"] = _now_iso()
        run_meta["elapsed_sec"] = round(time.time() - start, 2)
        run_meta = _refresh_stage_metadata(run_dir, run_meta, terminal_status=run_meta["status"])
        _persist_run_meta_durable(run_dir, run_meta)
        _append_index(workspace, run_id, run_meta["status"])
        return run_meta

    signoff = _signoff_guardrail(run_dir, top_module, docker_result)
    auto_checks.signoff = signoff["status"]

    netlist_path = _find_netlist(run_dir, top_module)
    run_meta["netlist_path"] = netlist_path
    # Authoritative sim contract: record the gate netlist synthesis just
    # produced (workspace-relative) so post-synth sim reads it, never re-hunts.
    _attach_sim_contract(run_meta, workspace, netlist_path, platform, top_module)

    if args.get("run_equiv") and netlist_path:
        equiv = _merge_orfs_lec_fallback(
            _run_equiv_check(copied_inputs, netlist_path, top_module),
            run_dir,
        )
        auto_checks.equiv = equiv["status"]
        run_meta["equiv_note"] = equiv["note"]
    elif args.get("run_equiv") and not netlist_path:
        auto_checks.equiv = "fail"
        run_meta["equiv_note"] = "No synthesized netlist found for equivalence check"

    run_meta["auto_checks"] = asdict(auto_checks)

    manifest = _load_stdcell_manifest(platform)
    run_meta["stdcell_manifest_version"] = manifest.get("updated_at") if manifest else None
    run_meta["stdcell_files_used"] = manifest.get("files", []) if manifest else []

    # Finalize PPA via the single shared parser so EVERY backend (local docker,
    # cloud job, remote VM) persists identical summary_metrics: area/cells from
    # synth_stat.txt, WNS/TNS/power from 6_finish.rpt (the targeted parsers handle
    # the "wns max <value>" finish-report format and the 4-column yosys cell row),
    # plus the honest fmax/worst-slack block and power_mw.
    run_meta["summary_metrics"] = _compute_summary_metrics(run_dir, run_meta)

    # The timing verdict (sc#64) reads the same 6_finish.rpt the metrics came
    # from. It is advisory — see _FINAL_OK_CHECKS — so it is computed AFTER the
    # auto_checks assignment above and re-persisted, never folded into final_ok.
    timing = _timing_guardrail(run_dir, run_meta)
    auto_checks.timing = timing["status"]
    run_meta["auto_checks"] = asdict(auto_checks)

    final_ok = auto_checks.signoff == "pass" and auto_checks.constraints == "pass" and auto_checks.equiv != "fail"
    run_meta["status"] = "completed" if final_ok else "failed"
    run_meta["current_stage"] = "finish" if final_ok else _infer_stage(_collect_log_tail(run_dir))
    # Honest rollup. The signoff guardrails check artifacts, logs and the
    # netlist; timing is now a separate term, so the rollup names the margin (or
    # the failing mode) instead of disclaiming that timing was never looked at.
    # And never summarize a run the flow marked FAILED as one where everything
    # passed: signoff can pass while constraints or equivalence did not.
    scope = "see summary_metrics" if timing["status"] != "skip" else "timing not evaluated; see summary_metrics"
    completed_note = (
        signoff["note"]
        if signoff["note"].startswith("ORFS command returned nonzero")
        else f"Artifact/log guardrails passed ({scope})"
    )
    check_notes = signoff["note"] if auto_checks.signoff != "pass" else completed_note
    if auto_checks.signoff == "pass" and not final_ok:
        failed = [name for name in _FINAL_OK_CHECKS if getattr(auto_checks, name) == "fail"]
        check_notes += f" | run failed on: {', '.join(failed) or 'a non-signoff check'}"
    if timing["note"]:
        check_notes += f" | {timing['note']}"
    # A default clock (bypass, spec/top module-name mismatch, or a period pinned
    # onto the spec's first input port) means every timing number below is only
    # as real as the guessed port — the rollup carries that warning, never
    # replaces it.
    run_meta["check_notes"] = _carry_unverified_clock_note(run_meta, check_notes)
    run_meta["next_action"] = (
        "Use search_logs_tool for detailed PPA/error verification." if run_meta["status"] == "completed"
        else "Use search_logs_tool with error/timing queries and fix RTL/constraints."
    )
    run_meta["finished_at"] = _now_iso()
    run_meta["elapsed_sec"] = round(time.time() - start, 2)
    run_meta = _refresh_stage_metadata(run_dir, run_meta, terminal_status=run_meta["status"])

    _persist_run_meta_durable(run_dir, run_meta)
    _append_index(workspace, run_id, run_meta["status"])
    return run_meta


def start_synthesis_job(
    workspace: str,
    verilog_files: List[str],
    top_module: str,
    platform: str = "sky130hd",
    clock_period_ns: float = 10.0,
    utilization: int = 40,
    aspect_ratio: float = 1.0,
    core_margin: float = 2.0,
    timeout: Optional[int] = None,
    run_equiv: bool = False,
    constraints_mode: str = "auto",
    max_stage: str = "finish",
    orfs_overrides_json: str = "",
    io_delay_pct: float = 0.0,
    pin_constraints_file: str = "",
) -> Dict[str, Any]:
    # Validate the stage bound before reserving quota or touching disk. Same
    # rejected shape retry_pd_job uses for an unsupported stage.
    max_stage = (max_stage or "").strip().lower()
    if max_stage not in PD_STAGE_SEQUENCE:
        return {
            "status": "error",
            "message": f"Unsupported max_stage '{max_stage}'.",
            "supported_stages": PD_STAGE_SEQUENCE,
        }
    try:
        _check_flow_tokens(top_module, platform,
                           [f"/workspace/inputs/{os.path.basename(str(f))}" for f in (verilog_files or [])])
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    try:
        orfs_overrides = _parse_orfs_overrides(orfs_overrides_json)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    try:
        io_delay_pct = float(io_delay_pct or 0)
    except (TypeError, ValueError):
        return {"status": "error", "message": f"io_delay_pct must be a number, got {io_delay_pct!r}."}
    if not 0 <= io_delay_pct < 100:
        return {"status": "error", "message": "io_delay_pct must be >= 0 and < 100 (percent of the clock period)."}
    # Pin constraints are read and validated HERE, before quota or disk, so a
    # bad line is an immediate error naming it — not a failed floorplan later.
    pins: Optional[Dict[str, Any]] = None
    if pin_constraints_file and str(pin_constraints_file).strip():
        try:
            pins = _load_pin_constraints(workspace, str(pin_constraints_file).strip())
        except (ValueError, OSError) as exc:
            return {"status": "error", "message": str(exc)}
    # A CORE_* override is what make runs with (it is exported after the
    # dedicated argument), so it is what this run records — same rule as
    # retry_pd_job.
    for key, out_key, cast in _PD_PARAMETER_KEYS:
        if key in orfs_overrides:
            try:
                value = cast(orfs_overrides[key])
            except (TypeError, ValueError):
                continue
            if out_key == "utilization":
                utilization = value
            elif out_key == "aspect_ratio":
                aspect_ratio = value
            else:
                core_margin = value

    # Quota gate (hosted): reject before doing any work if the user is over a cap
    # (concurrency / runs-per-day / monthly-compute). No-op in self-host.
    reservation, quota_error = _reserve_synth_quota()
    if quota_error is not None:
        return quota_error

    _ensure_dir(workspace)
    run_id, run_dir = _allocate_run_dir(workspace)

    # Stage-aware run ceiling: synth-only gets the fast budget, place-and-route /
    # full flow the long one. Persisted below as timeout_sec at dispatch.
    timeout_sec = _resolve_timeout_sec(max_stage, timeout)

    args = {
        "run_id": run_id,
        "verilog_files": verilog_files,
        "top_module": top_module,
        "platform": platform,
        "clock_period_ns": clock_period_ns,
        "utilization": utilization,
        "aspect_ratio": aspect_ratio,
        "core_margin": core_margin,
        "timeout": timeout_sec,
        "run_equiv": run_equiv,
        "constraints_mode": constraints_mode,
        "max_stage": max_stage,
        "orfs_overrides": orfs_overrides,
        "io_delay_pct": io_delay_pct,
        "pin_constraints": (
            {k: v for k, v in pins.items() if k != "staged_text"} if pins else None
        ),
    }
    if pins:
        # Staged at dispatch from the bytes just validated, so an edit racing
        # the queue cannot change what this run places pins with.
        _stage_pin_constraints(run_dir, pins["staged_text"])

    try:
        args["staged_sources"] = _stage_run_sources(workspace, run_dir, verilog_files)
    except OSError as exc:
        # e.g. a listed file does not exist: the worker raises this error, so it
        # is recorded as the run's failure under its run_id. It must not retry
        # the copy: by then the other files may have been edited.
        args["staging_error"] = exc

    # Initial meta AT DISPATCH (before submit): a queued run is visible and
    # tombstone-able out-of-process from second zero — run_id-only status
    # must answer even if the worker never starts.
    _write_dispatch_meta(run_dir, run_id, args, timeout_sec)

    with _JOB_LOCK:
        future = _submit_with_quota_release(
            reservation, _job_worker, workspace, run_dir, args, quick=_is_quick(max_stage)
        )
        _JOBS[_job_key(workspace, run_id)] = {
            "future": future,
            "workspace": workspace,
            "run_dir": run_dir,
            "created_at": _now_iso(),
            "line": _queue_line(_is_quick(max_stage)),
        }

    _append_index(workspace, run_id, "running")
    queue_position = _queue_position(_job_key(workspace, run_id))
    return {
        "run_id": run_id,
        "status": "queued",
        "stage": "queued",
        "queue_position": queue_position,
        "timeout_sec": timeout_sec,
        "poll_after_sec": POLL_BACKOFF_START_SEC,
    }


def retry_pd_job(
    workspace: str,
    source_run_id: str,
    start_stage: str,
    max_stage: str = "finish",
    orfs_overrides_json: str = "",
    timeout: Optional[int] = None,
) -> Dict[str, Any]:
    start_stage = (start_stage or "").strip().lower()
    max_stage = (max_stage or "").strip().lower()
    if start_stage not in PD_RETRYABLE_STAGES:
        return {
            "status": "error",
            "message": f"Unsupported start_stage '{start_stage}'.",
            "supported_stages": PD_RETRYABLE_STAGES,
        }
    if max_stage not in PD_RETRYABLE_STAGES:
        return {
            "status": "error",
            "message": f"Unsupported max_stage '{max_stage}'.",
            "supported_stages": PD_RETRYABLE_STAGES,
        }
    if PD_RETRYABLE_STAGES.index(max_stage) < PD_RETRYABLE_STAGES.index(start_stage):
        return {
            "status": "error",
            "message": "max_stage must be the same as or after start_stage.",
        }

    parent_run_dir = get_run_dir(workspace, source_run_id)
    if not parent_run_dir:
        return {
            "status": "error",
            "message": f"Source run '{source_run_id}' not found.",
        }
    parent_meta = _read_run_meta(parent_run_dir)
    top_module = parent_meta.get("top_module")
    platform = parent_meta.get("platform")
    if not top_module or not platform:
        return {
            "status": "error",
            "message": f"Source run '{source_run_id}' is missing top_module/platform metadata.",
        }
    try:
        child_overrides = _parse_orfs_overrides(orfs_overrides_json)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    # A child keeps the knobs its parent ran with (a first run's overrides, or
    # an earlier retry's) and layers its own on top — otherwise retrying one
    # knob would silently drop the others and the child would not be the same
    # flow with one change. Inherited values are re-checked at the config sink.
    inherited = parent_meta.get("orfs_overrides")
    orfs_overrides = {**(inherited if isinstance(inherited, dict) else {}), **child_overrides}

    try:
        _validate_retry_prerequisites(parent_run_dir, start_stage)
    except FileNotFoundError as exc:
        message = str(exc)
        # If the parent was a bounded (partial) run that never reached the
        # stage feeding this retry, say so instead of only listing filenames.
        parent_bound = _run_stage_bound(parent_meta)
        if parent_bound != "finish" and (
            PD_STAGE_SEQUENCE.index(start_stage) > PD_STAGE_SEQUENCE.index(parent_bound) + 1
        ):
            resume_stage = _next_stage_after(parent_bound)
            message += (
                f" Parent run '{source_run_id}' was a partial flow "
                f"(max_stage={parent_bound}) and never ran the stages feeding "
                f"'{start_stage}'; continue from '{resume_stage}' instead."
            )
        return {"status": "error", "message": message}

    # A PD retry is a synth run too — same quota gate.
    reservation, quota_error = _reserve_synth_quota()
    if quota_error is not None:
        return quota_error

    pd_parameters = _pd_parameters_from_run(parent_run_dir, parent_meta)
    # A CORE_* override is what make runs with, so it is what this run records.
    for key, out_key, cast in _PD_PARAMETER_KEYS:
        if key in orfs_overrides:
            try:
                pd_parameters[out_key] = cast(orfs_overrides[key])
            except (TypeError, ValueError):
                pass
    run_id, run_dir = _allocate_run_dir(workspace)
    # A retry is bounded at max_stage (floorplan..finish → the full P&R budget).
    timeout_sec = _resolve_timeout_sec(max_stage, timeout)
    args = {
        "run_id": run_id,
        "source_run_id": source_run_id,
        "start_stage": start_stage,
        "max_stage": max_stage,
        "top_module": top_module,
        "platform": platform,
        "utilization": pd_parameters["utilization"],
        "aspect_ratio": pd_parameters["aspect_ratio"],
        "core_margin": pd_parameters["core_margin"],
        "timeout": timeout_sec,
        "orfs_overrides": orfs_overrides,
    }

    # Same dispatch-time meta as start_synthesis_job (queued + dispatched_at).
    _write_dispatch_meta(run_dir, run_id, args, timeout_sec)

    with _JOB_LOCK:
        future = _submit_with_quota_release(
            reservation, _retry_pd_worker, workspace, run_dir, args, quick=_is_quick(max_stage)
        )
        _JOBS[_job_key(workspace, run_id)] = {
            "future": future,
            "workspace": workspace,
            "run_dir": run_dir,
            "created_at": _now_iso(),
            "line": _queue_line(_is_quick(max_stage)),
        }

    _append_index(workspace, run_id, "running")
    queue_position = _queue_position(_job_key(workspace, run_id))
    return {
        "run_id": run_id,
        "status": "queued",
        "stage": start_stage,
        "queue_position": queue_position,
        "timeout_sec": timeout_sec,
        "source_run_id": source_run_id,
        "mode": "pd_retry",
        "poll_after_sec": POLL_BACKOFF_START_SEC,
    }


def _read_run_meta(run_dir: str) -> Dict[str, Any]:
    path = os.path.join(run_dir, RUN_META_FILENAME)
    if not os.path.exists(path):
        return {}
    try:
        return _read_json(path)
    except Exception:
        return {}


def _recommended_poll_after_sec(status: str, elapsed_sec: Optional[float]) -> int:
    """Polling cadence for a live run, derived from its elapsed time.

    Stateless on purpose: a per-process call counter told the second caller of
    the same run to wait twice as long as the first (and reset on every new
    hosted instance), which described the process's polling habits rather than
    the run.
    """
    if status not in {"queued", "running"}:
        return 0
    elapsed = elapsed_sec if elapsed_sec is not None else 0.0
    for below, poll_after in POLL_BACKOFF_STEPS:
        if elapsed < below:
            return min(POLL_BACKOFF_MAX_SEC, poll_after)
    return min(POLL_BACKOFF_MAX_SEC, POLL_BACKOFF_LATE_SEC)


def _parse_iso_utc(value: Optional[str]) -> Optional[datetime]:
    """ISO string -> aware datetime; naive timestamps are UTC (sharp edge:
    never call .timestamp() on a naive datetime — it reads as LOCAL time)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _liveness_elapsed_sec(meta: Dict[str, Any], status: str) -> Optional[float]:
    """THE elapsed wall clock for a run — status AND metrics (dev#75).

    Both agent-facing surfaces (``get_synthesis_status`` and
    ``get_synthesis_metrics``) report this one number; a second created_at-based
    clock had the same run showing two different elapsed values depending on
    which endpoint was asked (created_at is written by the WORKER, so it missed
    the whole queued window).

    Terminal runs: the persisted ``elapsed_sec`` is authoritative (the worker's
    own dispatch-to-terminal measurement); an adopted/legacy meta without one
    falls back to dispatched_at -> finished_at. Live runs: dispatched_at -> now
    (dispatch covers the queued window, when created_at doesn't exist yet;
    created_at remains the fallback for legacy metas without dispatched_at).
    ``None`` when the timestamps are absent — never guess.
    """
    if status in _TERMINAL_SYNTH_STATES:
        persisted = meta.get("elapsed_sec")
        if persisted is not None:
            return persisted
        start = _parse_iso_utc(meta.get("dispatched_at") or meta.get("created_at"))
        end = _parse_iso_utc(meta.get("finished_at"))
        if start is not None and end is not None:
            return round((end - start).total_seconds(), 2)
        return None
    start = _parse_iso_utc(meta.get("dispatched_at") or meta.get("created_at"))
    if start is not None:
        # Clamp: another instance's clock can stamp dispatched_at slightly
        # ahead of ours — a fresh dispatch must never read as negative time.
        return round(max(0.0, (datetime.now(timezone.utc) - start).total_seconds()), 2)
    return None


def _build_status_response(
    run_id: str,
    run_dir: str,
    status: str,
    meta: Dict[str, Any],
    recovered: bool = False,
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    # A terminal run's persisted snapshot may predate the current metrics
    # schema. Heal it HERE too, not only in the runs list: this payload is what
    # the Report tab and every polling agent read, and serving the stored v1
    # fmax here while get_synthesis_metrics recomputed the honest one had the
    # two agent-facing surfaces disagreeing about the same run (found live on
    # staging, run synth_0003: 100.0 MHz here vs 8109.8 there). The stamp keeps
    # repeat polls write-free.
    _ensure_current_summary_metrics(run_dir, meta)
    last_log_lines = _collect_log_tail(run_dir)
    # Honest-state log source. Final (staged-back) logs win. When there are none
    # — a live hosted run mid-flight, or one killed before out.tar.gz — fall back
    # to the Job's partial log snapshot and LABEL it as partial + how stale, so a
    # reader never mistakes an in-progress tail for the complete record.
    last_log_source = "final" if last_log_lines else "none"
    if not last_log_lines:
        partial_age = stage_partial_logs_for_read(run_dir)
        if partial_age is not None:
            partial_lines = _tail_from_logs_root(_partial_logs_dir(run_dir))
            if partial_lines:
                last_log_lines = partial_lines
                last_log_source = f"partial (updated {int(partial_age)}s ago)"
    # Stage truth from the deterministic file trail (Wave 9 Item 1) — the log
    # tail stays as detail, never as the stage source.
    progress = stage_progress_from_files(run_dir, meta)
    stage = progress["current_stage"]
    # One clock for both agent-facing surfaces (dev#75): this is the same
    # dispatch-covering helper get_synthesis_metrics uses, so status and
    # metrics can never disagree about how long the same run has been going.
    elapsed_sec = _liveness_elapsed_sec(meta, status)
    # Backoff cadence needs a number, never None: a run with no timestamps at
    # all is treated as brand new rather than guessed at.
    poll_after = _recommended_poll_after_sec(
        status, elapsed_sec if elapsed_sec is not None else 0.0
    )

    next_action = (
        "Use search_logs_tool for detailed PPA/error verification."
        if status == "completed"
        else "Cancelled by request: nothing to diagnose. Start a new run when ready."
        if meta.get("cancelled")
        else "Use search_logs_tool with error/timing queries."
        if status == "failed"
        else f"wait/poll (recommended backoff: {poll_after}s)"
    )
    bound = _run_stage_bound(meta)
    if status == "completed" and bound != "finish":
        # Bounded run finished at its target stage — point at how to continue.
        next_stage = _next_stage_after(bound)
        if next_stage in PD_RETRYABLE_STAGES:
            next_action = (
                f"Partial flow completed at '{bound}'. Continue toward GDS with "
                f"retry_pd(run_id='{run_id}', start_stage='{next_stage}')."
            )
        else:
            next_action = (
                f"Partial flow completed at '{bound}'. Rerun start_synthesis "
                "with a later max_stage to continue."
            )

    if status == "completed":
        terminal_stage = _run_stage_bound(meta)
    elif status == "failed":
        terminal_stage = meta.get("current_stage") or stage
    else:
        terminal_stage = stage

    # C1: one stage truth in the PAYLOAD. While a run is non-terminal the
    # persisted stages table lags the file-derived history (readers never
    # write run_meta — Wave 9 persistence discipline), so the response
    # overlays the derived statuses onto a COPY of the persisted table,
    # keeping each stage's persisted artifact detail. Response-only: meta is
    # never mutated. Terminal runs stay persisted-authoritative (the worker /
    # reconciler refreshed stages at the terminal transition).
    stages_payload = meta.get("stages")
    if status not in _TERMINAL_SYNTH_STATES and isinstance(stages_payload, dict):
        derived = {
            h.get("stage"): h.get("status")
            for h in progress["stage_history"]
            if h.get("stage") and h.get("status")
        }
        overlaid: Dict[str, Any] = {}
        for name, entry in stages_payload.items():
            merged = dict(entry) if isinstance(entry, dict) else {"status": entry}
            if name in derived:
                merged["status"] = derived[name]
            overlaid[name] = merged
        stages_payload = overlaid

    resp = {
        "run_id": run_id,
        "status": status,
        # A cancelled run is terminal as "failed" (it produced nothing); this
        # flag is what says a person or agent stopped it, not the design.
        "cancelled": bool(meta.get("cancelled")),
        "stage": terminal_stage,
        # Mirror kept for existing consumers (failure attribution, UI
        # currentStage); file-derived while live, persisted when terminal.
        "current_stage": meta.get("current_stage") if status in {"completed", "failed"} else stage,
        "stages": stages_payload,
        "stage_history": progress["stage_history"],
        "dispatched_at": meta.get("dispatched_at"),
        "timeout_sec": meta.get("timeout_sec"),
        "top_module": meta.get("top_module"),
        # Live elapsed while running (dispatched_at -> now, covering the queued
        # window), the persisted measurement once terminal — the same clock
        # get_synthesis_metrics reports. So the UI always has a running timer.
        "elapsed_sec": elapsed_sec,
        "last_log_lines": last_log_lines,
        "last_log_source": last_log_source,
        "artifacts_found": _collect_artifacts(run_dir),
        "summary_metrics": meta.get("summary_metrics"),
        "auto_checks": _auto_checks_for_read(run_dir, meta),
        "check_notes": meta.get("check_notes", ""),
        # How this run's clock constraint was chosen; sources in
        # _UNVERIFIED_CLOCK_SOURCES mean the port was guessed, so the timing in
        # summary_metrics is only as real as that guess.
        "clock_source": meta.get("clock_source"),
        "constraints_note": meta.get("constraints_note"),
        "next_action": next_action,
        "poll_after_sec": poll_after,
        "poll_hint": (
            "Polling cadence follows how long this run has been going, not how "
            f"often you ask: {POLL_BACKOFF_START_SEC}s for the first "
            f"{POLL_BACKOFF_STEPS[0][0]}s, then 60s, 120s, and "
            f"{POLL_BACKOFF_LATE_SEC}s past {POLL_BACKOFF_STEPS[-1][0]}s. "
            "Honor poll_after_sec."
        ),
    }
    # Communicate where this run is executing so the UI can say e.g. "running on
    # remote VM" instead of implying it is local. Additive — existing fields are
    # untouched.
    backend = meta.get("backend") or _configured_orfs_backend()
    resp["backend"] = backend
    resp["remote"] = backend not in ("local_docker", "", None)
    resp["execution_label"] = "remote VM" if resp["remote"] else "local Docker"
    if recovered:
        resp["recovered_from_index"] = True
        if status not in {"completed", "failed"}:
            resp["check_notes"] = (
                (resp["check_notes"] + " | ") if resp["check_notes"] else ""
            ) + "Recovered from disk index; live executor state is not attached in this process."
    return resp


def _with_rate_limit_fields(resp: Dict[str, Any], retry_after_sec: float) -> Dict[str, Any]:
    out = dict(resp)
    out["rate_limited"] = True
    out["retry_after_sec"] = max(0.0, round(retry_after_sec, 2))
    note = out.get("check_notes", "")
    suffix = f"Rate limited: poll again after ~{out['retry_after_sec']}s."
    out["check_notes"] = f"{note} | {suffix}" if note else suffix
    out["next_action"] = f"wait/poll (recommended backoff: {max(1, int(round(retry_after_sec)))}s)"
    out["poll_hint"] = "Honor poll_after_sec/retry_after_sec to avoid excessive polling."
    return out


def _maybe_cache_poll_response(run_id: str, response: Dict[str, Any], workspace: Optional[str] = None) -> None:
    key = _job_key(workspace, run_id)
    status = response.get("status")
    if status in {"running", "queued"}:
        _POLL_CACHE[key] = {"ts": time.time(), "response": dict(response)}
    elif key in _POLL_CACHE:
        del _POLL_CACHE[key]


def get_synthesis_status(run_id: str, workspace: Optional[str] = None) -> Dict[str, Any]:
    """Self-healing status by the ONE durable key (run_id).

    Lookup order: in-process memory (live queued/running detail from the
    dispatching process) -> run_meta.json on disk -> reconcile (adopt
    artifacts as completed, or declare an expired silent run failed). The
    payload shape is identical from every source.
    """
    # All in-memory bookkeeping is keyed by workspace+run_id: run_ids
    # (synth_NNNN) are unique per WORKSPACE, not globally, so the same id in a
    # different workspace never hits this process's entry for someone else's
    # run — it falls through to that workspace's disk meta below.
    key = _job_key(workspace, run_id)
    with _JOB_LOCK:
        data = _JOBS.get(key)

    if not data:
        run_dir = get_run_dir(workspace, run_id) if workspace else None
        if run_dir:
            meta = _read_run_meta(run_dir)
            # Self-healing read: no live future in ANY process path here —
            # adopt on-disk completion, or tombstone an expired silent run.
            meta = _reconcile_stale_status(run_dir, meta, workspace=workspace, has_live_future=False)
            status = meta.get("status", "running")
            return _build_status_response(
                run_id=run_id,
                run_dir=run_dir,
                status=status,
                meta=meta,
                recovered=True,
                workspace=workspace,
            )
        return {"run_id": run_id, "status": "failed", "error": "unknown_run", "check_notes": "Unknown run_id", "next_action": "Start a new synthesis run."}

    future = data["future"]
    run_dir = data["run_dir"]

    if (
        _cancel_requested(run_dir)
        and _read_run_meta(run_dir).get("status") in _TERMINAL_SYNTH_STATES
        and future.cancel()
    ):
        # Cancelled from another process while it waited here. The run directory
        # has the ending; this process only held its place in the queue.
        with _JOB_LOCK:
            _JOBS.pop(key, None)
        _POLL_CACHE.pop(key, None)
        return get_synthesis_status(run_id, workspace)

    # Throttle aggressive polling while job is non-terminal.
    # Terminal states are never rate-limited.
    if not future.done():
        cached = _POLL_CACHE.get(key)
        if cached:
            elapsed = time.time() - cached["ts"]
            if elapsed < POLL_MIN_INTERVAL_SEC:
                return _with_rate_limit_fields(cached["response"], POLL_MIN_INTERVAL_SEC - elapsed)

    meta = _read_run_meta(run_dir)

    if future.running():
        if not meta.get("check_notes"):
            meta["check_notes"] = "Synthesis in progress."
        resp = _build_status_response(run_id, run_dir, "running", meta, workspace=workspace)
        _maybe_cache_poll_response(run_id, resp, workspace=workspace)
        return resp

    if not future.done():
        position = _queue_position(key)
        if not meta.get("check_notes"):
            meta["check_notes"] = _queue_note(position)
        resp = _build_status_response(run_id, run_dir, "queued", meta, workspace=workspace)
        resp["queue_position"] = position
        _maybe_cache_poll_response(run_id, resp, workspace=workspace)
        return resp

    if future.cancelled():
        # cancel_synthesis_job is writing this run's ending right now: answer
        # from disk, and leave the ending and its completion event to it.
        return _build_status_response(
            run_id, run_dir, meta.get("status", "queued"), meta, workspace=workspace
        )

    try:
        final = future.result()
    except Exception as exc:
        # C4: a future that RAISED left no terminal meta anywhere — the worker
        # died before its own finalize. Persist the tombstone (local + durable
        # push), refresh the stage table, index the run as failed, and emit
        # the completion event (idempotent via the O_EXCL marker + the
        # deterministic event id), so a later fresh reader — this instance
        # after _JOBS eviction, or another instance — sees the same "failed".
        # Everything best-effort: the response below never depends on it.
        ws = workspace or data.get("workspace") or _workspace_from_run_dir(run_dir)
        try:
            if meta.get("status") not in _TERMINAL_SYNTH_STATES:
                meta["status"] = "failed"
                meta["check_notes"] = f"Job execution error: {exc}"
                # Explicit marker: the worker died before writing its own
                # verdicts, so the auto_checks below are placeholders, not
                # statements about the design (src/reports reads this).
                meta["infra_error"] = f"job execution error: {exc}"[:500]
                meta["auto_checks"] = meta.get(
                    "auto_checks",
                    {"constraints": "fail", "signoff": "fail", "equiv": "skip", "timing": "skip"},
                )
                if not meta.get("finished_at"):
                    meta["finished_at"] = _now_iso()
                meta = _refresh_stage_metadata(run_dir, meta, terminal_status="failed")
                _persist_run_meta_durable(run_dir, meta)
                try:
                    _append_index(ws, run_id, "failed")
                except Exception:
                    pass
            _emit_completion_event(ws, run_dir, run_id, meta)
        except Exception:
            pass
        if not meta.get("check_notes"):
            meta["check_notes"] = f"Job execution error: {exc}"
        resp = _build_status_response(run_id, run_dir, "failed", meta, workspace=workspace)
        _maybe_cache_poll_response(run_id, resp, workspace=workspace)
        return resp

    final_status = final.get("status", "failed")
    resp = _build_status_response(run_id, run_dir, final_status, final, workspace=workspace)
    _maybe_cache_poll_response(run_id, resp, workspace=workspace)
    return resp


# ---------------------------------------------------------------------------
# Cancelling a run
# ---------------------------------------------------------------------------
# The request is a file in the run directory, so it reaches the worker whichever
# process owns it (the web backend and the MCP server share a workspace but not
# memory). Whoever computes still writes its own terminal state: the worker checks
# for the request before it launches ORFS and keeps checking while ORFS runs. The
# canceller writes an ending only for a run that is still queued, or one whose
# container it killed and whose worker did not answer (its process is gone).
CANCEL_FILENAME = "cancel.requested"
CANCEL_WAIT_SEC = 15
CANCEL_CHECK_SEC = 1.0


@contextmanager
def _enforce_cancel(runner: Any, run_dir: str):
    """While ORFS runs, kill it once a cancel request appears. The canceller
    cannot do this alone: the container may start after it stopped waiting (a
    first run pulls the image, which takes minutes)."""
    stop = getattr(runner, "stop", None)
    if not callable(stop):
        yield
        return
    done = threading.Event()

    def watch() -> None:
        while not done.wait(CANCEL_CHECK_SEC):
            if _cancel_requested(run_dir):
                stop(run_dir)

    threading.Thread(target=watch, name="orfs-cancel-watch", daemon=True).start()
    try:
        yield
    finally:
        done.set()


def _cancel_requested(run_dir: str) -> bool:
    return os.path.exists(os.path.join(run_dir, CANCEL_FILENAME))


def _mark_cancelled(workspace: str, run_dir: str, run_id: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """Write the terminal state of a cancelled run (idempotent)."""
    if meta.get("status") in _TERMINAL_SYNTH_STATES:
        return meta
    started = meta.get("created_at")  # written when a worker takes the run over
    if started:
        meta["current_stage"] = stage_progress_from_files(run_dir, meta)["current_stage"]
        note = f"Cancelled by request during '{meta['current_stage']}'."
    else:
        note = "Cancelled by request before it started."
    meta["status"] = "failed"
    meta["cancelled"] = True
    # Not a verdict about the design: src/reports maps this to "error".
    meta["infra_error"] = note
    meta["check_notes"] = note
    meta["next_action"] = "Start a new run when ready."
    meta["finished_at"] = _now_iso()
    began = _parse_iso_utc(started)
    meta["elapsed_sec"] = (
        round(max(0.0, (datetime.now(timezone.utc) - began).total_seconds()), 2) if began else 0.0
    )
    if started:
        meta = _refresh_stage_metadata(run_dir, meta, terminal_status="failed")
    _persist_run_meta_durable(run_dir, meta)
    _append_index(workspace, run_id, "failed")
    _emit_completion_event(workspace, run_dir, run_id, meta)
    return meta


def cancel_synthesis_job(workspace: str, run_id: str) -> Dict[str, Any]:
    """Cancel a queued or running run. Answers once the run is terminal, or
    says plainly that it is not."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id or ""):
        return {"status": "error", "message": f"Invalid run_id {run_id!r}."}
    run_dir = get_run_dir(workspace, run_id)
    if not run_dir or not os.path.isdir(run_dir):
        return {"status": "error", "message": f"Run '{run_id}' not found."}
    key = _job_key(workspace, run_id)
    with _JOB_LOCK:
        job = _JOBS.get(key)
    future = job["future"] if job else None
    live = future is not None and not future.done()

    meta = _reconcile_stale_status(run_dir, _read_run_meta(run_dir), workspace=workspace, has_live_future=live)
    if meta.get("status") in _TERMINAL_SYNTH_STATES:
        return {
            "run_id": run_id, "status": meta["status"], "cancelled": bool(meta.get("cancelled")),
            "message": f"{run_id} had already ended; nothing to cancel.",
        }

    if live and future.cancel():
        # Never started, so no worker will write its ending. Drop the dead
        # future too: every later read answers from the run directory.
        meta = _mark_cancelled(workspace, run_dir, run_id, meta)
        with _JOB_LOCK:
            _JOBS.pop(key, None)
        _POLL_CACHE.pop(key, None)
        return _cancel_reply(run_id, meta)

    stop = getattr(get_orfs_runner(), "stop", None)
    if not callable(stop):
        return {
            "run_id": run_id, "status": meta.get("status"), "cancelled": False,
            "message": (
                f"{run_id} is with the '{_configured_orfs_backend()}' backend, which cannot be "
                "stopped from here. It ends on its own or at its time limit."
            ),
        }

    with open(os.path.join(run_dir, CANCEL_FILENAME), "w", encoding="utf-8") as f:
        f.write(_now_iso() + "\n")

    if not live and meta.get("status") == "queued":
        # Another process holds it, or none does: a worker that reaches it
        # later finds the request and leaves this ending alone.
        return _cancel_reply(run_id, _mark_cancelled(workspace, run_dir, run_id, meta))

    # Repeat the kill: the worker may be a moment away from creating the container.
    deadline = time.time() + CANCEL_WAIT_SEC
    killed = False
    while time.time() < deadline:
        killed = stop(run_dir) or killed
        if live and future.done():
            break
        meta = _read_run_meta(run_dir)
        if not live and meta.get("status") in _TERMINAL_SYNTH_STATES:
            break
        time.sleep(0.5)
    meta = _read_run_meta(run_dir)
    if killed and not live:
        # Its container is dead and no worker answered (its process is gone):
        # write the ending for it. With nothing killed the worker may well be
        # alive (pulling the image, or finishing up), so the ending is its own.
        meta = _mark_cancelled(workspace, run_dir, run_id, meta)
    return _cancel_reply(run_id, meta)


def _cancel_reply(run_id: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    status = meta.get("status")
    cancelled = bool(meta.get("cancelled"))
    if cancelled:
        message = meta.get("check_notes")
    elif status in _TERMINAL_SYNTH_STATES:
        message = f"{run_id} finished before it could be cancelled."
    else:
        message = (
            f"Cancel requested, but {run_id} has not stopped yet. If its layout is still going it "
            "will be stopped; if it was just finishing it completes; if the server that ran it is "
            "gone it is marked failed after its time limit. Check get_synthesis_status."
        )
    return {"run_id": run_id, "status": status, "cancelled": cancelled, "message": message}


def get_run_dir(workspace: str, run_id: Optional[str]) -> Optional[str]:
    if run_id:
        path = os.path.join(_runs_root(workspace), run_id)
        return path if os.path.exists(path) else None
    latest = _latest_path(workspace)
    if not os.path.exists(latest):
        return None
    with open(latest, "r", encoding="utf-8") as f:
        rid = f.read().strip()
    path = os.path.join(_runs_root(workspace), rid)
    return path if os.path.exists(path) else None


# A run whose persisted status is one of these is done; anything else
# (running / queued / unknown) is non-terminal and eligible for reconciliation.
_TERMINAL_SYNTH_STATES = {"completed", "failed"}

# Slack past the dispatch ceiling (and the minimum file-activity silence)
# before a silent non-terminal run is declared dead.
STALE_RUN_GRACE_SEC = 120


def _latest_file_activity_ts(run_dir: str) -> Optional[float]:
    """Freshest mtime under the run dir — the local-docker liveness signal
    (ORFS logs/results are bind-mounted and grow during execution)."""
    latest: Optional[float] = None
    for root, _, files in os.walk(run_dir):
        for name in files:
            try:
                ts = os.path.getmtime(os.path.join(root, name))
            except OSError:
                continue
            if latest is None or ts > latest:
                latest = ts
    return latest


def _emit_completion_event(
    workspace: Optional[str], run_dir: str, run_id: str, meta: Dict[str, Any]
) -> None:
    """One activity event per terminal transition — the trigger the UI
    consumes. Exactly-once locally via an O_EXCL marker; cross-instance
    duplicates collapse at read time on the deterministic id
    (tool_call_id = "completion:<run_id>")."""
    if not workspace:
        return
    marker = os.path.join(run_dir, "completion.event")
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except FileExistsError:
        return  # already announced
    except OSError:
        return
    status = meta.get("status", "failed")
    sm = meta.get("summary_metrics") or {}
    bits = [f"{run_id} {status}"]
    if sm.get("wns_ns") is not None:
        bits.append(f"WNS {sm['wns_ns']}ns")
    if sm.get("cell_count") is not None:
        bits.append(f"{sm['cell_count']} cells")
    if status == "failed" and meta.get("check_notes"):
        bits.append(str(meta.get("check_notes"))[:160])
    try:
        from src.utils.session_context import get_current_session
        ctx = get_current_session()
        session_id = ctx.session_id if ctx else None
    except Exception:
        session_id = None
    try:
        from src.utils.attempt_logger import log_tool_result
        log_tool_result(
            workspace,
            session_id,
            source="system",
            tool="synthesis_run",
            result=" \u00b7 ".join(bits),
            status="success" if status == "completed" else "error",
            tool_call_id=f"completion:{run_id}",
            arguments={"run_id": run_id},
        )
    except Exception:
        pass


def past_ceiling(meta: Dict[str, Any], now: float) -> bool:
    """Pure ceiling arithmetic: is this run past its dispatch ceiling at
    ``now`` (epoch seconds)? No I/O, no file-activity check, no writes.

    Shared by :func:`_reconcile_stale_status` (which then also checks file
    activity before declaring the run dead) and the read-only home-page run
    facts (``src/api/run_facts.py``), which report a non-terminal run past
    its ceiling as "unknown" instead of pretending it is still running.

    Persisted ``timeout_sec`` is authoritative (the ceiling the run was
    DISPATCHED with — invariant #5). A legacy meta without one is judged by its
    own stage bound, not a flat default, so an old full-flow run isn't failed
    early. A meta without usable timestamps is never past its ceiling (never
    guess).
    """
    timeout_sec = meta.get("timeout_sec") or _stage_ceiling_sec(_run_stage_bound(meta))
    if meta.get("status") == "queued":
        # Worker never started: queue backlog is legitimate wait, so the
        # ceiling gets a full extra timeout past dispatch before a silent
        # queued run is declared dead.
        started = meta.get("dispatched_at") or meta.get("created_at")
        extra_sec = float(timeout_sec)
    else:
        # Deadline base is the WORKER start (created_at, written when the
        # worker takes over) when present — time spent queued must not eat
        # into the execution ceiling. dispatched_at is the fallback.
        started = meta.get("created_at") or meta.get("dispatched_at")
        extra_sec = 0.0
    if not started:
        return False  # legacy meta without timestamps: never guess
    try:
        started_dt = datetime.fromisoformat(str(started))
        if started_dt.tzinfo is None:
            started_dt = started_dt.replace(tzinfo=timezone.utc)
        started_ts = started_dt.timestamp()
        deadline = started_ts + float(timeout_sec) + extra_sec + STALE_RUN_GRACE_SEC
    except Exception:
        return False
    return now >= deadline


def _reconcile_stale_status(
    run_dir: str,
    meta: Dict[str, Any],
    workspace: Optional[str] = None,
    has_live_future: Optional[bool] = None,
) -> Dict[str, Any]:
    """Adopt on-disk artifacts as the source of truth for a run stuck at a
    non-terminal status.

    On serverless (Cloud Run) the worker that writes the terminal status can be
    killed once the HTTP response returns (instance scale-down), leaving
    run_meta at "running" even though ORFS finished and its artifacts synced to
    object storage.

    Completion signal: the **target stage's completion artifact** must exist.
    For a full-flow run (max_stage="finish", the default and every legacy run)
    that is the finish-stage report (6_finish.rpt) — the only artifact that
    proves the full ORFS flow reached the finish stage. ``synth_stat.txt``
    (area/cell_count) alone is NOT sufficient there — it is written right after
    logic synthesis, so a run that failed later (e.g. before CTS) also has it;
    keying on it would mis-mark a failed run as completed. For a bounded run
    (max_stage != "finish") the flow never produces 6_finish.rpt, so completion
    keys on that stage's own marker instead (see _STAGE_COMPLETION_MARKERS,
    e.g. synth -> 1_synth.odb, place -> 3_place.odb).

    Tombstone (Wave 9): a run that is past its dispatch ceiling, has no live
    worker in this process, and shows no file activity is declared FAILED —
    "orchestrator lost". No run is ever stuck at "running".

    Fail-safe: a run with a live future, fresh file activity, or an unexpired
    ceiling is left untouched (an in-flight run polled mid-read is never
    falsely failed). Mutates and returns ``meta``; persists only on reconcile.
    """
    if meta.get("status") in _TERMINAL_SYNTH_STATES:
        return meta
    run_id = meta.get("run_id") or os.path.basename(run_dir)

    # A live worker (in THIS process, for THIS workspace) owns the run: its
    # verdict always wins. Checked before BOTH the completed-marker leg and
    # the death leg — the target-stage marker can exist while the worker is
    # still running signoff/equiv guardrails that may yet fail the run, so
    # adopting "completed" under a live future would lie.
    if has_live_future is None:
        ws = workspace or _workspace_from_run_dir(run_dir)
        with _JOB_LOCK:
            data = _JOBS.get(_job_key(ws, run_id))
        has_live_future = bool(data and not data["future"].done())
    if has_live_future:
        return meta  # this process owns it — trust the worker

    # C2: durable-meta read-back (cloud mode, no live local future). Another
    # instance may have finalized this run and pushed its terminal meta to
    # <handle>/meta/run_meta.json while THIS instance's local copy is missing
    # or stuck non-terminal. Adopting a terminal remote meta persists it
    # locally (a terminal-transition write, allowed) and announces completion
    # (idempotent locally via the O_EXCL marker, cross-instance via the
    # deterministic event id). Comes strictly AFTER the live-future check.
    meta = _maybe_adopt_remote_run_meta(run_dir, meta, workspace, run_id)
    if meta.get("status") in _TERMINAL_SYNTH_STATES:
        return meta

    def _finalize_completed(m: Dict[str, Any]) -> Dict[str, Any]:
        # Shared COMPLETED leg (also re-run after cloud-output adoption).
        # Terminal write goes through the durable wrapper: a reconciling
        # status read is a WRITE, and status is not a mutating endpoint, so
        # the tombstone must not depend on the mutates-tarball sync.
        m["status"] = "completed"
        m["summary_metrics"] = _compute_summary_metrics(run_dir, m)
        # B3: a run adopted here never ran the worker's finalize legs, so it
        # carried NO auto_checks at all — leaving a reconciled run with metrics
        # but no timing verdict, the one gap that would let "timing" be absent
        # for a run that has timing data on disk. Fill the term (and only the
        # term: the artifact/log guardrails genuinely were not run here).
        adopted_timing = _timing_guardrail(run_dir, m)
        adopted_checks = dict(m.get("auto_checks") or {})
        for name in _FINAL_OK_CHECKS:
            adopted_checks.setdefault(name, "skip")
        adopted_checks["timing"] = adopted_timing["status"]
        m["auto_checks"] = adopted_checks
        if adopted_timing["note"] and adopted_timing["note"] not in (m.get("check_notes") or ""):
            m["check_notes"] = (
                f"{m['check_notes']} | {adopted_timing['note']}"
                if m.get("check_notes")
                else adopted_timing["note"]
            )
        # Adoption is a terminal write too. Normally a no-op here (check_notes
        # still holds the dispatch-time constraints note verbatim, and the helper
        # is idempotent), but it must not depend on that.
        m["check_notes"] = _carry_unverified_clock_note(m, m.get("check_notes") or "")
        if not m.get("finished_at"):
            m["finished_at"] = _now_iso()
        m = _refresh_stage_metadata(run_dir, m, terminal_status="completed")
        # A run adopted here (its worker died before writing the terminal
        # status) never ran the normal finalize legs, so it carries no
        # netlist_path / sim_contract — and post-synth sim would then fail with
        # netlist_not_found even though the gate netlist is on disk (issue #52).
        # Stamp the contract from the netlist under orfs_results so an adopted
        # "completed" run is simulatable exactly like a normally-finalized one.
        if not m.get(SIM_CONTRACT_KEY) or not m.get("netlist_path"):
            ws = workspace or _workspace_from_run_dir(run_dir)
            adopt_top = m.get("top_module")
            adopt_platform = m.get("platform")
            adopt_netlist = _find_netlist(run_dir, adopt_top) if adopt_top else None
            if adopt_netlist and not m.get("netlist_path"):
                m["netlist_path"] = adopt_netlist
            if not m.get(SIM_CONTRACT_KEY):
                _attach_sim_contract(m, ws, adopt_netlist, adopt_platform, adopt_top)
        try:
            _persist_run_meta_durable(run_dir, m)
        except Exception:
            pass
        _emit_completion_event(workspace, run_dir, run_id, m)
        return m

    # Only the target stage's present completion artifact proves the (possibly
    # bounded) flow actually completed.
    if _find_stage_completion_marker(run_dir, _run_stage_bound(meta)) is not None:
        return _finalize_completed(meta)

    # Adoption does not wait for the ceiling (C3): with no live future,
    # ``store.exists`` is a cheap check — if the hosted Job already uploaded
    # its outputs (orchestrating instance died between execute and stage_out),
    # pull them in and finalize COMPLETED on this very read instead of leaving
    # the run "running" until the timeout ceiling expires.
    if (
        _try_adopt_cloud_outputs(run_dir, meta)
        and _find_stage_completion_marker(run_dir, _run_stage_bound(meta)) is not None
    ):
        return _finalize_completed(meta)

    # ---- death verdict ----
    now_ts = time.time()
    if not past_ceiling(meta, now_ts):
        return meta  # ceiling not reached (or no timestamps) — honestly still "running"
    # Growing files are the local-docker heartbeat: a run this process lost
    # but docker still executes keeps living while its logs move. (Hosted
    # backends produce no local files mid-run, so the ceiling governs.)
    last_activity = _latest_file_activity_ts(run_dir)
    if last_activity is not None and (now_ts - last_activity) < STALE_RUN_GRACE_SEC:
        return meta

    timeout_sec = meta.get("timeout_sec") or _stage_ceiling_sec(_run_stage_bound(meta))
    meta["status"] = "failed"
    note = (
        "orchestrator lost (backend restarted or instance recycled); "
        f"no progress past the {timeout_sec}s ceiling"
    )
    # The flow never concluded: whatever auto_checks the dispatch wrote are
    # placeholders, not verdicts (src/reports maps this run to "error").
    meta["infra_error"] = note
    meta["check_notes"] = f"{meta.get('check_notes')} | {note}" if meta.get("check_notes") else note
    if not meta.get("finished_at"):
        meta["finished_at"] = _now_iso()
    meta = _refresh_stage_metadata(run_dir, meta, terminal_status="failed")
    try:
        # Durable tombstone (Round-2 amendment #1): the reconciling read's
        # terminal write must survive this instance, independent of the
        # mutates-tarball workspace sync.
        _persist_run_meta_durable(run_dir, meta)
    except Exception:
        pass
    _emit_completion_event(workspace, run_dir, run_id, meta)
    return meta


def _ensure_current_summary_metrics(run_dir: str, meta: Dict[str, Any]) -> bool:
    """Bring a TERMINAL run's persisted summary_metrics up to the current schema.

    Self-healing read (invariant #5: the run directory is the database, process
    and snapshot state are caches). Called from every surface that serves the
    PERSISTED snapshot — the runs list and the status payload — so a run card,
    a poll response and get_synthesis_metrics can never disagree about the same
    run. Returns True when the snapshot was rewritten.

    The trigger is the schema STAMP, not "some field is None" (B1): the old
    condition (``cell_count is None or fmax_mhz is None``) never fired for a
    completed full-flow run — fmax was always populated, because populating it
    with the clock TARGET was the bug — and it fired on EVERY read for partial
    runs, whose fmax is legitimately None forever. Stamping is therefore also
    what makes repeat reads write-free, which matters most here: statuses are
    polled hard.

    Non-terminal runs are left alone: their metrics are still being written, and
    a poll must never freeze a half-finished snapshot under a current stamp.
    """
    if meta.get("status") not in _TERMINAL_SYNTH_STATES:
        return False
    stored = meta.get("summary_metrics") or {}
    try:
        stamp = int(stored.get("metrics_schema_version") or 0)
    except (TypeError, ValueError):
        stamp = 0
    if stamp >= METRICS_SCHEMA_VERSION:
        return False

    recomputed = _compute_summary_metrics(run_dir, meta)
    if any(
        recomputed.get(k) is not None
        for k in ("area_um2", "cell_count", "wns_ns", "worst_slack_ns", "power_uw", "fmax_mhz")
    ):
        meta["summary_metrics"] = recomputed
    elif stamp >= TIMING_SCHEMA_VERSION:
        # Nothing on disk left to re-derive from, but its timing was already
        # right: keep the snapshot and stamp it so this read stops rewriting.
        meta["summary_metrics"] = dict(stored, metrics_schema_version=METRICS_SCHEMA_VERSION)
    else:
        # Nothing on disk left to re-derive from (reports pruned). Stamp so this
        # read stops rewriting run_meta forever — but a v1 snapshot cannot be
        # stamped as v2 wholesale: its fmax_mhz IS the target echo this wave
        # removed, and freezing it under a v2 stamp would make that lie
        # permanently unhealable. Keep what a v1 snapshot genuinely justifies
        # (area, cells, the raw wns/tns/power it parsed), null what it cannot,
        # and say why.
        meta["summary_metrics"] = dict(
            stored,
            fmax_mhz=None,
            worst_slack_ns=None,
            clock_period_min_ns=None,
            timing_met=None,
            timing_corner=None,
            timing_note=(
                "legacy snapshot (metrics schema v1); this run's reports are no "
                "longer on disk, so the real worst slack and achieved Fmax cannot "
                "be recovered — the v1 fmax was derived from ORFS's clamped wns "
                "and has been dropped rather than kept as a target echo"
            ),
            metrics_schema_version=METRICS_SCHEMA_VERSION,
        )
    try:
        _persist_run_meta(run_dir, meta)
    except Exception:
        pass
    return True


def _auto_checks_for_read(run_dir: str, meta: Dict[str, Any]) -> Dict[str, Any]:
    """The persisted auto_checks, corrected read-side from evidence on disk.

    Runs finalized before Wave C carry no ``timing`` key at all, and B3's rule
    is that the term is never ABSENT for a run that has timing evidence on
    disk. Derived here from that same evidence rather than written back: the
    stored dict is what that run's finalizer actually recorded, and the honest
    place to correct the omission is the answer, not the history.

    Same for a stored signoff ``pass``: older finalizers never read the route
    DRC report after a zero exit, so a report listing violations overrides it.
    """
    checks = dict(meta.get("auto_checks") or {})
    for name in _FINAL_OK_CHECKS:
        checks.setdefault(name, "skip")
    if "timing" not in checks:
        checks["timing"] = (
            _timing_guardrail(run_dir, meta)["status"]
            if meta.get("status") in _TERMINAL_SYNTH_STATES
            else "skip"
        )
    if checks["signoff"] == "pass" and _route_drc_guardrail(run_dir)["status"] == "fail":
        checks["signoff"] = "fail"
    return checks


def list_synthesis_runs(workspace: str) -> List[Dict[str, Any]]:
    index = _load_index(workspace)
    items: List[Dict[str, Any]] = []

    runs = sorted(
        index.get("runs", []),
        key=lambda x: x.get("updated_at") or "",
        reverse=True,
    )

    for item in runs:
        run_id = item.get("run_id")
        if not run_id:
            continue
        run_dir = os.path.join(_runs_root(workspace), run_id)
        if not os.path.exists(run_dir):
            continue

        meta = _read_run_meta(run_dir)
        # Reconcile a status stuck non-terminal (e.g. a Cloud Run worker killed
        # after the response returned) using on-disk finish artifacts, so a
        # finished run doesn't read as "running" forever.
        meta = _reconcile_stale_status(run_dir, meta, workspace=workspace)
        _ensure_current_summary_metrics(run_dir, meta)
        items.append(
            {
                "run_id": run_id,
                "status": meta.get("status", item.get("status", "unknown")),
                "updated_at": item.get("updated_at"),
                "created_at": meta.get("created_at"),
                "finished_at": meta.get("finished_at"),
                "top_module": meta.get("top_module"),
                "platform": meta.get("platform"),
                "elapsed_sec": meta.get("elapsed_sec"),
                "summary_metrics": meta.get("summary_metrics"),
                # Same read-side fill as the status payload (_build_status_response
                # calls this unconditionally), so the card and the poll response
                # cannot differ on whether timing was judged. The old ``if
                # meta.get("auto_checks")`` guard was exactly that difference: a
                # terminal run finalized before auto_checks existed showed null on
                # the run card and a full verdict in the poll payload.
                "auto_checks": _auto_checks_for_read(run_dir, meta),
                # Failing stage + reason so a failed run is legible in the list
                # without opening logs (F12). Absent in run_meta → null.
                "current_stage": meta.get("current_stage"),
                "check_notes": meta.get("check_notes"),
                "cancelled": bool(meta.get("cancelled")),
            }
        )

    return items


def _find_report_file(run_dir: str, name: str) -> Optional[str]:
    reports_root = os.path.join(run_dir, "orfs_reports")
    if not os.path.exists(reports_root):
        return None
    for root, _, files in os.walk(reports_root):
        if name in files:
            return os.path.join(root, name)
    return None


def _find_artifact_file(run_dir: str, subdir: str, name: str) -> Optional[str]:
    root_dir = os.path.join(run_dir, subdir)
    if not os.path.exists(root_dir):
        return None
    for root, _, files in os.walk(root_dir):
        if name in files:
            return os.path.join(root, name)
    return None


def _parse_post_route_area(run_dir: str) -> Dict[str, Any]:
    """Post-route std-cell area/count and die area from ORFS's 6_report.json.

    synth_stat.txt is Yosys's estimate BEFORE placement: it misses the
    timing-repair buffers, clock tree and tap cells OpenROAD adds (on an asap7
    AES core that gap was ~17%). ORFS's ``__stdcell`` totals exclude fill cells.
    Empty dict when the file or keys are absent (partial flow, old ORFS).
    """
    path = _find_artifact_file(run_dir, "orfs_logs", "6_report.json")
    if not path:
        return {}
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            data = json.load(f)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[str, Any] = {"path": path}
    area = data.get("finish__design__instance__area__stdcell")
    count = data.get("finish__design__instance__count__stdcell")
    die = data.get("finish__design__die__area")
    if isinstance(area, (int, float)) and not isinstance(area, bool):
        out["area_um2"] = float(area)
    if isinstance(count, (int, float)) and not isinstance(count, bool):
        out["cell_count"] = int(count)
    if isinstance(die, (int, float)) and not isinstance(die, bool):
        out["die_area_um2"] = float(die)
    return out if len(out) > 1 else {}


# ONE name per stage. There used to be three extra keys here — placement,
# global_route, final — that the tool's own enum never offered, so they were a
# second vocabulary no surface advertised and nothing tested end to end. A
# caller who uses one now gets a refusal that lists the real names, which is
# more useful than a synonym only the implementation knew about.
_STAGE_REPORT_CANDIDATES: Dict[str, List[tuple[str, str]]] = {
    "floorplan": [("orfs_reports", "2_floorplan_final.rpt")],
    "place": [("orfs_logs", "3_3_place_gp.json")],
    "cts": [("orfs_reports", "4_cts_final.rpt")],
    "grt": [("orfs_reports", "congestion.rpt")],
    "route": [("orfs_reports", "5_route_drc.rpt")],
    "finish": [("orfs_reports", "6_finish.rpt")],
}


def read_stage_report(workspace: str, stage: str, run_id: Optional[str] = None) -> Dict[str, Any]:
    run_dir = get_run_dir(workspace, run_id)
    requested_stage = (stage or "").strip().lower()
    if run_dir is None:
        return {
            "status": "error",
            "message": f"Run '{run_id}' not found." if run_id else "No synthesis run found.",
            "run_id": run_id,
            "stage": requested_stage or stage,
        }

    if requested_stage not in _STAGE_REPORT_CANDIDATES:
        return {
            "status": "error",
            "message": f"Unsupported stage '{stage}'.",
            "supported_stages": sorted(_STAGE_REPORT_CANDIDATES.keys()),
            "run_id": run_id,
            "stage": requested_stage or stage,
        }

    selected_path = None
    selected_scope = None
    selected_name = None
    checked = []
    for scope, filename in _STAGE_REPORT_CANDIDATES[requested_stage]:
        checked.append({"scope": scope, "filename": filename})
        selected_path = _find_artifact_file(run_dir, scope, filename)
        if selected_path:
            selected_scope = scope
            selected_name = filename
            break

    run_meta = _load_run_meta_with_inferred_stages(run_dir)
    resolved_run_id = run_meta.get("run_id") or os.path.basename(run_dir)
    if not selected_path:
        return {
            "status": "error",
            "message": f"No report artifact found for stage '{requested_stage}'.",
            "run_id": resolved_run_id,
            "top_module": run_meta.get("top_module"),
            "platform": run_meta.get("platform"),
            "stage": requested_stage,
            "checked_candidates": checked,
        }

    try:
        with open(selected_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except Exception as exc:
        return {
            "status": "error",
            "message": f"Failed to read stage artifact: {exc}",
            "run_id": resolved_run_id,
            "top_module": run_meta.get("top_module"),
            "platform": run_meta.get("platform"),
            "stage": requested_stage,
            "artifact_path": selected_path,
            "artifact_scope": selected_scope,
            "artifact_name": selected_name,
        }

    max_chars = 12000
    excerpt = content[:max_chars]
    return {
        "status": "ok",
        "run_id": resolved_run_id,
        "top_module": run_meta.get("top_module"),
        "platform": run_meta.get("platform"),
        "stage": requested_stage,
        "artifact_scope": selected_scope,
        "artifact_name": selected_name,
        "artifact_path": selected_path,
        "content_excerpt": excerpt,
        "content_truncated": len(content) > max_chars,
        "content_length": len(content),
        "checked_candidates": checked,
    }


def get_route_drc_summary(workspace: str, run_id: Optional[str] = None) -> Dict[str, Any]:
    run_dir = get_run_dir(workspace, run_id)
    if run_dir is None:
        return {
            "status": "error",
            "message": f"Run '{run_id}' not found." if run_id else "No synthesis run found.",
            "run_id": run_id,
            "stage": "route",
        }

    report_path = _find_report_file(run_dir, "5_route_drc.rpt")
    run_meta = _load_run_meta_with_inferred_stages(run_dir)
    resolved_run_id = run_meta.get("run_id") or os.path.basename(run_dir)
    if not report_path:
        return {
            "status": "error",
            "message": "5_route_drc.rpt not found.",
            "run_id": resolved_run_id,
            "top_module": run_meta.get("top_module"),
            "platform": run_meta.get("platform"),
            "stage": "route",
        }

    try:
        with open(report_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = [line.rstrip("\n") for line in f.readlines()]
    except Exception as exc:
        return {
            "status": "error",
            "message": f"Failed to read route DRC report: {exc}",
            "run_id": resolved_run_id,
            "top_module": run_meta.get("top_module"),
            "platform": run_meta.get("platform"),
            "stage": "route",
            "report_path": report_path,
        }

    nonempty = [line.strip() for line in lines if line.strip()]
    unique_entries: List[str] = []
    seen = set()
    for entry in nonempty:
        if entry not in seen:
            unique_entries.append(entry)
            seen.add(entry)

    route_stage = run_meta.get("stages", {}).get("route", {})
    route_completed = route_stage.get("status") == "completed"
    clean = len(nonempty) == 0 and route_completed
    notes = []
    if len(nonempty) == 0 and route_completed:
        notes.append("Empty 5_route_drc.rpt with completed route stage indicates no final route DRC entries.")
    elif len(nonempty) == 0:
        notes.append("Empty 5_route_drc.rpt is not treated as clean because route stage is not completed.")
    return {
        "status": "ok",
        "run_id": resolved_run_id,
        "top_module": run_meta.get("top_module"),
        "platform": run_meta.get("platform"),
        "stage": "route",
        "route_stage_status": route_stage.get("status"),
        "report_path": report_path,
        "line_count": len(lines),
        "violation_count": len(nonempty),
        "unique_violation_count": len(unique_entries),
        "clean": clean,
        "sample_violations": unique_entries[:20],
        "notes": notes,
    }


def get_cts_summary(workspace: str, run_id: Optional[str] = None) -> Dict[str, Any]:
    run_dir = get_run_dir(workspace, run_id)
    if run_dir is None:
        return {
            "status": "error",
            "message": f"Run '{run_id}' not found." if run_id else "No synthesis run found.",
            "run_id": run_id,
            "stage": "cts",
        }

    report_path = _find_report_file(run_dir, "4_cts_final.rpt")
    run_meta = _load_run_meta_with_inferred_stages(run_dir)
    resolved_run_id = run_meta.get("run_id") or os.path.basename(run_dir)
    if not report_path:
        return {
            "status": "error",
            "message": "4_cts_final.rpt not found.",
            "run_id": resolved_run_id,
            "top_module": run_meta.get("top_module"),
            "platform": run_meta.get("platform"),
            "stage": "cts",
        }

    try:
        with open(report_path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception as exc:
        return {
            "status": "error",
            "message": f"Failed to read CTS report: {exc}",
            "run_id": resolved_run_id,
            "top_module": run_meta.get("top_module"),
            "platform": run_meta.get("platform"),
            "stage": "cts",
            "report_path": report_path,
        }

    def _mfloat(pattern: str) -> Optional[float]:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if not match:
            return None
        try:
            return float(match.group(1))
        except Exception:
            return None

    def _mint(pattern: str) -> Optional[int]:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if not match:
            return None
        try:
            return int(match.group(1))
        except Exception:
            return None

    # Report times are in the platform liberty unit (ps on asap7); the *_ns
    # fields are normalized to canonical ns below. clock_fmax_mhz needs no
    # scaling — ORFS prints that line in MHz on every platform — and the
    # counts/ratio are dimensionless.
    summary = {
        "wns_ns": _mfloat(r"^\s*wns\s+max\s+([0-9.eE+-]+)"),
        "tns_ns": _mfloat(r"^\s*tns\s+max\s+([0-9.eE+-]+)"),
        "worst_slack_ns": _mfloat(r"^\s*worst\s+slack\s+max\s+([0-9.eE+-]+)"),
        "clock_period_min_ns": _mfloat(r"period_min\s*=\s*([0-9.eE+-]+)"),
        "clock_fmax_mhz": _mfloat(r"fmax\s*=\s*([0-9.eE+-]+)"),
        "setup_skew_ns": _mfloat(r"^\s*([0-9.eE+-]+)\s+setup\s+skew\s*$"),
        "max_slew_violation_count": _mint(r"max_slew_violation_count\s*-+\s*([0-9]+)"),
        "max_fanout_violation_count": _mint(r"max_fanout_violation_count\s*-+\s*([0-9]+)"),
        "max_cap_violation_count": _mint(r"max_cap_violation_count\s*-+\s*([0-9]+)"),
        "setup_violation_count": _mint(r"setup_violation_count\s*-+\s*([0-9]+)"),
        "hold_violation_count": _mint(r"hold_violation_count\s*-+\s*([0-9]+)"),
        "critical_path_delay_ns": _mfloat(r"critical\s+path\s+delay\s*-+\s*([0-9.eE+-]+)"),
        "critical_path_slack_ns": _mfloat(r"critical\s+path\s+slack\s*-+\s*([0-9.eE+-]+)"),
        "slack_over_delay_ratio": _mfloat(r"slack\s+div\s+critical\s+path\s+delay\s*-+\s*([0-9.eE+-]+)"),
    }
    for key in (
        "wns_ns",
        "tns_ns",
        "worst_slack_ns",
        "clock_period_min_ns",
        "setup_skew_ns",
        "critical_path_delay_ns",
        "critical_path_slack_ns",
    ):
        summary[key] = _normalize_report_time_ns(summary[key], run_meta)

    # Same OpenSTA sentinel the finish-report path nulls: "period_min = 0.00
    # fmax = inf" means no register-to-register path — 0.0 published as a real
    # minimum period reads as "infinite frequency achievable". The fmax regex
    # already can't match "inf" (correctly None); period must pair with it.
    if re.search(r"fmax\s*=\s*inf", text, re.IGNORECASE) or summary["clock_period_min_ns"] == 0.0:
        summary["clock_period_min_ns"] = None

    startpoints = re.findall(r"^Startpoint:\s+(.+)$", text, re.MULTILINE)
    endpoints = re.findall(r"^Endpoint:\s+(.+)$", text, re.MULTILINE)
    clock_names = re.findall(r"^Clock\s+(\S+)\s*$", text, re.MULTILINE)

    return {
        "status": "ok",
        "run_id": resolved_run_id,
        "top_module": run_meta.get("top_module"),
        "platform": run_meta.get("platform"),
        "stage": "cts",
        "report_path": report_path,
        "clock_names": clock_names,
        "startpoint_count": len(startpoints),
        "endpoint_count": len(endpoints),
        "sample_startpoints": startpoints[:5],
        "sample_endpoints": endpoints[:5],
        "summary": summary,
    }


def get_congestion_summary(workspace: str, run_id: Optional[str] = None) -> Dict[str, Any]:
    run_dir = get_run_dir(workspace, run_id)
    if run_dir is None:
        return {
            "status": "error",
            "message": f"Run '{run_id}' not found." if run_id else "No synthesis run found.",
            "run_id": run_id,
            "stage": "grt",
        }

    run_meta = _load_run_meta_with_inferred_stages(run_dir)
    resolved_run_id = run_meta.get("run_id") or os.path.basename(run_dir)

    artifact_path = _find_artifact_file(run_dir, "orfs_reports", "congestion.rpt")
    artifact_scope = "orfs_reports"
    # Clean OpenROAD runs write a 0-byte congestion.rpt; fall back to 5_1_grt.log
    # so per-layer usage, wirelength and routed nets are still surfaced.
    if not artifact_path or os.path.getsize(artifact_path) == 0:
        grt_log = _find_artifact_file(run_dir, "orfs_logs", "5_1_grt.log")
        if grt_log:
            artifact_path = grt_log
            artifact_scope = "orfs_logs"

    if not artifact_path:
        return {
            "status": "error",
            "message": "Neither congestion.rpt nor 5_1_grt.log was found.",
            "run_id": resolved_run_id,
            "top_module": run_meta.get("top_module"),
            "platform": run_meta.get("platform"),
            "stage": "grt",
        }

    try:
        with open(artifact_path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception as exc:
        return {
            "status": "error",
            "message": f"Failed to read congestion artifact: {exc}",
            "run_id": resolved_run_id,
            "top_module": run_meta.get("top_module"),
            "platform": run_meta.get("platform"),
            "stage": "grt",
            "artifact_path": artifact_path,
        }

    layer_rows = []
    # Legacy FastRoute table: Layer  Resource  Demand  Usage%  MaxH / MaxV / Overflow
    row_re = re.compile(
        r"^(?P<layer>\S+)\s+"
        r"(?P<resource>[0-9]+)\s+"
        r"(?P<demand>[0-9]+)\s+"
        r"(?P<usage>[0-9.]+)%\s+"
        r"(?P<max_h>[0-9]+)\s*/\s*(?P<max_v>[0-9]+)\s*/\s*(?P<overflow>[0-9]+)\s*$",
        re.MULTILINE,
    )
    for match in row_re.finditer(text):
        layer = match.group("layer")
        if layer.lower() == "total":
            continue
        layer_rows.append(
            {
                "layer": layer,
                "resource": int(match.group("resource")),
                "demand": int(match.group("demand")),
                "usage_pct": float(match.group("usage")),
                "max_h_overflow": int(match.group("max_h")),
                "max_v_overflow": int(match.group("max_v")),
                "total_overflow": int(match.group("overflow")),
            }
        )

    total_match = re.search(
        r"^Total\s+([0-9]+)\s+([0-9]+)\s+([0-9.]+)%\s+([0-9]+)\s*/\s*([0-9]+)\s*/\s*([0-9]+)\s*$",
        text,
        re.MULTILINE,
    )

    total = None
    if total_match:
        total = {
            "resource": int(total_match.group(1)),
            "demand": int(total_match.group(2)),
            "usage_pct": float(total_match.group(3)),
            "max_h_overflow": int(total_match.group(4)),
            "max_v_overflow": int(total_match.group(5)),
            "total_overflow": int(total_match.group(6)),
        }

    # Newer OpenROAD CUGR table:
    # Layer   Dir     Resource     Wire Dmd      Via Dmd    Total Dmd  Usage (%)
    # met1      H      2265.92       384.00        79.54       463.54      20.46
    # Total            7582.23      1000.30       152.26      1152.56      15.20
    if not layer_rows:
        cugr_row_re = re.compile(
            r"^(?P<layer>\S+)\s+(?P<dir>[HV])\s+"
            r"(?P<resource>[0-9]+(?:\.[0-9]+)?)\s+"
            r"(?P<wire_dmd>[0-9]+(?:\.[0-9]+)?)\s+"
            r"(?P<via_dmd>[0-9]+(?:\.[0-9]+)?)\s+"
            r"(?P<total_dmd>[0-9]+(?:\.[0-9]+)?)\s+"
            r"(?P<usage>[0-9]+(?:\.[0-9]+)?)\s*$",
            re.MULTILINE,
        )
        for match in cugr_row_re.finditer(text):
            layer = match.group("layer")
            if layer.lower() in ("layer", "total"):
                continue
            usage = float(match.group("usage"))
            resource = float(match.group("resource"))
            demand = float(match.group("total_dmd"))
            overflow = max(0, int(round(demand - resource))) if usage > 100.0 else 0
            layer_rows.append(
                {
                    "layer": layer,
                    "direction": match.group("dir"),
                    "resource": resource,
                    "demand": demand,
                    "usage_pct": usage,
                    "max_h_overflow": overflow if match.group("dir") == "H" else 0,
                    "max_v_overflow": overflow if match.group("dir") == "V" else 0,
                    "total_overflow": overflow,
                }
            )
    if total is None:
        cugr_total = re.search(
            r"^Total\s+([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s+"
            r"([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s*$",
            text,
            re.MULTILINE,
        )
        if cugr_total:
            import math

            cong_m = re.search(r"^Total congestion:\s*([0-9.eE+-]+)", text, re.MULTILINE)
            if cong_m:
                cong_val = float(cong_m.group(1))
                total_overflow = int(math.ceil(cong_val)) if cong_val > 0.0 else 0
            else:
                total_overflow = sum(row["total_overflow"] for row in layer_rows)
            total = {
                "resource": float(cugr_total.group(1)),
                "demand": float(cugr_total.group(4)),
                "usage_pct": float(cugr_total.group(5)),
                "max_h_overflow": 0,
                "max_v_overflow": 0,
                "total_overflow": total_overflow,
            }

    wirelength_um = None
    routed_nets = None
    wire_m = re.search(r"Total wirelength:\s*([0-9.eE+-]+)\s*um", text)
    if wire_m:
        try:
            wirelength_um = float(wire_m.group(1))
        except Exception:
            pass
    nets_m = re.search(r"Routed nets:\s*([0-9]+)", text)
    if nets_m:
        try:
            routed_nets = int(nets_m.group(1))
        except Exception:
            pass

    congested_layers = [row["layer"] for row in layer_rows if row["total_overflow"] > 0]
    return {
        "status": "ok",
        "run_id": resolved_run_id,
        "top_module": run_meta.get("top_module"),
        "platform": run_meta.get("platform"),
        "stage": "grt",
        "artifact_scope": artifact_scope,
        "artifact_path": artifact_path,
        "layer_count": len(layer_rows),
        "layers": layer_rows,
        "total": total,
        "wirelength_um": wirelength_um,
        "routed_nets": routed_nets,
        "has_overflow": bool(total and total["total_overflow"] > 0),
        "congested_layers": congested_layers,
    }


def _numeric_comparison(parent_value: Any, child_value: Any, better_when: str) -> Dict[str, Any]:
    out = {
        "parent": parent_value,
        "child": child_value,
        "delta": None,
        "percent_delta": None,
        "classification": "missing",
        "better_when": better_when,
    }
    if not isinstance(parent_value, (int, float)) or not isinstance(child_value, (int, float)):
        return out

    delta = child_value - parent_value
    out["delta"] = delta
    if parent_value != 0:
        out["percent_delta"] = (delta / abs(parent_value)) * 100.0

    if abs(delta) < 1e-12:
        out["classification"] = "unchanged"
    elif better_when == "higher":
        out["classification"] = "improved" if delta > 0 else "regressed"
    elif better_when == "lower":
        out["classification"] = "improved" if delta < 0 else "regressed"
    else:
        out["classification"] = "unknown"
    return out


def _violation_total(violations: Dict[str, Any]) -> Optional[int]:
    if not isinstance(violations, dict):
        return None
    values = [v for v in violations.values() if isinstance(v, int)]
    if not values:
        return None
    return sum(values)


def compare_pd_runs(
    workspace: str,
    child_run_id: str,
    parent_run_id: Optional[str] = None,
) -> Dict[str, Any]:
    child_dir = get_run_dir(workspace, child_run_id)
    if child_dir is None:
        return {
            "status": "error",
            "message": f"Child run '{child_run_id}' not found.",
            "child_run_id": child_run_id,
            "parent_run_id": parent_run_id,
        }

    child_meta = _read_run_meta(child_dir)
    resolved_child_id = child_meta.get("run_id") or os.path.basename(child_dir)
    resolved_parent_id = parent_run_id or child_meta.get("parent_run_id") or child_meta.get("source_run_id")
    if not resolved_parent_id:
        return {
            "status": "error",
            "message": "parent_run_id is required when the child run has no parent_run_id/source_run_id metadata.",
            "child_run_id": resolved_child_id,
            "parent_run_id": parent_run_id,
        }

    parent_dir = get_run_dir(workspace, resolved_parent_id)
    if parent_dir is None:
        return {
            "status": "error",
            "message": f"Parent run '{resolved_parent_id}' not found.",
            "child_run_id": resolved_child_id,
            "parent_run_id": resolved_parent_id,
        }

    parent_meta = _read_run_meta(parent_dir)
    parent_metrics = get_synthesis_metrics(workspace=workspace, run_id=resolved_parent_id)
    child_metrics = get_synthesis_metrics(workspace=workspace, run_id=resolved_child_id)
    if parent_metrics.get("status") != "ok" or child_metrics.get("status") != "ok":
        return {
            "status": "error",
            "message": "Unable to read metrics for one or both runs.",
            "parent_run_id": resolved_parent_id,
            "child_run_id": resolved_child_id,
            "parent_metrics_status": parent_metrics.get("status"),
            "child_metrics_status": child_metrics.get("status"),
        }

    parent_values = parent_metrics.get("metrics", {})
    child_values = child_metrics.get("metrics", {})
    metric_preferences = {
        "wns_ns": "higher",
        # The real margin: two runs that both MET timing have the same clamped
        # wns (0.00), so without this a retry that gained 1.5 ns of slack
        # compared as "unchanged" on the only number that moved.
        "worst_slack_ns": "higher",
        "tns_ns": "higher",
        "area_um2": "lower",
        "cell_count": "lower",
        "power_uw": "lower",
    }
    comparisons = {
        name: _numeric_comparison(parent_values.get(name), child_values.get(name), better_when)
        for name, better_when in metric_preferences.items()
    }

    parent_violation_total = _violation_total(parent_metrics.get("violations", {}))
    child_violation_total = _violation_total(child_metrics.get("violations", {}))
    comparisons["timing_violation_total"] = _numeric_comparison(
        parent_violation_total,
        child_violation_total,
        "lower",
    )

    parent_drc = get_route_drc_summary(workspace=workspace, run_id=resolved_parent_id)
    child_drc = get_route_drc_summary(workspace=workspace, run_id=resolved_child_id)
    route_drc_comparison = None
    if parent_drc.get("status") == "ok" and child_drc.get("status") == "ok":
        route_drc_comparison = {
            "violation_count": _numeric_comparison(
                parent_drc.get("violation_count"),
                child_drc.get("violation_count"),
                "lower",
            ),
            "parent_clean": parent_drc.get("clean"),
            "child_clean": child_drc.get("clean"),
        }

    parent_congestion = get_congestion_summary(workspace=workspace, run_id=resolved_parent_id)
    child_congestion = get_congestion_summary(workspace=workspace, run_id=resolved_child_id)
    congestion_comparison = None
    if parent_congestion.get("status") == "ok" and child_congestion.get("status") == "ok":
        parent_total = parent_congestion.get("total") or {}
        child_total = child_congestion.get("total") or {}
        congestion_comparison = {
            "total_overflow": _numeric_comparison(
                parent_total.get("total_overflow"),
                child_total.get("total_overflow"),
                "lower",
            ),
            "usage_pct": _numeric_comparison(
                parent_total.get("usage_pct"),
                child_total.get("usage_pct"),
                "lower",
            ),
            "wirelength_um": _numeric_comparison(
                parent_congestion.get("wirelength_um"),
                child_congestion.get("wirelength_um"),
                "lower",
            ),
            "parent_congested_layers": parent_congestion.get("congested_layers", []),
            "child_congested_layers": child_congestion.get("congested_layers", []),
        }

    improved = [name for name, item in comparisons.items() if item.get("classification") == "improved"]
    regressed = [name for name, item in comparisons.items() if item.get("classification") == "regressed"]
    if route_drc_comparison:
        cls = route_drc_comparison["violation_count"].get("classification")
        if cls == "improved":
            improved.append("route_drc_violation_count")
        elif cls == "regressed":
            regressed.append("route_drc_violation_count")
    if congestion_comparison:
        cls = congestion_comparison["total_overflow"].get("classification")
        if cls == "improved":
            improved.append("congestion_total_overflow")
        elif cls == "regressed":
            regressed.append("congestion_total_overflow")

    child_wns = child_values.get("wns_ns")
    child_tns = child_values.get("tns_ns")
    timing_closed = (
        isinstance(child_wns, (int, float))
        and child_wns >= 0
        and (child_tns is None or child_tns >= 0)
    )
    route_clean = child_drc.get("clean") if child_drc.get("status") == "ok" else None
    signoff_clean = bool(timing_closed and route_clean is True)

    if signoff_clean and not regressed:
        verdict = "closed"
    elif signoff_clean:
        verdict = "closed_with_tradeoffs"
    elif improved and not regressed:
        verdict = "improved"
    elif improved and regressed:
        verdict = "mixed"
    elif regressed:
        verdict = "regressed"
    else:
        verdict = "neutral"

    return {
        "status": "ok",
        "parent_run_id": resolved_parent_id,
        "child_run_id": resolved_child_id,
        "top_module": child_meta.get("top_module") or parent_meta.get("top_module"),
        "platform": child_meta.get("platform") or parent_meta.get("platform"),
        "lineage": {
            "child_mode": child_meta.get("mode"),
            "retry_start_stage": child_meta.get("retry_start_stage"),
            "retry_max_stage": child_meta.get("retry_max_stage"),
            "orfs_overrides": child_meta.get("orfs_overrides", {}),
        },
        "verdict": verdict,
        "signoff_clean": signoff_clean,
        "timing_closed": timing_closed,
        "route_clean": route_clean,
        "improved_metrics": improved,
        "regressed_metrics": regressed,
        "comparisons": comparisons,
        "route_drc_comparison": route_drc_comparison,
        "congestion_comparison": congestion_comparison,
        "parent_complete": parent_metrics.get("complete"),
        "child_complete": child_metrics.get("complete"),
        "notes": [
            "Positive WNS/TNS deltas are better; negative area/cell/power/DRC/congestion deltas are better.",
            "Use this as a retry triage summary; detailed diagnosis still comes from stage-specific reports.",
        ],
    }


_INF_TOKEN_RE = re.compile(r"^[+-]?inf(inity)?$", re.IGNORECASE)


def _parse_finish_report(path: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "wns_ns": None,
        "tns_ns": None,
        "worst_slack_ns": None,
        "clock_period_min_ns": None,
        "clock_fmax_mhz": None,
        "timing_unconstrained": False,
        "clock_fmax_unbounded": False,
        "clock_count": 0,
        "power_uw": None,
        "violations": {
            "setup": None,
            "hold": None,
            "max_slew": None,
            "max_cap": None,
            "max_fanout": None,
        },
    }
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return out

    def _mfloat(pattern: str) -> Optional[float]:
        m = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if not m:
            return None
        try:
            return float(m.group(1))
        except Exception:
            return None

    def _mint(pattern: str) -> Optional[int]:
        m = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if not m:
            return None
        try:
            return int(m.group(1))
        except Exception:
            return None

    def _mtoken(pattern: str) -> Optional[str]:
        m = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        return m.group(1) if m else None

    def _tofloat(token: Optional[str]) -> Optional[float]:
        # float("inf") parses, so INF must be rejected explicitly — it is a
        # sentinel, not a magnitude.
        if token is None or _INF_TOKEN_RE.match(token):
            return None
        try:
            return float(token)
        except Exception:
            return None

    out["wns_ns"] = _mfloat(r"^\s*wns\s+max\s+([0-9.eE+-]+)")
    out["tns_ns"] = _mfloat(r"^\s*tns\s+max\s+([0-9.eE+-]+)")

    # The REAL worst slack and ORFS's own achieved-Fmax line sit in this same
    # report, right next to the clamped wns (report_wns clamps positive slack to
    # 0 BY DESIGN — OpenSTA search/Search.tcl). Regexes lifted from
    # get_cts_summary, which has parsed these three lines since Wave sc#63.
    # The two INF cases are DIFFERENT facts and must not be conflated:
    #   * ``worst slack max INF`` — the design has no constrained timing paths
    #     at all (OpenROAD #4425), so there is no slack to judge;
    #   * ``fmax = inf`` — no register-to-register path (a combinational block),
    #     which says nothing about the IO-constrained paths: their slack is
    #     finite, possibly negative, and ORFS still counts their violations.
    # Keying "unconstrained" off the fmax line silently downgraded a failing
    # combinational design to "no timing data".
    # Single-clock assumption: the regexes take the FIRST clock's line, and
    # clock_count lets the caller disclose that when there are more.
    slack_token = _mtoken(r"^\s*worst\s+slack\s+max\s+(\S+)")
    fmax_token = _mtoken(r"fmax\s*=\s*(\S+)")
    out["timing_unconstrained"] = bool(slack_token is not None and _INF_TOKEN_RE.match(slack_token))
    out["clock_fmax_unbounded"] = bool(fmax_token is not None and _INF_TOKEN_RE.match(fmax_token))
    out["worst_slack_ns"] = _tofloat(slack_token)
    out["clock_fmax_mhz"] = _tofloat(fmax_token)
    out["clock_period_min_ns"] = _mfloat(r"period_min\s*=\s*([0-9.eE+-]+)")
    out["clock_count"] = len(re.findall(r"period_min\s*=", text, re.IGNORECASE))

    out["violations"]["setup"] = _mint(r"setup\s+violation\s+count\s+([0-9]+)")
    out["violations"]["hold"] = _mint(r"hold\s+violation\s+count\s+([0-9]+)")
    out["violations"]["max_slew"] = _mint(r"max\s+slew\s+violation\s+count\s+([0-9]+)")
    out["violations"]["max_cap"] = _mint(r"max\s+cap\s+violation\s+count\s+([0-9]+)")
    out["violations"]["max_fanout"] = _mint(r"max\s+fanout\s+violation\s+count\s+([0-9]+)")

    # Power table line shape:
    # Total <internal> <switching> <leakage> <total> 100.0%
    total_w = _mfloat(r"^\s*Total\s+[0-9.eE+-]+\s+[0-9.eE+-]+\s+[0-9.eE+-]+\s+([0-9.eE+-]+)\s+100")
    if total_w is not None:
        out["power_uw"] = total_w * 1e6
    return out


def _parse_synth_stat(path: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {"area_um2": None, "cell_count": None}
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return out

    # A design that keeps hierarchy prints one section per submodule, then the
    # design totals LAST ("Chip area for top module"); a flat design prints one
    # section. The first match would be some leaf cell's area.
    areas = re.findall(r"Chip area for (?:top )?module .*:\s*([0-9.]+)", text, re.IGNORECASE)
    if areas:
        try:
            out["area_um2"] = float(areas[-1])
        except Exception:
            pass

    # The yosys/ORFS stat summary row that reports the total cell count comes in
    # two shapes depending on the flow version:
    #   * old/abbreviated:  "814 7.33E+03 cells"   (count, area, "cells")
    #   * real ORFS output: "37  339.075  37  339.075 cells"
    #                       (count, area, local-count, local-area, "cells")
    # The total cell count is always the FIRST integer on the line that ends in
    # the bare word "cells" (the per-cell breakdown lines below it end in a cell
    # name, not "cells", so they are not matched). Last row for the same reason
    # as the area: the design total follows the per-submodule sections.
    cells = re.findall(r"^\s*([0-9]+)\b.*\bcells\s*$", text, re.IGNORECASE | re.MULTILINE)
    if cells:
        try:
            out["cell_count"] = int(cells[-1])
        except Exception:
            pass
    return out


def _derive_fmax_mhz(clock_period_ns: Optional[float], wns_ns: Optional[float]) -> Optional[float]:
    """Achievable Fmax = 1000 / (clock_period_ns - wns_ns).

    WNS is the worst negative slack: positive slack means timing met with margin
    (the clock could be tightened by WNS), negative means the period must grow by
    |WNS|. Either way the achieved period is ``clock_period_ns - wns_ns``.
    """
    try:
        if clock_period_ns is None or wns_ns is None:
            return None
        achieved_period = float(clock_period_ns) - float(wns_ns)
        if achieved_period <= 0:
            return None
        return round(1000.0 / achieved_period, 2)
    except Exception:
        return None


def _normalize_report_time_ns(value: Optional[float], run_meta: Dict[str, Any]) -> Optional[float]:
    """A time value FRESHLY PARSED from this run's STA reports -> canonical ns.

    Reports are written in the platform's liberty time unit (ps on asap7),
    recorded per-run as the ``sdc_time_unit`` marker at dispatch. Runs finalized
    before that marker existed have none — and the unit of the text sitting in
    6_finish.rpt is a property of the PDK that wrote it, not of the snapshot, so
    the platform's own unit is the fallback.

    This does NOT reopen issue #63's rule. That rule protects STORED values (a
    persisted summary_metrics number produced under the old behavior must not be
    silently rescaled); every caller here hands in a number it just parsed out of
    the report text, which carries its unit with it. Leaving those unscaled is
    what published asap7 picoseconds as nanoseconds: a legacy asap7 run read back
    "worst_slack_ns = 9876.69" and "timing met" against a 0.31 ns clock, and
    _ensure_current_summary_metrics then froze it under the current schema stamp.
    """
    if value is None:
        return None
    unit = (run_meta or {}).get("sdc_time_unit") or platform_time_unit((run_meta or {}).get("platform"))
    if unit == "ns":
        return value
    ns = time_unit_to_ns(value, unit)
    return round(ns, 6) if ns is not None else None


# Bumped whenever summary_metrics gains fields or changes meaning, so the runs
# list can re-finalize snapshots written by an older finalizer (a run card and
# the detail panel must never disagree about the same run).
# v3: the legacy-unit fallback (platform_time_unit when sdc_time_unit is
# absent) changed what the normalizer computes — v2 snapshots of marker-less
# asap7 runs hold ps published as ns and must be re-derived, or the card
# serves 1000x-wrong slack next to a corrected detail panel forever.
# v4: post_route_area_um2 / post_route_cell_count / die_area_um2 added, so v3
# snapshots of finished runs are re-derived and gain the routed area.
# v5: area_um2/cell_count of a hierarchical design are the design total, not the
# first submodule's, so v4 snapshots are re-derived.
METRICS_SCHEMA_VERSION = 5
# Snapshots from this version on carry correct slack and Fmax. Later bumps only
# touched area and cell counts, so they must not hide or drop good timing.
TIMING_SCHEMA_VERSION = 3

# ORFS runs each platform at its config.mk default corner: asap7 ships
# ``CORNER ?= BC`` (FF libraries — best case, optimistic), sky130hd ships TT.
# An unlabelled 8-GHz figure from a best-case corner is its own kind of lie, so
# the label travels with the number. Platforms whose default corner we have not
# confirmed from ORFS's own config stay unlabelled rather than guessed.
#
# ``honors_corner`` is the SECOND fact this table has to carry: CORNER is not a
# generic ORFS knob. asap7's platform config selects its liberty/lef set FROM
# ``$(CORNER)``; sky130hd's config.mk hard-wires the TT libraries and ORFS's
# variables.mk declares no CORNER at all. _write_orfs_config exports every
# override it is given, so ``orfs_overrides={"CORNER": "WC"}`` on sky130hd lands
# in config.mk and is then ignored by ORFS — labelling that run "overridden: WC"
# invents a corner the run was never measured at.
# Keyed platform -> (ORFS corner code, human label, honors CORNER).
_PLATFORM_TIMING_CORNER = {
    "asap7": ("BC", "BC/FF (best-case)", True),
    "sky130hd": ("TT", "TT (typical)", False),
}


def _timing_corner_fields(
    platform: Optional[str], run_meta: Optional[Dict[str, Any]] = None
) -> Dict[str, Optional[str]]:
    """The corner this run's timing was measured at, plus any disclosure.

    Returns ``{"label": ..., "note": ...}``; either may be None.

    A retry can pass ``orfs_overrides={"CORNER": "WC"}``, which _write_orfs_config
    genuinely exports. On a platform whose ORFS config is CORNER-driven (asap7)
    that override is real, so the platform DEFAULT would be a wrong label —
    worse than no label — and the override is reported. On a platform that
    ignores CORNER the opposite is true: the run really did execute at the
    platform default, and the honest answer is that label plus a note that the
    override did nothing. On a platform we have no entry for we can verify
    NEITHER claim, so there is no label at all — only the note.
    """
    entry = _PLATFORM_TIMING_CORNER.get((platform or "").strip().lower())
    default_label = entry[1] if entry else None
    override = ((run_meta or {}).get("orfs_overrides") or {}).get("CORNER")
    override = str(override).strip() if override is not None else ""
    if not override:
        return {"label": default_label, "note": None}

    if entry is None:
        return {
            "label": None,
            "note": (
                f"CORNER override '{override}' cannot be verified on this platform: "
                "SiliconCrew only knows asap7's ORFS config to be CORNER-driven, so "
                "whether this run honored the override is unknown and the timing "
                "corner is left unlabelled"
            ),
        }
    if not entry[2]:
        return {
            "label": default_label,
            "note": (
                f"CORNER override '{override}' has no effect on this platform (only "
                "asap7's ORFS config is CORNER-driven); timing is at the platform "
                "default corner"
            ),
        }
    if override.upper() != entry[0]:
        return {"label": f"overridden: {override}", "note": None}
    return {"label": default_label, "note": None}


def _timing_corner_label(platform: Optional[str], run_meta: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Just the corner label — see _timing_corner_fields for the whole answer."""
    return _timing_corner_fields(platform, run_meta)["label"]


def _timing_metric_fields(
    finish_data: Dict[str, Any],
    run_meta: Dict[str, Any],
    clock_period_ns: Optional[float],
    have_finish_report: bool,
) -> Dict[str, Any]:
    """The honest timing block, shared by both metric assembly sites.

    ``wns_ns`` keeps ORFS's clamped ``report_wns`` semantics (unchanged); the
    real margin is ``worst slack max``. Fmax is ORFS's own ``fmax =`` value when
    the report carries it, a LABELLED derivation from the real slack otherwise,
    and ``None`` when there is no slack data at all — never the clock target
    echoed back as an achieved frequency (issue dev#70).

    Returns the metric fields plus ``notes``: disclosure the caller must surface
    (parse_notes on the read path, ``timing_note`` in the persisted snapshot).
    """
    notes: List[str] = []
    unconstrained = bool(finish_data.get("timing_unconstrained"))
    worst_slack_ns = _normalize_report_time_ns(finish_data.get("worst_slack_ns"), run_meta)
    clock_period_min_ns = _normalize_report_time_ns(finish_data.get("clock_period_min_ns"), run_meta)
    wns_ns = _normalize_report_time_ns(finish_data.get("wns_ns"), run_meta)

    # report_wns clamps POSITIVE slack to 0; a NEGATIVE value passes through
    # unclamped and therefore IS the worst slack. A zero or positive wns without
    # a worst-slack line carries no margin information at all — that absence is
    # exactly what used to be laundered into "fmax = the clock target".
    effective_slack = worst_slack_ns
    if effective_slack is None and not unconstrained and wns_ns is not None and wns_ns < 0:
        effective_slack = wns_ns

    fmax_mhz = finish_data.get("clock_fmax_mhz")  # MHz on every platform: never rescaled
    if unconstrained:
        effective_slack = None
        fmax_mhz = None
        # OpenSTA prints the sentinel PAIR ``period_min = 0.00 fmax = inf``. 0.0
        # published as a real metric reads as "infinite frequency achievable" —
        # the same laundering of an absent fact that the fmax handling below
        # exists to prevent.
        clock_period_min_ns = None
        notes.append(
            "no constrained timing paths (the report reads INF): slack and Fmax are "
            "undefined for this design, not merely unknown"
        )
    elif finish_data.get("clock_fmax_unbounded"):
        # No register-to-register path (combinational block): there is no
        # maximum frequency to state, and deriving one from the IO-path slack
        # would invent a number ORFS explicitly declined to give. The slack
        # itself is still real and still governs timing_met below.
        fmax_mhz = None
        # Same sentinel pair as above: no reg-to-reg path means there is no
        # minimum period either, and 0.00 is how OpenSTA says so.
        clock_period_min_ns = None
        notes.append(
            "no maximum frequency: ORFS reports fmax = INF (no register-to-register "
            "paths); any timing here comes from IO-constrained paths"
        )
    elif fmax_mhz is None and effective_slack is not None and clock_period_ns:
        fmax_mhz = _derive_fmax_mhz(clock_period_ns, effective_slack)
        if fmax_mhz is not None:
            notes.append(
                "fmax_mhz is APPROXIMATE: derived as 1000/(clock period - worst slack) "
                "because this report carries no 'fmax =' line (OpenSTA's own "
                "find_clk_min_period iterates instead of dividing once)"
            )
    elif fmax_mhz is None and have_finish_report:
        notes.append(
            "fmax_mhz unavailable: this report carries neither an 'fmax =' line nor a "
            "'worst slack max' line, and ORFS's clamped wns cannot stand in for the "
            "achieved frequency"
        )

    clock_count = finish_data.get("clock_count") or 0
    if clock_count > 1:
        notes.append(
            f"this report covers {clock_count} clocks; clock_period_min_ns and "
            "fmax_mhz are the FIRST clock's, not the design's worst"
        )

    corner = _timing_corner_fields(run_meta.get("platform"), run_meta)
    if corner["note"]:
        notes.append(corner["note"])

    return {
        "worst_slack_ns": worst_slack_ns,
        "clock_period_min_ns": clock_period_min_ns,
        "fmax_mhz": fmax_mhz,
        "timing_met": None if effective_slack is None else effective_slack >= 0,
        "timing_corner": corner["label"],
        "notes": notes,
    }


def _compute_summary_metrics(run_dir: str, run_meta: Dict[str, Any]) -> Dict[str, Any]:
    """Parse PPA from on-disk ORFS reports into the canonical summary_metrics shape.

    This is the SINGLE finalization parser shared by every backend (local docker,
    cloud job, remote VM) and by the PD-retry path, so a successful run is
    finalized identically regardless of where ORFS actually executed. It reuses
    the targeted ``_parse_synth_stat`` / ``_parse_finish_report`` parsers (which
    handle the "wns max <value>" finish-report format and the 4-column yosys cell
    row), derives Fmax from the effective clock period and WNS, and exposes power
    in both micro- and milliwatts.
    """
    finish_path = _find_report_file(run_dir, "6_finish.rpt")
    stat_path = _find_report_file(run_dir, "synth_stat.txt")
    finish_data = _parse_finish_report(finish_path) if finish_path else {}
    stat_data = _parse_synth_stat(stat_path) if stat_path else {}
    post_route = _parse_post_route_area(run_dir)

    wns_ns = _normalize_report_time_ns(finish_data.get("wns_ns"), run_meta)
    clock_period_ns = (
        run_meta.get("effective_clock_period_ns")
        or run_meta.get("clock_period_ns")
        or run_meta.get("requested_clock_period_ns")
    )
    power_uw = finish_data.get("power_uw")
    power_mw = round(power_uw / 1000.0, 6) if power_uw is not None else None
    timing = _timing_metric_fields(finish_data, run_meta, clock_period_ns, bool(finish_path))

    return {
        "area_um2": stat_data.get("area_um2"),
        "cell_count": stat_data.get("cell_count"),
        # area_um2/cell_count are the SYNTHESIS estimate (synth_stat.txt). A
        # routed design is larger (repair buffers, CTS, taps), so the routed
        # numbers get their own keys rather than silently changing a meaning.
        "post_route_area_um2": post_route.get("area_um2"),
        "post_route_cell_count": post_route.get("cell_count"),
        "die_area_um2": post_route.get("die_area_um2"),
        "wns_ns": wns_ns,
        "tns_ns": _normalize_report_time_ns(finish_data.get("tns_ns"), run_meta),
        "power_uw": power_uw,
        "power_mw": power_mw,
        "fmax_mhz": timing["fmax_mhz"],
        "worst_slack_ns": timing["worst_slack_ns"],
        "clock_period_min_ns": timing["clock_period_min_ns"],
        "timing_met": timing["timing_met"],
        "timing_corner": timing["timing_corner"],
        # The runs list renders THIS snapshot, not the read path's parse_notes,
        # so the disclosure has to travel with it — otherwise a run card reads
        # as more certain than the detail panel for the same run.
        "timing_note": "; ".join(timing["notes"]) or None,
        "metrics_schema_version": METRICS_SCHEMA_VERSION,
    }


def get_synthesis_metrics(workspace: str, run_id: Optional[str] = None) -> Dict[str, Any]:
    run_dir = get_run_dir(workspace, run_id)
    if run_dir is None:
        return {
            "status": "error",
            "message": f"Run '{run_id}' not found." if run_id else "No synthesis run found.",
            "run_id": run_id,
            "complete": False,
        }

    # Liveness (dev#75): reconcile this run's status on THIS read — the run
    # directory is the database (invariant #5) — before parsing reports, so a
    # dead worker's finished artifacts are adopted (and an expired silent run
    # tombstoned) by the same self-healing call the status path makes. A run
    # with a live worker in this process is never touched.
    run_meta = _read_run_meta(run_dir)
    run_meta = _reconcile_stale_status(run_dir, run_meta, workspace=workspace)
    run_status = run_meta.get("status") or "unknown"
    elapsed_sec = _liveness_elapsed_sec(run_meta, run_status)

    finish = _find_report_file(run_dir, "6_finish.rpt")
    stat = _find_report_file(run_dir, "synth_stat.txt")
    finish_data = _parse_finish_report(finish) if finish else {}
    stat_data = _parse_synth_stat(stat) if stat else {}
    post_route = _parse_post_route_area(run_dir)

    clock_period_ns = (
        run_meta.get("effective_clock_period_ns")
        or run_meta.get("clock_period_ns")
        or run_meta.get("requested_clock_period_ns")
    )
    power_uw = finish_data.get("power_uw")
    wns_ns = _normalize_report_time_ns(finish_data.get("wns_ns"), run_meta)
    timing = _timing_metric_fields(finish_data, run_meta, clock_period_ns, bool(finish))
    metrics = {
        "area_um2": stat_data.get("area_um2"),
        "cell_count": stat_data.get("cell_count"),
        # area_um2/cell_count are the SYNTHESIS estimate (synth_stat.txt). A
        # routed design is larger (repair buffers, CTS, taps), so the routed
        # numbers get their own keys rather than silently changing a meaning.
        "post_route_area_um2": post_route.get("area_um2"),
        "post_route_cell_count": post_route.get("cell_count"),
        "die_area_um2": post_route.get("die_area_um2"),
        "wns_ns": wns_ns,
        "tns_ns": _normalize_report_time_ns(finish_data.get("tns_ns"), run_meta),
        "power_uw": power_uw,
        "power_mw": round(power_uw / 1000.0, 6) if power_uw is not None else None,
        "fmax_mhz": timing["fmax_mhz"],
        "worst_slack_ns": timing["worst_slack_ns"],
        "clock_period_min_ns": timing["clock_period_min_ns"],
        "timing_met": timing["timing_met"],
        "timing_corner": timing["timing_corner"],
        # Same key, same construction as the persisted snapshot's, so the runs
        # card (which reads summary_metrics) and the detail panel (which reads
        # this) cannot disagree about the caveats on the same run.
        "timing_note": "; ".join(timing["notes"]) or None,
    }
    sources = {
        "area_um2": stat,
        "cell_count": stat,
        "post_route_area_um2": post_route.get("path"),
        "post_route_cell_count": post_route.get("path"),
        "die_area_um2": post_route.get("path"),
        "wns_ns": finish,
        "tns_ns": finish,
        "power_uw": finish,
        "power_mw": finish,
        "fmax_mhz": finish,
        "worst_slack_ns": finish,
        "clock_period_min_ns": finish,
        "timing_met": finish,
        # Not parsed from an artifact: the corner is a property of the platform
        # config ORFS ran with. Named only when a label was actually derived —
        # claiming a source for a value we don't have is its own small lie.
        "timing_corner": (
            f"platform config ({run_meta.get('platform')})" if metrics["timing_corner"] else None
        ),
    }
    # Completeness is judged on the core PPA fields; fmax/power_mw are derived
    # and may legitimately be absent without the run being "incomplete".
    core = ("area_um2", "cell_count", "wns_ns", "tns_ns", "power_uw")
    missing = [k for k in core if metrics.get(k) is None]
    notes = list(timing["notes"])
    if not finish:
        notes.append("6_finish.rpt not found")
    if not stat:
        notes.append("synth_stat.txt not found")
    bound = _run_stage_bound(run_meta)
    if bound != "finish":
        notes.append(
            f"partial flow (max_stage={bound}): timing/power fields come from the "
            "finish stage and are expected to be missing"
        )

    # Progress fact from the same file trail the status path renders: this
    # run's completed stages out of its planned flow (out-of-plan stages are
    # "skipped" and don't count toward the denominator; PD-retry stages
    # "inherited" from the parent run are completed upstream work, so they
    # count toward the numerator — otherwise a finished retry never reads N/N).
    progress = stage_progress_from_files(run_dir, run_meta)
    planned = [h for h in progress["stage_history"] if h.get("status") != "skipped"]
    done = sum(1 for h in planned if h.get("status") in ("completed", "inherited"))
    stages_completed = f"{done}/{len(planned)}"

    if run_status in ("queued", "running") and missing:
        elapsed_txt = (
            f"{elapsed_sec}s since dispatch" if elapsed_sec is not None else "elapsed unknown"
        )
        notes.append(
            f"run is still {run_status} ({elapsed_txt}, stages {stages_completed}): "
            "missing reports are expected mid-flight — treat this as in progress, "
            "not failed. elapsed_sec is the authoritative clock; your own sense "
            "of elapsed time is not."
        )

    return {
        "status": "ok",
        "run_id": run_meta.get("run_id") or os.path.basename(run_dir),
        "top_module": run_meta.get("top_module"),
        "platform": run_meta.get("platform"),
        # Liveness (dev#75): a caller holding nulls must be able to tell from
        # this ONE response whether to wait or give up. run_status is the
        # reconciled run state; elapsed_sec is the platform's clock (agents
        # have none): dispatch->now while live, the persisted dispatch-to-
        # terminal measurement once finished.
        "run_status": run_status,
        "elapsed_sec": elapsed_sec,
        "stages_completed": stages_completed,
        "metrics": metrics,
        "violations": finish_data.get("violations", {}),
        "sources": sources,
        "complete": len(missing) == 0,
        "missing_fields": missing,
        "parse_notes": notes,
    }
