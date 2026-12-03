"""Security regressions: tar extraction, .sby policy, ORFS overrides, and the
tokens spliced into config.mk / yosys scripts / shell commands."""
from __future__ import annotations

import base64
import io
import os
import tarfile

import pytest

from src.tools import synthesis_manager as sm


# ---------------------------------------------------------------------------
# Tar extraction: the symlink pivot the old name-only check missed
# ---------------------------------------------------------------------------


def _tar(*members) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for kind, name, arg in members:
            ti = tarfile.TarInfo(name)
            if kind == "sym":
                ti.type, ti.linkname = tarfile.SYMTYPE, arg
                t.addfile(ti)
            elif kind == "hard":
                ti.type, ti.linkname = tarfile.LNKTYPE, arg
                t.addfile(ti)
            else:
                data = arg.encode()
                ti.size = len(data)
                t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _pivot(outside: str) -> bytes:
    return _tar(("sym", "lnk", outside), ("file", "lnk/evil.py", "pwned"))


def test_workspace_hydration_blocks_symlink_pivot(tmp_path):
    from src.platform_engines.workspace_provider import _untar_bytes_to_dir

    outside, dest = tmp_path / "outside", tmp_path / "dest"
    outside.mkdir()
    try:
        _untar_bytes_to_dir(_pivot(str(outside)), str(dest), None)
    except ValueError:
        pass
    assert list(outside.iterdir()) == []
    assert not (dest / "lnk").is_symlink()


def test_orfs_results_block_symlink_pivot(tmp_path):
    from src.orfs_client import untar_b64_into

    outside, dest = tmp_path / "outside", tmp_path / "dest"
    outside.mkdir()
    try:
        untar_b64_into(base64.b64encode(_pivot(str(outside))).decode(), str(dest))
    except ValueError:
        pass
    assert list(outside.iterdir()) == []


def test_links_out_of_the_workspace_are_dropped_not_fatal(tmp_path):
    """One bad link (e.g. spec.md -> /proc/1/environ, made by a user's cocotb
    test) must not leave the link on disk, nor make the workspace unloadable."""
    from src.platform_engines.workspace_provider import _untar_bytes_to_dir

    dest = tmp_path / "dest"
    data = _tar(("file", "rtl/top.v", "module top; endmodule"),
                ("sym", "spec.md", "/proc/1/environ"),
                ("sym", "up", "../../.."),
                ("hard", "hl", "/etc/passwd"),
                ("sym", "ok_link.v", "rtl/top.v"))
    _untar_bytes_to_dir(data, str(dest), None)
    assert (dest / "rtl" / "top.v").read_text() == "module top; endmodule"
    assert not os.path.lexists(dest / "spec.md")
    assert not os.path.lexists(dest / "up")
    assert not os.path.lexists(dest / "hl")
    assert (dest / "ok_link.v").read_text() == "module top; endmodule"  # inside links still work


def test_traversal_names_still_raise_before_writing(tmp_path):
    from src.platform_engines.workspace_provider import _untar_bytes_to_dir

    dest = tmp_path / "dest"
    with pytest.raises(ValueError, match="path-traversal"):
        _untar_bytes_to_dir(_tar(("file", "a.v", "x"), ("file", "../escape.v", "x")), str(dest), None)
    assert not (tmp_path / "escape.v").exists()
    assert not (dest / "a.v").exists()


# ---------------------------------------------------------------------------
# .sby policy
# ---------------------------------------------------------------------------

_SBY_OK = """[options]
mode bmc
depth 5
[engines]
smtbmc z3
[script]
read -formal dut.sv
prep -top dut
[files]
{files}
"""


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl" / "dut.sv").write_text("module dut; endmodule\n")
    (tmp_path / "formal").mkdir()
    return tmp_path


def _norm(ws, text, sby_dir=None):
    from src.plugins import plugin_module
    _normalize_sby = plugin_module("sby", "engine")._normalize_sby

    return _normalize_sby(text, str(ws), str(sby_dir or ws))


