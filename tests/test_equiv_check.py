"""The post-synthesis yosys equivalence check (run_equiv=True) gives verdicts.

On main it failed on every design, equivalent or not: the script copied
modules named "gold"/"gate" out of the stashes, but the stashes hold
``top_module`` ("Selection "gold" did not match any module"). With that fixed,
a design with a register still "failed" because nothing proved the sequential
$equiv cells. And a PDK gate netlist (standard cells yosys cannot model here)
was reported as a failed equivalence, which reads as "your synthesis is wrong".
"""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from src.tools import synthesis_manager as sm

RTL = """
module top(input clk, input rst, input a, input b, output y, output reg [3:0] q);
  assign y = a & b;
  always @(posedge clk) if (rst) q <= 0; else q <= q + {3'b0, a ^ b};
endmodule
"""

needs_yosys = pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")


def _gate(tmp_path, rtl, name="gate.v"):
    src = tmp_path / "src.v"
    src.write_text(rtl)
    out = tmp_path / name
    subprocess.run(
        ["yosys", "-q", "-p", f"read_verilog {src}; synth -top top; write_verilog -noattr {out}"],
        check=True,
    )
    return str(out)


def test_script_selects_the_top_module_and_proves_sequential_cells(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["script"] = cmd[-1]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(sm.shutil, "which", lambda name: "/usr/bin/yosys")
    monkeypatch.setattr(sm.subprocess, "run", fake_run)
    assert sm._run_equiv_check(["g.v"], "n.v", "my_top")["status"] == "pass"
    script = seen["script"]
    assert "design -copy-from gold -as gold_top my_top" in script
    assert "design -copy-from gate -as gate_top my_top" in script
    assert "equiv_simple -seq" in script and "equiv_induct" in script


def test_unmodelled_standard_cell_is_a_skip_not_a_fail(monkeypatch):
    err = ("ERROR: Module `\\sky130_fd_sc_hd__dfxtp_1' referenced in module `\\top' "
           "in cell `\\_1_' is not part of the design.\n")
    monkeypatch.setattr(sm.shutil, "which", lambda name: "/usr/bin/yosys")
    monkeypatch.setattr(sm.subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr=err))
    out = sm._run_equiv_check(["g.v"], "n.v", "top")
    assert out["status"] == "skip"
    assert "sky130_fd_sc_hd__dfxtp_1" in out["note"]


@pytest.mark.requires_eda
@needs_yosys
def test_equivalent_netlist_passes(tmp_path):
    (tmp_path / "rtl.v").write_text(RTL)
    gate = _gate(tmp_path, RTL)
    out = sm._run_equiv_check([str(tmp_path / "rtl.v")], gate, "top")
    assert out["status"] == "pass", out["note"]  # pre-fix: fail, "gold" matched no module


@pytest.mark.requires_eda
@needs_yosys
def test_different_netlist_fails(tmp_path):
    (tmp_path / "rtl.v").write_text(RTL)
    gate = _gate(tmp_path, RTL.replace("a ^ b", "a | b"))
    out = sm._run_equiv_check([str(tmp_path / "rtl.v")], gate, "top")
    assert out["status"] == "fail"
    assert "unproven" in out["note"]


@pytest.mark.requires_eda
@needs_yosys
def test_pdk_cell_netlist_is_skipped(tmp_path):
    (tmp_path / "rtl.v").write_text(RTL)
    gate = tmp_path / "pdk.v"
    gate.write_text(
        "module top(input clk, input rst, input a, input b, output y, output [3:0] q);\n"
        " sky130_fd_sc_hd__and2_1 g0(.A(a), .B(b), .X(y));\nendmodule\n"
    )
    out = sm._run_equiv_check([str(tmp_path / "rtl.v")], str(gate), "top")
    assert out["status"] == "skip", out["note"]


@pytest.mark.requires_eda
@needs_yosys
def test_a_module_missing_from_the_rtl_is_a_fail_not_a_skip(tmp_path):
    """Review follow-up: the golden side's own missing submodule raises the
    same yosys error as a PDK cell, but it is an input error, not a cell the
    check cannot model, so it must not read as a skip."""
    rtl = tmp_path / "rtl.v"
    rtl.write_text("module top(input a, input b, output y);\n adder u(.a(a), .b(b), .y(y));\nendmodule\n")
    gate = tmp_path / "gate.v"
    gate.write_text("module top(input a, input b, output y);\n assign y = a ^ b;\nendmodule\n")
    out = sm._run_equiv_check([str(rtl)], str(gate), "top")
    assert out["status"] == "fail", out
    assert "adder" in out["note"] and "RTL" in out["note"]
