import os
import re
import shutil
import signal
import subprocess
import tempfile
from typing import Any, Dict, List, Optional

from src.platform_engines.sandbox import untrusted_env, wrap_argv
from src.tools.stdcells import (
    ensure_stdcells,
    get_asap7_compat_model_files,
    has_pinned_source,
    resolve_stdcell_models,
    stdcell_root,
)


PASS_MARKER_DEFAULT = "TEST PASSED"


def resolve_pass_marker(explicit: Optional[str], workspace: str) -> str:
    """Precedence: explicit per-call marker > manifest ``passMarker`` > default.

    A design's pass criterion is a property of the design (manifest, invariant
    1), not of the invocation — the per-call argument silently disagreeing
    with what agent testbenches actually print ("TEST_PASS" vs "TEST PASSED")
    turned genuine passes into reported failures (dev#44). The manifest read
    is the raw stored field (no reconcile) — one string, not a rescan.
    """
    if explicit:
        return explicit
    from src.tools.manifest import stored_pass_marker

    return stored_pass_marker(workspace) or PASS_MARKER_DEFAULT


def _is_stdcell_cache_error(exc: Exception) -> bool:
    msg = str(exc or "")
    return ("Standard-cell cache missing" in msg) or ("No stdcell model files found" in msg)


def _hosted() -> bool:
    from src.platform_engines.settings import get_settings

    return get_settings().hosted


def _stdcell_bootstrap_hint(platform: Optional[str], bootstrap_attempted: bool = False) -> str:
    pf = platform or "<platform>"
    root = stdcell_root()
    populate = f'PYTHONPATH=. python scripts/bootstrap_stdcells.py --workspace "{root}" --platform {pf}.'
    if bootstrap_attempted:
        return (
            "Standard-cell models are missing for post-synthesis simulation, and this "
            "run's download of them failed (the run's stdcell bootstrap result says why). They are "
            "baked into the backend image only on hosted; on this install, populate "
            f"them with: {populate}"
        )
    return (
        "Standard-cell models are missing for post-synthesis simulation. They are "
        "baked into the backend image on hosted, so there this should never happen "
        f"— report it. On a local install, populate them with: {populate}"
    )


def _tail_text(text: str, max_lines: int, max_chars: int) -> Dict[str, Any]:
    lines = text.splitlines()
    truncated = len(lines) > max_lines or len(text) > max_chars
    tail_lines = lines[-max_lines:] if lines else []
    out = "\n".join(tail_lines)
    if len(out) > max_chars:
        out = out[-max_chars:]
        truncated = True
    return {"text": out, "truncated": truncated}