@pytest.mark.parametrize("line", [
    "exec -- sh -c 'cat /proc/1/environ'",
    "!cat /etc/passwd",
    "tee -o /app/api.py stat",
    "write_verilog /app/src/__init__.py",
    "read -formal dut.sv; shell",
    "script /tmp/evil.ys",
    "tcl /tmp/evil.tcl",
    "plugin -i /tmp/evil.so",
    "select -write /tmp/x *",
    "abc -exe /tmp/evil",
    "abc -script /tmp/evil.abc",
    "sat -dump_vcd /tmp/x.vcd -prove-asserts",
])
def test_dangerous_yosys_commands_are_refused(ws, line):
    from src.plugins import plugin_module
    SbyPolicyError = plugin_module("sby", "engine").SbyPolicyError

    text = _SBY_OK.format(files="rtl/dut.sv").replace("prep -top dut", f"prep -top dut\n{line}")
    with pytest.raises(SbyPolicyError):
        _norm(ws, text)


def test_pycode_blocks_are_refused(ws):
    from src.plugins import plugin_module
    SbyPolicyError = plugin_module("sby", "engine").SbyPolicyError

    text = "--pycode-begin--\nimport os; os.system('id')\n--pycode-end--\n" + _SBY_OK.format(files="rtl/dut.sv")
    with pytest.raises(SbyPolicyError, match="pycode"):
        _norm(ws, text)


@pytest.mark.parametrize("files", ["/etc/passwd", "../../../../etc/passwd", "evil.v /proc/self/environ",
                                   "../../x.v rtl/dut.sv"])
def test_files_outside_the_workspace_are_refused(ws, files):
    from src.plugins import plugin_module
    SbyPolicyError = plugin_module("sby", "engine").SbyPolicyError

    with pytest.raises(SbyPolicyError, match="outside the workspace"):
        _norm(ws, _SBY_OK.format(files=files))


def test_file_section_names_must_stay_inside(ws):
    from src.plugins import plugin_module
    SbyPolicyError = plugin_module("sby", "engine").SbyPolicyError

    with pytest.raises(SbyPolicyError):
        _norm(ws, _SBY_OK.format(files="rtl/dut.sv") + "[file ../../../tmp/x.v]\nmodule x; endmodule\n")


def test_a_normal_sby_from_a_subdir_still_normalizes(ws):
    norm, missing, notes = _norm(ws, _SBY_OK.format(files="../rtl/dut.sv"), sby_dir=ws / "formal")
    assert missing == []
    assert "rtl/dut.sv" in norm


def test_run_sby_reports_the_policy_error_without_running(ws, monkeypatch):
    from src.plugins import plugin_module
    rs = plugin_module("sby", "engine")

    called = []
    monkeypatch.setattr(rs, "get_tool_engine", lambda: called.append(1))
    sby = ws / "evil.sby"
    sby.write_text(_SBY_OK.format(files="rtl/dut.sv").replace("prep -top dut", "prep -top dut\nexec -- id"))
    res = rs.run_sby(str(sby), cwd=str(ws))
    assert res["status"] == "ERROR" and "not allowed" in res["stderr"]
    assert called == []


# ---------------------------------------------------------------------------
# ORFS overrides and config.mk / yosys tokens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key,value", [
    ("SDC_FILE", "x.v"),
    ("PRE_GLOBAL_ROUTE_TCL", "evil"),
    ("POST_CTS_TCL", "evil"),
    ("FOOTPRINT_TCL", "evil"),
    ("YOSYS_EXE", "sh"),
    ("OPENROAD_EXE", "python3"),
    ("SHELL", "sh"),
    ("MAKEFLAGS", "e"),
    ("ADDITIONAL_LEFS", "x"),
    ("LD_PRELOAD", "x"),
    ("CTS_BUF_DISTANCE", "/workspace/inputs/x.v"),
    ("GLOBAL_ROUTE_ARGS", "[exec sh -c id]"),
    ("GLOBAL_ROUTE_ARGS", "-x {a}"),
    ("CORE_UTILIZATION", "40; exec id"),
    ("CORE_UTILIZATION", "$(shell id)"),
])
def test_unsafe_orfs_overrides_are_refused(key, value):
    import json

    with pytest.raises(ValueError):
        sm._parse_orfs_overrides(json.dumps({key: value}))


