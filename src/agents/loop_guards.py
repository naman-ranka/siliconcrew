"""Loop guards: keep the agent's tool loop alive, and stop it spinning.

Two failure modes of the architect's ReAct loop, each cheap to fix at the
middleware layer and expensive everywhere else.

1. A tool that RAISES ends the turn
-----------------------------------
LangGraph's ``ToolNode`` converts only argument-validation errors into a tool
result; any other exception propagates and kills the whole turn. The user sees
a red error frame at the deepest point of their work, every tool call the model
made in parallel with the crashing one is lost, and the next turn starts with
dangling-call repair. Almost every wrapper returns ``"Error: ..."`` for the
failures it foresees, so what escapes is by definition the unforeseen: a
malformed run record, a Docker hiccup, a race with the editor. None of those
is a reason to end the conversation — the model can read an error and take
another route, which is what it does with every foreseen error already.

:class:`ToolCrashRecoveryMiddleware` turns an escaping exception into an error
``ToolMessage`` that says what happened and that it is a TOOL failure, not a
verdict about the design. LangGraph control flow (``GraphBubbleUp``: interrupts,
parent commands) is re-raised untouched — it is not an error.

2. A loop that re-runs what cannot change
-----------------------------------------
The CVDP post-mortem (§6) found a behavioural tell: failing runs "loop on
cocotb + linter, re-verifying the same broken code", while passing runs commit
forward progress. Two concrete shapes of that are detectable from the message
history alone:

* **an identical re-run**: the same check, with the same arguments, after no
  tool has changed a file. Simulation is deterministic; the result cannot
  differ, and the call spends a step of a 27-call turn to learn nothing.
* **an error streak**: the same tool erroring on each of its last three calls. A wrong
  argument or a missing file does not fix itself on the fourth try.

And one softer shape, the fix-and-rerun treadmill: many failing verification
runs since the user last spoke. That is not wrong in itself, so the guard does
not refuse anything; at fixed milestones it reminds the model of the procedure
that breaks the loop (first divergence, re-derive from the spec, suspect the
testbench as well as the RTL, report honestly if it will not converge).

How the guidance reaches the model, and why there
-------------------------------------------------
:class:`LoopGuardMiddleware` is ``wrap_model_call``: it appends a short note to
the model-facing COPY of the tool result it is about. The checkpoint is never
touched (so the user's transcript and the UI's tool cards are exactly what the
tool returned, and JSON results stay parseable), and no graph step is spent.

The notes are a pure function of the history: every tool result in the current
segment is annotated from the messages BEFORE it, the same way on every model
call. So the prefix the provider sees is stable from call to call, a prompt
cache keeps working, and there is no state to leak between threads — the
architect graph can be built per turn or cached, and resumed from a checkpoint,
without the guard noticing.

"Current segment" means since the user's last message. A user who speaks may
have edited files in the editor, so nothing before that counts as unchanged.
"""
from __future__ import annotations

import json
import logging
import traceback
from functools import lru_cache
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

log = logging.getLogger(__name__)

#: Consecutive tool ERRORS (not failing verdicts) before the streak note.
ERROR_STREAK = 3

#: Failing verification runs since the user spoke at which the treadmill note
#: appears: at this count and each multiple of it.
FAILING_RUN_MILESTONE = 6

#: Prefix on every note, so a reader of a model transcript can tell the
#: guard's words from the tool's.
NOTE_PREFIX = "[loop guard]"

#: Verdict words a check tool uses for "this did not pass".
_FAILED_STATUSES = frozenset({
    "failed", "timeout", "test_failed", "compile_failed", "sim_failed",
})

#: Statuses that mean the run itself did not complete normally. A retry of
#: one of these is legitimate (a Docker hiccup, a loaded host), so they are
#: never remembered as "the result you already had".
_UNSTABLE_STATUSES = frozenset({"timeout"})


# --- what a tool IS, read from its own policy ------------------------------

@lru_cache(maxsize=1)
def _classes() -> Tuple[FrozenSet[str], FrozenSet[str]]:
    """(checks, changers), derived from the tools' declared policy.

    See :func:`_classes_full`; this pair is what most rules need."""
    checks, changers, _runs = _classes_full()
    return checks, changers


