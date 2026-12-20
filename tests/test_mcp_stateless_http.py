"""The Streamable HTTP endpoint serves both MCP protocol eras, statelessly.

MCP 2026-07-28 removed the ``initialize`` handshake and ``Mcp-Session-Id``:
every request carries its protocol version and client capabilities in
``_meta``, and any server instance must be able to answer any request. 2025-era
clients still handshake. SiliconCrew serves both from one endpoint through the
SDK's ``StreamableHTTPSessionManager(stateless=True)``.

This replaces test_mcp_preinit_error_mapping.py, which pinned the v1 SDK's
internals behind F9c/F15: after a restart or a Cloud Run revision swap, a
client that reused its connection without re-handshaking got JSON-RPC -32602
"Invalid request parameters" from the hand-wired transport. The same scenario
is asserted here at the HTTP boundary, so the test survives SDK internals.

Driven in-process through httpx's ASGI transport; no network, no uvicorn.
"""
import asyncio
import json

import httpx
import pytest

from mcp_server import RTLDesignMCPServer
from src.platform_engines.identity import Identity
from src.platform_engines.mcp_auth import MCP_IDENTITY_STATE_KEY
from src.platform_engines.settings import reset_settings_cache

_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
_MODERN = "2026-07-28"
_MODERN_META = {
    "io.modelcontextprotocol/protocolVersion": _MODERN,
    "io.modelcontextprotocol/clientCapabilities": {},
}


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("RTL_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("RTL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("SILICONCREW_HOSTED", raising=False)
    reset_settings_cache()
    try:
        yield RTLDesignMCPServer()
    finally:
        monkeypatch.delenv("SILICONCREW_HOSTED", raising=False)
        reset_settings_cache()


def _payload(response: httpx.Response) -> dict:
    """The JSON-RPC message, from a JSON body or the first SSE ``data:`` line."""
    assert response.status_code == 200, response.text
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        for line in response.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[len("data:"):])
        raise AssertionError(f"no data line in SSE body: {response.text!r}")
    return response.json()


def _exchange(app, session_manager, requests):
    """POST each (headers, body) pair in order; return the responses."""

    async def main():
        async with session_manager.run():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return [
                    await client.post("/mcp/", headers={**_HEADERS, **headers}, json=body)
                    for headers, body in requests
                ]

    return asyncio.run(main())


def _modern(method, rid, params=None, name=None):
    headers = {"MCP-Protocol-Version": _MODERN, "Mcp-Method": method}
    if name:
        headers["Mcp-Name"] = name
    body = {"jsonrpc": "2.0", "id": rid, "method": method,
            "params": {**(params or {}), "_meta": dict(_MODERN_META)}}
    return headers, body


def test_2025_client_without_handshake_is_served_not_refused(server):
    """F9c/F15: a request with no prior ``initialize`` (a reconnect after a
    restart) gets a real answer, never -32602 "Invalid request parameters"."""
    app, manager = server.get_http_app()
    [response] = _exchange(app, manager, [(
        {"MCP-Protocol-Version": "2025-06-18"},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )])

    message = _payload(response)
    assert "error" not in message, message
    assert any(t["name"] == "create_session_tool" for t in message["result"]["tools"])
    # Stateless: no session is minted for the client to carry.
    assert "mcp-session-id" not in response.headers


def test_2026_client_discovers_and_calls_with_no_session(server):
    """The 2026-07-28 flow end to end: server/discover advertises the
    instructions, then a tools/call with no handshake and no session id works
    and carries the 2026 result envelope."""
    from mcp_server import SERVER_INSTRUCTIONS

    app, manager = server.get_http_app()
    discover, listed, called = _exchange(app, manager, [
        _modern("server/discover", 1),
        _modern("tools/list", 2),
        _modern("tools/call", 3, {"name": "list_sessions_tool", "arguments": {}}, name="list_sessions_tool"),
    ])

    found = _payload(discover)["result"]
    assert _MODERN in found["supportedVersions"]
    assert found["instructions"] == SERVER_INSTRUCTIONS

    tools = _payload(listed)["result"]
    # SEP-2549 cache hints are present on the cacheable list result.
    assert tools["ttlMs"] > 0 and tools["cacheScope"] == "private"

    result = _payload(called)["result"]
    assert result["resultType"] == "complete"
    assert result["isError"] is False
    assert "mcp-session-id" not in called.headers


