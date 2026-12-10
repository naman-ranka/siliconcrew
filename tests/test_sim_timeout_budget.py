"""The agent can give a long simulation the time it needs.

run_simulation compiled and ran under a fixed 60 s budget that no tool argument
could change. A 5-stage RV32I core's gate-level regression (45 programs on the
routed sky130 netlist) passes in 279 s run by hand, but through the tool it
always ended as `sim_failed: timeout`, whatever the design. Now: rtl keeps 60 s,
post_synth defaults to 110 s, `timeout_sec` raises it up to SIM_TIMEOUT_MAX, the
record says which budget ran, and a timeout says how to rerun.
"""
import json
import os
import shutil
import subprocess

import pytest

from src.tools import sim_manager as sm
from src.tools import wrappers


def _runner(seen, status="test_passed", failure_type=None, line=None):
    def runner(verilog_files, top_module, cwd, mode, run_id, netlist_file,
               platform, sim_profile, pass_marker, timeout, log_path=None, engine="auto"):
        seen.append(timeout)
        return {"status": status, "pass_marker_found": status == "test_passed",
                "failure_type": failure_type, "first_failure_line": line,
                "stdout_tail": "", "stderr_tail": "", "log_truncated": False}
    return runner


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "tb.v").write_text("module tb; endmodule\n")
    return str(tmp_path)


def test_defaults_per_mode():
    assert sm.resolve_sim_timeout("rtl") == 60
    assert sm.resolve_sim_timeout("post_synth") == 110
    assert sm.resolve_sim_timeout("rtl", 0) == 60


def test_negative_request_uses_the_default():
    assert sm.resolve_sim_timeout("rtl", -5) == 60


@pytest.mark.parametrize("raw", ["60s", "", "  ", "-3", "0"])
def test_bad_env_value_falls_back_instead_of_breaking_import(monkeypatch, raw):
    monkeypatch.setenv("SC_SIM_TIMEOUT", raw)
    assert sm._env_seconds("SC_SIM_TIMEOUT", 60) == 60


def test_request_is_capped(monkeypatch):
    monkeypatch.setattr(sm, "SIM_TIMEOUT_MAX", 900)
    assert sm.resolve_sim_timeout("rtl", 300) == 300
    assert sm.resolve_sim_timeout("post_synth", 5000) == 900


def test_rtl_run_keeps_60s_and_records_it(ws):
    seen = []
    rec = sm.run_sim_isolated(ws, ["tb.v"], "tb", _runner=_runner(seen))
    assert seen == [60] and rec["timeoutSec"] == 60


def test_requested_budget_reaches_the_runner(ws):
    seen = []
    rec = sm.run_sim_isolated(ws, ["tb.v"], "tb", timeout=300, _runner=_runner(seen))
    assert seen == [300] and rec["timeoutSec"] == 300


def test_timeout_failure_says_how_to_rerun(ws):
    rec = sm.run_sim_isolated(
        ws, ["tb.v"], "tb",
        _runner=_runner([], status="sim_failed", failure_type="timeout", line="Simulation timed out."))
    assert rec["failure"]["type"] == "timeout"
    assert "60 s limit" in rec["failure"]["hint"] and "timeout_sec" in rec["failure"]["hint"]


def test_tool_passes_timeout_sec_through(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "tb.v").write_text("module tb; endmodule\n")
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(workspace))
    monkeypatch.setattr(wrappers, "current_session_id", lambda: "s1")
    seen = []
    monkeypatch.setattr(wrappers, "run_sim_isolated",
                        lambda **kw: seen.append(kw.get("timeout")) or {"id": "sim_0001", "status": "passed"})
    json.loads(wrappers.run_simulation.invoke({"verilog_files": ["tb.v"], "sim_top": "tb", "timeout_sec": 240}))
    json.loads(wrappers.run_simulation.invoke({"verilog_files": ["tb.v"], "sim_top": "tb"}))
    assert seen == [240, None]   # None -> the mode's default inside run_sim_isolated


# Busy for a few seconds on any machine: well past a 1 s budget, well under 120 s.
SLOW_TB = """`timescale 1ns/1ps
module slow_tb;
  integer i; reg [31:0] acc = 0;
  initial begin
    for (i = 0; i < 30000000; i = i + 1) acc = acc + i;
    $display("TEST PASSED %0d", acc);
    $finish;
  end
endmodule
"""


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_real_long_testbench_finishes_with_a_bigger_budget(tmp_path):
    (tmp_path / "slow_tb.v").write_text(SLOW_TB)
    short = sm.run_sim_isolated(str(tmp_path), ["slow_tb.v"], "slow_tb", timeout=1)
    assert short["failure"]["type"] == "timeout"
    long = sm.run_sim_isolated(str(tmp_path), ["slow_tb.v"], "slow_tb", timeout=120)
    assert long["status"] == "passed", long.get("stdoutTail")