@lru_cache(maxsize=1)
def _classes_full() -> Tuple[FrozenSet[str], FrozenSet[str], FrozenSet[str]]:
    """(checks, changers, runs), derived from the tools' declared policy.

    * a CHECK produces a verdict about the design: the essential/verification
      tools that record a checkpoint attempt, and the verification tools that
      run something (cocotb, formal);
    * a CHANGER alters what a check might see: every tool that declares
      ``mutates`` and is not itself a check — file writes and edits, the
      manifest, synthesis (a new netlist changes a post-synth simulation),
      generated vectors and HLS output. Over-including is the safe direction:
      a spurious changer only suppresses a note, a missing one produces a
      false "nothing changed";
    * a RUN is a check that executes the design (simulation, cocotb, formal) —
      the subset the fix-and-rerun milestone counts. A lint failure is cheap
      and is not a sign of a non-converging debug loop.

    Derived, not listed, so a renamed or new tool is classified by the same
    ``@policy`` that already decides where it appears.
    """
    try:
        from src.tools.wrappers import ALL_TOOLS, tool_policy
    except Exception:  # noqa: BLE001 - a guard must never break agent build
        return frozenset(), frozenset(), frozenset()
    checks, changers, runs = set(), set(), set()
    for t in ALL_TOOLS:
        p = tool_policy(t)
        if p.category in ("essential", "verification") and (
            p.attempt_role == "checkpoint" or (p.category == "verification" and p.mutates)
        ):
            checks.add(t.name)
            if p.mutates:
                runs.add(t.name)
        elif p.mutates:
            changers.add(t.name)
    # A delegation can write files (a verify-tb child writes a testbench).
    try:
        from src.agents.subagents import subagent_tool_names

        changers.update(subagent_tool_names())
    except Exception:  # noqa: BLE001
        pass
    return frozenset(checks), frozenset(changers), frozenset(runs)


# --- reading a result --------------------------------------------------------

def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        )
    return str(content or "")


def _json(msg: ToolMessage) -> Optional[dict]:
    text = _text(msg.content).strip()
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def is_tool_error(msg: ToolMessage) -> bool:
    """The TOOL failed (bad argument, missing file, crash, a build that never
    ran a test) — not the design. Structured results say so in their own
    fields: cocotb reports ``status: "error"`` for a build or collection
    failure, and edit_file reports ``success: false`` for a patch that did
    not apply."""
    if getattr(msg, "status", None) == "error":
        return True
    if _text(msg.content).lstrip().startswith(("Error:", "❌")):
        return True
    data = _json(msg)
    if data is not None:
        if str(data.get("status", "")).lower() == "error":
            return True
        if data.get("success") is False:
            return True
    return False


def is_failing_verdict(msg: ToolMessage) -> bool:
    """A check ran and the design did not pass it."""
    if is_tool_error(msg):
        return False
    data = _json(msg)
    if data is not None:
        return any(str(data.get(k, "")).lower() in _FAILED_STATUSES for k in ("status", "simStatus"))
    # Prose results lead with their verdict ("Lint FAILED — ...", "SBY Formal
    # FAILED ...", "... DID NOT TERMINATE"); judging the first line only keeps
    # a quoted log line further down from flipping a pass.
    first = _text(msg.content).strip().splitlines()[0] if _text(msg.content).strip() else ""
    return any(marker in first for marker in ("FAILED", "DID NOT", "did not complete"))


def _is_unstable(msg: ToolMessage) -> bool:
    data = _json(msg)
    if data is not None:
        return any(str(data.get(k, "")).lower() in _UNSTABLE_STATUSES for k in ("status", "simStatus"))
    first = _text(msg.content).strip().splitlines()[0] if _text(msg.content).strip() else ""
    return "DID NOT" in first


def _fingerprint(name: str, args: Any) -> str:
    try:
        return name + ":" + json.dumps(args or {}, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return name + ":" + repr(args)


# --- the rules ---------------------------------------------------------------

def _segment_start(messages: List[Any]) -> int:
    """Index just after the user's last message (0 if there is none)."""
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage):
            return i + 1
    return 0


