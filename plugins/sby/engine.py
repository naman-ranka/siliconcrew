"""Run SymbiYosys (SBY) formal verification through the ToolEngine seam.

Part of the bundled ``sby`` plugin (plugins/sby); was src/tools/run_sby.py.

Execution is delegated to ``get_tool_engine()``:
  * **docker** (local default): the ``siliconcrew-sby`` container (sby + yosys + z3),
    named + hard-killed on timeout so a non-terminating proof cannot orphan a container.
  * **native** (hosted / Cloud Run): ``sby`` runs as a subprocess in the per-session
    workspace — needs ``sby`` + ``z3`` on PATH (installed in the hosted image).

Robustness (added after a forensics pass over real runs, where the dominant failures were NOT the
solver but agent-written .sby mistakes — see cvdp-pipeline/research/AUDIT_XLS_TOOLING_LEAK.md):
  1. Runs from the **workspace root** deterministically (not the .sby's own dir), so a .sby placed in
     a subdir (e.g. formal/) no longer breaks relative [files] paths.
  2. **Normalizes the .sby before running**: resolves every [files] path against the workspace and
     rewrites it workspace-root-relative (validating it exists, with a clear error naming the cwd);
     and rewrites an unavailable solver engine (boolector/yices/bare smtbmc) to the installed ``z3``.
  3. The original .sby is never mutated — a normalized copy is run and cleaned up.
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import tempfile

from src.platform_engines.tool_engine import get_tool_engine, local_image_exists
from src.tools.sva_lower import lower_sva, needs_lowering

DEFAULT_SBY_IMAGE = "siliconcrew-sby:latest"   # openroad/orfs + z3 (build: python -m src.plugins build sby)
DEFAULT_TIMEOUT = 110                           # under codex's ~120s MCP tool-call limit
INSTALLED_SOLVER = "z3"                         # the solver guaranteed present in both images
_UNAVAILABLE_SOLVERS = ("boolector", "btor", "yices")  # not installed; rewrite to z3


_HDL_EXT = (".sv", ".v", ".svh", ".vh")


class SbyPolicyError(ValueError):
    """A .sby that asks for something a formal run never needs and that would
    run code or touch files outside the workspace. Refused before sby starts."""


# Yosys commands that run programs, load code, or write files. A formal
# [script] reads and elaborates the design; none of these belong in one, and
# each is a code-execution or file-write primitive on the server.
_DENIED_YOSYS = {
    "exec", "shell", "tcl", "script", "plugin", "python", "tee", "show", "viz", "dump",
}


def _check_script_line(line: str) -> None:
    for cmd in line.split(";"):
        toks = cmd.strip().split()
        if not toks:
            continue
        head = toks[0].lower()
        if head.startswith("!") or head in _DENIED_YOSYS or head.startswith("write") \
                or head.startswith("--pycode"):
            raise SbyPolicyError(
                f"[script] command '{toks[0]}' is not allowed in a formal run here: a formal script "
                "reads and elaborates the design (read -formal, prep -top, chparam, hierarchy, ...) and "
                "must not run programs or write files."
            )
        # Options that name a program/script to run or a file to write
        # (abc -exe/-script, sat -dump_vcd, select -write, ...).
        bad = [t for t in toks[1:] if t.lower() in ("-exe", "-script")
               or t.lower().startswith(("-dump", "-write"))]
        if bad:
            raise SbyPolicyError(
                f"[script] option '{bad[0]}' on '{toks[0]}' is not allowed in a formal run here "
                "(it runs a program or writes a file)."
            )


def _check_inside(path: str, workdir: str, what: str) -> None:
    from src.utils.paths import is_within

    if not is_within(workdir, path if os.path.isabs(path) else os.path.join(workdir, path)):
        raise SbyPolicyError(f"{what} '{path}' is outside the workspace; list workspace files only.")


def _index_basenames(workdir: str) -> dict:
    """basename -> [workspace-relative paths] for every HDL file under workdir (skips hidden/sby dirs)."""
    idx: dict[str, list[str]] = {}
    for root, dirs, files in os.walk(workdir):
        dirs[:] = [d for d in dirs if not d.startswith(".") and not d.startswith("_sc_sby_") and d != "sim_build"]
        for f in files:
            if f.lower().endswith(_HDL_EXT):
                idx.setdefault(f, []).append(os.path.relpath(os.path.join(root, f), workdir).replace("\\", "/"))
    return idx


def _resolve_file(path: str, workdir: str, sby_dir: str, bn_index: dict):
    """Resolve an HDL source path to a workdir-relative path. Tries the path as written (vs workdir and
    the .sby's dir), then falls back to a unique basename match anywhere in the workspace — which
    auto-fixes the common 'wrong relative prefix' mistake. Returns (relpath|None, how)."""
    cands = [path] if os.path.isabs(path) else [
        os.path.normpath(os.path.join(workdir, path)),
        os.path.normpath(os.path.join(sby_dir, path)),
    ]
    for c in cands:
        if os.path.exists(c):
            return os.path.relpath(c, workdir).replace("\\", "/"), None
    hits = bn_index.get(os.path.basename(path), [])
    # Prefer real source locations over sby sandbox copies (`<task>/src/...`) and build dirs.
    real = [h for h in hits if "/src/" not in h and "/sim_build/" not in h]
    pick = real or hits
    if len(pick) == 1:
        return pick[0], "basename"
    if len(pick) > 1:
        return None, f"ambiguous: {pick}"
    return None, "missing"


def _normalize_sby(text: str, workdir: str, sby_dir: str):
    """Return (normalized_text, missing_files, notes). Makes an agent-written .sby robust:
      * [engines]: rewrite an unavailable solver (boolector/yices/bare smtbmc) to 'smtbmc z3'.
      * [files]: resolve each source path workspace-relative (with basename fallback), validate.
      * [script] reads: rewrite HDL path args to basenames (sby copies [files] flat into the sandbox),
        and make sure every file a [script] read references is present in [files].
    """
    bn = _index_basenames(workdir)
    notes, missing, out = [], [], []
    section = None
    files_hdr_idx = None
    files_have: set[str] = set()
    script_refs: dict[str, str] = {}   # basename -> workdir-relative source

    for raw in text.splitlines():
        s = raw.strip()
        if s.lower().startswith("--pycode"):
            # sby exec()s these blocks as Python inside its own process.
            raise SbyPolicyError(
                "--pycode-begin-- blocks are not allowed: sby runs them as Python on the server. "
                "Write the [tasks]/[script] lines out explicitly instead."
            )
        file_sec = re.match(r"^\[file\s+([^\]]+)\]", s, re.I)
        if file_sec:
            _check_inside(file_sec.group(1).strip(), workdir, "[file] section name")
        head = re.match(r"^\[(\w+)\]", s)
        if head:
            section = head.group(1).lower()
            out.append(raw)
            if section == "files":
                files_hdr_idx = len(out) - 1
            continue
        if s and not s.startswith("#") and section == "engines":
            low = s.lower()
            if any(b in low for b in _UNAVAILABLE_SOLVERS) or low == "smtbmc":
                out.append(f"smtbmc {INSTALLED_SOLVER}")
                notes.append(f"engine '{s}' -> 'smtbmc {INSTALLED_SOLVER}'")
                continue
        if s and not s.startswith("#") and section == "script":
            _check_script_line(s)
        if s and not s.startswith("#") and section == "files":
            toks = s.split()
            if len(toks) > 1:
                _check_inside(toks[0], workdir, "[files] destination")
            res, how = _resolve_file(toks[-1], workdir, sby_dir, bn)
            if res is not None:
                _check_inside(res, workdir, "[files] source")
            if res is None:
                missing.append(f"{toks[-1]} ({how})")
                out.append(raw)
                continue
            if res != toks[-1]:
                notes.append(f"[files] '{toks[-1]}' -> '{res}'" + (f" (by {how})" if how else ""))
            toks[-1] = res
            files_have.add(os.path.basename(res))
            out.append(" ".join(toks))
            continue
        if s and not s.startswith("#") and section == "script" and s.lower().startswith("read"):
            toks = s.split()
            new = []
            for t in toks:
                if t.lower().endswith(_HDL_EXT):
                    res, how = _resolve_file(t, workdir, sby_dir, bn)
                    if res is not None:
                        _check_inside(res, workdir, "[script] read")
                    bnm = os.path.basename(res or t)
                    if res:
                        script_refs[bnm] = res
                    if bnm != t:
                        notes.append(f"[script] read '{t}' -> '{bnm}'")
                    new.append(bnm)
                else:
                    new.append(t)
            out.append(" ".join(new))
            continue
        out.append(raw)

    # ensure every [script]-read file is copied via [files]
    additions = [r for b, r in script_refs.items() if b not in files_have]
    if additions:
        if files_hdr_idx is None:
            out.append("[files]")
            files_hdr_idx = len(out) - 1
        for r in additions:
            out.insert(files_hdr_idx + 1, r)
            notes.append(f"[files] += '{r}' (referenced by [script])")

    return "\n".join(out) + "\n", missing, notes


def _files_section(norm: str) -> list:
    """The workdir-relative sources a NORMALIZED .sby copies: after
    ``_normalize_sby`` every ``[files]`` line ends in the path the engine
    resolved (basename fallback included), so this is what the proof read."""
    out, section = [], ""
    for raw in norm.splitlines():
        s = raw.strip()
        head = re.match(r"^\[(\w+)\]", s)
        if head:
            section = head.group(1).lower()
            continue
        if section == "files" and s and not s.startswith("#"):
            rel = s.split()[-1]
            if rel not in out:
                out.append(rel)
    return out


def _lower_sva_files(norm: str, workdir: str):
    """Point every [files] source that carries SVA open Yosys cannot read at a
    lowered copy (src/tools/sva_lower.py), same basename, in a scratch dir
    under ``workdir``. The agent's files are never modified.

    Returns (text, scratch_dir_or_None, notes)."""
    out, notes = [], []
    scratch = None
    section = None
    for raw in norm.splitlines():
        s = raw.strip()
        head = re.match(r"^\[(\w+)\]", s)
        if head:
            section = head.group(1).lower()
            out.append(raw)
            continue
        if section != "files" or not s or s.startswith("#"):
            out.append(raw)
            continue
        toks = s.split()
        src = toks[-1]
        path = os.path.join(workdir, src)
        if not src.lower().endswith(_HDL_EXT) or not os.path.isfile(path):
            out.append(raw)
            continue
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            out.append(raw)
            continue
        if not needs_lowering(text):
            out.append(raw)
            continue
        res = lower_sva(text, os.path.basename(src))
        notes.extend(res.notes)
        if not res.changed:
            out.append(raw)
            continue
        if scratch is None:
            scratch = tempfile.mkdtemp(prefix="_sc_sva_", dir=workdir)
        dest = os.path.join(scratch, os.path.basename(src))
        with open(dest, "w", encoding="utf-8", newline="\n") as f:
            f.write(res.text)
        n = res.text.count("/* sc-sva ")
        notes.append(
            f"{src}: {n} SVA statement(s) rewritten for open Yosys "
            "(clocked concurrent assertions -> immediate assertions in clocked blocks; "
            "line numbers unchanged)"
        )
        toks[-1] = os.path.relpath(dest, workdir).replace("\\", "/")
        out.append(" ".join(toks))
    return "\n".join(out) + "\n", scratch, notes


def run_sby(sby_file, cwd=None, timeout=DEFAULT_TIMEOUT, image=DEFAULT_SBY_IMAGE) -> dict:
    """Run `sby` on a (normalized) copy of the agent's .sby via the selected ToolEngine.

    Returns: {success, status: PASS|FAIL|TIMEOUT|ERROR|UNKNOWN, timed_out, stdout, stderr,
              tasks, traces, counter_example, command}

    ``status`` is PASS only when every task passed. ``traces`` lists the VCDs sby
    reported, copied to formal_traces/ (the run dirs are deleted); ``counter_example``
    is the first counterexample among them, or None.
    """
    abs_sby = os.path.abspath(sby_file)
    if not os.path.exists(abs_sby):
        return _err(f"SBY file not found: {sby_file}")

    sby_dir = os.path.dirname(abs_sby)
    workdir = os.path.abspath(cwd) if cwd else sby_dir   # deterministic: workspace root

    try:
        text = open(abs_sby, encoding="utf-8", errors="ignore").read()
    except OSError as e:
        return _err(f"could not read {sby_file}: {e}")

    try:
        norm, missing, notes = _normalize_sby(text, workdir, sby_dir)
    except SbyPolicyError as exc:
        return _err(str(exc))
    if missing:
        return _err(
            f"SBY [files] not found from the workspace root ({workdir}): {', '.join(missing)}. "
            "List source files in [files] using workspace-root-relative paths "
            "(e.g. 'rtl/dut.sv', 'verif/dut_formal.sv')."
        )

    # Recorded BEFORE SVA lowering repoints sources at scratch copies.
    resolved_files = _files_section(norm)
    sva_dir = None
    try:
        norm, sva_dir, sva_notes = _lower_sva_files(norm, workdir)
        notes.extend(sva_notes)
    except Exception as exc:  # lowering is a convenience; never block a run on it
        notes.append(f"SVA lowering skipped: {exc}")

    # Run a normalized copy inside workdir so its (workdir-relative) [files] resolve; never touch
    # the agent's original. sby creates a task dir named after the .sby stem — clean both up.
    fd, norm_path = tempfile.mkstemp(prefix="_sc_sby_", suffix=".sby", dir=workdir)
    os.close(fd)
    open(norm_path, "w", encoding="utf-8", newline="\n").write(norm)
    sby_name = os.path.basename(norm_path)
    task_dir = os.path.join(workdir, sby_name[:-4])      # strip ".sby"
    command = f"sby -f {sby_name}"

    engine = get_tool_engine()
    if getattr(engine, "mode", "") == "docker" and local_image_exists(image) is False:
        # A locally built tag with nothing to pull: say what to build instead of
        # letting docker answer with "pull access denied".
        try:
            os.remove(norm_path)
        except OSError:
            pass
        if sva_dir:
            shutil.rmtree(sva_dir, ignore_errors=True)
        return _err(f"Formal image '{image}' is not built on this server. Build it with: "
                    f"python -m src.plugins build sby  (or: docker build -t {image} - < "
                    "plugins/sby/Dockerfile)", command)

    namespace = _trace_namespace(abs_sby, workdir)
    traces: list = []
    try:
        res = engine.run(
            image=image, command=command, cwd=workdir, timeout=timeout, name_prefix="sc_sby"
        )
        raw_out = (res.get("stdout", "") or "") + "\n" + (res.get("stderr", "") or "")
        traces = _keep_traces(raw_out, workdir, sby_name[:-4], namespace)
    finally:
        for p in (norm_path,):
            try:
                os.remove(p)
            except OSError:
                pass
        # sby names the run dir after the .sby stem, and a .sby with [tasks]
        # gets one dir per task: <stem>_<task>. Remove them all, not just <stem>.
        for d in [task_dir, *glob.glob(glob.escape(task_dir) + "_*")]:
            shutil.rmtree(d, ignore_errors=True)
        if sva_dir:
            shutil.rmtree(sva_dir, ignore_errors=True)

    stdout = res.get("stdout", "") or ""
    stderr = res.get("stderr", "") or ""
    if notes:
        stdout = "[sby_tool normalized: " + "; ".join(notes) + "]\n" + stdout
    timed_out = bool(res.get("timed_out"))
    tasks = _task_statuses(stdout + "\n" + stderr, sby_name[:-4])
    status = _classify(stdout + stderr, 0 if res.get("success") else 1, timed_out)
    cex = [t["path"] for t in traces if t["kind"] == "counterexample"]
    return {
        "success": status == "PASS",
        "status": status,
        "timed_out": timed_out,
        "stdout": stdout,
        "stderr": stderr,
        "tasks": tasks,
        "traces": traces,
        "counter_example": cex[0] if cex else None,
        "command": res.get("command", command),
        "notes": notes,
        # Workdir-relative sources the engine resolved and copied: the inputs
        # the verdict is about (src/reports freshness).
        "files": resolved_files,
    }


# One "DONE (<STATUS>" per task; with [tasks] sby prints one line per task plus a
# final "The following tasks failed: [...]".
_DONE_RE = re.compile(r"DONE \((\w+)")
_TASK_DONE_RE = re.compile(r"\[(?P<dir>[^\]\s]+)\]\s+DONE \((?P<status>\w+)")
_TRACE_RE = re.compile(
    r"^SBY\s+\S+\s+\[(?P<dir>[^\]\s]+)\]\s+summary:\s+"
    r"(?P<label>counterexample trace(?: \[(?P<phase>\w+)\])?|trace):\s+(?P<path>\S+\.vcd)\s*$",
    re.M,
)
TRACE_DIR = "formal_traces"


def _task_name(run_dir: str, temp_stem: str) -> str:
    """'_sc_sby_ab12_bmc' -> 'bmc'; the untasked run dir '_sc_sby_ab12' -> ''."""
    if run_dir == temp_stem:
        return ""
    if run_dir.startswith(temp_stem + "_"):
        return run_dir[len(temp_stem) + 1:]
    return run_dir


def _task_statuses(out: str, temp_stem: str) -> dict:
    """{task: STATUS} from sby's per-task DONE lines ('' is an untasked .sby)."""
    return {_task_name(m.group("dir"), temp_stem): m.group("status")
            for m in _TASK_DONE_RE.finditer(out)}


def _trace_namespace(abs_sby: str, workdir: str) -> str:
    """formal_traces/ subdir for one .sby: its workspace-relative path without
    the extension, so fifo/proof.sby and arbiter/proof.sby keep separate traces."""
    rel = os.path.relpath(os.path.splitext(abs_sby)[0], workdir)
    if rel.startswith(".."):
        rel = os.path.basename(rel)
    parts = [re.sub(r"[^A-Za-z0-9_.-]", "_", p) for p in rel.replace(os.sep, "/").split("/")]
    return "/".join(p for p in parts if p not in ("", ".", "..")) or "_"


def _keep_traces(out: str, workdir: str, temp_stem: str, namespace: str) -> list:
    """Copy the traces sby reports out of its run dirs before they are deleted.

    The run dirs carry a random temp name and are removed after every run, so a
    path sby prints is dead by the time the agent reads it. Kept copies live at
    formal_traces/<sby path>/<task>/<engine>/<file>.vcd. Each run replaces the
    previous run's copies for the same .sby, including when it produces none,
    so a stale counterexample never outlives a passing rerun. Induction traces
    are not counterexamples (the step may be unreachable) and are not kept.
    """
    kept = []
    dest_root = os.path.join(workdir, TRACE_DIR, *namespace.split("/"))
    shutil.rmtree(dest_root, ignore_errors=True)
    for m in _TRACE_RE.finditer(out):
        run_dir, rel = m.group("dir"), m.group("path")
        if m.group("phase") == "induction" or not run_dir.startswith(temp_stem):
            continue
        if not rel.startswith(run_dir + "/") or ".." in rel.split("/"):
            continue
        src = os.path.realpath(os.path.join(workdir, rel))
        if not src.startswith(os.path.realpath(os.path.join(workdir, run_dir)) + os.sep):
            continue
        if not os.path.isfile(src):
            continue
        task = _task_name(run_dir, temp_stem) or "default"
        dest = os.path.join(dest_root, task, rel[len(run_dir) + 1:])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)
        kept.append({
            "task": task,
            "kind": "counterexample" if m.group("label").startswith("counterexample") else "cover",
            "path": os.path.relpath(dest, workdir).replace(os.sep, "/"),
        })
    return kept


def _classify(out: str, rc: int, timed_out: bool) -> str:
    """Overall verdict. Every task must pass for PASS: a .sby with [tasks]
    prints one DONE line per task, and any FAIL among them is the verdict."""
    if timed_out:
        return "TIMEOUT"
    done = _DONE_RE.findall(out)
    if "FAIL" in done:
        return "FAIL"
    if any(d != "PASS" for d in done) or "The following tasks failed" in out:
        return "ERROR"
    if done:
        return "PASS"
    if "ERROR:" in out or "Traceback (most recent call last)" in out or rc != 0:
        return "ERROR"
    return "UNKNOWN"


def _err(msg: str, command: str = "") -> dict:
    return {"success": False, "status": "ERROR", "timed_out": False,
            "stdout": "", "stderr": msg, "counter_example": None, "command": command}
