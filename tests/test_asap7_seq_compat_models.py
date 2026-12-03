"""Every ASAP7 sequential cell has an Icarus-safe behavioral model.

The vendor SEQ views clock their primitives from delayed_CLK/delayed_D, which
only a $setuphold with delayed-signal support drives; Icarus leaves them
undriven and the cell output stays X. Only DFFASRHQNx1 had a compat model, so
any netlist with a plain DFFHQNx1 (nearly every sequential design) simulated
as all-X: an XLS isqrt pipeline on asap7 failed 2044 of 2044 gate-level
checks, and passes all of them with these models.
"""
import os
import re
import shutil
import subprocess

import pytest

from src.tools.stdcells import get_asap7_compat_model_files

# The module list of asap7sc7p5t_SEQ_RVT_TT_220101.v (ORFS 5f96c41c / asap7sc7p5t_28 f970bd3c).
VENDOR_SEQ_CELLS = [
    "DFFASRHQNx1", "DFFHQNx1", "DFFHQNx2", "DFFHQNx3", "DFFHQx4", "DFFLQNx1", "DFFLQNx2",
    "DFFLQNx3", "DFFLQx4", "DHLx1", "DHLx2", "DHLx3", "DLLx1", "DLLx2", "DLLx3", "ICGx1",
    "ICGx2", "ICGx2p67DC", "ICGx3", "ICGx4DC", "ICGx4", "ICGx5", "ICGx5p33DC", "ICGx6p67DC",
    "ICGx8DC", "SDFHx1", "SDFHx2", "SDFHx3", "SDFHx4", "SDFLx1", "SDFLx2", "SDFLx3", "SDFLx4",
]


def _defined():
    mods = {}
    for f in get_asap7_compat_model_files():
        for m in re.finditer(r"^module\s+(\w+)_ASAP7_75t_R\b", open(f).read(), re.M):
            mods[m.group(1)] = mods.get(m.group(1), 0) + 1
    return mods


def test_every_vendor_seq_cell_has_exactly_one_compat_model():
    mods = _defined()
    assert sorted(mods) == sorted(VENDOR_SEQ_CELLS)
    assert all(n == 1 for n in mods.values())


TB = r"""
`timescale 1ns/1ps
module tb;
  reg clk = 0, d = 0, se = 0, si = 0, ena = 0;
  wire qn_h, q_h4, qn_l, q_l4, q_hl, q_ll, gclk, sqn_h, sqn_l;
  DFFHQNx1_ASAP7_75t_R  f1(.QN(qn_h), .D(d), .CLK(clk));
  DFFHQx4_ASAP7_75t_R   f2(.Q(q_h4), .D(d), .CLK(clk));
  DFFLQNx2_ASAP7_75t_R  f3(.QN(qn_l), .D(d), .CLK(clk));
  DFFLQx4_ASAP7_75t_R   f4(.Q(q_l4), .D(d), .CLK(clk));
  DHLx1_ASAP7_75t_R     l1(.Q(q_hl), .D(d), .CLK(clk));
  DLLx2_ASAP7_75t_R     l2(.Q(q_ll), .D(d), .CLK(clk));
  ICGx4DC_ASAP7_75t_R   g1(.GCLK(gclk), .ENA(ena), .SE(se), .CLK(clk));
  SDFHx1_ASAP7_75t_R    s1(.QN(sqn_h), .D(d), .SE(se), .SI(si), .CLK(clk));
  SDFLx3_ASAP7_75t_R    s2(.QN(sqn_l), .D(d), .SE(se), .SI(si), .CLK(clk));
  integer errors = 0;
  task check(input got, input exp, input [8*16-1:0] what);
    if (got !== exp) begin errors = errors + 1; $display("FAIL %0s got %b exp %b", what, got, exp); end
  endtask
  initial begin
    // posedge flops capture d=1; negedge ones still hold their first value
    d = 1; #1 clk = 1; #1;
    check(qn_h, 0, "DFFHQN"); check(q_h4, 1, "DFFHQ"); check(q_hl, 1, "DHL open");
    check(sqn_h, 0, "SDFH D");
    d = 0; #1;
    check(q_hl, 0, "DHL follows"); check(qn_h, 0, "DFFHQN holds");
    #1 clk = 0; #1;                       // negedge: capture d=0
    check(qn_l, 1, "DFFLQN"); check(q_l4, 0, "DFFLQ"); check(q_ll, 0, "DLL open");
    check(sqn_l, 1, "SDFL D");
    d = 1; #1 check(q_ll, 1, "DLL follows"); check(q_hl, 0, "DHL holds");
    // scan path: SE=1 selects SI
    se = 1; si = 0; d = 1; #1 clk = 1; #1 check(sqn_h, 1, "SDFH SI");
    #1 clk = 0; #1 check(sqn_l, 1, "SDFL SI");
    // clock gate: enable latched while clk low, GCLK = clk & en
    se = 0; ena = 0; #1 clk = 1; #1 check(gclk, 0, "ICG off");
    #1 clk = 0; ena = 1; #1 check(gclk, 0, "ICG low");
    #1 clk = 1; #1 check(gclk, 1, "ICG on");
    ena = 0; #1 check(gclk, 1, "ICG glitch-free");
    #1 clk = 0; #1 clk = 1; #1 check(gclk, 0, "ICG off again");
    if (errors == 0) $display("TEST PASSED"); else $display("TEST FAILED");
    $finish;
  end
endmodule
"""


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_models_simulate_without_x(tmp_path):
    tb = tmp_path / "tb.v"
    tb.write_text(TB)
    exe = tmp_path / "a.out"
    subprocess.run(["iverilog", "-g2012", "-o", str(exe), str(tb), *get_asap7_compat_model_files()],
                   check=True, capture_output=True, text=True)
    out = subprocess.run(["vvp", "-n", str(exe)], capture_output=True, text=True, timeout=30).stdout
    assert "TEST PASSED" in out, out
