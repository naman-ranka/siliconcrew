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
  A compile list may name only the design sources (manifest roles ``rtl`` and
  ``include``, stored or inferred), files the child wrote, and files created
  after it started. The parent's testbenches (registered or recognised by the
  manifest's own heuristics), cocotb modules and ``.sby`` files are refused,
  because the parent's checks carry the parent's reading.
* Every file argument is judged where the TOOL will resolve it — absolute
  in-workspace paths, bare basenames found in subdirectories, extension-less
  names and dotted cocotb import names — not as the raw string.
* A workspace too large to snapshot completely refuses to start the child
  (fail closed): an incomplete "before" set would make unseen files look new.

What this is NOT
----------------
It is not a security boundary, and it does not try to be one. The fence in
``config/tool_sets.yaml`` still holds: authority over what may run lives in the
tools. A determined model could learn implementation detail from a waveform of
an internal net, or from a lint warning that quotes a line. The blindfold closes
the cheap, accidental routes — the ones a model takes when it is stuck — which
is what decides whether the second reading is independent in practice.

Two leaks it knowingly leaves: a pre-existing module the manifest classifies
as RTL can be compiled even if the parent wrote it as a helper, and a spec
document the PARENT wrote (``write_spec`` from a prose request) is readable,
because in that flow it is the only spec there is. The skill tells the parent
to name the spec file the oracle should judge against.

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

#: Extensions each read tool completes, mirroring the tool's own resolver.
_READ_EXTS = {"waveform_tool": (".vcd",)}

#: Extensions the compile tools complete (src.tools.manifest.RTL_EXTS).
_HDL_EXTS = (".v", ".sv", ".vh", ".svh")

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


class BlindfoldUnavailable(RuntimeError):
    """The blindfold cannot be built honestly, so the blind child must not run.

    The rule is "what existed before the child started"; a snapshot that missed
    part of the workspace would treat every unseen pre-existing file as new,
    and therefore readable and overwritable. Refusing to start is the only
    safe answer (fail closed)."""


def snapshot(workspace: str, limit: int = SNAPSHOT_LIMIT) -> Set[str]:
    """Every file path in ``workspace`` right now, workspace-relative.

    Raises :class:`BlindfoldUnavailable` when the workspace has more files than
    ``limit`` rather than returning a partial set.
    """
    seen: Set[str] = set()
    if not workspace or not os.path.isdir(workspace):
        return seen
    for root, dirs, files in os.walk(workspace):
        for name in files:
            if len(seen) >= limit:
                raise BlindfoldUnavailable(
                    f"the workspace has more than {limit} files, so the oracle cannot "
                    "tell the design's files from its own; clean up old run "
                    "directories or raise blindfold.SNAPSHOT_LIMIT"
                )
            seen.add(_norm(os.path.relpath(os.path.join(root, name), workspace)))
    return seen


def _manifest_roles(workspace: str) -> Dict[str, str]:
    """``{path: role}`` as the manifest sees the workspace — stored roles where
    the manifest has them, inferred ones (``_looks_like_tb``) where it does not,
    so an unregistered testbench is still recognised as one."""
    roles: Dict[str, str] = {}
    try:
        from src.tools.manifest import read_manifest

        for f in read_manifest(workspace).files:
            roles[_norm(f.path)] = f.role
    except Exception:  # noqa: BLE001 - no manifest means no design sources known
        pass
    try:
        with open(os.path.join(workspace, "manifest.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        for entry in data.get("testbenches") or []:
            if isinstance(entry, dict) and entry.get("file"):
                roles[_norm(entry["file"])] = "tb"
    except (OSError, ValueError, AttributeError):
        pass
    roles.pop("", None)
    return roles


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
        roles = _manifest_roles(workspace)
        self.parent_testbenches: Set[str] = {p for p, r in roles.items() if r == "tb"} & self.before
        #: Pre-existing files the child may COMPILE: the design under test.
        #: Everything else that pre-existed (an unregistered testbench, a
        #: helper module carrying the parent's expectations) may not.
        self.design_sources: Set[str] = (
            {p for p, r in roles.items() if r in ("rtl", "include")} & self.before
        ) - self.parent_testbenches
        self.written: Set[str] = set()

    def _resolve(self, value: str, exts: tuple = ()) -> str:
        """The workspace-relative path the TOOL will use for ``value``.

        The tools resolve liberally: an absolute in-workspace path, a bare
        basename found in a subdirectory, an extension-less name. Judging the
        raw string would let any of those spellings reach a file the rule
        refuses, so the blindfold resolves exactly as the tools do and judges
        the result. A value the resolver cannot place is judged as written —
        the tool will refuse it too.
        """
        if not self.workspace:
            return _norm(value)
        try:
            from src.tools.file_resolver import resolve_workspace_file

            return _norm(resolve_workspace_file(self.workspace, str(value), exts=exts))
        except Exception:  # noqa: BLE001 - unresolvable: the tool fails as well
            return _norm(value)

    def may_compile(self, rel: str) -> bool:
        rel = _norm(rel)
        return rel in self.written or rel not in self.before or rel in self.design_sources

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
            if target and not (self.may_read(str(target))
                               and self.may_read(self._resolve(str(target), _READ_EXTS.get(tool, ())))):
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
            if tool == "cocotb_tool":
                # A cocotb module is an import name: 'verif.test_dut' is the
                # file verif/test_dut.py.
                raw = str(target)
                if raw.endswith(".py"):
                    raw = raw[:-3]
                as_path = raw.replace(".", "/")
                candidates = {_norm(as_path + ".py"), self._resolve(as_path, (".py",))}
            else:
                candidates = {_norm(str(target)), self._resolve(str(target), (".sby",))}
            if not candidates & self.written and candidates & self.before:
                return (
                    f"'{target}' is the design session's own check, written from the "
                    "same reading of the spec as the RTL. An oracle runs only checks "
                    "it wrote itself."
                )
        if tool in ("run_simulation", "linter_tool", "cocotb_tool"):
            raw = _as_list(args.get("verilog_files"))
            if tool == "run_simulation" and not raw:
                return (
                    "run_simulation without verilog_files compiles the manifest's "
                    "testbench, which is the design session's own check. Pass "
                    "verilog_files explicitly: the design sources plus the testbench "
                    "you wrote."
                )
            files = {self._resolve(f, _HDL_EXTS) for f in raw} | {_norm(f) for f in raw}
            borrowed = sorted(f for f in files if not self.may_compile(f))
            if borrowed:
                return (
                    f"{', '.join(borrowed)} is not part of the design under test: it is "
                    "the design session's own testbench or helper, written from the same "
                    "reading of the spec as the RTL. Compile the design sources "
                    f"({', '.join(sorted(self.design_sources)) or 'see get_manifest'}) "
                    "with a testbench you wrote yourself."
                )
        return None

    def record(self, tool: str, args: Dict[str, Any], result: Any = None) -> None:
        """Note a write that actually succeeded, so the child can read it back.

        ``write_file`` reports failure as an ``Error: ...`` string rather than
        by raising, so the result is checked: ``written`` means files the
        child really wrote."""
        content = getattr(result, "content", result)
        if getattr(result, "status", None) == "error" or (
            isinstance(content, str) and content.lstrip().startswith("Error")
        ):
            return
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
        self.blindfold.record(name, args, result)
        return result

    async def awrap_tool_call(self, request, handler):
        name, args, refused = self._check(request)
        if refused is not None:
            return refused
        result = await handler(request)
        self.blindfold.record(name, args, result)
        return result