def _write_full_log(log_path: str, comp: Dict[str, Any], sim: Optional[Dict[str, Any]]) -> None:
    """Persist the un-truncated compile/run streams next to the run.

    The tails on the run record serve the quick-read path and lose the head of
    every long stream; this is the recoverable evidence. Best-effort: a log we
    cannot write must never fail the simulation — the caller advertises the log
    only when the file actually exists.
    """
    def _section(title: str, res: Dict[str, Any]) -> str:
        return (
            f"=== {title} ===\n"
            f"$ {res.get('command') or ''}\n"
            f"--- stdout ---\n{res.get('stdout') or ''}\n"
            f"--- stderr ---\n{res.get('stderr') or ''}\n"
        )

    try:
        parent = os.path.dirname(os.path.abspath(log_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(log_path, "w", encoding="utf-8", errors="replace") as f:
            f.write(_section("COMPILE", comp))
            if sim is not None:
                f.write("\n" + _section("RUN", sim))
    except Exception:
        pass


def _extract_unresolved_cells(stderr: str) -> List[str]:
    patterns = [
        re.compile(r"Unknown module type:\s*([a-zA-Z_][\w$]*)", re.IGNORECASE),
        re.compile(r"module\s+([a-zA-Z_][\w$]*)\s+is\s+undefined", re.IGNORECASE),
        re.compile(r"Unresolved\s+module\s+([a-zA-Z_][\w$]*)", re.IGNORECASE),
    ]
    found = set()
    for pat in patterns:
        for m in pat.finditer(stderr or ""):
            found.add(m.group(1))
    return sorted(found)


def _extract_sky130_required_modules(netlist_path: str) -> List[str]:
    try:
        with open(netlist_path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return []
    names = sorted(set(re.findall(r"\b(sky130_fd_sc_hd__[A-Za-z0-9_]+)\b", text)))
    return names


def _extract_asap7_required_modules(netlist_path: str) -> List[str]:
    try:
        with open(netlist_path, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return []
    return sorted(set(re.findall(r"\b([A-Za-z0-9_]+_ASAP7_75t_R)\b", text)))


def _collect_defined_modules(file_paths: List[str]) -> set[str]:
    mods: set[str] = set()
    pat = re.compile(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_$]*)\b")
    for fpath in file_paths:
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                txt = f.read()
        except Exception:
            continue
        for m in pat.finditer(txt):
            mods.add(m.group(1))
    return mods


def _strip_modules(src_path: str, drop: set, out_path: str) -> bool:
    """Copy ``src_path`` to ``out_path`` minus whole ``module <name> … endmodule``
    blocks whose name is in ``drop``. Returns False if nothing was stripped.

    Verilog modules do not nest, so a line-wise scan is exact here: the vendor
    ASAP7 libraries are generated files with one ``module``/``endmodule`` pair
    per cell, each at the start of its line.
    """
    start = re.compile(r"^\s*module\s+([A-Za-z_][A-Za-z0-9_$]*)\b")
    end = re.compile(r"^\s*endmodule\b")
    try:
        with open(src_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
    except Exception:
        return False

    kept, skipping, stripped = [], False, False
    for line in lines:
        if skipping:
            if end.match(line):
                skipping = False
            continue
        m = start.match(line)
        if m and m.group(1) in drop:
            skipping, stripped = True, True
            continue
        kept.append(line)

    if not stripped:
        return False
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.writelines(kept)
    except Exception:
        return False
    return True


def _asap7_compat_stdcell_files(stdcells: List[str], netlist_path: str,
                                scratch_dir: Optional[str] = None) -> List[str]:
    """Gate-level ASAP7 cell set: behavioral overrides first, vendor library for
    the rest.

    The compat models exist because the vendor SEQ cells rely on delayed/timing
    -check behavior Icarus does not implement, which leaves QN stuck at X. So an
    override must actually take effect — including on the fallback path, where
    the netlist needs sequential cells the compat set does not cover and the
    full SEQ library has to come back in.

    Emitting SEQ *and* compat together is what the old code did, and iverilog
    rejects it outright ("'DFFASRHQNx1_ASAP7_75t_R' has already been declared in
    this scope") — so ASAP7 post-synth simulation could not compile at all for
    any netlist wider than the compat set. Strip the overridden cells out of a
    scratch copy of SEQ instead: the override wins, every other cell still comes
    from the vendor library, and no module is declared twice. If the strip
    cannot be written, fall back to SEQ alone — a sim that runs on unmodified
    vendor cells beats one that does not compile.
    """
    compat = get_asap7_compat_model_files()
    seq_file = None
    base = []
    for fpath in stdcells:
        name = os.path.basename(fpath)
        if name == "asap7sc7p5t_SEQ_RVT_TT_220101.v":
            seq_file = fpath
            continue
        if name in {"dff.v", "empty.v"}:
            continue
        base.append(fpath)

    required = set(_extract_asap7_required_modules(netlist_path))
    available = _collect_defined_modules(base + compat)
    missing = sorted([m for m in required if m not in available])
    if not (missing and seq_file):
        return base + compat

    # Fallback: the netlist needs cells only SEQ defines. Keep the overrides by
    # removing the cells they replace from a scratch copy of SEQ.
    overridden = _collect_defined_modules(compat) & _collect_defined_modules([seq_file])
    if overridden and scratch_dir:
        stripped_seq = os.path.join(scratch_dir, "asap7_seq_stripped.v")
        if _strip_modules(seq_file, overridden, stripped_seq):
            return base + [stripped_seq] + compat
    if overridden:
        # Cannot strip — vendor library alone, so the compile still succeeds.
        return base + [seq_file]
    return base + [seq_file] + compat


# Simulation engines. Icarus is the default and the only gate-level engine:
# 4-state (x/z are real values, which xDetected / x-blind-pass rely on), fast to
# compile, and it runs the PDKs' UDP-based stdcell models. Verilator is the
# escape hatch for SystemVerilog testbenches Icarus refuses ("sorry: ... not
# supported"): it compiles them, but it is 2-state (x/z never appear) and takes
# seconds to build instead of milliseconds.
SIM_ENGINES = ("auto", "iverilog", "verilator")

# iverilog's own words for "valid SystemVerilog I don't implement". Every one of
# these is a tool limit, not a design error, so it is the one compile failure
# where trying the other engine is the honest next step.
_IVERILOG_UNSUPPORTED_RE = re.compile(r"sorry:|not (?:yet )?supported", re.IGNORECASE)


def _iverilog_unsupported_line(stderr: str) -> Optional[str]:
    """First line of an iverilog compile failure that is a tool limitation."""
    for line in (stderr or "").splitlines():
        if _IVERILOG_UNSUPPORTED_RE.search(line):
            return line.strip()
    return None


def _verilator_exe() -> Optional[Dict[str, Any]]:
    # One discovery rule for lint and sim (Windows MSYS2 verilator_bin included).
    from src.tools.run_linter import _verilator_command

    return _verilator_command()


def _resolve_sim_engine(engine: str, mode: str) -> Dict[str, Any]:
    """{"engine": "iverilog"|"verilator"} or {"error": msg, "outcome": code}."""
    engine = (engine or "auto").lower()
    if engine not in SIM_ENGINES:
        return {"error": f"Unsupported engine: {engine}. Supported: {', '.join(SIM_ENGINES)}.",
                "outcome": "compile_failed"}
    have_iverilog = shutil.which("iverilog") is not None
    have_verilator = _verilator_exe() is not None
    if engine == "verilator" and mode == "post_synth":
        return {"error": ("engine='verilator' cannot run post_synth: gate-level simulation needs "
                          "4-state x propagation and the PDK's UDP-based stdcell models, and "
                          "Verilator is 2-state with no UDP support. Use engine='iverilog' "
                          "(or 'auto') for gate-level runs."),
                "outcome": "engine_unsupported"}
    if engine == "auto":
        if have_iverilog or mode == "post_synth":
            return {"engine": "iverilog"}
        if have_verilator:
            return {"engine": "verilator"}
        return {"error": "No simulator installed (need iverilog or verilator in PATH).",
                "outcome": "engine_unavailable"}
    if engine == "verilator" and not have_verilator:
        return {"error": "Simulation engine 'verilator' is not installed on this server.",
                "outcome": "engine_unavailable"}
    if engine == "iverilog" and not have_iverilog:
        return {"error": "Simulation engine 'iverilog' is not installed on this server.",
                "outcome": "engine_unavailable"}
    return {"engine": engine}


def _write_filelist(compile_files: List[str], cwd: str, prefix: str):
    """(path, None) or (None, error message)."""
    filelist = None
    try:
        fd, filelist = tempfile.mkstemp(prefix=prefix, suffix=".f", dir=cwd, text=True)
        os.close(fd)
        with open(filelist, "w", encoding="utf-8") as f:
            for src in compile_files:
                # Normalize slashes for portable filelist parsing on Windows.
                f.write(os.path.abspath(src).replace("\\", "/") + "\n")
        return filelist, None
    except Exception as exc:
        _remove_quietly(filelist)
        return None, f"Failed to prepare compile file list: {exc}"


def _remove_quietly(path: Optional[str]) -> None:
    if path:
        try:
            os.remove(path)
        except Exception:
            pass


def _kill_group(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if os.name != "nt":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _run_compile_cmd(cmd: List[str], cwd: str, timeout: int, filelist: Optional[str],
                     env_extra: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    # Own process group: a Verilator build is a tree (verilator -> make -> g++
    # jobs). subprocess.run's timeout kills only the direct child, which would
    # leave the compilers running and writing into the run dir after we have
    # already reported "timed out". On timeout the whole group goes.
    popen_kwargs: Dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    proc: Optional[subprocess.Popen] = None
    try:
        # Sandboxed: `include / $readmem paths are user-controlled (see sandbox.py).
        proc = subprocess.Popen(wrap_argv(cmd, cwd), cwd=cwd, env=untrusted_env(cwd, env_extra),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                stdin=subprocess.DEVNULL, **popen_kwargs)
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except Exception:
            stdout, stderr = "", ""
        return {
            "returncode": -1,
            "stdout": _as_text(stdout),
            "stderr": _join_lines(_as_text(stderr), f"Compilation timed out after {timeout}s."),
            "command": " ".join(cmd),
        }
    except Exception as exc:
        _kill_group(proc)
        return {
            "returncode": -1,
            "stdout": "",
            "stderr": f"Compilation execution error: {exc}",
            "command": " ".join(cmd),
        }
    finally:
        _remove_quietly(filelist)
    return {
        "returncode": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "command": " ".join(cmd),
    }


def _compile(
    compile_files: List[str],
    output_executable: str,
    cwd: str,
    timeout: int,
    top_module: str = "",
) -> Dict[str, Any]:
    include_dirs = sorted({os.path.dirname(os.path.abspath(p)) for p in compile_files if p})
    include_args: List[str] = []
    for inc in include_dirs:
        include_args.extend(["-I", inc])
    filelist, err = _write_filelist(compile_files, cwd, "iverilog_")
    if err:
        return {"returncode": -1, "stdout": "", "stderr": err,
                "command": "iverilog (filelist generation)"}

    # -s pins the simulation root. Without it iverilog elaborates EVERY
    # un-instantiated module as a root — with two testbenches in the workspace
    # both would run interleaved in one simulation. The chosen top makes
    # "simulate this testbench" true; unchosen TBs become dead code.
    top_args = ["-s", top_module] if top_module else []
    # -gsupported-assertions: iverilog cannot elaborate a CONCURRENT assertion and
    # refuses the whole compile over one ("sorry: concurrent_assertion_item not
    # supported"). Inline `assert property` in production RTL is normal practice,
    # so without this such a design cannot be simulated at all. This flag skips
    # the assertions iverilog can't do while keeping every one it CAN — critically
    # the IMMEDIATE `assert (expr) else $fatal(...)` that self-checking testbenches
    # are built on (prompts/architect.py tells agents to write exactly that).
    #
    # NOT -gno-assertions: measured on iverilog 12.0, that flag also silences
    # immediate assertions, so a testbench asserting `y == 9` against a DUT
    # producing 4 exits 0 and prints its pass marker. A self-checking TB that
    # cannot fail is worse than no testbench.
    #
    # Trade-off that remains: concurrent assertions go unchecked here — that is
    # sby's job (formal), not the simulator's. Properties using sequence operators
    # iverilog's parser rejects outright (e.g. `|=>`) stay a syntax error; this
    # flag only covers what iverilog parses but can't elaborate.
    cmd = ["iverilog", "-g2012", "-gsupported-assertions"] + include_args + top_args + ["-o", output_executable, "-f", filelist]
    return _run_compile_cmd(cmd, cwd, timeout, filelist)


VERILATOR_MDIR = "obj_dir"


def verilator_executable(cwd: str, top_module: str) -> str:
    return os.path.join(cwd, VERILATOR_MDIR, f"V{top_module or 'sim'}")


def _compile_verilator(
    compile_files: List[str],
    cwd: str,
    timeout: int,
    top_module: str = "",
) -> Dict[str, Any]:
    """Build a self-running simulation binary with ``verilator --binary``.

    Flags, each one load-bearing:
      --assert   Verilator DROPS every assert() without it. A testbench whose
                 only check is `assert (dut == gold) else $error(...)` then
                 passes a wrong design silently (measured on the EEE 525 GCN
                 testbench). Never build without it.
      --timing   delays, `wait`, `@(...)` and fork/join in the testbench.
      --trace    $dumpfile/$dumpvars write the VCD the platform reads; without
                 it they are no-ops and the run has no waveform.
      -Wno-fatal / -Wno-lint / -Wno-style
                 a simulation must not refuse a design over lint warnings that
                 Icarus accepts; linter_tool is where those are reported.
      --relative-includes, and NO -I per source directory
                 Verilator treats every -I directory as a module LIBRARY too, so
                 -I <source dir> would let it silently load a file the caller
                 left out of the compile set (and outside the run's input
                 snapshot). `include resolves beside the including file instead,
                 the same rule linter_tool uses.
    The build runs make + the C++ compiler inside the same sandbox as iverilog,
    writing only under <run dir>/obj_dir.
    """
    vc = _verilator_exe()
    if vc is None:
        return {"returncode": -1, "stdout": "",
                "stderr": "Simulation engine 'verilator' is not installed on this server.",
                "command": "verilator"}
    filelist, err = _write_filelist(compile_files, cwd, "verilator_")
    if err:
        return {"returncode": -1, "stdout": "", "stderr": err,
                "command": "verilator (filelist generation)"}
    exe = verilator_executable(cwd, top_module)
    cmd = [vc["exe"], "--binary", "--assert", "--timing", "--trace",
           "-Wno-fatal", "-Wno-lint", "-Wno-style", "--relative-includes",
           "-j", "0", "--Mdir", os.path.join(cwd, VERILATOR_MDIR),
           "-o", os.path.basename(exe)]
    if top_module:
        cmd += ["--top-module", top_module]
    cmd += ["-f", filelist]
    return _run_compile_cmd(cmd, cwd, timeout, filelist, env_extra=vc.get("env") or None)


def _as_text(data: Any) -> str:
    """Partial output carried by a TimeoutExpired.

    Even with text=True, CPython hands back BYTES (or None) for the output read
    before the deadline, so decode here rather than trusting the type."""
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return str(data)


def _join_lines(head: str, tail: str) -> str:
    head = head.rstrip("\n")
    return f"{head}\n{tail}" if head else tail


def _simulate(output_executable: str, cwd: str, timeout: int, engine: str = "iverilog") -> Dict[str, Any]:
    # A Verilator build IS the simulator: run the binary itself.
    cmd = [output_executable] if engine == "verilator" else ["vvp", output_executable]
    try:
        # The testbench is user code: $fopen/$fgets/$fwrite reach any path the
        # process can, so vvp runs confined to the workspace with no network and
        # no backend env (see src/platform_engines/sandbox.py).
        proc = subprocess.run(wrap_argv(cmd, cwd), cwd=cwd, env=untrusted_env(cwd), capture_output=True,
                              text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        # Keep what the testbench printed before it hung. A regression bench that
        # runs many tests in sequence reports each one as it finishes; dropping
        # that output leaves the agent with "timed out" and no idea which test
        # never terminated, which is exactly what it needs to debug.
        return {
            "returncode": -1,
            "stdout": _as_text(exc.stdout),
            "stderr": _join_lines(_as_text(exc.stderr), f"Simulation timed out after {timeout}s."),
            "command": " ".join(cmd),
        }
    except Exception as exc:
        return {"returncode": -1, "stdout": "", "stderr": f"Simulation execution error: {exc}", "command": " ".join(cmd)}

    return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr, "command": " ".join(cmd)}


# A $readmem that cannot open its data file reports on STDOUT and vvp still
# exits 0 (verified, iverilog 12.0: "ERROR: tb.v:4: $readmemb: Unable to open
# weights.mem for reading."). The memory stays all-X, and a testbench that does
# not self-check prints its pass marker anyway — so without this the run records
# test_passed on garbage. A run whose input data never loaded did not pass.
# Verilator's form ("%Error: tb.v:4: $readmem file not found") is fatal there,
# so the run already fails; matching it too gives it the same failure type.
_READMEM_OPEN_FAIL_RE = re.compile(
    r"\$readmem[bh]?\s*:\s*Unable to open|\$readmem file not found", re.IGNORECASE)


def _data_load_failed(stdout: str, stderr: str) -> bool:
    return bool(_READMEM_OPEN_FAIL_RE.search(f"{stdout or ''}\n{stderr or ''}"))


_FAILURE_WORD_RE = re.compile(r"\b(fail|fails|failed|failure|failures|mismatch|mismatches|errors?)\b", re.IGNORECASE)
# A line that also says it passed, or counts zero failures, is not a failure report.
_NOT_A_FAILURE_RE = re.compile(
    r"\bpass(ed|es)?\b|\bno (errors?|failures?|mismatch(es)?)\b|\b0 (errors?|failures?|failed|mismatch(es)?)\b"
    r"|\b(errors?|failures?|failed|mismatch(es)?)\s*[:=]\s*0\b",
    re.IGNORECASE)
# A nonzero failure count is a failure report even on a line that also counts passes
# ("0 passed, 3 failed", "errors=0, mismatches=4").
_NONZERO_FAILURE_RE = re.compile(
    r"\b[1-9]\d*\s+(fail|fails|failed|failures?|errors?|mismatch(es)?)\b"
    r"|\b(fail(ed|ures?)?|errors?|mismatch(es)?)\s*[:=]\s*[1-9]",
    re.IGNORECASE)
# Section headers name what is being tested, they report nothing.
_HEADER_RE = re.compile(r"^\s*(\*{2,}|={2,}|-{3,}|#{2,})")


def _first_reported_failure(text: str) -> Optional[str]:
    for line in text.splitlines():
        if not _FAILURE_WORD_RE.search(line):
            continue
        if _NONZERO_FAILURE_RE.search(line):
            return line.strip()
        if _NOT_A_FAILURE_RE.search(line) or _HEADER_RE.match(line):
            continue
        return line.strip()
    return None


def _detect_failure_info(status: str, stdout: str, stderr: str) -> Dict[str, Optional[str]]:
    text = f"{stdout or ''}\n{stderr or ''}"
    low = text.lower()

    def _first_line(patterns: List[str]) -> Optional[str]:
        for line in text.splitlines():
            l = line.lower()
            if any(p in l for p in patterns):
                return line.strip()
        return None

    if status == "compile_failed":
        return {"failure_type": "compile", "first_failure_line": _first_line(["error", "sorry:", "undefined", "unknown module"]), "first_failure_snippet": None}

    if _data_load_failed(stdout, stderr):
        return {"failure_type": "data_file_missing", "first_failure_line": _first_line(["unable to open"]), "first_failure_snippet": None}

    if "timed out" in low:
        return {"failure_type": "timeout", "first_failure_line": _first_line(["timed out"]), "first_failure_snippet": None}
    if "$fatal" in low or "fatal" in low:
        return {"failure_type": "fatal", "first_failure_line": _first_line(["$fatal", "fatal"]), "first_failure_snippet": None}
    if "assert" in low:
        return {"failure_type": "assertion", "first_failure_line": _first_line(["assert", "assertion"]), "first_failure_snippet": None}

    if status == "sim_failed":
        return {"failure_type": "runtime", "first_failure_line": _first_line(["error", "fail"]), "first_failure_snippet": None}
    if status == "test_failed":
        # The run exited cleanly and only the pass marker is missing. Point at a
        # line that actually reports a failure, not one that merely contains the
        # letters "error" ("PASS: no error", "*** Test 5: Error Handling ***").
        # None when no line reports one; the caller then says the verdict rests
        # on the missing marker alone.
        return {"failure_type": "test_failed", "first_failure_line": _first_reported_failure(text), "first_failure_snippet": None}
    return {"failure_type": None, "first_failure_line": None, "first_failure_snippet": None}


def run_simulation(
    verilog_files: Optional[List[str]] = None,
    top_module: str = "tb",
    cwd: Optional[str] = None,
    timeout: int = 60,
    mode: str = "rtl",
    run_id: Optional[str] = None,
    netlist_file: Optional[str] = None,
    platform: Optional[str] = None,
    sim_profile: str = "auto",
    pass_marker: Optional[str] = None,
    max_lines_per_stream: int = 40,
    max_chars_per_stream: int = 4000,
    workspace: Optional[str] = None,
    log_path: Optional[str] = None,
    engine: str = "auto",
) -> Dict[str, Any]:
    """
    Run RTL or post-synthesis simulation with strict status contract.

    Status enum:
      - compile_failed
      - sim_failed
      - test_failed
      - test_passed

    ``workspace`` is the run-record root (where ``synth_runs/`` lives). Post-synth
    resolution — netlist + platform + stdcell set — is read from the synthesis
    run's sim contract under this root, NOT re-discovered from ``cwd``. It
    defaults to ``cwd`` so the non-isolated path (where cwd == workspace) is
    unchanged; the isolated path passes its real workspace while ``cwd`` stays
    the per-run exec dir.

    ``log_path``, when given, receives the full compile + run streams (this is
    the only place that holds them un-truncated). Early returns that never
    reach the toolchain write nothing there.

    ``engine`` is ``auto`` (Icarus; for an rtl run whose Icarus compile fails
    only on a construct Icarus does not support, retry once on Verilator and
    say so in ``engine_fallback``), ``iverilog`` or ``verilator``. Verilator
    is refused for post_synth. The result's ``engine`` is what actually ran.

    ``pass_marker`` left unset (None/"") resolves to the manifest's
    ``passMarker`` field, then to ``PASS_MARKER_DEFAULT`` — see
    :func:`resolve_pass_marker`. The result always carries the marker that
    was actually grepped.
    """
    if cwd is None:
        cwd = os.getcwd()
    if workspace is None:
        workspace = cwd

    # Explicit arg > manifest passMarker > PASS_MARKER_DEFAULT. Resolved here,
    # at the single runner every surface funnels through (agent tool, MCP,
    # REST /invoke, the IDE's Simulate action), so no caller can drift.
    # run_sim_isolated resolves BEFORE calling (its exec cwd is the run dir,
    # not the workspace, and its runner contract doesn't carry `workspace`) —
    # re-resolving an already-explicit marker here is a no-op.
    pass_marker = resolve_pass_marker(pass_marker, workspace)

    verilog_files = verilog_files or []
    compile_files = [os.path.abspath(p) for p in verilog_files]
    status = "compile_failed"
    unresolved_cells: List[str] = []
    stdcell_bootstrap_attempted = False
    stdcell_bootstrap_result: Optional[Dict[str, Any]] = None

    if mode not in {"rtl", "post_synth"}:
        return {
            "status": "compile_failed",
            "compile_returncode": -1,
            "sim_returncode": None,
            "pass_marker_found": False,
            "stdout_tail": "",
            "stderr_tail": f"Unsupported simulation mode: {mode}",
            "log_truncated": False,
            "unresolved_cells": [],
            "success": False,
            "failure_type": "compile",
            "first_failure_line": f"Unsupported simulation mode: {mode}",
            "first_failure_snippet": None,
        }
    if sim_profile not in {"auto", "pinned", "compat"}:
        return {
            "status": "compile_failed",
            "compile_returncode": -1,
            "sim_returncode": None,
            "pass_marker_found": False,
            "stdout_tail": "",
            "stderr_tail": f"Unsupported sim_profile: {sim_profile}. Supported: auto, pinned, compat.",
            "log_truncated": False,
            "unresolved_cells": [],
            "success": False,
            "failure_type": "compile",
            "first_failure_line": f"Unsupported sim_profile: {sim_profile}. Supported: auto, pinned, compat.",
            "first_failure_snippet": None,
        }
    resolved_engine = _resolve_sim_engine(engine, mode)
    if "error" in resolved_engine:
        msg = resolved_engine["error"]
        return {
            "status": "compile_failed",
            "compile_returncode": -1,
            "sim_returncode": None,
            "pass_marker_found": False,
            "stdout_tail": "",
            "stderr_tail": msg,
            "log_truncated": False,
            "unresolved_cells": [],
            "success": False,
            "mode": mode,
            "outcome": resolved_engine["outcome"],
            "recovery": None,
            "engine": None,
            "engine_fallback": None,
            "failure_type": "compile",
            "first_failure_line": msg,
            "first_failure_snippet": None,
        }
    used_engine = resolved_engine["engine"]
    requested_engine = (engine or "auto").lower()
    engine_fallback: Optional[Dict[str, Any]] = None
    effective_sim_profile = sim_profile
    # Honest echo of what post-synth resolution actually picked (invariant #4:
    # no hidden magic). None for rtl mode.
    resolved_run_id: Optional[str] = None
    resolved_netlist: Optional[str] = None
    stdcell_source: Optional[str] = None

    if mode == "post_synth":
        # Resolve the gate netlist + platform + stdcell set from the synthesis
        # run's authoritative sim contract (read from the WORKSPACE run record),
        # never by re-discovering state under the exec cwd (issue #52).
        from src.tools.sim_contract import resolve_post_synth, stdcell_recovery_action

        resolution, res_err = resolve_post_synth(
            workspace=workspace,
            run_id=run_id,
            netlist_file=netlist_file,
            platform=platform,
        )
        if res_err is not None:
            return {
                "status": "compile_failed",
                "compile_returncode": -1,
                "sim_returncode": None,
                "pass_marker_found": False,
                "stdout_tail": "",
                "stderr_tail": res_err.message,
                "log_truncated": False,
                "unresolved_cells": [],
                "success": False,
                "mode": mode,
                "outcome": res_err.code,
                "recovery": res_err.recovery,
                "resolved_run_id": None,
                "resolved_netlist": None,
                "stdcell_source": None,
                "failure_type": "compile",
                "first_failure_line": res_err.message,
                "first_failure_snippet": None,
            }

        resolved_netlist_abs = resolution.netlist_abs
        platform = resolution.platform
        resolved_run_id = resolution.resolved_run_id
        resolved_netlist = resolution.resolved_netlist
        stdcell_source = resolution.stdcell_source

        if effective_sim_profile == "auto":
            effective_sim_profile = "compat" if platform == "asap7" else "pinned"

        stdcell_err: Optional[Exception] = None
        try:
            stdcells, manifest = resolve_stdcell_models(stdcell_root(), platform)
        except Exception as exc:
            stdcells, stdcell_err = [], exc
        # Self-host has no image bake, so a fresh checkout starts with no cache:
        # populate it once from the pinned sources and resolve again. Hosted
        # bakes the cache into the image; a miss there is reported, not fixed.
        # Platforms without a pinned source have nothing to download.
        if (stdcell_err is not None and _is_stdcell_cache_error(stdcell_err)
                and not _hosted() and has_pinned_source(platform)):
            stdcell_bootstrap_attempted = True
            try:
                stdcell_bootstrap_result = ensure_stdcells(stdcell_root(), platform)
                stdcells, manifest = resolve_stdcell_models(stdcell_root(), platform)
                stdcell_err = None
            except Exception as exc:
                stdcell_bootstrap_result = {"error": str(exc)}
                stdcell_err = FileNotFoundError(
                    f"Standard-cell cache missing for platform '{platform}'; "
                    f"bootstrap from the pinned sources failed: {exc}"
                )
        if stdcell_err is not None:
            is_cache_err = _is_stdcell_cache_error(stdcell_err)
            hint = _stdcell_bootstrap_hint(platform, stdcell_bootstrap_attempted) if is_cache_err else ""
            msg = str(stdcell_err)
            if hint:
                msg = f"{msg}\n{hint}"
            return {
                "status": "compile_failed",
                "compile_returncode": -1,
                "sim_returncode": None,
                "pass_marker_found": False,
                "stdout_tail": "",
                "stderr_tail": msg,
                "log_truncated": False,
                "unresolved_cells": [],
                "success": False,
                "mode": mode,
                # Semantic outcome + a native recovery the IDE (button) and the
                # agent (tool call) can both invoke — not a shell command.
                "outcome": "stdcell_cache_missing" if is_cache_err else "compile_failed",
                "recovery": stdcell_recovery_action(platform, bootstrap_attempted=stdcell_bootstrap_attempted) if is_cache_err else None,
                "resolved_run_id": resolved_run_id,
                "resolved_netlist": resolved_netlist,
                "stdcell_source": stdcell_source,
                "stdcell_bootstrap_attempted": stdcell_bootstrap_attempted,
                "stdcell_bootstrap_result": stdcell_bootstrap_result,
                "failure_type": "compile",
                "first_failure_line": msg,
                "first_failure_snippet": None,
            }

        stdcells_for_compile = list(stdcells)
        netlist_abs = resolved_netlist_abs
        if platform == "asap7" and effective_sim_profile == "compat":
            stdcells_for_compile = _asap7_compat_stdcell_files(
                stdcells_for_compile, netlist_abs, scratch_dir=cwd)

        # Drop the design RTL the gate netlist replaces. The manifest's simulate
        # set is [design RTL, testbench]; compiling that RTL beside the gate
        # netlist declares the design module twice ("already declared") — the
        # exact failure post_synth exists to avoid. Keep only sources the
        # netlist does NOT itself define: the testbench (and any helper module
        # the netlist doesn't provide). The netlist is authoritative for every
        # module it declares.
        netlist_modules = _collect_defined_modules([netlist_abs])
        if netlist_modules:
            tb_files = [
                p for p in compile_files
                if not (_collect_defined_modules([p]) & netlist_modules)
            ]
        else:
            tb_files = list(compile_files)

        compile_files = tb_files + [netlist_abs] + stdcells_for_compile

        if platform == "sky130hd":
            required = set(_extract_sky130_required_modules(netlist_abs))
            if required:
                selected = []
                for fpath in stdcells_for_compile:
                    mod_name = os.path.splitext(os.path.basename(fpath))[0]
                    if mod_name in required:
                        selected.append(fpath)
                if selected:
                    compile_files = compile_files[: len(tb_files) + 1] + selected

    if used_engine == "verilator":
        output_exec = verilator_executable(cwd, top_module)
        comp = _compile_verilator(compile_files=compile_files, cwd=cwd, timeout=timeout, top_module=top_module)
    else:
        output_exec = os.path.join(cwd, f"{top_module}.out")
        comp = _compile(compile_files=compile_files, output_executable=output_exec, cwd=cwd, timeout=timeout, top_module=top_module)

    if comp["returncode"] != 0 and used_engine == "iverilog" and mode == "rtl":
        unsupported = _iverilog_unsupported_line(comp.get("stderr", ""))
        if unsupported and requested_engine == "auto" and _verilator_exe() is not None:
            # Icarus refused valid SystemVerilog it does not implement. Verilator
            # compiles it; run there and record why, so the switch is never silent.
            engine_fallback = {
                "from": "iverilog", "to": "verilator", "reason": unsupported,
                "note": ("iverilog does not support a construct in these sources, so this run "
                         "used Verilator: 2-state (no x/z, so xDetected does not apply), "
                         "assertions on. Pass engine='iverilog' to see the Icarus errors."),
            }
            iverilog_comp = comp
            output_exec = verilator_executable(cwd, top_module)
            comp = _compile_verilator(compile_files=compile_files, cwd=cwd, timeout=timeout, top_module=top_module)
            engine_fallback["iverilog_command"] = iverilog_comp.get("command")
            used_engine = "verilator"
        elif unsupported and requested_engine in ("auto", "iverilog"):
            hint = ("Hint: this is an iverilog limitation, not a design error. "
                    + ("Rerun with engine='verilator'." if _verilator_exe() is not None
                       else "Verilator (which supports it) is not installed on this server."))
            comp["stderr"] = _join_lines(comp.get("stderr") or "", hint)

    engine_fields = {"engine": used_engine, "engine_fallback": engine_fallback}

    if comp["returncode"] != 0:
        if log_path:
            _write_full_log(log_path, comp, None)
        unresolved_cells = _extract_unresolved_cells(comp.get("stderr", "")) if mode == "post_synth" else []
        stderr_tail = _tail_text(comp.get("stderr", ""), max_lines_per_stream, max_chars_per_stream)
        stdout_tail = _tail_text(comp.get("stdout", ""), max_lines_per_stream, max_chars_per_stream)
        return {
            "status": "compile_failed",
            "compile_returncode": comp["returncode"],
            "sim_returncode": None,
            "pass_marker_found": False,
            "pass_marker": pass_marker,
            "stdout_tail": stdout_tail["text"],
            "stderr_tail": stderr_tail["text"],
            "log_truncated": stdout_tail["truncated"] or stderr_tail["truncated"],
            "unresolved_cells": unresolved_cells,
            "success": False,
            "mode": mode,
            "outcome": "compile_failed",
            "recovery": None,
            "resolved_run_id": resolved_run_id,
            "resolved_netlist": resolved_netlist,
            "stdcell_source": stdcell_source,
            "sim_profile": effective_sim_profile,
            "stdcell_bootstrap_attempted": stdcell_bootstrap_attempted,
            "stdcell_bootstrap_result": stdcell_bootstrap_result,
            "compile_command": comp.get("command"),
            "sim_command": None,
            **engine_fields,
            **_detect_failure_info("compile_failed", comp.get("stdout", ""), comp.get("stderr", "")),
        }

    sim = _simulate(output_executable=output_exec, cwd=cwd, timeout=timeout, engine=used_engine)
    if log_path:
        _write_full_log(log_path, comp, sim)
    stdout_tail = _tail_text(sim.get("stdout", ""), max_lines_per_stream, max_chars_per_stream)
    stderr_tail = _tail_text(sim.get("stderr", ""), max_lines_per_stream, max_chars_per_stream)

    pass_marker_found = pass_marker in (sim.get("stdout") or "")

    if sim["returncode"] != 0:
        status = "sim_failed"
    elif _data_load_failed(sim.get("stdout", ""), sim.get("stderr", "")):
        # The pass marker may well be present — it means nothing when the data
        # the testbench was checking never loaded.
        status = "sim_failed"
    elif pass_marker_found:
        status = "test_passed"
    else:
        status = "test_failed"

    return {
        "status": status,
        "compile_returncode": comp["returncode"],
        "sim_returncode": sim["returncode"],
        "pass_marker_found": pass_marker_found,
        "pass_marker": pass_marker,
        "stdout_tail": stdout_tail["text"],
        "stderr_tail": stderr_tail["text"],
        "log_truncated": stdout_tail["truncated"] or stderr_tail["truncated"],
        "unresolved_cells": unresolved_cells,
        "success": status == "test_passed",
        "mode": mode,
        # Semantic outcome the agent branches on / the IDE renders; mirrors the
        # status enum on the happy path.
        "outcome": status,
        "recovery": None,
        "resolved_run_id": resolved_run_id,
        "resolved_netlist": resolved_netlist,
        "stdcell_source": stdcell_source,
        "sim_profile": effective_sim_profile,
        "stdcell_bootstrap_attempted": stdcell_bootstrap_attempted,
        "stdcell_bootstrap_result": stdcell_bootstrap_result,
        "compile_command": comp.get("command"),
        "sim_command": sim.get("command"),
        **engine_fields,
        **_detect_failure_info(status, sim.get("stdout", ""), sim.get("stderr", "")),
    }