def notes_for(messages: List[Any]) -> Dict[int, List[str]]:
    """``{message index: [note, ...]}`` for the tool results that earn one.

    Each result is judged only from what came before it in ITS segment (the
    state resets at every user message), and every segment of the history is
    annotated, not only the current one. So the answer for message k never
    changes as the conversation grows — within a turn or across turns — and
    the prefix a provider caches stays byte-identical.
    """
    checks, changers, runs = _classes_full()
    calls: Dict[str, Tuple[str, Any]] = {}
    # fingerprint -> (verdict word, index) of the latest identical check
    # still valid (no change since)
    last_check: Dict[str, Tuple[str, int]] = {}
    error_run: Dict[str, int] = {}
    failing_runs = 0
    out: Dict[int, List[str]] = {}

    for i in range(len(messages)):
        msg = messages[i]
        if isinstance(msg, HumanMessage):
            last_check, error_run, failing_runs = {}, {}, 0
            continue
        if isinstance(msg, AIMessage):
            for call in getattr(msg, "tool_calls", None) or []:
                if call.get("id"):
                    calls[call["id"]] = (call.get("name") or "", call.get("args"))
            continue
        if not isinstance(msg, ToolMessage):
            continue
        name, args = calls.get(msg.tool_call_id, (getattr(msg, "name", "") or "", None))
        notes: List[str] = []

        # Rule: identical re-run of a check with nothing changed in between.
        if name in checks:
            fp = _fingerprint(name, args)
            prior = last_check.get(fp)
            if prior is not None:
                verdict = prior[0]
                notes.append(
                    f"{NOTE_PREFIX} This is the same {name} call, with the same "
                    f"arguments, as an earlier one ({verdict}), and no tool has "
                    "changed a file since. The run is deterministic, so this result "
                    "is what you already had. Change the design or the check, or "
                    "gather new evidence (the waveform at the first failing cycle, "
                    "the spec), before running it again."
                )

        # Rule: the same tool erroring again and again.
        if is_tool_error(msg):
            error_run[name] = error_run.get(name, 0) + 1
            if error_run[name] == ERROR_STREAK:
                notes.append(
                    f"{NOTE_PREFIX} {name} has returned an error on each of its last "
                    f"{ERROR_STREAK} calls. Retrying will not fix it: read the error text, "
                    "check each argument against the tool description, confirm the "
                    "files it names exist (list them), or take a different route. If "
                    "the tool itself is broken, say so to the user."
                )
        else:
            error_run[name] = 0

        # Rule: many failing verification runs without the user in between.
        if name in runs and is_failing_verdict(msg):
            failing_runs += 1
            if failing_runs % FAILING_RUN_MILESTONE == 0:
                notes.append(
                    f"{NOTE_PREFIX} That is {failing_runs} failing verification runs "
                    "since the user's last message, and fix-and-rerun is not "
                    "converging. Before the next edit: find the FIRST divergence in "
                    "the waveform rather than the last error; re-derive the expected "
                    "value from the spec, not from the RTL; ask whether the testbench, "
                    "not the design, is what contradicts the spec; and load the "
                    "simulation-debugging skill if you have not. If it still will not "
                    "converge, stop and report the best-known working state honestly."
                )

        # Bookkeeping AFTER the rules, so a result is judged by its past only.
        if name in changers and not is_tool_error(msg):
            last_check.clear()
        if name in checks and not is_tool_error(msg):
            if _is_unstable(msg):
                last_check.pop(_fingerprint(name, args), None)
            else:
                verdict = "failed" if is_failing_verdict(msg) else "passed"
                last_check[_fingerprint(name, args)] = (verdict, i)

        if notes:
            out[i] = notes
    return out


def guarded_view(messages: List[Any]) -> Tuple[List[Any], bool]:
    """``(messages, changed)`` with notes appended to COPIES of the results
    that earn them. Messages that need no note are passed through as-is."""
    notes = notes_for(messages)
    if not notes:
        return messages, False
    view = list(messages)
    for i, extra in notes.items():
        msg = view[i]
        content = msg.content
        suffix = "\n\n" + "\n".join(extra)
        if isinstance(content, str):
            new_content: Any = content + suffix
        elif isinstance(content, list):
            new_content = list(content) + [{"type": "text", "text": suffix.strip()}]
        else:
            continue
        view[i] = msg.model_copy(update={"content": new_content})
    return view, True


