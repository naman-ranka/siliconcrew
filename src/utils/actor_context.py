"""Who is calling a tool, as the platform knows it (not as the caller says).

No wrapper knows its caller: each surface hands a ``source`` literal to the
attempt logger. Report notes need an author that cannot be typed into a tool
argument, so the four entry points (agent WS loop, subagents, MCP server,
REST) set an :class:`ActorContext` beside that logging, and a tool reads it.

This is attribution, not authentication. Unset reads ``actor="unknown"``,
never "agent".

The same module carries the id of the tool call being executed, so a record a
tool emits can name the call that produced it (pairing by id beats pairing by
order when two calls of one tool overlap).
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Iterator, Optional

ACTORS = ("agent", "user", "mcp", "unknown")


@dataclass(frozen=True)
class ActorContext:
    actor: str = "unknown"            # agent | user | mcp | unknown
    model: Optional[str] = None       # the agent's model id; None over MCP/REST
    surface: Optional[str] = None     # chat | subagent:<role> | mcp | rest

    def as_dict(self) -> dict:
        return asdict(self)


UNKNOWN = ActorContext()

_ACTOR: contextvars.ContextVar[Optional[ActorContext]] = contextvars.ContextVar(
    "siliconcrew_actor", default=None)
_TOOL_CALL_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "siliconcrew_tool_call_id", default=None)


def current_actor() -> ActorContext:
    return _ACTOR.get() or UNKNOWN


def set_actor(actor: str, model: Optional[str] = None,
              surface: Optional[str] = None) -> contextvars.Token:
    """Set for the rest of the current context. Prefer :func:`actor_scope`;
    this is for a context that is itself disposable (a thread's copied
    context, an asyncio task)."""
    if actor not in ACTORS:
        actor = "unknown"
    return _ACTOR.set(ActorContext(actor=actor, model=model or None, surface=surface or None))


@contextmanager
def actor_scope(actor: str, model: Optional[str] = None,
                surface: Optional[str] = None) -> Iterator[ActorContext]:
    token = set_actor(actor, model, surface)
    try:
        yield current_actor()
    finally:
        _ACTOR.reset(token)


def current_tool_call_id() -> Optional[str]:
    return _TOOL_CALL_ID.get()


def set_tool_call_id(call_id: Optional[str]) -> contextvars.Token:
    return _TOOL_CALL_ID.set(call_id or None)


@contextmanager
def tool_call_scope(call_id: Optional[str]) -> Iterator[None]:
    token = _TOOL_CALL_ID.set(call_id or None)
    try:
        yield
    finally:
        _TOOL_CALL_ID.reset(token)
