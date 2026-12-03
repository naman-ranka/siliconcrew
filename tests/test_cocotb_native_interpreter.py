"""Native cocotb runs under the server's own interpreter and says where it ran.

Found running a FIFO cocotb test on a server started as venv/bin/python
(venv not activated): the runner was launched as a bare `python3`, which PATH
resolved to the system Python, and every run ended "No module named 'cocotb'".
With the venv on PATH it then passed, and the tool reported "verified in the
reference container" for a run that never touched a container.
"""
import json
import os
import shlex
import sys

import pytest

import src.platform_engines.tool_engine as te
from src.tools import wrappers
from src.tools.run_cocotb import run_cocotb


class Engine:
    def __init__(self, mode):
        self.mode, self.calls = mode, []

    def run(self, *, image, command, cwd, env=None, timeout, workdir="/workspace",
            name_prefix="sc_tool", base_env=None):
        self.calls.append(command)
        return {"success": True, "stdout": "SC_COCOTB_RESULT pass=2 fail=0 xml=yes",
                "stderr": "", "command": command, "timed_out": False}


@pytest.fixture(autouse=True)
def _clear():
    yield
    te.set_tool_engine(None)


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "dut.v").write_text("module dut(); endmodule\n")
    return tmp_path


def test_native_runs_the_servers_interpreter(ws):
    eng = Engine("native")
    te.set_tool_engine(eng)
    res = run_cocotb(["dut.v"], "dut", "t", cwd=str(ws))
    assert eng.calls[-1].split("&& ", 1)[1].startswith(shlex.quote(sys.executable) + " ")
    assert res["engine"] == "native"


def test_docker_keeps_the_images_python3(ws):
    eng = Engine("docker")
    te.set_tool_engine(eng)
    res = run_cocotb(["dut.v"], "dut", "t", cwd=str(ws))
    assert eng.calls[-1].split("&& ", 1)[1].startswith("python3 ")
    assert res["engine"] == "docker"


def _summary(ws, monkeypatch, engine):
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(ws))
    monkeypatch.setattr(wrappers, "run_cocotb", lambda *a, **k: {
        "status": "PASS", "passed": 2, "failed": 0, "stdout": "", "stderr": "", "engine": engine})
    out = wrappers.cocotb_tool.func(verilog_files=["dut.v"], top_module="dut", python_module="t")
    return json.loads(out)["summary"]


def test_native_pass_does_not_claim_the_reference_container(ws, monkeypatch):
    s = _summary(ws, monkeypatch, "native")
    assert "reference container" not in s and "native toolchain" in s


def test_docker_pass_still_says_reference_container(ws, monkeypatch):
    assert "verified in the reference container" in _summary(ws, monkeypatch, "docker")


def test_result_without_engine_does_not_claim_the_reference_container(ws, monkeypatch):
    assert "reference container" not in _summary(ws, monkeypatch, None)
