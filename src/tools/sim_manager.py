"""Isolated, provenance-stamped simulation runs.

Today simulation runs in the workspace ``cwd`` and the VCD from ``$dumpfile``
overwrites the previous one — so sims are neither isolated nor comparable. This
mirrors the synthesis run model (``synth_runs/synth_NNNN/`` + ``index.json`` +
``run_meta.json``) for simulation: every sim gets ``sim_runs/sim_NNNN/`` with
its own VCD, a persisted :class:`SimRun` record, and a stamped provenance block.

The actual compile/run still goes through :func:`run_simulation` (the single
tool) — this module only adds the per-run directory, VCD capture, metadata, and
the run index. Both the REST handler (human click) and the agent tool call the
same entry point, :func:`run_sim_isolated`.
"""
from __future__ import annotations

import json
import os
import time
import re
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.tools.read_waveform import scan_vcd_for_x
from src.tools.run_simulation import resolve_pass_marker, run_simulation

RUNS_DIRNAME = "sim_runs"
INDEX_FILENAME = "index.json"
LATEST_FILENAME = "LATEST"
RUN_META_FILENAME = "run_meta.json"
SIM_LOG_FILENAME = "sim.log"

# Wall-clock budget, in seconds, for EACH of a run's two steps (compile, then
# simulate), so one call can take up to twice this. 60 s fits an RTL unit test.
# A gate-level run of the same testbench is often 10-100x slower (every cell is
# a UDP), so post_synth defaults higher. A caller that knows its testbench is
# long can ask for more, up to SIM_TIMEOUT_MAX; a call that long will outlast
# the tool-call limit of some MCP clients (about 120 s for Codex).
def _env_seconds(name: str, default: int) -> int:
    """A positive int from the environment, else the default (never raises at import)."""
    try:
        value = int(str(os.environ.get(name, "")).strip())
    except ValueError:
        return default
    return value if value > 0 else default


SIM_TIMEOUT_DEFAULT = _env_seconds("SC_SIM_TIMEOUT", 60)
SIM_TIMEOUT_POST_SYNTH = _env_seconds("SC_SIM_TIMEOUT_POST_SYNTH", 110)
SIM_TIMEOUT_MAX = _env_seconds("SC_SIM_TIMEOUT_MAX", 900)


def resolve_sim_timeout(mode: str, requested: Optional[int] = None) -> int:
    """Seconds a run may take: the request (capped at SIM_TIMEOUT_MAX), else the mode's default."""
    if requested is not None and int(requested) > 0:
        return min(int(requested), SIM_TIMEOUT_MAX)
    default = SIM_TIMEOUT_POST_SYNTH if mode == "post_synth" else SIM_TIMEOUT_DEFAULT
    return min(default, SIM_TIMEOUT_MAX)

_ALLOC_LOCK = threading.Lock()
#: Guards the load-modify-save of ``sim_runs/index.json``, exactly as
#: ``synthesis_manager._INDEX_LOCK`` guards its own. Simulations became
#: concurrent when subagents arrived: two ``verify-tb`` children each run a
#: testbench, both finish, both read the index, and the second write drops the
#: first run — a completed simulation that exists on disk and is invisible to
#: the runs API and the UI.
_INDEX_LOCK = threading.Lock()
_PROVENANCE_CACHE: Dict[str, Any] = {}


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
        return {"runs": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("runs", [])
            return data
    except Exception:
        return {"runs": []}


def _save_index(workspace: str, data: Dict[str, Any]) -> None:
    # Written whole, then moved into place. A truncating write leaves a window
    # where the file is half a JSON document, and ``_load_index`` answers a
    # parse failure with ``{"runs": []}`` — so a reader landing in that window
    # is told this workspace has no simulations at all. os.replace is atomic
    # on the same filesystem, so a reader sees either the old index or the new.
    path = _index_path(workspace)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _next_run_id(workspace: str) -> str:
    root = _runs_root(workspace)
    existing = [d for d in os.listdir(root) if re.match(r"sim_\d{4}$", d)]
    if not existing:
        return "sim_0001"
    max_id = max(int(x.split("_")[1]) for x in existing)
    return f"sim_{max_id + 1:04d}"


def _allocate_run_dir(workspace: str) -> tuple[str, str]:
    with _ALLOC_LOCK:
        while True:
            run_id = _next_run_id(workspace)
            run_dir = os.path.join(_runs_root(workspace), run_id)
            try:
                os.makedirs(run_dir, exist_ok=False)
                return run_id, run_dir
            except FileExistsError:
                continue


def _set_latest(workspace: str, run_id: str) -> None:
    with open(_latest_path(workspace), "w", encoding="utf-8") as f:
        f.write(run_id)


def _git_commit() -> Optional[str]:
    if "repoCommit" in _PROVENANCE_CACHE:
        return _PROVENANCE_CACHE["repoCommit"]
    commit = None
    try:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL
        )
        if out.returncode == 0:
            commit = out.stdout.strip()
    except Exception:
        commit = None
    _PROVENANCE_CACHE["repoCommit"] = commit
    return commit