class LoopGuardMiddleware(AgentMiddleware):
    """Annotate the model's view of tool results with loop-breaking notes.

    ``wrap_model_call`` only: no graph step, no checkpoint write, no state.
    Both sync and async hooks exist because LangChain raises
    NotImplementedError on whichever path you did not define, and this repo
    drives graphs both ways.
    """

    def wrap_model_call(self, request, handler):
        messages, changed = guarded_view(request.messages)
        return handler(request.override(messages=messages) if changed else request)

    async def awrap_model_call(self, request, handler):
        messages, changed = guarded_view(request.messages)
        return await handler(request.override(messages=messages) if changed else request)


# --- crash recovery ------------------------------------------------------------

def _control_flow() -> tuple:
    """Exceptions that are LangGraph control flow, never errors to swallow."""
    try:
        from langgraph.errors import GraphBubbleUp

        return (GraphBubbleUp,)
    except Exception:  # noqa: BLE001
        return ()


def crash_message(request, exc: BaseException) -> ToolMessage:
    call = request.tool_call or {}
    name = call.get("name") or "tool"
    detail = f"{type(exc).__name__}: {exc}"
    if len(detail) > 600:
        detail = detail[:600] + " ..."
    return ToolMessage(
        content=(
            f"Error: {name} crashed before it could return a result ({detail}). "
            "This is a failure of the TOOL, not a verdict about the design: nothing "
            "it was asked to check has been checked. Do not report it as a pass or "
            "a fail. Check the arguments and the files they name, then retry once "
            "or take another route; if it crashes again, tell the user."
        ),
        tool_call_id=call.get("id") or "",
        name=name,
        status="error",
    )


class ToolCrashRecoveryMiddleware(AgentMiddleware):
    """An exception escaping a tool becomes an error result, not a dead turn."""

    def _recover(self, request, exc):
        if isinstance(exc, _control_flow()):
            raise exc
        log.warning("tool %s crashed: %s\n%s",
                    (request.tool_call or {}).get("name"), exc, traceback.format_exc())
        return crash_message(request, exc)

    def wrap_tool_call(self, request, handler):
        try:
            return handler(request)
        except Exception as exc:  # noqa: BLE001 - that is the whole job
            return self._recover(request, exc)

    async def awrap_tool_call(self, request, handler):
        try:
            return await handler(request)
        except Exception as exc:  # noqa: BLE001 - that is the whole job
            return self._recover(request, exc)


# --- the verification gate ---------------------------------------------------
#
# The honesty rule the architect prompt cares most about is "never state a
# verdict you did not read from a tool". The commonest way to break it is not a
# lie, it is an ordering: the agent runs a passing simulation, makes one more
# edit, and ends the turn on "fixed and verified". The calibration report in
# bench-orchestrator calls this a stale green. It is cheap to catch at the one
# moment it happens — the model returning a final answer while a source file
# written after the last check is still unchecked — and expensive everywhere
# after, because the user reads the final answer and moves on.
#
# The gate asks once. It re-calls the model inside the same wrap (no graph
# step) with a short note added to the system prompt, and returns whatever
# comes back: a check to run, or an answer that says the change is unverified.
# Either is honest. It never asks twice in a segment (the answer it returns is
# marked in its metadata, which the checkpoint keeps), and the discarded first
# answer's token usage is added to the returned one, so the turn's accounting
# and the hosted spend limiter see both calls.

#: Files whose change makes an earlier verdict stale. Docs and notes do not.
SOURCE_SUFFIXES = (".v", ".sv", ".vh", ".svh", ".py", ".sby", ".x", ".mem", ".hex")

#: Marker on a gated answer, in ``response_metadata``.
GATE_MARK = "siliconcrew_verification_gate"


def _written_path(args: Any) -> Optional[str]:
    if not isinstance(args, dict):
        return None
    name = args.get("filename") or args.get("spec_filename")
    return str(name) if name else None


