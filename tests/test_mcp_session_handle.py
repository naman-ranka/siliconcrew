"""The explicit session handle on MCP tools (MCP 2026-07-28, SEP-2567).

The 2026-07-28 MCP spec removed protocol-level sessions (``Mcp-Session-Id``,
the ``initialize`` handshake). Its prescribed replacement for cross-call state
is a server-minted handle the model passes back as an ordinary tool argument.
SiliconCrew's session id is such a handle, so every tool that acts in a
workspace now takes an optional ``session_id``:

* advertised on exactly the tools whose policy needs a session, never required;
* it routes THIS call to that workspace and never moves the active pointer;
* it works with no active session at all (a stateless client);
* an id the caller does not own is refused and never materialized;
* omitted, today's active-session behaviour is unchanged.

The read-only annotation is checked here too: it is derived from the same
``@policy`` and lands on the same ``tools/list`` entries.
"""
import asyncio
import os

import pytest

from mcp.shared.memory import create_connected_server_and_client_session

from mcp_server import SESSION_HANDLE_ARG, RTLDesignMCPServer
from src.api.tool_catalog import MUTATING_TOOLS, requires_session
from src.platform_engines.workspace_provider import set_workspace_provider
from src.utils.session_context import LocalWorkspaceProvider


def _text(results) -> str:
    return " ".join(getattr(r, "text", "") for r in results)


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("RTL_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("RTL_DATA_DIR", str(tmp_path / "data"))
    # The workspace provider is a process-wide cache: pin it to THIS test's
    # workspace, or tool calls land in whichever test built it first.
    set_workspace_provider(LocalWorkspaceProvider(str(tmp_path / "ws")))
    yield RTLDesignMCPServer()
    set_workspace_provider(None)


def _advertised(server) -> dict:
    return {t.name: t for t in asyncio.run(server.list_tools())}


def test_handle_is_advertised_on_exactly_the_session_tools(server):
    advertised = _advertised(server)
    assert advertised, "no tools advertised"
    for name, tool in advertised.items():
        props = (tool.inputSchema or {}).get("properties") or {}
        required = (tool.inputSchema or {}).get("required") or []
        if requires_session(name):
            assert SESSION_HANDLE_ARG in props, f"{name} does not take the session handle"
            assert props[SESSION_HANDLE_ARG]["type"] == "string"
            assert SESSION_HANDLE_ARG not in required, f"{name} requires the handle"
    # Sessionless tools keep their own schemas untouched: set_active_session's
    # session_id is its own REQUIRED argument, not the optional handle.
    own = advertised["set_active_session"].inputSchema
    assert SESSION_HANDLE_ARG in own["required"]
    assert "list_sessions_tool" in advertised
    assert SESSION_HANDLE_ARG not in (advertised["list_sessions_tool"].inputSchema.get("properties") or {})


def test_handle_routes_the_call_and_leaves_the_active_session_alone(server):
    mgr = server.session_manager
    a = mgr.create_session("design_a")
    b = mgr.create_session("design_b")
    server.current_session = b

    out = _text(asyncio.run(server.call_tool(
        "write_file", {"filename": "top.v", "content": "module top; endmodule\n", SESSION_HANDLE_ARG: a},
    )))

    assert "error" not in out.lower(), out
    assert os.path.isfile(os.path.join(mgr.get_workspace_path(a), "top.v"))
    assert not os.path.exists(os.path.join(mgr.get_workspace_path(b), "top.v"))
    # The handle named the workspace for one call; the pointer did not move.
    assert server.current_session == b


def test_handle_works_with_no_active_session(server):
    """A stateless client never calls set_active_session at all."""
    mgr = server.session_manager
    sid = mgr.create_session("stateless")
    assert server.current_session is None

    asyncio.run(server.call_tool(
        "write_file", {"filename": "a.v", "content": "// a\n", SESSION_HANDLE_ARG: sid},
    ))
    out = _text(asyncio.run(server.call_tool("read_file", {"filename": "a.v", SESSION_HANDLE_ARG: sid})))

    assert "// a" in out
    assert server.current_session is None


def test_unknown_handle_is_refused_and_never_materialized(server):
    ghost = "no_such_session_123"
    out = _text(asyncio.run(server.call_tool(
        "write_file", {"filename": "x.v", "content": "x", SESSION_HANDLE_ARG: ghost},
    )))

    assert "not found" in out.lower()
    assert not os.path.exists(server.session_manager.get_workspace_path(ghost))


def test_non_string_handle_is_refused(server):
    out = _text(asyncio.run(server.call_tool("list_files_tool", {SESSION_HANDLE_ARG: 7})))
    assert SESSION_HANDLE_ARG in out and "string" in out


def test_omitted_handle_keeps_the_active_session_behaviour(server):
    mgr = server.session_manager
    sid = mgr.create_session("classic")
    server.current_session = sid

    asyncio.run(server.call_tool("write_file", {"filename": "c.v", "content": "// c\n"}))

    assert os.path.isfile(os.path.join(mgr.get_workspace_path(sid), "c.v"))


def test_hosted_handle_for_another_tenants_session_is_refused(server):
    """Tenancy: a handle is checked against the CALLER on every call."""
    mgr = server.session_manager
    server._hosted = True
    alice = mgr.create_session("alice_design", user_id="alice")
    bob = mgr.create_session("bob_design", user_id="bob")
    server.scoped_user_id = lambda: "alice"

    out = _text(asyncio.run(server.call_tool(
        "write_file", {"filename": "evil.v", "content": "x", SESSION_HANDLE_ARG: bob},
    )))
    assert "not found" in out.lower()
    assert not os.path.exists(os.path.join(mgr.get_workspace_path(bob), "evil.v"))

    asyncio.run(server.call_tool(
        "write_file", {"filename": "ok.v", "content": "// ok\n", SESSION_HANDLE_ARG: alice},
    ))
    assert os.path.isfile(os.path.join(mgr.get_workspace_path(alice), "ok.v"))


def test_handle_passes_the_sdk_input_validation_over_the_wire(server):
    """End to end through a real client: the SDK validates arguments against
    the advertised inputSchema, so the handle must be IN that schema."""
    sid = server.session_manager.create_session("wire")

    async def main():
        async with create_connected_server_and_client_session(server.server) as client:
            await client.call_tool("write_file", {"filename": "w.v", "content": "// w\n", SESSION_HANDLE_ARG: sid})
            return await client.call_tool("read_file", {"filename": "w.v", SESSION_HANDLE_ARG: sid})

    result = asyncio.run(main())
    assert not result.isError
    assert "// w" in result.content[0].text


def test_read_only_annotation_follows_the_policy(server):
    advertised = _advertised(server)
    for name, tool in advertised.items():
        read_only = bool(tool.annotations and tool.annotations.readOnlyHint)
        expected = requires_session(name) and name not in MUTATING_TOOLS
        assert read_only == expected, f"{name}: readOnlyHint={read_only}, policy says {expected}"
    assert advertised["read_file"].annotations.readOnlyHint is True
    assert advertised["write_file"].annotations is None
    # The session tools never claim read-only: creating or deleting a session
    # changes the server even though their policy has mutates=False.
    assert advertised["delete_session_tool"].annotations is None
