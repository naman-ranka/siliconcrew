"""run_simulation's engine switch: auto | iverilog | verilator.

Unit tests drive run_simulation with the toolchain stubbed. The two
``requires_eda`` tests at the bottom run the real tools: they prove the one
property this feature exists for, that a testbench Icarus refuses still runs,
and that its assert() can still fail it.
"""
import os
import shutil
import tempfile

import pytest

from src.tools import run_simulation as rs
from src.tools import sim_manager as sm
from tests.test_sim_x_scan import VCD_WITH_X, _write

SORRY = "tb.sv:12: sorry: Assignment to an entire array or to an array slice is not yet supported.\n1 error(s) during elaboration.\n"


def _ok(cmd):
    return {"returncode": 0, "stdout": "", "stderr": "", "command": cmd}


@pytest.fixture
def both_installed(monkeypatch):
    monkeypatch.setattr(rs.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(rs, "_verilator_exe", lambda: {"exe": "verilator", "env": {}})


@pytest.fixture
def calls(monkeypatch):
    seen = {"iverilog": 0, "verilator": 0, "sim_engine": None}

    def fake_iv(**kw):
        seen["iverilog"] += 1
        return seen.get("iv_result") or _ok("iverilog")

    def fake_vl(**kw):
        seen["verilator"] += 1
        return seen.get("vl_result") or _ok("verilator --binary --assert")

    def fake_sim(output_executable, cwd, timeout, engine="iverilog"):
        seen["sim_engine"] = engine
        seen["exe"] = output_executable
        return {"returncode": 0, "stdout": "TEST PASSED\n", "stderr": "", "command": output_executable}

    monkeypatch.setattr(rs, "_compile", fake_iv)
    monkeypatch.setattr(rs, "_compile_verilator", fake_vl)
    monkeypatch.setattr(rs, "_simulate", fake_sim)
    return seen


def _run(tmp_path, **kw):
    tb = tmp_path / "tb.sv"
    tb.write_text("module tb; endmodule\n")
    return rs.run_simulation(verilog_files=[str(tb)], top_module="tb", cwd=str(tmp_path),
                             pass_marker="TEST PASSED", **kw)


def test_default_is_iverilog_and_says_so(tmp_path, both_installed, calls):
    r = _run(tmp_path)
    assert r["status"] == "test_passed"
    assert r["engine"] == "iverilog" and r["engine_fallback"] is None
    assert (calls["iverilog"], calls["verilator"]) == (1, 0)
    assert calls["sim_engine"] == "iverilog"


def test_explicit_verilator_runs_the_built_binary(tmp_path, both_installed, calls):
    r = _run(tmp_path, engine="verilator")
    assert r["status"] == "test_passed" and r["engine"] == "verilator"
    assert (calls["iverilog"], calls["verilator"]) == (0, 1)
    assert calls["sim_engine"] == "verilator"
    assert calls["exe"] == rs.verilator_executable(str(tmp_path), "tb")


def test_auto_falls_back_to_verilator_only_on_an_iverilog_limitation(tmp_path, both_installed, calls):
    calls["iv_result"] = {"returncode": 1, "stdout": "", "stderr": SORRY, "command": "iverilog"}
    r = _run(tmp_path, engine="auto")
    assert r["status"] == "test_passed"
    assert r["engine"] == "verilator"
    fb = r["engine_fallback"]
    assert fb["from"] == "iverilog" and fb["to"] == "verilator"
    assert "sorry" in fb["reason"]
    assert calls["sim_engine"] == "verilator"


def test_auto_does_not_fall_back_on_a_real_design_error(tmp_path, both_installed, calls):
    calls["iv_result"] = {"returncode": 1, "stdout": "",
                          "stderr": "tb.sv:3: error: Unknown module type: dut\n", "command": "iverilog"}
    r = _run(tmp_path, engine="auto")
    assert r["status"] == "compile_failed"
    assert r["engine"] == "iverilog" and r["engine_fallback"] is None
    assert calls["verilator"] == 0


def test_explicit_iverilog_never_switches_but_hints(tmp_path, both_installed, calls):
    calls["iv_result"] = {"returncode": 1, "stdout": "", "stderr": SORRY, "command": "iverilog"}
    r = _run(tmp_path, engine="iverilog")
    assert r["status"] == "compile_failed" and r["engine"] == "iverilog"
    assert calls["verilator"] == 0
    assert "engine='verilator'" in r["stderr_tail"]


def test_auto_without_verilator_reports_the_limitation(tmp_path, monkeypatch, calls):
    monkeypatch.setattr(rs.shutil, "which", lambda name: "/usr/bin/iverilog" if name == "iverilog" else None)
    monkeypatch.setattr(rs, "_verilator_exe", lambda: None)
    calls["iv_result"] = {"returncode": 1, "stdout": "", "stderr": SORRY, "command": "iverilog"}
    r = _run(tmp_path, engine="auto")
    assert r["status"] == "compile_failed" and r["engine_fallback"] is None
    assert "not installed" in r["stderr_tail"]
    assert calls["verilator"] == 0


def test_verilator_is_refused_for_post_synth_before_any_tool_runs(tmp_path, both_installed, calls):
    r = _run(tmp_path, engine="verilator", mode="post_synth")
    assert r["status"] == "compile_failed"
    assert r["outcome"] == "engine_unsupported"
    assert "2-state" in r["stderr_tail"]
    assert (calls["iverilog"], calls["verilator"]) == (0, 0)


def test_unknown_or_missing_engine_is_an_honest_error(tmp_path, monkeypatch, calls):
    r = _run(tmp_path, engine="modelsim")
    assert r["status"] == "compile_failed" and "Supported: auto, iverilog, verilator" in r["stderr_tail"]
    monkeypatch.setattr(rs, "_verilator_exe", lambda: None)
    r = _run(tmp_path, engine="verilator")
    assert r["outcome"] == "engine_unavailable"
    assert calls["verilator"] == 0


def test_verilator_build_always_keeps_assertions_and_tracing(tmp_path, monkeypatch):
    """--assert is the whole point: without it Verilator drops assert() and a
    testbench whose only check is an assert passes a wrong design."""
    monkeypatch.setattr(rs, "_verilator_exe", lambda: {"exe": "verilator", "env": {}})
    seen = {}

    def fake_run(cmd, cwd, timeout, filelist, env_extra=None):
        seen["cmd"] = cmd
        return _ok(" ".join(cmd))

    monkeypatch.setattr(rs, "_run_compile_cmd", fake_run)
    rs._compile_verilator([str(tmp_path / "tb.sv")], str(tmp_path), 60, "tb")
    for flag in ("--binary", "--assert", "--timing", "--trace"):
        assert flag in seen["cmd"], flag
    assert seen["cmd"][seen["cmd"].index("--top-module") + 1] == "tb"


def _engine_runner(engine, fallback=None, vcd=VCD_WITH_X):
    def runner(verilog_files, top_module, cwd, mode, run_id, netlist_file,
               platform, sim_profile, pass_marker, timeout, log_path=None, engine="auto"):
        _write(os.path.join(cwd, "dump.vcd"), vcd)
        return {"status": "test_passed", "pass_marker_found": True, "stdout_tail": "TEST PASSED",
                "stderr_tail": "", "log_truncated": False, "compile_returncode": 0,
                "sim_returncode": 0, "engine": ran, "engine_fallback": fallback}
    ran = engine
    return runner


def test_run_record_names_the_engine_and_skips_the_x_scan_on_verilator():
    with tempfile.TemporaryDirectory() as ws:
        _write(os.path.join(ws, "tb.v"), "module tb; endmodule")
        run = sm.run_sim_isolated(ws, ["tb.v"], "tb", _runner=_engine_runner("verilator"))
        assert run["engine"] == "verilator"
        # 2-state: a clean scan would be a lie, so it is not applicable, not False.
        assert run["xDetected"] is None
        assert run["xScan"]["status"].startswith("not applicable")
        assert "x-blind-pass" not in run["warnings"]
        assert sm.get_sim_run(ws, run["id"])["engine"] == "verilator"


def test_fallback_is_a_warning_on_the_run_record():
    fb = {"from": "iverilog", "to": "verilator", "reason": "sorry: ..."}
    with tempfile.TemporaryDirectory() as ws:
        _write(os.path.join(ws, "tb.v"), "module tb; endmodule")
        run = sm.run_sim_isolated(ws, ["tb.v"], "tb", _runner=_engine_runner("verilator", fb))
        assert run["engineFallback"] == fb
        assert "engine-fallback" in run["warnings"]


def test_iverilog_runs_still_scan_for_x():
    with tempfile.TemporaryDirectory() as ws:
        _write(os.path.join(ws, "tb.v"), "module tb; endmodule")
        run = sm.run_sim_isolated(ws, ["tb.v"], "tb", _runner=_engine_runner("iverilog"))
        assert run["engine"] == "iverilog"
        assert run["xDetected"] is True and run["warnings"] == ["x-blind-pass"]


# --------------------------------------------------------------- real tools --

# Valid SystemVerilog that Icarus 12 refuses ("sorry: Assignment to an entire
# array ... not yet supported"), checked ONLY by assert(): the shape of the
# EEE 525 GCN course testbench.
_TB = """
module tb;
  logic [3:0] src [0:3];
  logic [3:0] dst [0:3];
  logic [3:0] y;
  dut u (.a(dst[2]), .y(y));
  initial begin
    $dumpfile("dump.vcd"); $dumpvars(0, tb);
    src[0] = 1; src[1] = 2; src[2] = 3; src[3] = 4;
    dst = src;
    #1;
    assert (y == 4'd4) else $error("y=%0d, expected 4", y);
    $display("TEST PASSED");
    $finish;
  end
endmodule
"""
_GOOD = "module dut(input logic [3:0] a, output logic [3:0] y); assign y = a + 4'd1; endmodule\n"
_BAD = "module dut(input logic [3:0] a, output logic [3:0] y); assign y = a + 4'd2; endmodule\n"

_have_tools = shutil.which("iverilog") and shutil.which("verilator") and shutil.which("make")


def _real_run(dut_src, engine):
    ws = tempfile.mkdtemp()
    _write(os.path.join(ws, "tb.sv"), _TB)
    _write(os.path.join(ws, "dut.sv"), dut_src)
    return sm.run_sim_isolated(ws, ["tb.sv", "dut.sv"], "tb", engine=engine, pass_marker="TEST PASSED")


@pytest.mark.requires_eda
@pytest.mark.skipif(not _have_tools, reason="needs iverilog, verilator and make")
def test_real_auto_runs_a_testbench_icarus_refuses():
    run = _real_run(_GOOD, "auto")
    assert run["engine"] == "verilator", run.get("stderrTail")
    assert run["engineFallback"]["from"] == "iverilog"
    assert run["status"] == "passed", run.get("stderrTail")
    assert run["vcdPath"], "--trace must keep $dumpvars writing the VCD"
    assert run["xDetected"] is None


@pytest.mark.requires_eda
@pytest.mark.skipif(not _have_tools, reason="needs iverilog, verilator and make")
def test_real_verilator_assert_fails_a_wrong_design():
    run = _real_run(_BAD, "verilator")
    assert run["status"] == "failed", run.get("stdoutTail")
    assert run["simStatus"] == "sim_failed"
    assert "Assertion failed" in (run["stdoutTail"] + run["stderrTail"])


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_compile_timeout_kills_the_whole_build_tree(tmp_path, monkeypatch):
    """A Verilator build is verilator -> make -> g++. A timeout that kills only
    the direct child leaves the compilers running after we report 'timed out'."""
    import time
    from src.platform_engines import sandbox

    monkeypatch.setenv("NATIVE_SANDBOX", "off")
    sandbox.reset_sandbox_cache()
    pidfile = tmp_path / "child.pid"
    cmd = ["sh", "-c", f"sleep 60 & echo $! > {pidfile}; wait"]
    res = rs._run_compile_cmd(cmd, str(tmp_path), 1, None)
    assert res["returncode"] == -1 and "timed out" in res["stderr"]
    pid = int(pidfile.read_text().strip())
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(pid, 9)
        pytest.fail("grandchild of the compile survived the timeout")
    sandbox.reset_sandbox_cache()


@pytest.mark.requires_eda
@pytest.mark.skipif(not _have_tools, reason="needs iverilog, verilator and make")
def test_real_verilator_does_not_load_a_file_left_out_of_the_compile_set():
    """-I <source dir> would make Verilator search that dir as a module library
    and silently pick up an unlisted alu.sv beside top.sv."""
    ws = tempfile.mkdtemp()
    os.makedirs(os.path.join(ws, "rtl"))
    _write(os.path.join(ws, "rtl", "top.sv"),
           "module top(input logic [3:0] a, output logic [3:0] y); alu u(.a(a), .y(y)); endmodule\n")
    _write(os.path.join(ws, "rtl", "alu.sv"),
           "module alu(input logic [3:0] a, output logic [3:0] y); assign y = a; endmodule\n")
    _write(os.path.join(ws, "rtl", "tb.sv"),
           "module tb; logic [3:0] y; top t(.a(4'd1), .y(y));\n"
           "initial begin #1 $display(\"TEST PASSED\"); $finish; end endmodule\n")
    run = sm.run_sim_isolated(ws, ["rtl/tb.sv", "rtl/top.sv"], "tb", engine="verilator",
                              pass_marker="TEST PASSED")
    assert run["simStatus"] == "compile_failed", run.get("stdoutTail")
    assert "alu" in (run["stdoutTail"] + run["stderrTail"])