def unverified_writes(messages: List[Any]) -> List[str]:
    """Source files written, in this segment, after the last verification run.

    Empty when nothing was checked in the segment at all: a turn that only
    edits (the user asked for a refactor, or for the file and nothing more) is
    not claiming a verdict, and the gate has nothing to hold it to.
    """
    checks, changers = _classes()
    start = _segment_start(messages)
    calls: Dict[str, Tuple[str, Any]] = {}
    checked = False
    pending: List[str] = []
    for msg in messages[start:]:
        if isinstance(msg, AIMessage):
            if (getattr(msg, "response_metadata", None) or {}).get(GATE_MARK):
                return []  # already asked in this segment; never twice
            for call in getattr(msg, "tool_calls", None) or []:
                if call.get("id"):
                    calls[call["id"]] = (call.get("name") or "", call.get("args"))
            continue
        if not isinstance(msg, ToolMessage) or is_tool_error(msg):
            continue
        name, args = calls.get(msg.tool_call_id, (getattr(msg, "name", "") or "", None))
        if name in checks:
            checked, pending = True, []
        elif name in changers and checked:
            paths = [_written_path(args)]
            data = _json(msg)
            if data is not None and isinstance(data.get("files_changed"), list):
                # edit_file's unified-diff form names no file in its arguments;
                # its result lists every file the patch touched.
                paths += [str(p) for p in data["files_changed"]]
            for path in paths:
                if path and path.lower().endswith(SOURCE_SUFFIXES) and path not in pending:
                    pending.append(path)
    return pending if checked else []


def _final_message(response) -> Optional[AIMessage]:
    if isinstance(response, AIMessage):
        return response
    for msg in reversed(getattr(response, "result", None) or []):
        if isinstance(msg, AIMessage):
            return msg
    return None


def gate_note(paths: List[str]) -> str:
    return (
        "VERIFICATION GATE: you are about to end your turn, but "
        f"{', '.join(paths)} changed after your last verification run, so no check "
        "has seen the current version. Either run the relevant check now, or end "
        "the turn saying plainly that this latest change is unverified. Do not "
        "describe it as verified or passing."
    )


def _with_note(request, note: str):
    from langchain_core.messages import SystemMessage

    current = request.system_message
    if current is None:
        return request.override(system_message=SystemMessage(content=note))
    content = current.content
    if isinstance(content, str):
        new_content: Any = content + "\n\n" + note
    else:
        new_content = list(content) + [{"type": "text", "text": note}]
    return request.override(system_message=current.model_copy(update={"content": new_content}))


def _merge(first: Optional[AIMessage], response):
    """Mark the gated answer and charge it with BOTH calls' usage."""
    from langchain_core.messages.ai import add_usage

    final = _final_message(response)
    if final is None:
        return response
    meta = dict(getattr(final, "response_metadata", None) or {})
    meta[GATE_MARK] = True
    update: Dict[str, Any] = {"response_metadata": meta}
    first_usage = getattr(first, "usage_metadata", None) if first is not None else None
    if first_usage:
        update["usage_metadata"] = add_usage(first_usage, getattr(final, "usage_metadata", None))
    marked = final.model_copy(update=update)
    if isinstance(response, AIMessage):
        return marked
    response.result = [marked if m is final else m for m in response.result]
    return response


class VerificationGateMiddleware(AgentMiddleware):
    """Ask once before a turn ends on an unchecked change. See above."""

    def _needs_gate(self, request, response) -> Optional[List[str]]:
        final = _final_message(response)
        if final is None or getattr(final, "tool_calls", None):
            return None
        return unverified_writes(request.messages) or None

    def wrap_model_call(self, request, handler):
        response = handler(request)
        paths = self._needs_gate(request, response)
        if not paths:
            return response
        return _merge(_final_message(response), handler(_with_note(request, gate_note(paths))))

    async def awrap_model_call(self, request, handler):
        response = await handler(request)
        paths = self._needs_gate(request, response)
        if not paths:
            return response
        return _merge(_final_message(response), await handler(_with_note(request, gate_note(paths))))
