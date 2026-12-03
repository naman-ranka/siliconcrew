"""MCP resources read the workspace a tool would see, on any instance (#78).

On hosted a workspace lives in object storage and is materialized onto an
instance only by ``workspace_for``. Tools go through that; the resource surface
stat'ed the scratch path directly, so on a cold instance a real workspace was
listed as empty and every file read said "File not found".

``RemoteProvider`` below stands in for ``CloudWorkspaceProvider``: the store is
a dict, the scratch tree starts empty (a fresh instance), and only
``workspace_for`` copies the store down.
"""
import asyncio
import importlib
import json
import os
from urllib.parse import quote

import pytest


class RemoteProvider:
    def __init__(self, scratch_dir):
        self.scratch_dir = str(scratch_dir)
        self.store = {}  # session_id -> {relpath: text}
        self.hydrations = []

    def workspace_path_for(self, session_id):
        return os.path.join(self.scratch_dir, session_id)

    def workspace_for(self, session_id):
        self.hydrations.append(session_id)
        path = self.workspace_path_for(session_id)
        os.makedirs(path, exist_ok=True)
        for rel, text in self.store.get(session_id, {}).items():
            dest = os.path.join(path, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "w", encoding="utf-8") as f:
                f.write(text)
        return path

    def sync(self, session_id):
        pass


@pytest.fixture
def provider_reset():
    from src.platform_engines import workspace_provider as wp

    original = wp._PROVIDER
    wp.set_workspace_provider(None)
    try:
        yield wp
    finally:
        wp.set_workspace_provider(original)


@pytest.fixture
def server(tmp_path, monkeypatch, provider_reset):
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("RTL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RTL_WORKSPACE", str(tmp_path / "ws"))
    import mcp_server as mcp_mod

    importlib.reload(mcp_mod)
    return mcp_mod.RTLDesignMCPServer(codex_tools=False)


@pytest.fixture
def cold(server, tmp_path, provider_reset):
    """A session whose files exist only in the store: another instance wrote
    them, this instance has never hydrated it."""
    sid = server.session_manager.create_session("d1")
    provider = RemoteProvider(tmp_path / "scratch")
    provider.store[sid] = {"design.v": "module d; endmodule\n", "rtl/sub.v": "module s; endmodule\n"}
    provider_reset.set_workspace_provider(provider)
    assert not os.path.exists(provider.workspace_path_for(sid))
    return server, provider, sid


def test_file_read_on_a_cold_instance_hydrates(cold):
    server, provider, sid = cold
    uri = f"rtl://session/{quote(sid, safe='')}/file/{quote('rtl/sub.v', safe='')}"
    result = asyncio.run(server.read_resource(uri))
    assert result.contents[0].text == "module s; endmodule\n"  # pre-fix: "File not found"
    assert provider.hydrations == [sid]


def test_session_info_on_a_cold_instance_lists_real_files(cold):
    server, _provider, sid = cold
    result = asyncio.run(server.read_resource(f"rtl://session/{quote(sid, safe='')}"))
    info = json.loads(result.contents[0].text)
    assert "design.v" in info["files"]  # pre-fix: []


def test_listing_never_presents_unhydrated_scratch_as_the_file_list(cold):
    server, provider, sid = cold
    listed = asyncio.run(server.list_resources())
    session_res = [r for r in listed if str(r.uri) == f"rtl://session/{quote(sid, safe='')}"]
    assert len(session_res) == 1
    assert "read this resource" in session_res[0].description
    # No per-file entries from whatever scratch is (or isn't) on this instance,
    # and a browse does not hydrate every session.
    assert not any("/file/" in str(r.uri) for r in listed)
    assert provider.hydrations == []


def test_traversal_is_denied_before_existence_is_revealed(cold, tmp_path):
    server, provider, sid = cold
    secret = os.path.join(provider.scratch_dir, "secret.txt")
    os.makedirs(provider.scratch_dir, exist_ok=True)
    with open(secret, "w") as f:
        f.write("x")
    for name in ("../secret.txt", "../does-not-exist.txt"):
        uri = f"rtl://session/{quote(sid, safe='')}/file/{quote(name, safe='')}"
        with pytest.raises(ValueError, match="Access denied"):
            asyncio.run(server.read_resource(uri))


def test_a_store_outage_reads_as_unavailable_without_store_internals(cold):
    """Review follow-up: the provider's raw exception (bucket names, object
    keys) used to reach the MCP client verbatim."""
    server, provider, sid = cold

    def down(session_id):
        raise RuntimeError("workspace blob missing for 's': gs://secret-bucket/blobs/abc")

    provider.workspace_for = down
    uri = f"rtl://session/{quote(sid, safe='')}/file/{quote('design.v', safe='')}"
    with pytest.raises(ValueError) as err:
        asyncio.run(server.read_resource(uri))
    assert "unavailable" in str(err.value)
    assert "secret-bucket" not in str(err.value)
