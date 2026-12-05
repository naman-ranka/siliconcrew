"""I5: walkers that assumed a small, Silicon-Crew-only tree.

In an attached git repo, an unpruned ``os.walk`` lists (or ships to the UI)
every object under ``.git/``, a venv, or ``node_modules``. Recorded sweep:
  * list_files_tool (wrappers.py)      — was unpruned; fixed here.
  * GET /layouts GDS walk (api.py)     — was unpruned; fixed here.
  * GET /waveforms VCD walk (api.py)   — already pruned.
  * workspace_fs.walk_paths            — already pruned (_excluded).
  * manifest iter_workspace_files      — already pruned.
"""
import os

import pytest

from src.tools import wrappers


@pytest.fixture
def repo(tmp_path, monkeypatch):
    ws = tmp_path / "repo"
    for d in (".git/objects/ab", ".venv/lib", "node_modules/pkg", "rtl", "sim_runs/sim_0001",
              "synth_runs/synth_0001", "__pycache__"):
        (ws / d).mkdir(parents=True)
    (ws / ".git" / "objects" / "ab" / "cdef").write_bytes(b"x")
    (ws / ".venv" / "lib" / "site.py").write_text("x")
    (ws / "node_modules" / "pkg" / "index.js").write_text("x")
    (ws / "__pycache__" / "m.pyc").write_bytes(b"x")
    (ws / "rtl" / "top.v").write_text("module top; endmodule\n")
    (ws / ".gitignore").write_text("sim_runs/\n")
    (ws / "sim_runs" / "sim_0001" / "run_meta.json").write_text("{}")
    (ws / "synth_runs" / "synth_0001" / "top.gds").write_bytes(b"g")
    (ws / ".git" / "fake.gds").write_bytes(b"g")
    (ws / "node_modules" / "pkg" / "vendor.gds").write_bytes(b"g")
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(ws))
    return ws


def test_list_files_prunes_hidden_and_vendor_dirs_but_keeps_runs(repo):
    out = wrappers.list_files_tool.invoke({})
    assert "rtl/top.v" in out
    assert "sim_runs/sim_0001/run_meta.json" in out  # run dirs stay listed
    assert ".gitignore" in out                         # dot FILES stay
    for hidden in (".git/", ".venv/", "node_modules/", "__pycache__/"):
        assert hidden not in out


def test_list_files_caps_a_huge_tree(repo, monkeypatch):
    monkeypatch.setattr(wrappers, "_LIST_FILES_CAP", 2)
    out = wrappers.list_files_tool.invoke({})
    assert out.startswith("Files in workspace (first 2 of")
    assert len(out.splitlines()) == 3


def test_layouts_endpoint_skips_git_and_vendor(repo, monkeypatch):
    import api as api_mod
    from starlette.testclient import TestClient

    monkeypatch.setattr(api_mod, "_resolve_workspace", lambda sid: str(repo))
    monkeypatch.setattr(api_mod, "_require_owned", lambda sid, identity: None, raising=False)
    r = TestClient(api_mod.app).get("/api/workspace/s/layouts")
    assert r.status_code == 200, r.text
    layouts = [p.replace(os.sep, "/") for p in r.json()["layouts"]]
    assert layouts == ["synth_runs/synth_0001/top.gds"]
