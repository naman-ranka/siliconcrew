"""The SiliconCrew workspace view, served as an MCP App.

MCP Apps (extension ``io.modelcontextprotocol/ui``, spec 2026-01-26) let a tool
point at an HTML page the server serves under ``ui://``. A host that supports
the extension (Claude on the web and desktop, ChatGPT, VS Code, Goose, ...)
renders that page in a sandboxed iframe next to the tool call and hands it the
call's arguments and result. A host that does not support it ignores the
metadata, so a plain MCP client (Claude Code, Codex, Cursor CLI) sees exactly
the tools it saw before.

What this module adds, and nothing else:

* ONE view, ``ui://siliconcrew/workspace.html``: a self-contained page (no CDN,
  no network) with the run list, file tree, activity, a waveform viewer and a
  layout viewer. It is a viewer, not an actor (invariant 6): it never runs a
  design tool on its own.
* WHICH tools open it is declared on each tool (``@policy(opens_view=True)``:
  the call produces or inspects a run, or lists the workspace), not listed
  here. Its call opens the view focused on that run.
* THREE app-only read tools (``visibility: ["app"]``) that the view calls for
  data the design tools do not return in a drawable form: the workspace
  snapshot, a parsed VCD, a rendered layout. They are viewer reads, the MCP
  twin of the workbench's REST GETs (``/runs``, ``/waveform``, ``/layout``),
  which is why they are not in the design-tool registry and do not write
  activity events. They are advertised only to clients that declare the
  extension, so they never reach a plain client's tool list.

The transport-specific question "did this client declare the extension?" is
answered by ``client_supports_ui`` from a capabilities object; the server
decides where that object comes from (initialize today, per-request ``_meta``
under the stateless 2026-07-28 protocol).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

UI_EXTENSION_ID = "io.modelcontextprotocol/ui"
UI_MIME_TYPE = "text/html;profile=mcp-app"
WORKSPACE_VIEW_URI = "ui://siliconcrew/workspace.html"

# Payload ceilings for the app-only tools. A view is not a download channel:
# past these the tool answers with an honest "too large" instead of a payload
# the host may refuse or truncate silently.
MAX_FILES = 2000
MAX_ACTIVITY = 40
MAX_PAYLOAD_CHARS = 4_000_000

_HTML_PATH = Path(__file__).with_name("workspace.html")

VIEW_SNAPSHOT_TOOL = "ui_workspace_snapshot"
VIEW_WAVEFORM_TOOL = "ui_waveform_data"
VIEW_LAYOUT_TOOL = "ui_layout_svg"
VIEW_TOOL_NAMES = frozenset({VIEW_SNAPSHOT_TOOL, VIEW_WAVEFORM_TOOL, VIEW_LAYOUT_TOOL})


# --- Negotiation ---------------------------------------------------------------


def client_supports_ui(capabilities: Any) -> bool:
    """True iff ``capabilities`` declares MCP Apps with HTML views.

    Accepts the SDK's ``ClientCapabilities`` (the ``extensions`` key arrives as
    a pydantic extra) or a plain dict, so the caller can pass whatever its
    protocol version delivers.
    """
    if capabilities is None:
        return False
    if isinstance(capabilities, dict):
        extensions = capabilities.get("extensions")
    else:
        extensions = getattr(capabilities, "extensions", None)
        if extensions is None:
            extensions = (getattr(capabilities, "model_extra", None) or {}).get("extensions")
    if not isinstance(extensions, dict):
        return False
    ui = extensions.get(UI_EXTENSION_ID)
    if not isinstance(ui, dict):
        return False
    mime_types = ui.get("mimeTypes")
    # The spec makes mimeTypes REQUIRED; a client that names the extension but
    # lists no types has still said it renders views, so do not punish it.
    return mime_types is None or UI_MIME_TYPE in (mime_types or [])


# Key under which a view-opening tool result names the session it acted on.
RESULT_SESSION_KEY = "siliconcrew/sessionId"


def result_meta(session_id: str) -> Dict[str, Any]:
    """``CallToolResult._meta`` for a view-opening call: the resolved session."""
    return {RESULT_SESSION_KEY: session_id}


# --- Tool metadata -------------------------------------------------------------


def opens_workspace_view(tool_name: str) -> bool:
    """Whether a design tool's call should open the workspace view.

    Declared on the tool itself (``@policy(opens_view=True)``) and read through
    the one policy view, ``tool_catalog.OPENS_VIEW``: no tool list here.
    """
    from src.api import tool_catalog

    return tool_name in tool_catalog.OPENS_VIEW


def design_tool_meta(tool_name: str) -> Optional[Dict[str, Any]]:
    """``Tool._meta`` for a design tool: links it to the view, or None."""
    if not opens_workspace_view(tool_name):
        return None
    return {"ui": {"resourceUri": WORKSPACE_VIEW_URI}}


def view_tools() -> List[Any]:
    """The app-only tools, as MCP ``Tool`` objects (hidden from the model)."""
    from mcp.types import Tool

    meta = {"ui": {"resourceUri": WORKSPACE_VIEW_URI, "visibility": ["app"]}}
    session_arg = {
        "type": "string",
        "description": "Session id. Omit to use the caller's active session.",
    }
    return [
        Tool(
            name=VIEW_SNAPSHOT_TOOL,
            description=(
                "Workspace view data: files, sim and synthesis runs, recent "
                "activity. Called by the SiliconCrew view, not by the model."
            ),
            inputSchema={"type": "object", "properties": {"session_id": session_arg}},
            _meta=meta,
        ),
        Tool(
            name=VIEW_WAVEFORM_TOOL,
            description="Parsed VCD for the waveform view. Called by the view, not by the model.",
            inputSchema={
                "type": "object",
                "properties": {"session_id": session_arg, "path": {"type": "string"}},
                "required": ["path"],
            },
            _meta=meta,
        ),
        Tool(
            name=VIEW_LAYOUT_TOOL,
            description="GDS rendered as SVG for the layout view. Called by the view, not by the model.",
            inputSchema={
                "type": "object",
                "properties": {"session_id": session_arg, "path": {"type": "string"}},
                "required": ["path"],
            },
            _meta=meta,
        ),
    ]


# --- The view resource ---------------------------------------------------------


def view_html() -> str:
    return _HTML_PATH.read_text(encoding="utf-8")


def view_resource_listing() -> Any:
    from mcp.types import Resource

    return Resource(
        uri=WORKSPACE_VIEW_URI,
        name="SiliconCrew workspace view",
        description="Live view of the active design workspace: runs, files, waveforms, layout.",
        mimeType=UI_MIME_TYPE,
    )


def view_resource_contents() -> Any:
    """The ``resources/read`` content item for the view.

    No ``csp`` block: the page loads nothing from the network, so the spec's
    restrictive default CSP (no connect, no remote scripts) is exactly right.
    ``preferredDisplayMode`` is Claude's own extension: open in the side panel
    next to the conversation when there is one. Other hosts ignore it.
    """
    from mcp.types import TextResourceContents

    return TextResourceContents(
        uri=WORKSPACE_VIEW_URI,
        mimeType=UI_MIME_TYPE,
        text=view_html(),
        _meta={"ui": {"prefersBorder": False, "preferredDisplayMode": "fullscreen"}},
    )


# --- App-only tool bodies ------------------------------------------------------
# Each runs INSIDE the caller's session scope (the server binds it), takes the
# resolved workspace, and returns (text summary, structured payload).


class ViewToolError(ValueError):
    """A view request that cannot be answered (bad path, missing file)."""


def _contained(workspace: str, rel_path: Any) -> str:
    from src.utils.paths import is_within

    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ViewToolError("'path' must be a workspace-relative file path.")
    # Run records written on Windows carry backslash paths (vcdPath).
    rel_path = rel_path.replace("\\", "/")
    full = os.path.join(workspace, rel_path)
    if os.path.isabs(rel_path) or not is_within(workspace, full):
        raise ViewToolError("Access denied: the path leaves the workspace.")
    if not os.path.isfile(full):
        raise ViewToolError(f"File not found: {rel_path}")
    return full


def _bounded(payload: Dict[str, Any], what: str) -> Dict[str, Any]:
    size = len(json.dumps(payload, default=str))
    if size > MAX_PAYLOAD_CHARS:
        return {
            "tooLarge": True,
            "message": (
                f"This {what} is {size:,} characters as JSON, over the view's "
                f"{MAX_PAYLOAD_CHARS:,} limit. Open it in the SiliconCrew workbench."
            ),
        }
    return payload


def _list_files(workspace: str) -> Tuple[List[Dict[str, Any]], int]:
    """Workspace files, shallowest first, capped. Hidden entries skipped."""
    found: List[Tuple[int, str, int]] = []
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, workspace).replace(os.sep, "/")
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            found.append((rel.count("/"), rel, size))
    found.sort()
    total = len(found)
    return [{"path": p, "size": s} for _, p, s in found[:MAX_FILES]], total


def workspace_snapshot(workspace: str, session_id: str) -> Dict[str, Any]:
    from datetime import datetime, timezone

    from src.api.actions import _synth_to_run
    from src.api.activity import read_activity
    from src.tools.sim_manager import list_sim_runs
    from src.tools.synthesis_manager import list_synthesis_runs

    files, total = _list_files(workspace)
    runs: List[Dict[str, Any]] = list(list_sim_runs(workspace))
    runs.extend(_synth_to_run(workspace, item) for item in list_synthesis_runs(workspace))
    runs.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
    return {
        "sessionId": session_id,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "files": files,
        "fileCount": total,
        "filesTruncated": total > len(files),
        "runs": runs,
        "activity": read_activity(workspace, limit=MAX_ACTIVITY)["events"],
    }


def waveform_data(workspace: str, rel_path: Any) -> Dict[str, Any]:
    from src.utils.vcd_view import VcdParseError, parse_vcd_payload

    full = _contained(workspace, rel_path)
    try:
        payload = parse_vcd_payload(full, rel_path)
    except VcdParseError as exc:
        raise ViewToolError(f"Could not parse {rel_path}: {exc}") from exc
    return _bounded(payload, "waveform")


def layout_svg(workspace: str, rel_path: Any) -> Dict[str, Any]:
    from src.utils.layout_view import render_layout_svg

    full = _contained(workspace, rel_path)
    return _bounded(render_layout_svg(full, rel_path), "layout")


def run_view_tool(name: str, arguments: Dict[str, Any], workspace: str, session_id: str) -> Tuple[str, Dict[str, Any]]:
    """Dispatch one app-only tool. Returns (short text, structured payload)."""
    if name == VIEW_SNAPSHOT_TOOL:
        snap = workspace_snapshot(workspace, session_id)
        text = f"{len(snap['runs'])} runs, {snap['fileCount']} files in session {session_id}."
        return text, snap
    if name == VIEW_WAVEFORM_TOOL:
        data = waveform_data(workspace, arguments.get("path"))
        return f"Waveform {arguments.get('path')}: {data.get('signalCount', 0)} signals.", data
    if name == VIEW_LAYOUT_TOOL:
        data = layout_svg(workspace, arguments.get("path"))
        return f"Layout {arguments.get('path')}.", data
    raise ViewToolError(f"Unknown view tool: {name}")
