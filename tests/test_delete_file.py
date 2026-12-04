"""delete_file: the typed delete primitive.

Before it, the only ways an agent could remove a file were to empty it with
write_file (a zero-byte .v the manifest still lists) or to hand-write a
``+++ /dev/null`` diff. These tests pin what the one deliberate delete path
removes, what it refuses, and that the manifest sees the removal at once.
"""
import json
import os

import pytest

from src.tools import file_ops
from src.tools import manifest as mf
from src.tools import wrappers


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.setenv("RTL_WORKSPACE", str(ws))
    return ws


def _delete(filename: str) -> dict:
    return json.loads(wrappers.delete_file.invoke({"filename": filename}))


def test_deletes_a_file_and_reports_its_role(workspace):
    (workspace / "alu.v").write_text("module alu(input a, output y); assign y = a; endmodule\n")
    mf.read_manifest(str(workspace))  # the file is in the manifest before the delete
    res = _delete("alu.v")
    assert res["success"] is True
    assert res["deleted"] == "alu.v"
    assert res["role"] == "rtl"
    assert res["bytes"] > 0
    assert not (workspace / "alu.v").exists()
    assert "alu.v" not in {f.path for f in mf.read_manifest(str(workspace)).files}


def test_deleting_a_duplicate_clears_the_collision_warning(workspace):
    body = "module counter(input clk, output reg q); endmodule\n"
    (workspace / "counter.v").write_text(body)
    (workspace / "old").mkdir()
    (workspace / "old" / "counter_v1.v").write_text(body)
    assert mf.read_manifest(str(workspace)).warnings, "precondition: duplicate module warned"
    res = _delete("old/counter_v1.v")
    assert res["success"] is True
    assert "manifestWarnings" not in res
    assert (workspace / "counter.v").exists()


def test_deleting_the_testbench_warns_about_a_dangling_simtop(workspace):
    (workspace / "dut.v").write_text("module dut(input a, output y); assign y = a; endmodule\n")
    (workspace / "dut_tb.v").write_text(
        "module dut_tb; reg a; wire y; dut u(.a(a), .y(y));\n"
        "initial begin a = 0; #1 $display(\"TEST PASSED\"); $finish; end endmodule\n"
    )
    assert mf.read_manifest(str(workspace)).simTop == "dut_tb"
    res = _delete("dut_tb.v")
    assert res["role"] == "tb"
    # The manifest keeps a top once it is set; the delete is where that is
    # known to have gone stale, so the reply says so.
    assert res["simTop"] == "dut_tb"
    assert any("simTop 'dut_tb'" in w for w in res["manifestWarnings"])


@pytest.mark.parametrize("target, why", [
    ("../outside.v", "outside"),
    ("missing.v", "does not exist"),
    ("sub", "directory"),
    ("manifest.json", "update_manifest"),
    ("sim_runs/sim_0001/sim.log", "run"),
    (".git/config", "hidden"),
    ("", "empty"),
])
def test_refusals_delete_nothing(workspace, target, why):
    (workspace.parent / "outside.v").write_text("module outside; endmodule\n")
    (workspace / "sub").mkdir()
    (workspace / "sub" / "keep.v").write_text("module keep; endmodule\n")
    (workspace / "sim_runs" / "sim_0001").mkdir(parents=True)
    (workspace / "sim_runs" / "sim_0001" / "sim.log").write_text("TEST PASSED\n")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("[core]\n")
    mf.read_manifest(str(workspace))  # writes manifest.json

    res = _delete(target)
    assert res["success"] is False
    assert why in res["message"]
    for p in [workspace.parent / "outside.v", workspace / "sub" / "keep.v",
              workspace / "sim_runs" / "sim_0001" / "sim.log",
              workspace / ".git" / "config", workspace / "manifest.json"]:
        assert p.exists(), f"{p} was removed by a refused delete"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlinked_directory_cannot_reach_outside(workspace, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    victim = elsewhere / "victim.v"
    victim.write_text("module victim; endmodule\n")
    os.symlink(elsewhere, workspace / "link")
    res = _delete("link/victim.v")
    assert res["success"] is False
    assert victim.exists()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
@pytest.mark.parametrize("link_to, through, protected", [
    ("sim_runs", "runs/sim_0001/sim.log", "sim_runs/sim_0001/sim.log"),
    (".", "root/manifest.json", "manifest.json"),
    (".git", "g/config", ".git/config"),
])
def test_a_symlinked_alias_does_not_unprotect_a_file(workspace, link_to, through, protected):
    (workspace / "sim_runs" / "sim_0001").mkdir(parents=True)
    (workspace / "sim_runs" / "sim_0001" / "sim.log").write_text("TEST PASSED\n")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("[core]\n")
    mf.read_manifest(str(workspace))
    os.symlink(workspace / link_to, workspace / through.split("/")[0])
    res = _delete(through)
    assert res["success"] is False, res
    assert (workspace / protected).exists()


def test_orfs_directories_are_run_records_too(workspace):
    (workspace / "orfs_objects").mkdir()
    (workspace / "orfs_objects" / "x.v").write_text("module x; endmodule\n")
    assert _delete("orfs_objects/x.v")["success"] is False
    assert (workspace / "orfs_objects" / "x.v").exists()


def test_an_os_refusal_is_a_clean_error(workspace, monkeypatch):
    (workspace / "a.v").write_text("module a; endmodule\n")

    def refuse(path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(file_ops.os, "unlink", refuse)
    res = _delete("a.v")
    assert res["success"] is False
    assert "Could not delete a.v: Permission denied" in res["message"]


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlink_is_removed_as_a_link_not_its_target(workspace, tmp_path):
    target = workspace / "real.v"
    target.write_text("module real_m; endmodule\n")
    os.symlink(target, workspace / "alias.v")
    out = file_ops.delete_file(str(workspace), "alias.v")
    assert out["path"] == "alias.v"
    assert not os.path.lexists(workspace / "alias.v")
    assert target.exists()


def test_delete_is_a_protected_mutating_editing_tool():
    p = wrappers.tool_policy(wrappers.delete_file)
    assert p.category == "editing"
    assert p.protected is True
    assert p.mutates is True
    assert p.attempt_role == "rtl_change"
