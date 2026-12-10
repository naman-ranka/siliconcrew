"""The workspace view as an MCP App (io.modelcontextprotocol/ui, 2026-01-26).

What must hold:

* the run-producing tools point at the view through ``_meta.ui.resourceUri``,
  and which tools do so is the tools' own ``@policy(opens_view=True)``;
* the view's app-only tools reach ONLY clients that declared the extension,
  and carry ``visibility: ["app"]`` so a host keeps them from the model;
* ``resources/read`` serves the page with the MCP App MIME type and no network
  allowance (no ``csp`` block = the spec's restrictive default);
* the app-only tools return drawable payloads for a real VCD and a real GDS,
  stay inside the workspace, refuse a session the caller does not own, and
  write NO activity event (they are viewer reads, like the REST GETs).
"""
import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from mcp_server import RTLDesignMCPServer
from src import mcp_app
from src.api import tool_catalog
from src.platform_engines.workspace_provider import set_workspace_provider
from src.utils.session_context import LocalWorkspaceProvider

VCD = """$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 4 " count [3:0] $end
$upscope $end
$enddefinitions $end
#0
0!
b0000 "
#5
1!
#10
0!
b0001 "
#15
1!
#20
0!
b0010 "
"""


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("RTL_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("RTL_DATA_DIR", str(tmp_path / "data"))
    set_workspace_provider(LocalWorkspaceProvider(str(tmp_path / "ws")))
    yield RTLDesignMCPServer()
    set_workspace_provider(None)


@pytest.fixture
def session(server):
    sid = server.session_manager.create_session("view_demo")
    ws = server.session_manager.get_workspace_path(sid)
    os.makedirs(os.path.join(ws, "sim_runs", "sim_0001"), exist_ok=True)
    with open(os.path.join(ws, "sim_runs", "sim_0001", "dump.vcd"), "w") as f:
        f.write(VCD)
    with open(os.path.join(ws, "counter.v"), "w") as f:
        f.write("module counter; endmodule\n")
    server.current_session = sid
    return sid, ws


def _tools(server, ui: bool) -> dict:
    server.client_supports_ui = lambda: ui  # the one negotiation seam
    return {t.name: t for t in asyncio.run(server.list_tools())}


# --- negotiation ---------------------------------------------------------------


@pytest.mark.parametrize("caps,expected", [
    (None, False),
    ({}, False),
    ({"extensions": {}}, False),
    ({"extensions": {mcp_app.UI_EXTENSION_ID: {"mimeTypes": [mcp_app.UI_MIME_TYPE]}}}, True),
    ({"extensions": {mcp_app.UI_EXTENSION_ID: {"mimeTypes": ["text/x-other"]}}}, False),
    ({"extensions": {mcp_app.UI_EXTENSION_ID: {}}}, True),
])
def test_client_supports_ui_reads_the_extension(caps, expected):
    assert mcp_app.client_supports_ui(caps) is expected


def test_client_supports_ui_reads_sdk_capabilities_extra():
    from mcp.types import ClientCapabilities

    caps = ClientCapabilities.model_validate(
        {"extensions": {mcp_app.UI_EXTENSION_ID: {"mimeTypes": [mcp_app.UI_MIME_TYPE]}}}
    )
    assert mcp_app.client_supports_ui(caps)
    assert not mcp_app.client_supports_ui(ClientCapabilities())


def test_server_seam_is_false_outside_a_request(server):
    assert server.client_supports_ui() is False


# --- tools/list ----------------------------------------------------------------


def test_run_tools_link_to_the_view_by_policy(server):
    tools = _tools(server, ui=False)
    linked = {n for n, t in tools.items() if (t.meta or {}).get("ui", {}).get("resourceUri") == mcp_app.WORKSPACE_VIEW_URI}
    assert linked == set(tool_catalog.OPENS_VIEW) & set(tools)
    assert {"run_simulation", "start_synthesis", "waveform_tool"} <= linked
    assert "write_file" not in linked and "read_file" not in linked


def test_view_tools_reach_only_declaring_clients(server):
    plain = _tools(server, ui=False)
    assert not (set(plain) & mcp_app.VIEW_TOOL_NAMES)
    apps = _tools(server, ui=True)
    assert mcp_app.VIEW_TOOL_NAMES <= set(apps)
    for name in mcp_app.VIEW_TOOL_NAMES:
        assert apps[name].meta["ui"]["visibility"] == ["app"]
    # Everything else is identical: the extension only ADDS the view tools.
    assert set(apps) - mcp_app.VIEW_TOOL_NAMES == set(plain)


def test_view_tool_names_never_collide_with_design_tools():
    from src.tools.wrappers import ALL_TOOLS

    assert not ({t.name for t in ALL_TOOLS} & mcp_app.VIEW_TOOL_NAMES)


# --- resources -----------------------------------------------------------------


def test_view_resource_is_served_with_the_app_mime_type(server):
    res = asyncio.run(server.read_resource(mcp_app.WORKSPACE_VIEW_URI))
    item = res.contents[0]
    assert str(item.uri) == mcp_app.WORKSPACE_VIEW_URI
    assert item.mime_type == "text/html;profile=mcp-app"
    assert item.text.lstrip().lower().startswith("<!doctype html>")
    assert "ui/initialize" in item.text
    ui = item.meta["ui"]
    assert "csp" not in ui  # restrictive default: the page loads nothing remote
    assert ui["preferredDisplayMode"] == "fullscreen"


def test_view_page_loads_nothing_from_the_network():
    html = mcp_app.view_html()
    for needle in ("http://", "https://", "<script src", "<link "):
        assert needle not in html, needle


def test_view_resource_is_listed(server):
    uris = [r.uri for r in asyncio.run(server.list_resources())]
    assert mcp_app.WORKSPACE_VIEW_URI in [str(u) for u in uris]


# --- app-only tools ------------------------------------------------------------


def _events(ws) -> int:
    path = os.path.join(ws, "attempt_events.jsonl")
    if not os.path.exists(path):
        return 0
    with open(path) as f:
        return sum(1 for _ in f)


def test_snapshot_lists_files_runs_and_activity(server, session):
    sid, ws = session
    before = _events(ws)
    res = asyncio.run(server.call_tool(mcp_app.VIEW_SNAPSHOT_TOOL, {}))
    assert not res.is_error
    snap = res.structured_content
    assert snap["sessionId"] == sid
    paths = [f["path"] for f in snap["files"]]
    assert "counter.v" in paths and "sim_runs/sim_0001/dump.vcd" in paths
    assert paths.index("counter.v") < paths.index("sim_runs/sim_0001/dump.vcd")  # shallowest first
    assert isinstance(snap["runs"], list) and isinstance(snap["activity"], list)
    assert _events(ws) == before, "a viewer read must not write activity"


def test_waveform_payload_is_drawable(server, session):
    _, ws = session
    res = asyncio.run(server.call_tool(mcp_app.VIEW_WAVEFORM_TOOL, {"path": "sim_runs/sim_0001/dump.vcd"}))
    assert not res.is_error, res.content
    data = res.structured_content
    assert data["signalCount"] == 2
    count = next(s for s in data["signals"] if s["name"] == "count")
    assert count["isBus"] and count["values"][-1] == 2
    assert json.dumps(data)  # serializable as-is


def test_layout_payload_renders_a_real_gds(server, session):
    gdstk = pytest.importorskip("gdstk")
    _, ws = session
    lib = gdstk.Library()
    cell = lib.new_cell("TOP")
    cell.add(gdstk.rectangle((0, 0), (2, 1), layer=1))
    os.makedirs(os.path.join(ws, "synth_runs", "synth_0001"), exist_ok=True)
    lib.write_gds(os.path.join(ws, "synth_runs", "synth_0001", "6_final.gds"))
    res = asyncio.run(server.call_tool(mcp_app.VIEW_LAYOUT_TOOL, {"path": "synth_runs/synth_0001/6_final.gds"}))
    assert not res.is_error, res.content
    assert res.structured_content["svg"].lstrip().startswith("<")
    assert res.structured_content["cell_name"] == "TOP"


@pytest.mark.parametrize("path", ["../outside.vcd", "/etc/passwd", "", "missing.vcd"])
def test_view_tools_stay_in_the_workspace(server, session, tmp_path, path):
    (tmp_path / "outside.vcd").write_text(VCD)
    res = asyncio.run(server.call_tool(mcp_app.VIEW_WAVEFORM_TOOL, {"path": path}))
    assert res.is_error
    assert "VCD" not in res.content[0].text and "enddefinitions" not in res.content[0].text


def test_view_tools_refuse_an_unowned_session_handle(server, session):
    res = asyncio.run(server.call_tool(mcp_app.VIEW_SNAPSHOT_TOOL, {"session_id": "nobody_s_session"}))
    text = res[0].text if isinstance(res, list) else res.content[0].text
    assert "not found" in text.lower()


def test_view_tools_need_a_session(server):
    res = asyncio.run(server.call_tool(mcp_app.VIEW_SNAPSHOT_TOOL, {}))
    assert "no active session" in res[0].text.lower()


def test_oversized_payload_is_refused_honestly(monkeypatch):
    monkeypatch.setattr(mcp_app, "MAX_PAYLOAD_CHARS", 10)
    out = mcp_app._bounded({"signals": ["x" * 100]}, "waveform")
    assert out["tooLarge"] and "workbench" in out["message"]


def test_bound_server_refuses_view_calls_for_another_session(server, session):
    sid, _ = session
    srv = RTLDesignMCPServer(bound_session=sid)
    other = server.session_manager.create_session("other_design")
    res = asyncio.run(srv.call_tool(mcp_app.VIEW_SNAPSHOT_TOOL, {"session_id": other}))
    assert "denied" in res[0].text.lower()
    ok = asyncio.run(srv.call_tool(mcp_app.VIEW_SNAPSHOT_TOOL, {}))
    assert ok.structured_content["sessionId"] == sid


def test_layout_sidecar_is_not_read_through_a_symlink(server, session, tmp_path):
    _, ws = session
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET")
    gds = os.path.join(ws, "x.gds")
    with open(gds, "wb") as f:
        f.write(b"not a gds")
    os.symlink(secret, gds + ".svg")
    res = asyncio.run(server.call_tool(mcp_app.VIEW_LAYOUT_TOOL, {"path": "x.gds"}))
    assert "TOP SECRET" not in json.dumps(res.structured_content or {})


def test_view_tool_result_survives_the_registered_handler(server, session):
    """Through the SDK's own call_tool handler and a real client session: the
    structuredContent the view depends on must arrive intact."""
    from mcp import Client

    sid, _ = session

    async def go(mode):
        async with Client(server.server, mode=mode) as client:
            return await client.call_tool(mcp_app.VIEW_SNAPSHOT_TOOL, {"session_id": sid})

    for mode in ("legacy", "auto"):
        res = asyncio.run(go(mode))
        assert not res.is_error, (mode, res.content)
        assert res.structured_content["sessionId"] == sid, mode


def test_resources_read_works_over_the_wire(server, session):
    """Through the SDK handler the uri is an AnyUrl and the SDK wants
    ReadResourceContents back; both the view and the existing rtl:// resources
    must survive that boundary (they used to raise AttributeError)."""
    from mcp import Client

    async def go(mode):
        async with Client(server.server, mode=mode) as client:
            view = await client.read_resource(mcp_app.WORKSPACE_VIEW_URI)
            sessions = await client.read_resource("rtl://sessions")
            return view, sessions

    for mode in ("legacy", "auto"):
        view, sessions = asyncio.run(go(mode))
        item = view.contents[0]
        assert item.mime_type == mcp_app.UI_MIME_TYPE, mode
        assert "ui/initialize" in item.text
        assert item.meta["ui"]["preferredDisplayMode"] == "fullscreen"
        assert session[0] in sessions.contents[0].text


def test_view_opening_result_names_its_session_for_view_clients(server, session):
    sid, _ = session
    server.client_supports_ui = lambda: True
    res = asyncio.run(server.call_tool("list_files_tool", {}))
    assert res.meta == {mcp_app.RESULT_SESSION_KEY: sid}
    assert "counter.v" in res.content[0].text
    # A plain client gets the plain list, unchanged.
    server.client_supports_ui = lambda: False
    plain = asyncio.run(server.call_tool("list_files_tool", {}))
    assert isinstance(plain, list) and "counter.v" in plain[0].text
    # A tool that does not open the view never carries it.
    server.client_supports_ui = lambda: True
    assert isinstance(asyncio.run(server.call_tool("read_file", {"filename": "counter.v"})), list)


def test_result_session_survives_the_registered_handler(server, session):
    from mcp import Client

    sid, _ = session
    server.client_supports_ui = lambda: True

    async def go(mode):
        async with Client(server.server, mode=mode) as client:
            return await client.call_tool("list_files_tool", {})

    for mode in ("legacy", "auto"):
        res = asyncio.run(go(mode))
        assert (res.meta or {}).get(mcp_app.RESULT_SESSION_KEY) == sid, mode


def test_real_negotiation_in_both_eras(server, session):
    """A real client that advertises the extension gets the view tools; one
    that does not, does not. Both protocol eras, through the one seam."""
    from mcp import Client
    from mcp.client.extension import advertise

    ui = advertise(mcp_app.UI_EXTENSION_ID, {"mimeTypes": [mcp_app.UI_MIME_TYPE]})

    async def names(mode, extensions):
        async with Client(server.server, mode=mode, extensions=extensions) as client:
            return {t.name for t in (await client.list_tools()).tools}

    for mode in ("legacy", "auto"):
        assert mcp_app.VIEW_TOOL_NAMES <= asyncio.run(names(mode, [ui])), mode
        assert not (mcp_app.VIEW_TOOL_NAMES & asyncio.run(names(mode, None))), mode
