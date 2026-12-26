"""cocotb_tool's time limit: callers can raise it, and hitting it is reported honestly.

Regression: the limit was a fixed 110 s, a run that reached it lost all its
output under docker, and the result always blamed a "combinational loop". Nine
of twelve agents in one session hit it with tests that were only slow.
"""
import json
import subprocess

import pytest

import src.tools.run_docker as rd
from src.tools import run_cocotb as rc
from src.tools import sim_manager, wrappers


@pytest.mark.parametrize("asked,used", [(0, 110), (-5, 110), (None, 110), (300, 300), (99999, 900)])
def test_limit_default_request_and_cap(monkeypatch, asked, used):
    monkeypatch.setattr(sim_manager, "SIM_TIMEOUT_MAX", 900)
    assert rc.resolve_cocotb_timeout(asked) == used


def _tool(tmp_path, monkeypatch, stdout="", timed_out=True, **args):
    calls = []

    class Engine:
        mode = "docker"

        def run(self, **kw):
            calls.append(kw)
            return {"success": not timed_out, "stdout": stdout, "stderr": "", "timed_out": timed_out}

    monkeypatch.setattr(rc, "get_tool_engine", lambda: Engine())
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(tmp_path))
    (tmp_path / "dut.v").write_text("module dut(); endmodule\n")
    out = json.loads(wrappers.cocotb_tool.invoke(
        {"verilog_files": ["dut.v"], "top_module": "dut", "python_module": "test_dut", **args}))
    return out, calls


def test_timeout_sec_reaches_the_engine(tmp_path, monkeypatch):
    _, calls = _tool(tmp_path, monkeypatch, timeout_sec=240)
    assert calls[0]["timeout"] == 240
    _, calls = _tool(tmp_path, monkeypatch)
    assert calls[0]["timeout"] == 110


def test_stopped_test_says_the_limit_and_keeps_progress(tmp_path, monkeypatch):
    out, _ = _tool(tmp_path, monkeypatch, stdout="SC_COCOTB_STAGE test\nblock 41 ok\n", timeout_sec=240)
    assert out["status"] == "timeout" and out["stage"] == "test" and out["timeout_sec"] == 240
    assert "240 s limit" in out["summary"] and "timeout_sec" in out["summary"]
    assert "block 41 ok" in out["output_tail"]


def test_stopped_build_is_not_blamed_on_the_design(tmp_path, monkeypatch):
    seen = []
    import src.reports.producers as producers
    monkeypatch.setattr(producers, "emit_generic", lambda *a, **k: seen.append(k))
    out, _ = _tool(tmp_path, monkeypatch, stdout="verilator: compiling\n")
    assert out["status"] == "timeout" and out["stage"] == "build"
    assert "no test ran" in out["summary"] and "loop" not in out["summary"]
    assert seen[0]["checks"] == [] and seen[0]["status"] == "error"


def test_pass_printed_before_the_limit_is_still_a_timeout(tmp_path, monkeypatch):
    out, _ = _tool(tmp_path, monkeypatch,
                   stdout="SC_COCOTB_STAGE test\nSC_COCOTB_RESULT pass=3 fail=0 xml=yes\n")
    assert out["status"] == "timeout"


def test_docker_timeout_keeps_partial_output(tmp_path, monkeypatch):
    """A real child process that prints, then outlives its limit."""
    real_popen = subprocess.Popen
    monkeypatch.setattr(rd.subprocess, "Popen", lambda cmd, **kw: real_popen(
        ["bash", "-c", "echo progress 7; echo warn >&2; exec sleep 30"], **kw))
    res = rd.run_docker_command("x", image="img", workspace_path=str(tmp_path), timeout=1)
    assert res["timed_out"] and not res["success"]
    assert "progress 7" in res["stdout"]
    assert res["stderr"].splitlines() == ["warn", "Error: Docker command timed out."]
