"""A simulation that hangs keeps the output it printed before the deadline.

Regression: ``_simulate`` used to return ``stdout=""`` on TimeoutExpired, so a
multi-test bench that hung on test 7 of 45 reported only "Simulation timed out"
and the agent could not tell which test never terminated.
"""
import shutil
import subprocess

import pytest

from src.tools import run_simulation as rs


def test_timeout_keeps_partial_bytes_output(monkeypatch):
    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"),
                                        output=b"PASS test_a\nPASS test_b\n", stderr=b"warn\n")
    monkeypatch.setattr(rs.subprocess, "run", fake_run)
    res = rs._simulate("tb.out", cwd=".", timeout=7)
    assert res["returncode"] == -1
    assert "PASS test_b" in res["stdout"]
    assert res["stderr"].splitlines() == ["warn", "Simulation timed out after 7s."]


def test_timeout_with_no_output_still_says_timed_out(monkeypatch):
    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
    monkeypatch.setattr(rs.subprocess, "run", fake_run)
    res = rs._simulate("tb.out", cwd=".", timeout=3)
    assert res["stdout"] == ""
    assert res["stderr"] == "Simulation timed out after 3s."


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="needs iverilog")
def test_real_hang_reports_progress_and_fails(tmp_path):
    (tmp_path / "tb.v").write_text(
        "module tb;\n"
        "  initial begin\n"
        "    $display(\"PASS first\"); $fflush;\n"
        "    $display(\"TEST PASSED\"); $fflush;  // printed, then the bench hangs\n"
        "    forever #1;\n"
        "  end\n"
        "endmodule\n"
    )
    res = rs.run_simulation(verilog_files=[str(tmp_path / "tb.v")], top_module="tb",
                            cwd=str(tmp_path), timeout=3)
    assert res["status"] == "sim_failed"          # a marker printed before a hang is not a pass
    assert res["failure_type"] == "timeout"
    assert "PASS first" in res["stdout_tail"]
    assert "timed out after 3s" in res["stderr_tail"]