def _iverilog_version() -> Optional[str]:
    if "iverilogVersion" in _PROVENANCE_CACHE:
        return _PROVENANCE_CACHE["iverilogVersion"]
    version = None
    try:
        out = subprocess.run(["iverilog", "-V"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
        first = (out.stdout or out.stderr or "").splitlines()
        if first:
            m = re.search(r"version\s+(\S+)", first[0])
            version = m.group(1) if m else first[0].strip()
    except Exception:
        version = None
    _PROVENANCE_CACHE["iverilogVersion"] = version
    return version


def _verilator_version() -> Optional[str]:
    if "verilatorVersion" in _PROVENANCE_CACHE:
        return _PROVENANCE_CACHE["verilatorVersion"]
    version = None
    try:
        from src.tools.run_linter import _verilator_command

        vc = _verilator_command()
        if vc is not None:
            out = subprocess.run([vc["exe"], "--version"], capture_output=True, text=True, timeout=5,
                                 stdin=subprocess.DEVNULL, env={**os.environ, **(vc.get("env") or {})})
            m = re.search(r"Verilator\s+(\S+)", out.stdout or "")
            version = m.group(1) if m else None
    except Exception:
        version = None
    _PROVENANCE_CACHE["verilatorVersion"] = version
    return version


def _provenance(platform: Optional[str], engine: Optional[str] = None) -> Dict[str, Any]:
    prov = {
        "repoCommit": _git_commit(),
        "iverilogVersion": _iverilog_version(),
        "orfsImageDigest": None,
        "pdk": platform,
        "numCores": None,
    }
    if engine == "verilator":
        prov["verilatorVersion"] = _verilator_version()
    return prov


# Data a testbench loads at RUNTIME with $readmemh/$readmemb. ASCII digit text
# only, which is why ".bin" is deliberately absent — $readmem reads text; raw
# binary is $fread's job, so listing .bin here would encode a factual error.
# ".vcd" and ".log" must NEVER be added: they are run OUTPUT, and copying one
# run's output into another run's directory destroys the isolation this module
# exists to provide.
_DATA_EXTS = {".mem", ".hex", ".vmem", ".dat", ".txt"}


def _stage_data_files(workspace: str, run_dir: str) -> List[Dict[str, Any]]:
    """Copy the workspace's data files into the run dir before compile.

    vvp runs with ``cwd=run_dir``, so a testbench's ``$readmemb("weights.mem", …)``
    — a bare, CWD-relative path — had nothing to open, and the sim silently read
    all-X memory. Every data file the user's ``ignore`` rules didn't exclude gets
    a copy here: at its workspace-relative path (so ``$readmemh("data/w.hex")``
    resolves) and, when its basename is unique across the staged set, at the run
    dir root (the ecosystem convention is to reference data by basename).

    Copies, never links — the run dir stays a self-contained record of what ran.
    The extension allowlist only decides what to STAGE; it never claims to have
    validated a file's format.
    """
    from src.tools import manifest as manifest_mod

    ignore = manifest_mod.stored_ignore(workspace)
    candidates = [
        rel for rel in manifest_mod.iter_workspace_files(workspace, ignore)
        if os.path.splitext(rel)[1].lower() in _DATA_EXTS
    ]
    basename_counts: Dict[str, int] = {}
    for rel in candidates:
        base = os.path.basename(rel)
        basename_counts[base] = basename_counts.get(base, 0) + 1

    staged: List[Dict[str, Any]] = []
    for rel in candidates:
        src = os.path.join(workspace, rel)
        if not os.path.isfile(src):
            continue
        placements: List[str] = []
        for dest_rel in _placements_for(rel, basename_counts):
            dest = os.path.join(run_dir, dest_rel.replace("/", os.sep))
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(src, dest)
            except Exception:
                continue
            placements.append(dest_rel)
        if placements:
            staged.append({"source": rel, "stagedAs": placements})
    return staged


def _placements_for(rel: str, basename_counts: Dict[str, int]) -> List[str]:
    """Where one data file is staged: its relative path, plus the run-dir root
    when its basename is unambiguous (two ``init.mem`` files can't both be the
    root ``init.mem``, and guessing which one wins would be a lie)."""
    base = os.path.basename(rel)
    if rel == base:
        return [rel]
    if basename_counts.get(base, 0) == 1:
        return [rel, base]
    return [rel]


def _find_vcd(run_dir: str) -> Optional[str]:
    """Return the workspace-relative path of the VCD produced in the run dir."""
    candidates = []
    for name in os.listdir(run_dir):
        if name.endswith(".vcd"):
            candidates.append(os.path.join(run_dir, name))
    if not candidates:
        return None
    # Largest VCD is the real dump if several exist.
    return max(candidates, key=lambda p: os.path.getsize(p))


_RUN_STATUS = {
    "test_passed": "passed",
    "test_failed": "failed",
    "sim_failed": "failed",
    "compile_failed": "failed",
}


def _to_run_status(sim_status: str) -> str:
    return _RUN_STATUS.get(sim_status, "failed")


def sim_status_to_outcome(sim_status: Optional[str]) -> Optional[str]:
    """Fallback semantic outcome for a runner that predates the ``outcome`` field
    (e.g. the test fakes). run_simulation itself now always sets ``outcome``."""
    return sim_status


def _persist_resolution_failure(
    workspace: str,
    sim_run_id: str,
    run_dir: str,
    top_module: str,
    mode: str,
    parent_run_id: Optional[str],
    platform: Optional[str],
    res_err: Any,
) -> Dict[str, Any]:
    """Persist a typed post-synth resolution failure as a SimRun card.

    When the run record can't yield a netlist/platform, the caller gets a
    structured, self-describing record (semantic ``outcome`` + optional
    ``recovery``) — not an exception or a leaked traceback — so the IDE renders
    a card and the agent can branch/recover.
    """
    sim_run: Dict[str, Any] = {
        "id": sim_run_id,
        "kind": "sim",
        "status": "failed",
        "createdAt": _now_iso(),
        "top": top_module,
        "pinned": False,
        "parentRunId": parent_run_id,
        "provenance": _provenance(platform),
        "mode": mode,
        "vcdPath": "",
        "xDetected": None,  # nothing ran: no VCD, honestly unknown
        "xScan": None,
        "warnings": [],  # nothing ran, so nothing to warn about
        "stagedDataFiles": [],  # nothing ran, so nothing was staged
        "passMarkerFound": False,
        "passMarker": "",
        "failure": {"type": res_err.code, "firstFailureLine": res_err.message, "timeNs": None},
        "resolvedRunId": None,
        "resolvedNetlist": None,
        "stdcellSource": None,
        "outcome": res_err.code,
        "recovery": res_err.recovery,
        "compileCommand": "",
        "simCommand": "",
        "simStatus": "compile_failed",
        "stdoutTail": "",
        "stderrTail": res_err.message,
        "logTruncated": False,
    }
    _persist_run_meta(run_dir, sim_run)
    _append_to_index(workspace, sim_run)
    _set_latest(workspace, sim_run_id)
    return sim_run


def run_sim_isolated(
    workspace: str,
    verilog_files: List[str],
    top_module: str,
    mode: str = "rtl",
    run_id: Optional[str] = None,
    netlist_file: Optional[str] = None,
    # The manifest's platform: design INTENT. It labels provenance in rtl mode
    # and is a last-resort fallback in post_synth — it never overrides the
    # platform the synthesis run recorded (see the post_synth branch below).
    platform: Optional[str] = None,
    # The caller PINNING the stdcell set, as opposed to ``platform`` above,
    # which is only intent. Used by the escape hatch on the simulation tool:
    # "link against this PDK's models whatever the run recorded".
    platform_override: Optional[str] = None,
    sim_profile: str = "auto",
    # None/"" = resolve from the manifest's passMarker, then the default.
    # An explicit marker still wins (dev#44 precedence chain).
    pass_marker: Optional[str] = None,
    timeout: Optional[int] = None,
    parent_run_id: Optional[str] = None,
    # auto | iverilog | verilator (see run_simulation.SIM_ENGINES).
    engine: str = "auto",
    _runner=run_simulation,
) -> Dict[str, Any]:
    """Run a simulation in its own ``sim_runs/sim_NNNN/`` directory.

    ``verilog_files`` are workspace-relative (or absolute) source paths. The
    compile/run executes with ``cwd`` set to the new run directory, so the
    ``$dumpfile`` VCD and the compiled ``a.out`` land inside it and never
    collide with other runs. Returns a :class:`SimRun`-shaped dict (camelCase,
    per data-model.md) plus the raw simulation log fields.

    In ``post_synth`` mode the netlist, top and **platform** come from the
    synthesis run's sim contract — the record of what was actually built.
    ``platform`` here is only the caller's intent (the manifest's field) and is
    used solely when the run recorded no platform of its own.
    """
    _ensure_dir(workspace)
    sim_run_id, run_dir = _allocate_run_dir(workspace)

    abs_files: List[str] = []
    for f in verilog_files:
        abs_files.append(f if os.path.isabs(f) else os.path.join(workspace, f))

    abs_netlist = None
    if netlist_file:
        abs_netlist = netlist_file if os.path.isabs(netlist_file) else os.path.join(workspace, netlist_file)

    # Post-synth resolution reads the synthesis run's authoritative *sim
    # contract* from the WORKSPACE run record (issue #52) — never re-discovered
    # under the isolated exec cwd (run_dir). The one resolver serves both the
    # isolated path (here) and the non-isolated run_simulation path. We resolve
    # here and forward the ABSOLUTE netlist + platform so run_simulation does not
    # re-resolve under cwd; cwd=run_dir stays purely for iverilog/vvp execution.
    forward_run_id = run_id
    resolved_run_id: Optional[str] = None
    resolved_netlist: Optional[str] = None
    stdcell_source: Optional[str] = None
    if mode == "post_synth":
        from src.tools.sim_contract import resolve_post_synth

        # ``platform`` reaching here is the MANIFEST's platform (both callers —
        # the run_simulation wrapper and the IDE's Simulate button — pass it as
        # intent; a caller PINNING a PDK passes platform_override). The manifest is
        # design intent, defaults to sky130hd, and synthesis never writes the
        # real platform back to it; the run's sim contract is the record of what
        # was actually synthesised. Linking an asap7 gate netlist against
        # sky130 stdcell models is a hardware-correctness bug, so intent goes in
        # as ``fallback_platform`` — used only if the run recorded none.
        resolution, res_err = resolve_post_synth(
            workspace=workspace,
            run_id=run_id,
            netlist_file=netlist_file,
            platform=platform_override,
            fallback_platform=platform,
        )
        if res_err is not None:
            # Typed, semantic failure — a SimRun card, never a leaked traceback.
            return _persist_resolution_failure(
                workspace, sim_run_id, run_dir, top_module, mode,
                parent_run_id, platform, res_err,
            )
        abs_netlist = resolution.netlist_abs
        platform = resolution.platform
        resolved_run_id = resolution.resolved_run_id
        resolved_netlist = resolution.resolved_netlist
        stdcell_source = resolution.stdcell_source
        forward_run_id = None  # already resolved; don't re-resolve under cwd

    # Resolve the marker HERE, against the real workspace: the runner executes
    # with cwd=run_dir (no manifest there), and the runner contract does not
    # carry `workspace` — so run_simulation's own fallback would look in the
    # wrong directory. Explicit arg > manifest passMarker > default (dev#44).
    pass_marker = resolve_pass_marker(pass_marker, workspace)

    # Runtime data ($readmem*) must be in place BEFORE the run — vvp's cwd is
    # the run dir, not the workspace.
    staged_data = _stage_data_files(workspace, run_dir)

    created_at = _now_iso()
    _t0 = time.monotonic()
    # What this run is ABOUT, hashed before it starts: the report compares
    # these against the workspace later to say whether the verdict still
    # describes the design (src/reports/inputs.py). Never fatal.
    try:
        from src.reports.inputs import manifest_roles, snapshot_files

        input_snapshot = snapshot_files(
            workspace,
            list(abs_files) + ([abs_netlist] if abs_netlist else [])
            + [d["source"] for d in staged_data if d.get("source")],
            roles=manifest_roles(workspace),
        )
    except Exception:
        input_snapshot = None
    log_abs = os.path.join(run_dir, SIM_LOG_FILENAME)
    timeout = resolve_sim_timeout(mode, timeout)
    sim_result = _runner(
        verilog_files=abs_files,
        top_module=top_module,
        cwd=run_dir,
        mode=mode,
        run_id=forward_run_id,
        netlist_file=abs_netlist,
        platform=platform,
        sim_profile=sim_profile,
        pass_marker=pass_marker,
        timeout=timeout,
        log_path=log_abs,
        engine=engine,
    )
    # What actually ran. Legacy/fake runners that predate the field ran Icarus.
    ran_engine = sim_result.get("engine") or ("iverilog" if "engine" not in sim_result else None)

    vcd_abs = _find_vcd(run_dir)
    vcd_rel = os.path.relpath(vcd_abs, workspace) if vcd_abs else ""

    # X-propagation warning surface (dev#76): `x !== x` is FALSE, so a
    # testbench comparing undefined values silently passes — the VCD is the
    # one artifact that shows it. This NEVER changes the verdict (invariant 4:
    # no ambiguous verdicts — the pass/fail stays what the testbench printed);
    # it adds honest state beside it. No VCD -> fields stay None (unknown, not
    # a fake false); an oversized VCD is scanned up to the budget and says it
    # was partial, an unreadable one reports "skipped" — never a pretend full scan.
    x_scan: Optional[Dict[str, Any]] = None
    if vcd_abs and ran_engine == "verilator":
        # Verilator is 2-state: x/z are never simulated, so a scan would always
        # come back clean. "Clean" would be a lie; say it does not apply.
        x_scan = {"status": "not applicable (verilator is 2-state; x/z are not simulated)"}
    elif vcd_abs:
        try:
            x_scan = scan_vcd_for_x(vcd_abs)
        except Exception:
            x_scan = {"status": "skipped (scan error)"}
    x_detected: Optional[bool] = None
    if x_scan is not None and x_scan.get("status") == "scanned":
        # A partial scan that found X is still a finding; a partial scan that
        # found none reports status "partial" and leaves this None (unknown).
        x_detected = bool(x_scan.get("xDetected"))

    status = _to_run_status(sim_result.get("status", "compile_failed"))
    failure = None
    if status == "failed":
        failure = {
            "type": sim_result.get("failure_type") or sim_result.get("status"),
            "firstFailureLine": sim_result.get("first_failure_line"),
            "timeNs": _extract_time_ns(sim_result.get("first_failure_line")),
        }
        if failure["type"] == "test_failed" and not sim_result.get("pass_marker_found"):
            marker = sim_result.get("pass_marker") or "TEST PASSED"
            failure["hint"] = (
                (f'The run finished, but no line reported a failure: this verdict rests only on the '
                 f'pass marker "{marker}" never being printed. '
                 if not failure["firstFailureLine"] else
                 f'The pass marker "{marker}" was never printed. ')
                + f'If the testbench checks its outputs and they all passed, make it print "{marker}" '
                "at the end, or rerun with pass_marker set to the line it prints on success. A "
                "testbench that checks nothing cannot pass."
            )
        if failure["type"] == "timeout":
            failure["hint"] = (
                f"Stopped at the {timeout} s limit. A hung testbench (no $finish, a "
                "clock that never toggles) times out at any limit; a long one (many "
                "vectors, a gate-level run) finishes if you rerun with timeout_sec, "
                f"up to {SIM_TIMEOUT_MAX}."
            )

    # The x-blind pass (rule R1). `x !== x` is FALSE in Verilog, so a testbench
    # that compares a checked output against an undefined expected value counts
    # the mismatch as a match and prints its pass marker. The rule telling an
    # agent to guard those comparisons with `$isunknown` lived only in an
    # embedded prompt that was never loaded, so it has never once run. Here it
    # is a field instead: a run that PASSED while its own waveform carried x/z
    # after t=0 is flagged, with the evidence already beside it (`xDetected`,
    # `xScan`). It is a warning, never a verdict — the status stays exactly what
    # the testbench said (invariant 4), and a run with no VCD or a skipped scan
    # is not flagged, because unknown is not the same as clean.
    warnings: List[str] = []
    if status == "passed" and x_detected is True:
        warnings.append("x-blind-pass")
    # engine='auto' switched simulators. Not a problem, but the agent must know
    # the run was 2-state (engineFallback carries the iverilog line that forced it).
    if sim_result.get("engine_fallback"):
        warnings.append("engine-fallback")

    sim_run: Dict[str, Any] = {
        "id": sim_run_id,
        "kind": "sim",
        "status": status,
        "createdAt": created_at,
        "finishedAt": _now_iso(),
        "elapsedSec": round(time.monotonic() - _t0, 3),
        # {"files": [{path, role, sha256}]} or absent when hashing failed.
        **({"inputs": {"files": input_snapshot}} if input_snapshot is not None else {}),
        "top": top_module,
        "pinned": False,
        "parentRunId": parent_run_id,
        "provenance": _provenance(platform, ran_engine),
        "mode": mode,
        # The simulator that actually ran (None: the run never reached one).
        "engine": ran_engine,
        # Set when engine='auto' switched from iverilog to verilator, with the
        # iverilog line that forced it. None = no switch.
        "engineFallback": sim_result.get("engine_fallback"),
        "vcdPath": vcd_rel,
        # Warning surface, not a verdict: x/z seen in the VCD after t=0.
        # None = no VCD (or scan skipped) — honestly unknown, never false.
        "xDetected": x_detected,
        "xScan": x_scan,
        # Empty list = looked and found nothing to warn about, never absent.
        "warnings": warnings,
        # Evidence: exactly which data files this run could see, and where.
        "stagedDataFiles": staged_data,
        # run_simulation reports the marker it actually grepped (post manifest/
        # default resolution); the raw argument is only a fallback for legacy
        # runners that predate the field. "" = honestly unknown, never a guess.
        "passMarkerFound": bool(sim_result.get("pass_marker_found")),
        "passMarker": sim_result.get("pass_marker") or pass_marker or "",
        "failure": failure,
        # The budget this run had (compile and simulate each), in seconds.
        "timeoutSec": timeout,
        # Honest echo of what post-synth resolution actually ran (invariant #4):
        # which run, which gate netlist (workspace-relative), which stdcell set.
        # The IDE renders it; the agent (which can't see the tree) reasons on it.
        "resolvedRunId": resolved_run_id,
        "resolvedNetlist": resolved_netlist,
        "stdcellSource": stdcell_source,
        # Semantic outcome + native recovery propagated from the run (e.g.
        # stdcell_cache_missing -> a bootstrap action the IDE/agent can invoke).
        "outcome": sim_result.get("outcome") or sim_status_to_outcome(sim_result.get("status")),
        "recovery": sim_result.get("recovery"),
        "stdcellBootstrapAttempted": sim_result.get("stdcell_bootstrap_attempted"),
        "stdcellBootstrapResult": sim_result.get("stdcell_bootstrap_result"),
        "compileCommand": sim_result.get("compile_command") or "",
        "simCommand": sim_result.get("sim_command") or "",
        # raw log surfaces for the console (not part of the frozen RunBase, but
        # handy and harmless to carry on the record).
        "simStatus": sim_result.get("status"),
        "stdoutTail": sim_result.get("stdout_tail", ""),
        "stderrTail": sim_result.get("stderr_tail", ""),
        "logTruncated": bool(sim_result.get("log_truncated")),
    }
    # Advertise the full log only when it is really there: run_simulation has
    # early returns (bad mode/profile, post-synth resolution errors) that never
    # reach the toolchain and so produce no streams to write. WORKSPACE-relative
    # like every sibling path on this record (vcdPath, resolvedNetlist): a bare
    # basename was unreadable through read_file, which resolves against the
    # workspace root — the durable evidence existed and no tool could open it.
    if os.path.exists(log_abs):
        sim_run["logFile"] = os.path.relpath(log_abs, workspace).replace(os.sep, "/")

    _persist_run_meta(run_dir, sim_run)
    _append_to_index(workspace, sim_run)
    _set_latest(workspace, sim_run_id)
    return sim_run


_TIME_RE = re.compile(r"(?:t\s*=\s*|@\s*|time\s*)(\d+)\s*ns", re.IGNORECASE)


def _extract_time_ns(line: Optional[str]) -> Optional[int]:
    if not line:
        return None
    m = _TIME_RE.search(line)
    return int(m.group(1)) if m else None


def _persist_run_meta(run_dir: str, sim_run: Dict[str, Any]) -> None:
    with open(os.path.join(run_dir, RUN_META_FILENAME), "w", encoding="utf-8") as f:
        json.dump(sim_run, f, indent=2)


def _read_run_meta(run_dir: str) -> Dict[str, Any]:
    path = os.path.join(run_dir, RUN_META_FILENAME)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _index_entry(sim_run: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "run_id": sim_run["id"],
        "status": sim_run["status"],
        "created_at": sim_run["createdAt"],
        "updated_at": _now_iso(),
        "top": sim_run.get("top"),
        "mode": sim_run.get("mode"),
        "pinned": sim_run.get("pinned", False),
        "parentRunId": sim_run.get("parentRunId"),
    }


def _append_to_index(workspace: str, sim_run: Dict[str, Any]) -> None:
    # Read and write under one lock: two concurrent children that both read
    # before either writes would each save a list missing the other's run.
    with _INDEX_LOCK:
        index = _load_index(workspace)
        index["runs"] = [r for r in index.get("runs", []) if r.get("run_id") != sim_run["id"]]
        index["runs"].append(_index_entry(sim_run))
        _save_index(workspace, index)


def get_sim_run_dir(workspace: str, run_id: Optional[str]) -> Optional[str]:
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


def get_sim_run(workspace: str, run_id: str) -> Optional[Dict[str, Any]]:
    run_dir = get_sim_run_dir(workspace, run_id)
    if not run_dir:
        return None
    meta = _read_run_meta(run_dir)
    return meta or None


def list_sim_runs(workspace: str) -> List[Dict[str, Any]]:
    """Newest-first list of :class:`SimRun` records."""
    if not os.path.isdir(os.path.join(workspace, RUNS_DIRNAME)):
        return []
    index = _load_index(workspace)
    # run_id tie-breaker: two runs can share a created_at at clock granularity,
    # and a stable sort would then leave them oldest-first. Numeric, so the
    # ordering survives the sim_9999 -> sim_10000 id-width change.
    def _ordinal(item: Dict[str, Any]) -> int:
        try:
            return int(str(item.get("run_id", "")).rsplit("_", 1)[1])
        except (IndexError, ValueError):
            return 0

    runs = sorted(
        index.get("runs", []),
        key=lambda x: (x.get("created_at") or "", _ordinal(x)),
        reverse=True,
    )
    out: List[Dict[str, Any]] = []
    for item in runs:
        run_id = item.get("run_id")
        if not run_id:
            continue
        run_dir = os.path.join(_runs_root(workspace), run_id)
        if not os.path.exists(run_dir):
            continue
        meta = _read_run_meta(run_dir)
        if meta:
            # Reflect any pin toggles persisted to the index.
            meta["pinned"] = item.get("pinned", meta.get("pinned", False))
            out.append(meta)
    return out


def set_sim_run_pinned(workspace: str, run_id: str, pinned: bool) -> Optional[Dict[str, Any]]:
    run_dir = get_sim_run_dir(workspace, run_id)
    if not run_dir:
        return None
    meta = _read_run_meta(run_dir)
    if not meta:
        return None
    meta["pinned"] = pinned
    _persist_run_meta(run_dir, meta)

    index = _load_index(workspace)
    for r in index.get("runs", []):
        if r.get("run_id") == run_id:
            r["pinned"] = pinned
    _save_index(workspace, index)
    return meta
