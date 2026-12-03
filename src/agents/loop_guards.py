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
* **an error streak**: the same tool erroring three times in a row. A wrong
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
    "failed", "error", "timeout", "test_failed", "compile_failed", "sim_failed",
})


# --- what a tool IS, read from its own policy ------------------------------

@lru_cache(maxsize=1)
def _classes() -> Tuple[FrozenSet[str], FrozenSet[str]]:
    """(checks, changers), derived from the tools' declared policy.

    * a CHECK produces a verdict about the design: the essential/verification
      tools that record a checkpoint attempt, and the verification tools that
      run something (cocotb, formal);
    * a CHANGER alters what a check would see: anything recorded as an RTL
      change, and any mutating manifest tool.

    Derived, not listed, so a renamed or new tool is classified by the same
    ``@policy`` that already decides where it appears.
    """
    try:
        from src.tools.wrappers import ALL_TOOLS, tool_policy
    except Exception:  # noqa: BLE001 - a guard must never break agent build
        return frozenset(), frozenset()
    checks, changers = set(), set()
    for t in ALL_TOOLS:
        p = tool_policy(t)
        if p.category in ("essential", "verification") and (
            p.attempt_role == "checkpoint" or (p.category == "verification" and p.mutates)
        ):
            checks.add(t.name)
        if p.attempt_role == "rtl_change" or (p.category == "manifest" and p.mutates):
            changers.add(t.name)
    # A delegation can write files (a verify-tb child writes a testbench).
    try:
        from src.agents.subagents import subagent_tool_names

        changers.update(subagent_tool_names())
    except Exception:  # noqa: BLE001
        pass
    return frozenset(checks), frozenset(changers)


# --- reading a result --------------------------------------------------------

def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        )
    return str(content or "")


def is_tool_error(msg: ToolMessage) -> bool:
    """The TOOL failed (bad argument, missing file, crash) — not the design."""
    if getattr(msg, "status", None) == "error":
        return True
    return _text(msg.content).lstrip().startswith(("Error:", "❌"))


def is_failing_verdict(msg: ToolMessage) -> bool:
    """A check ran and the design did not pass it."""
    if is_tool_error(msg):
        return False
    text = _text(msg.content).strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            for key in ("status", "simStatus"):
                if str(data.get(key, "")).lower() in _FAILED_STATUSES:
                    return True
            return False
    head = text[:400]
    return any(marker in head for marker in ("FAILED", "DID NOT", "did not complete"))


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

    Each result is judged only from what came before it in the segment, so
    the answer for message k never changes as the conversation grows.
    """
    checks, changers = _classes()
    start = _segment_start(messages)
    calls: Dict[str, Tuple[str, Any]] = {}
    # fingerprint -> (verdict word, index) of the latest identical check
    # still valid (no change since)
    last_check: Dict[str, Tuple[str, int]] = {}
    error_run: Dict[str, int] = {}
    failing_runs = 0
    out: Dict[int, List[str]] = {}

    for i in range(start, len(messages)):
        msg = messages[i]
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
                    f"{NOTE_PREFIX} {name} has now returned an error {ERROR_STREAK} "
                    "times in a row. Retrying will not fix it: read the error text, "
                    "check each argument against the tool description, confirm the "
                    "files it names exist (list them), or take a different route. If "
                    "the tool itself is broken, say so to the user."
                )
        else:
            error_run[name] = 0

        # Rule: many failing verification runs without the user in between.
        if name in checks and is_failing_verdict(msg):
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
