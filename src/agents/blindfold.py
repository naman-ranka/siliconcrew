"""The blindfold: a child that can run the design but cannot read it.

Why this exists
---------------
The CVDP post-mortem (``cvdp-pipeline/research/CVDP_FINAL_RESULTS.md`` §4–§5)
put one number on the table that nothing else in this repo addresses: 76% of
the real failures were *comprehension* failures, and the agent's own tests
caught 2 of 34 of them. The reason is structural. An agent that writes the RTL,
the reference model and the testbench from ONE reading of the spec has checked
that reading against itself. A misread latency or bit order passes identically
through all three.

More effort by the same agent cannot fix that. Independence can: a second
agent that derives its expected behaviour from the spec ALONE, and only then
meets the design as a black box. Where the two readings agree, the agreement is
evidence. Where they disagree, either the RTL has a bug or the spec has an
ambiguity — and both are exactly what the user needs to hear before a chip is
called done.

"Blind to the RTL" is worthless as a prompt instruction: a model that is told
not to peek and then sees a ``read_file`` tool peeks the moment it is stuck. So
the blindness is enforced HERE, on every tool call the child makes, and the
prompt only explains it.

What the blindfold allows, and why
----------------------------------
The rule is about provenance, not file types: **anything that existed before
the child started is the parent's work, and the child may read only the parts
of it that describe intent rather than implementation.** Concretely:

* READ a pre-existing file only when it is a document (``.md``, ``.txt``,
  ``.rst``, ``.yaml``/``.yml``) outside any run directory, or the manifest.
  The spec lives there. RTL, the parent's testbenches, its cocotb modules, its
  formal properties, its VCDs and logs, and the ``attempt_*`` event logs (which
  record every ``write_file`` the parent made, contents included) do not.
* READ anything the child itself wrote, and anything inside a run directory
  created after it started (its own simulations).
* WRITE only new paths, or paths it already wrote. It never overwrites the
  parent's files and never rewrites the spec — the oracle reports, it does not
  repair.
* RUN the design freely. Simulating, linting and formally checking the DUT is
  black-box use: the child sees what the design DOES, which is the point.
  What it may not run is the parent's own testbench, cocotb module or ``.sby``
  file, because the parent's checks carry the parent's reading.

What this is NOT
----------------
It is not a security boundary, and it does not try to be one. The fence in
``config/tool_sets.yaml`` still holds: authority over what may run lives in the
tools. A determined model could learn implementation detail from a waveform of
an internal net, or from a lint warning that quotes a line. The blindfold closes
the cheap, accidental routes — the ones a model takes when it is stuck — which
is what decides whether the second reading is independent in practice.

Wrap-style on purpose (``wrap_tool_call``): it costs no graph step, so it does
not shrink the child's budget (``test_the_event_log_hook_costs_no_graph_step``
is the rule this module also keeps).
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, Iterable, Optional, Set

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

#: Pre-existing files a blind child may read: documents that state intent.
DOC_EXTS = frozenset({".md", ".txt", ".rst", ".yaml", ".yml"})

#: Pre-existing files readable by exact basename, whatever their extension.
DOC_NAMES = frozenset({"manifest.json"})

#: A path under a directory with this suffix is a run artifact, not a document.
RUN_DIR_SUFFIX = "_runs"

#: Hard cap on how many paths the start-of-run snapshot walks. A workspace past
#: this is pathological; the snapshot records what it saw and the cap is
#: reported in the prompt rather than silently trusted.
SNAPSHOT_LIMIT = 20000

#: Which argument of which tool names a file the child wants to READ.
_READ_ARGS = {
    "read_file": ("filename",),
    "waveform_tool": ("vcd_file",),
}

#: Which argument names a file the child wants to WRITE.
_WRITE_ARGS = {
    "write_file": ("filename",),
}

#: Tools a blind child may never call: they change the spec or the manifest,
#: which the oracle must report against, never edit.
_REFUSED_TOOLS = frozenset({"write_spec", "update_manifest", "edit_file"})

#: Single-file arguments that RUN a check. Running the parent's own check is
#: not an independent reading, so the named file must be the child's.
_OWN_CHECK_ARGS = {
    "cocotb_tool": ("python_module",),
    "sby_tool": ("sby_file",),
}


def _norm(path: str) -> str:
    """Workspace-relative, forward-slash, no ``./``. Not a confinement check —
    the tools still do that themselves; this only makes two spellings of one
    path compare equal."""
    path = str(path or "").strip().replace("\\", "/")
    path = os.path.normpath(path).replace("\\", "/")
    return "" if path == "." else path.lstrip("/")


def _in_run_dir(rel: str) -> bool:
    return any(part.endswith(RUN_DIR_SUFFIX) for part in rel.split("/")[:-1])


def _is_document(rel: str) -> bool:
    base = rel.rsplit("/", 1)[-1]
    if base.startswith(".") or base.startswith("attempt_"):
        return False
    if base in DOC_NAMES:
        return True
    return os.path.splitext(base)[1].lower() in DOC_EXTS and not _in_run_dir(rel)


def snapshot(workspace: str, limit: int = SNAPSHOT_LIMIT) -> Set[str]:
    """Every file path in ``workspace`` right now, workspace-relative."""
    seen: Set[str] = set()
    if not workspace or not os.path.isdir(workspace):
        return seen
    for root, dirs, files in os.walk(workspace):
        dirs.sort()
        for name in sorted(files):
            rel = _norm(os.path.relpath(os.path.join(root, name), workspace))
            seen.add(rel)
            if len(seen) >= limit:
                return seen
    return seen


def _manifest_testbenches(workspace: str) -> Set[str]:
    """Paths the manifest marks as testbenches: the parent's checks."""
    try:
        with open(os.path.join(workspace, "manifest.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return set()
    out: Set[str] = set()
    for entry in data.get("files") or []:
        if isinstance(entry, dict) and entry.get("role") == "tb":
            out.add(_norm(entry.get("path") or entry.get("name") or ""))
    for entry in data.get("testbenches") or []:
        if isinstance(entry, dict) and entry.get("file"):
            out.add(_norm(entry["file"]))
    out.discard("")
    return out


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    text = str(value).strip()
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(v) for v in parsed]
        except ValueError:
            pass
    return [text] if text else []


class Blindfold:
    """The rules, separated from the middleware so they test without a graph.

    ``before`` is the set of paths that existed when the child started;
    ``written`` grows as the child writes. Everything is decided from those two
    sets plus the manifest's testbench list, read once at start.
    """

    def __init__(self, workspace: str, before: Optional[Iterable[str]] = None):
        self.workspace = workspace
        self.before: Set[str] = set(before) if before is not None else snapshot(workspace)
        self.parent_testbenches: Set[str] = _manifest_testbenches(workspace) & self.before
        self.written: Set[str] = set()

    # -- what the prompt may tell the child ---------------------------------

    def readable_documents(self) -> list:
        """Pre-existing files the child may read, for the prompt. Sorted."""
        return sorted(p for p in self.before if _is_document(p))

    def hidden_count(self) -> int:
        return sum(1 for p in self.before if not _is_document(p))

    # -- the decisions -------------------------------------------------------

    def may_read(self, rel: str) -> bool:
        rel = _norm(rel)
        if rel in self.written or rel not in self.before:
            # Its own file, or something created after it started (its runs).
            return True
        return _is_document(rel)

    def may_write(self, rel: str) -> bool:
        rel = _norm(rel)
        return rel in self.written or rel not in self.before

    def refusal(self, tool: str, args: Dict[str, Any]) -> Optional[str]:
        """Why this call is refused, or None to let it run."""
        if tool in _REFUSED_TOOLS:
            return (
                f"{tool} is not available to an independent oracle: you report "
                "against the spec and the manifest, you never change them. Put "
                "what you would have changed in your answer instead."
            )
        for key in _READ_ARGS.get(tool, ()):
            target = args.get(key)
            if target and not self.may_read(str(target)):
                return (
                    f"'{target}' is part of the design under test (it existed before "
                    "you started and is not a spec document). You are the independent "
                    "oracle: derive expected behaviour from the spec only, then judge "
                    "the design by running it. Spec documents you may read: "
                    f"{', '.join(self.readable_documents()) or 'none found'}."
                )
        for key in _WRITE_ARGS.get(tool, ()):
            target = args.get(key)
            if target and not self.may_write(str(target)):
                return (
                    f"'{target}' belongs to the design session and will not be "
                    "overwritten by the oracle. Write your reference and testbench "
                    "under new names (for example 'oracle_ref.py', 'oracle_tb.v')."
                )
        for key in _OWN_CHECK_ARGS.get(tool, ()):
            target = args.get(key)
            if not target:
                continue
            rel = _norm(str(target))
            # cocotb modules are named without the .py; accept either spelling.
            candidates = {rel, rel + ".py"} if tool == "cocotb_tool" else {rel}
            if not candidates & self.written and candidates & self.before:
                return (
                    f"'{target}' is the design session's own check, written from the "
                    "same reading of the spec as the RTL. An oracle runs only checks "
                    "it wrote itself."
                )
        if tool in ("run_simulation", "linter_tool", "cocotb_tool"):
            files = {_norm(f) for f in _as_list(args.get("verilog_files"))}
            if tool == "run_simulation" and not files:
                return (
                    "run_simulation without verilog_files compiles the manifest's "
                    "testbench, which is the design session's own check. Pass "
                    "verilog_files explicitly: the design sources plus the testbench "
                    "you wrote."
                )
            borrowed = sorted(files & self.parent_testbenches)
            if borrowed:
                return (
                    f"{', '.join(borrowed)} is the design session's own testbench. "
                    "Compile the design sources with a testbench you wrote yourself."
                )
        return None

    def record(self, tool: str, args: Dict[str, Any]) -> None:
        """Note a write that actually ran, so the child can read it back."""
        for key in _WRITE_ARGS.get(tool, ()):
            target = args.get(key)
            if target:
                self.written.add(_norm(str(target)))


class BlindfoldMiddleware(AgentMiddleware):
    """Enforce :class:`Blindfold` on every tool call a child makes.

    A refused call returns an error ``ToolMessage`` — the child sees why and can
    take another route — and the tool never runs. Order matters: this sits
    INSIDE the activity hook in the child's middleware list, so a refused call
    still lands in ``attempt_events.jsonl`` as an error. A blindfold that hid
    its own refusals from the event log would be a second, invisible actor.
    """

    def __init__(self, blindfold: Blindfold):
        super().__init__()
        self.blindfold = blindfold

    def _check(self, request):
        call = request.tool_call or {}
        name = call.get("name") or ""
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        reason = self.blindfold.refusal(name, args)
        if reason is None:
            return name, args, None
        return name, args, ToolMessage(
            content=f"Refused (independent oracle): {reason}",
            tool_call_id=call.get("id") or "",
            name=name,
            status="error",
        )

    def wrap_tool_call(self, request, handler):
        name, args, refused = self._check(request)
        if refused is not None:
            return refused
        result = handler(request)
        self.blindfold.record(name, args)
        return result

    async def awrap_tool_call(self, request, handler):
        name, args, refused = self._check(request)
        if refused is not None:
            return refused
        result = await handler(request)
        self.blindfold.record(name, args)
        return result