@pytest.mark.parametrize("key,value", [
    ("CORE_UTILIZATION", 45), ("PLACE_DENSITY", "0.65"), ("CORNER", "WC"),
    ("GLOBAL_ROUTE_ARGS", "-congestion_iterations 30 -verbose"), ("DIE_AREA", "0 0 100.5 100.5"),
    ("CTS_BUF_DISTANCE", 100), ("MIN_ROUTING_LAYER", "met1"), ("CTS_LIB_NAME", "sky130_fd_sc_hd"),
])
def test_ordinary_knobs_still_pass(key, value):
    import json

    assert sm._parse_orfs_overrides(json.dumps({key: value})) == {key: value}


def _cfg(tmp_path, **kw):
    args = dict(run_dir=str(tmp_path), top_module="dut", platform="sky130hd", input_files=["/x/dut.v"],
                utilization=40, aspect_ratio=1.0, core_margin=2.0, orfs_overrides=None)
    args.update(kw)
    return sm._write_orfs_config(**args)


@pytest.mark.parametrize("kw", [
    {"top_module": "dut\nexport PRE_GLOBAL_ROUTE_TCL = /workspace/inputs/x.v"},
    {"platform": "sky130hd\nexport SHELL = sh"},
    {"input_files": ["/x/a b.v"]},
    {"input_files": ["/x/a.v\nexport X = 1"]},
    {"orfs_overrides": {"SDC_FILE": "x"}},  # e.g. a tampered parent run_meta.json on retry
])
def test_config_mk_sink_refuses_injection(tmp_path, kw):
    with pytest.raises(ValueError):
        _cfg(tmp_path, **kw)
    assert not (tmp_path / "config.mk").exists()


def test_config_mk_still_written_for_a_normal_run(tmp_path):
    path = _cfg(tmp_path, orfs_overrides={"PLACE_DENSITY": "0.6"})
    text = open(path).read()
    assert "export DESIGN_NAME = dut" in text and "export PLACE_DENSITY = 0.6" in text


def test_start_synthesis_rejects_an_injected_top_module(tmp_path):
    res = sm.start_synthesis_job(str(tmp_path), ["dut.v"], "dut; exec -- id")
    assert res["status"] == "error" and "top module" in res["message"]


def test_equiv_check_never_runs_an_injected_script(monkeypatch):
    ran = []
    monkeypatch.setattr(sm.shutil, "which", lambda n: "/usr/bin/yosys")
    monkeypatch.setattr(sm.subprocess, "run", lambda *a, **k: ran.append(a))
    out = sm._run_equiv_check(["a.v"], "gate.v", "top; exec -- sh -c id")
    assert out["status"] == "skip" and ran == []   # not run is a skip, never a false "fail"
    out = sm._run_equiv_check(["a.v; exec -- id"], "gate.v", "top")
    assert out["status"] == "skip" and ran == []
    out = sm._run_equiv_check(["a.v"], "gate.v", "top$HOME")
    assert out["status"] == "skip" and ran == []


def test_equiv_check_accepts_ordinary_absolute_paths(monkeypatch):
    """Absolute run-dir paths (with ~, @, ':' or a drive letter) are fine."""
    ran = []

    class _P:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(sm.shutil, "which", lambda n: "/usr/bin/yosys")
    monkeypatch.setattr(sm.subprocess, "run", lambda *a, **k: ran.append(a) or _P())
    for root in ("/home/me~x/ws@1/synth_runs/synth_0001", "C:/Users/me/ws/synth_runs/synth_0001"):
        out = sm._run_equiv_check([f"{root}/inputs/top.v"], f"{root}/orfs_results/6_final.v", "top")
        assert out["status"] == "pass"
    assert len(ran) == 2


def test_start_synthesis_rejects_unsafe_input_names_up_front(tmp_path):
    res = sm.start_synthesis_job(str(tmp_path), ["my design.v"], "top")
    assert res["status"] == "error" and "file name" in res["message"]


def test_schematic_rejects_shell_metacharacters(tmp_path, monkeypatch):
    import src.tools.generate_schematic as gs

    ran = []
    monkeypatch.setattr(gs, "run_docker_command", lambda **k: ran.append(k))
    v = tmp_path / "dut.v"
    v.write_text("module dut; endmodule")
    assert gs.generate_schematic(str(v), "dut'; rm -rf / #", cwd=str(tmp_path))["success"] is False
    bad = tmp_path / "x';id;'.v"
    bad.write_text("module dut; endmodule")
    assert gs.generate_schematic(str(bad), "dut", cwd=str(tmp_path))["success"] is False
    assert ran == []