def test_2026_unknown_tool_is_a_protocol_error(server):
    app, manager = server.get_http_app()
    [response] = _exchange(app, manager, [
        _modern("tools/call", 1, {"name": "no_such_tool", "arguments": {}}, name="no_such_tool"),
    ])
    # The contract is the JSON-RPC error, not the HTTP status: mcp 2.3 sent it
    # as HTTP 400, mcp 2.4 sends a well-formed call's handler error as HTTP 200
    # (it reserves 400 for a malformed envelope; see _is_handler_error in
    # mcp/server/_streamable_http_modern.py). requirements.txt allows both.
    assert response.status_code in (200, 400)
    assert response.json()["error"]["code"] == -32602


def test_2026_request_identity_reaches_the_tool(server, monkeypatch):
    """Hosted tenancy over the 2026 path: the identity the auth middleware puts
    on the ASGI scope is the identity the call runs as (``ctx.request.state``
    replaced v1's ``server.request_context``)."""
    alice = server.session_manager.create_session("alice_design", user_id="workos_alice")
    server.session_manager.create_session("bob_design", user_id="workos_bob")
    # Built before hosted mode is switched on, so the real WorkOS middleware is
    # not mounted; ``as_alice`` below stands in for it, writing the identity
    # exactly where HostedMCPAuthMiddleware does.
    app, manager = server.get_http_app()
    server._hosted = True
    monkeypatch.setenv("SILICONCREW_HOSTED", "true")
    reset_settings_cache()

    async def as_alice(scope, receive, send):
        if scope["type"] == "http":
            scope.setdefault("state", {})[MCP_IDENTITY_STATE_KEY] = Identity(
                user_id="workos_alice", provider="workos"
            )
        await app(scope, receive, send)

    [response] = _exchange(as_alice, manager, [
        _modern("tools/call", 1, {"name": "list_sessions_tool", "arguments": {}}, name="list_sessions_tool"),
    ])
    text = _payload(response)["result"]["content"][0]["text"]
    assert alice in text
    assert "bob_design" not in text


def test_client_capabilities_are_read_in_both_eras(server, monkeypatch):
    """Optional features gate on what the CALLER declared. A 2025 client
    declares capabilities in initialize; a 2026 client on every request.
    ``client_capabilities()`` must see both, through one seam."""
    from mcp import Client

    seen = []
    original = server.list_tools

    async def spy():
        seen.append(server.client_capabilities())
        return await original()

    monkeypatch.setattr(server, "list_tools", spy)

    async def main(mode):
        async with Client(server.server, mode=mode) as client:
            await client.list_tools()

    for mode in ("legacy", "auto"):
        asyncio.run(main(mode))
    assert len(seen) == 2
    assert all(caps is not None for caps in seen), seen
    # Outside a call there is no caller.
    assert server.client_capabilities() is None


def test_resources_read_over_a_real_client_in_both_eras(server):
    """resources/read through a real client session. On main (SDK 1.x) every
    read failed this way: the SDK passed a pydantic AnyUrl and the handler
    called ``uri.startswith``. The v2 handler stringifies ``params.uri``."""
    from mcp import Client

    sid = server.session_manager.create_session("readable")

    async def main(mode):
        async with Client(server.server, mode=mode) as client:
            listing = await client.read_resource("rtl://sessions")
            one = await client.read_resource(f"rtl://session/{sid}")
            return listing.contents[0].text, one.contents[0].text

    for mode in ("legacy", "auto"):
        listing, one = asyncio.run(main(mode))
        assert sid in listing, mode
        assert json.loads(one)["session_id"] == sid, mode
