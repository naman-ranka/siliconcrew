"""Self-host attach, part 2: the ``attach_folder`` MCP tool (I3, A2, A10, A11).

Driven through the real MCP server object (``asyncio.run``, no transport), the
same way a Claude Code / Codex stdio client reaches it.
"""
import asyncio
import hashlib
import json
import os

import pytest

pytest.importorskip("langgraph")

from mcp_server import RTLDesignMCPServer  # noqa: E402
from src.platform_engines import workspace_provider as wp  # noqa: E402
from src.utils import attached as attached_mod  # noqa: E402
from src.utils.session_context import LocalWorkspaceProvider  # noqa: E402


def _tree_digest(root):
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for f in sorted(filenames):
            p = os.path.join(dirpath, f)
            h.update(os.path.relpath(p, root).encode())
            with open(p, "rb") as fh:
                h.update(fh.read())
    return h.hexdigest()


def _call(server, name, args=None):
    return asyncio.run(server.call_tool(name, args or {}))[0].text


@pytest.fixture
def world(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    repo = projects / "uart"
    (repo / "rtl").mkdir(parents=True)
    (repo / "tb").mkdir()
    (repo / "rtl" / "uart.v").write_text("module uart(input clk, output q); assign q = clk; endmodule\n")
    (repo / "tb" / "tb_uart.v").write_text(
        "module tb_uart; reg clk=0; wire q; uart u(.clk(clk),.q(q)); "
        "initial begin $display(\"TEST PASSED\"); $finish; end endmodule\n")
    (repo / "README.md").write_text("mine\n")
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("[core]\n")
    monkeypatch.setenv("RTL_WORKSPACE", str(tmp_path / "workspace"))
    monkeypatch.setenv("RTL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SILICONCREW_ATTACH_ROOTS", str(projects))
    monkeypatch.delenv("SILICONCREW_PLUGINS_DIR", raising=False)
    monkeypatch.setattr(attached_mod, "in_container", lambda: False)
    original = wp._PROVIDER
    wp.set_workspace_provider(None)
    try:
        yield {"tmp": tmp_path, "projects": projects, "repo": repo, "server": RTLDesignMCPServer()}
    finally:
        wp.set_workspace_provider(original)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

def test_attach_makes_the_folder_the_active_workspace(world):
    server, repo = world["server"], world["repo"]
    out = _call(server, "attach_folder", {"path": str(repo)})
    real = os.path.realpath(str(repo))
    assert out.startswith("✅ Attached"), out
    assert f"Workspace: {real}" in out
    assert "Design files found: 2" in out
    assert server.current_session == "uart"
    assert server.workspace_path("uart") == real
    # A6 honest copy, A4 pattern list, gitignore lines.
    assert "attempt_events.jsonl" in out and "sim_runs/" in out and ".gitignore" in out
    # Tools act in the folder.
    _call(server, "write_file", {"filename": "rtl/extra.v", "content": "module extra; endmodule\n"})
    assert (repo / "rtl" / "extra.v").exists()
    assert (repo / "attempt_events.jsonl").exists()
    # The placeholder exists and stays empty.
    assert os.listdir(world["tmp"] / "workspace" / "uart") == []
    # Nothing outside the folder apart from the data dir and the placeholder.
    assert sorted(os.listdir(world["projects"])) == ["uart"]


def test_session_name_defaults_to_the_basename_and_can_be_chosen(world):
    server = world["server"]
    out = _call(server, "attach_folder", {"path": str(world["repo"]), "session_name": "my-uart"})
    assert "session 'my-uart'" in out


def test_reattach_resumes_with_earlier_runs(world):
    server, repo = world["server"], world["repo"]
    (repo / "sim_runs" / "sim_0001").mkdir(parents=True)
    (repo / "sim_runs" / "sim_0001" / "run_meta.json").write_text("{}")
    out = _call(server, "attach_folder", {"path": str(repo)})
    assert "Existing run directories kept and listed: sim_runs" in out


# ---------------------------------------------------------------------------
# Manifest (A2 + sessionId rewrite)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("content", ['{"name": "my-web-app", "icons": []}', "not json", "[1, 2]"])
def test_a_foreign_manifest_is_refused_and_untouched(world, content):
    server, repo = world["server"], world["repo"]
    (repo / "manifest.json").write_text(content)
    out = _call(server, "attach_folder", {"path": str(repo)})
    assert out.startswith("❌") and "manifest.json" in out
    assert (repo / "manifest.json").read_text() == content
    assert server.current_session is None
    assert server.session_manager.get_all_sessions() == []


def test_a_silicon_crew_manifest_gets_the_new_session_id_and_keeps_roles(world):
    server, repo = world["server"], world["repo"]
    manifest = {
        "sessionId": "old-session",
        "files": [{"path": "rtl/uart.v", "name": "uart.v", "role": "rtl"},
                  {"path": "tb/tb_uart.v", "name": "tb_uart.v", "role": "ignore"}],
    }
    (repo / "manifest.json").write_text(json.dumps(manifest))
    out = _call(server, "attach_folder", {"path": str(repo)})
    assert out.startswith("✅"), out
    stored = json.loads((repo / "manifest.json").read_text())
    assert stored["sessionId"] == "uart"
    roles = {f["path"]: f["role"] for f in stored["files"]}
    assert roles["tb/tb_uart.v"] == "ignore"


# ---------------------------------------------------------------------------
# Refusals (L1, L2, L3, L7, A10)
# ---------------------------------------------------------------------------

def _refused(server, path, needle=""):
    out = _call(server, "attach_folder", {"path": str(path)})
    assert out.startswith("❌"), out
    assert needle.lower() in out.lower(), out
    assert server.current_session is None
    return out


def test_refused_when_hosted(world, monkeypatch):
    import src.platform_engines.settings as settings_mod

    class S:
        hosted = True
        is_cloud_workspace = True

    monkeypatch.setattr(settings_mod, "get_settings", lambda: S())
    _refused(world["server"], world["repo"], "self-hosted")


def test_refused_when_the_allow_list_is_unset(world, monkeypatch):
    monkeypatch.delenv("SILICONCREW_ATTACH_ROOTS")
    out = _refused(world["server"], world["repo"], "SILICONCREW_ATTACH_ROOTS")
    # The refusal is not the session gate's message (A11).
    assert "has no workspace to act on" not in out


def test_refused_outside_the_allow_list(world, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    _refused(world["server"], other, "outside")


def test_refused_symlink_that_resolves_outside(world, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    os.symlink(str(other), str(world["projects"] / "link"))
    _refused(world["server"], world["projects"] / "link", "outside")


def test_refused_in_container(world, monkeypatch):
    monkeypatch.setattr(attached_mod, "in_container", lambda: True)
    _refused(world["server"], world["repo"], "container")


@pytest.mark.parametrize("bad", ["relative/path", "", "~nonexistent_user_xyz/x"])
def test_refused_non_absolute(world, bad):
    _refused(world["server"], bad)


def test_refused_a_file(world):
    _refused(world["server"], world["repo"] / "README.md", "not a folder")


def test_refused_missing(world):
    _refused(world["server"], world["projects"] / "nope", "does not exist")


def test_refused_root_home_base_data_and_plugins(world, monkeypatch, tmp_path):
    server = world["server"]
    monkeypatch.setenv("SILICONCREW_ATTACH_ROOTS", os.pathsep.join(["/", str(tmp_path)]))
    _refused(server, "/", "'/'")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _refused(server, home, "home directory")
    (tmp_path / "workspace").mkdir(exist_ok=True)
    _refused(server, tmp_path / "workspace", "workspace base")
    _refused(server, tmp_path, "workspace base")  # an ancestor of the base
    (tmp_path / "data").mkdir(exist_ok=True)
    _refused(server, tmp_path / "data", "data dir")
    plugins = tmp_path / "myplugins"
    plugins.mkdir()
    monkeypatch.setenv("SILICONCREW_PLUGINS_DIR", str(plugins))
    _refused(server, plugins, "plugins")


def test_refused_parent_named_runs(world):
    d = world["projects"] / "synth_runs" / "x"
    d.mkdir(parents=True)
    _refused(world["server"], d, "_runs")


def test_one_folder_one_session(world, tmp_path):
    server, repo = world["server"], world["repo"]
    assert _call(server, "attach_folder", {"path": str(repo)}).startswith("✅")
    server2 = RTLDesignMCPServer()
    _refused(server2, repo, "already attached")
    (repo / "sub").mkdir()
    _refused(server2, repo / "sub", "overlaps")  # nested inside
    _refused(server2, world["projects"], "overlaps")  # ancestor


def test_refused_when_the_name_is_taken(world):
    server = world["server"]
    _call(server, "create_session_tool", {"session_name": "uart"})
    out = _call(server, "attach_folder", {"path": str(world["repo"])})
    assert out.startswith("❌") and "session_name" in out


def test_rolls_back_when_the_provider_disagrees(world):
    """Fail closed: a provider that does not see the attachment must not leave
    a half-made session behind (rollback removes only the placeholder)."""
    server, repo = world["server"], world["repo"]
    before = _tree_digest(repo)
    wp.set_workspace_provider(LocalWorkspaceProvider(str(world["tmp"] / "workspace")))
    out = _call(server, "attach_folder", {"path": str(repo)})
    assert out.startswith("❌ Could not attach"), out
    assert server.session_manager.get_all_sessions() == []
    assert server.current_session is None
    assert _tree_digest(repo) == before


def test_bound_server_refuses_attach(world):
    world["server"].session_manager.create_session("whatever")
    server = RTLDesignMCPServer(bound_session="whatever")
    out = _call(server, "attach_folder", {"path": str(world["repo"])})
    assert "Session management is disabled" in out


# ---------------------------------------------------------------------------
# Delete = detach (I4 copy, L4) through the MCP tool and REST
# ---------------------------------------------------------------------------

def test_delete_session_tool_detaches_and_says_so(world):
    server, repo = world["server"], world["repo"]
    _call(server, "attach_folder", {"path": str(repo)})
    _call(server, "write_file", {"filename": "notes.txt", "content": "x"})
    before = _tree_digest(repo)
    _call(server, "create_session_tool", {"session_name": "other"})
    out = _call(server, "delete_session_tool", {"session_id": "uart"})
    assert "Detached session 'uart'" in out and "not" in out and str(os.path.realpath(str(repo))) in out
    assert _tree_digest(repo) == before
    assert not (world["tmp"] / "workspace" / "uart").exists()


def test_rest_delete_leaves_the_folder_byte_identical(world, monkeypatch):
    import api as api_mod
    from starlette.testclient import TestClient

    server, repo = world["server"], world["repo"]
    _call(server, "attach_folder", {"path": str(repo)})
    monkeypatch.setattr(api_mod, "session_manager", server.session_manager)
    client = TestClient(api_mod.app)
    before = _tree_digest(repo)
    r = client.delete("/api/sessions/uart")
    assert r.status_code == 200, r.text
    assert _tree_digest(repo) == before


def test_rest_session_responses_carry_attached_root(world, monkeypatch):
    import api as api_mod
    from starlette.testclient import TestClient

    server, repo = world["server"], world["repo"]
    _call(server, "attach_folder", {"path": str(repo)})
    _call(server, "create_session_tool", {"session_name": "plain"})
    monkeypatch.setattr(api_mod, "session_manager", server.session_manager)
    client = TestClient(api_mod.app)
    real = os.path.realpath(str(repo))
    listed = {s["id"]: s for s in client.get("/api/sessions").json()}
    assert listed["uart"]["attached_root"] == real
    assert listed["plain"]["attached_root"] is None
    assert client.get("/api/sessions/uart").json()["attached_root"] == real
    patched = client.patch("/api/sessions/uart", json={"name": "renamed"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["attached_root"] == real


def test_an_npm_style_manifest_with_a_files_list_is_refused(world):
    """Adversarial review #2: {"files": ["index.js"]} passed the old 'has a
    files list' test and attach itself rewrote the file."""
    foreign = json.dumps({"name": "my-pkg", "version": "1.2.3",
                          "files": ["index.js", "lib/x.js"], "scripts": {"t": "x"}})
    (world["repo"] / "manifest.json").write_text(foreign)
    before = _tree_digest(world["repo"])
    out = _call(world["server"], "attach_folder", {"path": str(world["repo"])})
    assert "✅" not in out and "manifest.json" in out
    assert _tree_digest(world["repo"]) == before


def test_turning_the_allow_list_off_turns_existing_attachments_off(world, monkeypatch):
    """Adversarial review #4."""
    assert "✅" in _call(world["server"], "attach_folder", {"path": str(world["repo"])})
    monkeypatch.setenv("SILICONCREW_ATTACH_ROOTS", "")
    out = _call(world["server"], "write_file", {"filename": "x.v", "content": "module x; endmodule\n"})
    assert not (world["repo"] / "x.v").exists()
    assert "allows" in out


def test_a_folder_swapped_for_a_symlink_is_not_followed(world, tmp_path):
    """Adversarial review #4: the stored root must still BE the folder."""
    assert "✅" in _call(world["server"], "attach_folder", {"path": str(world["repo"])})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.rename(world["repo"], tmp_path / "moved")
    os.symlink(elsewhere, world["repo"])
    _call(world["server"], "write_file", {"filename": "x.v", "content": "module x; endmodule\n"})
    assert os.listdir(elsewhere) == []


def test_a_symlinked_manifest_is_refused_and_its_target_untouched(world, tmp_path):
    """Codex review on PR 141: a manifest.json symlink to a Silicon Crew
    manifest OUTSIDE the folder passed recognition and was rewritten through
    the link."""
    outside = tmp_path / "outside_manifest.json"
    content = json.dumps({"sessionId": "other", "files": [{"path": "a.v", "role": "rtl"}]})
    outside.write_text(content)
    os.symlink(outside, world["repo"] / "manifest.json")
    out = _call(world["server"], "attach_folder", {"path": str(world["repo"])})
    assert "✅" not in out and "manifest.json" in out
    assert outside.read_text() == content
