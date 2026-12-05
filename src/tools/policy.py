"""Tool policy — the one declaration every registry tool carries.

Lives in its own dependency-free module (no LangChain, no tool engines) so a
PLUGIN can declare policy on its tools without importing ``src.tools.wrappers``
— which is the module that loads plugins, so importing it from a plugin would be
a cycle. ``src.tools.wrappers`` re-exports every name here unchanged, so every
existing ``from src.tools.wrappers import ToolPolicy, policy, ...`` still works.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

# =============================================================================
# Tool policy — declared AT the tool, read everywhere
# =============================================================================
# One rule: a tool's policy is written once, on the tool itself. Nothing else
# in this repo may hand-maintain a list of tool names to classify them.
#
# Carrier: ``__tool_policy__`` on the undecorated function, which LangChain's
# ``@tool`` keeps reachable as ``StructuredTool.func`` (already relied on by
# ``tool_catalog.validate_and_execute``). ``BaseTool.metadata`` was the
# alternative and was rejected on evidence: ``langchain_core.tools.tool()``
# (1.6.0) takes no ``metadata`` argument, so it could only be assigned AFTER
# the definition — a second site, i.e. exactly the drift this removes.
#
# Readers (there are no others; add one and add it here):
#   category         -> tool_catalog.TOOL_CATEGORIES / category_of / build_catalog;
#                       mcp_server picks Action.SYNTHESIZE vs Action.SAVE from it
#   protected        -> tool_catalog.PROTECTED_TOOLS -> /invoke sign-in gate
#                       (actions.py) and the MCP capability gate
#   mutates          -> tool_catalog.MUTATING_TOOLS -> hosted workspace sync
#                       (mcp_server, actions.run_scoped) and the catalog flag
#   async_job        -> tool_catalog.ASYNC_TOOLS -> catalog flag; the UI renders
#                       dispatch-then-poll instead of blocking
#   surfaces         -> which registries a tool is in: "agent" (architect_tools),
#                       "mcp" (mcp_tools), "ui" (Command Surface; absence is
#                       tool_catalog.EXCLUDED_FROM_UI), "codex" (the extra tool
#                       only a Codex-launched MCP server advertises, on top of
#                       the mcp set)
#   requires_session -> tool_catalog.requires_session() -> the MCP server's
#                       session gate. False ONLY for the session tools below:
#                       the gate fires before every call, so a tool a stranger
#                       needs BEFORE a session exists must say so here. This is
#                       what the gate reads instead of naming those tools.
#   disabled_when_bound
#                    -> mcp_server's bound-session refusal AND the codex
#                       engine's disabled_tools. A server bound to ONE session
#                       (Codex) cannot offer tools that create, list, switch or
#                       delete sessions; the tools say so, the two consumers
#                       read it.
#   attempt_role     -> attempt_logger: which tool calls open a new attempt
#                       (a change) and which close one (a checkpoint)
#   attempt_parser   -> attempt_logger: how THIS tool's result fills the
#                       attempt summary. Declared here so there is no
#                       name-keyed dispatch chain in the logger.


# Where a tool is offered. "agent" is the in-process architect's tool list;
# "mcp" is what a default MCP connection is advertised; "ui" is the Command
# Surface / REST /invoke; "codex" is served ONLY by a server started with
# --codex-tools, in addition to the "mcp" set — that flag is how our own first
# party clients start it (the Codex runtime and the benchmark harness), so it
# means "this client asked for the extra tools", not "this client is Codex".
SURFACE_NAMES = frozenset({"agent", "mcp", "ui", "codex"})
ALL_SURFACES = ("agent", "mcp", "ui")

# HIDDEN BY DEFAULT, and hidden from WHOM: a rare-flow or environment-dependent
# tool that no longer costs an agent description bytes it will almost never use.
# It is NOT deleted and NOT unreachable — a person can still run it from the
# Command Surface, and a first-party client that started the server with
# --codex-tools is still offered it. What it leaves is the two surfaces that pay
# for every description on every turn: the architect's tool list, and the
# default MCP advertisement a stranger's client caches.
#
# cocotb_tool and sby_tool are NOT hidden: the main use of SiliconCrew is people
# attaching their own workflows over MCP, and a testbench-with-coverage tool and
# a formal tool are what those workflows verify with. Their descriptions are
# worth the bytes. Per-client narrowing is connect-time tool scoping (P6);
# there is deliberately no runtime toggle (the last one leaked across tenants).
HIDDEN_BY_DEFAULT = ("ui", "codex")

# How a tool call moves the attempt log forward (see attempt_logger).
ATTEMPT_ROLES = frozenset({"rtl_change", "synth_change", "checkpoint"})


@dataclass(frozen=True)
class ToolPolicy:
    """Everything about a tool that is not derivable from its own schema.

    Every field is required except ``disabled_when_bound`` and the two attempt
    fields, whose honest defaults are "a session-bound server may run this" and
    "this tool does not take part in attempt tracking". Omitting a required
    field is a TypeError at import; omitting the whole policy is caught by
    tests/test_tool_policy.py.
    """

    category: str
    protected: bool
    mutates: bool
    async_job: bool
    surfaces: frozenset
    requires_session: bool
    disabled_when_bound: bool = False
    attempt_role: "str | None" = None
    attempt_parser: "Callable | None" = None
    # MCP Apps: this call produces or inspects a run (or the workspace as a
    # whole), so a client that renders views opens the workspace view focused
    # on it (src/mcp_app). Presentation only: never changes what the tool does.
    opens_view: bool = False

    def __post_init__(self):
        if not self.category or not self.category.strip():
            raise ValueError("ToolPolicy.category must be a non-empty category name")
        surfaces = frozenset(self.surfaces)
        unknown = surfaces - SURFACE_NAMES
        if unknown:
            raise ValueError(f"unknown surface(s) {sorted(unknown)}; known: {sorted(SURFACE_NAMES)}")
        if not surfaces:
            raise ValueError("a tool with no surface is unreachable — delete it instead")
        object.__setattr__(self, "surfaces", surfaces)
        if self.attempt_role is not None and self.attempt_role not in ATTEMPT_ROLES:
            raise ValueError(f"unknown attempt_role {self.attempt_role!r}; known: {sorted(ATTEMPT_ROLES)}")


def policy(**fields):
    """Attach a :class:`ToolPolicy` to the function ``@tool`` will wrap.

    Applied UNDER ``@tool`` so the attribute lands on the plain function that
    survives as ``StructuredTool.func``::

        @tool
        @policy(category="essential", ...)
        def read_file(filename: str) -> str: ...
    """
    p = ToolPolicy(**fields)

    def attach(fn):
        fn.__tool_policy__ = p
        return fn

    return attach


def tool_policy(t) -> ToolPolicy:
    """The policy declared on a registry tool. Raises for a tool without one —
    there is no permissive default, by design."""
    p = getattr(getattr(t, "func", None), "__tool_policy__", None)
    if p is None:
        raise ValueError(
            f"tool '{getattr(t, 'name', t)}' declares no @policy — every tool must "
            "(see ToolPolicy above)"
        )
    return p
