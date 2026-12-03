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


# ---------------------------------------------------------------------------
# Equivalence with the vendor cells. The vendor SEQ file is not in the repo
# (it is downloaded into the stdcell cache), so this runs wherever the asap7
# cache exists. Its delayed_* wires are tied to their inputs, which is what a
# simulator with delayed-signal timing checks does at zero delay, so every
# vendor cell becomes simulable and is compared with its model on random
# stimulus. Every one of the 33 cells, every drive strength.

from src.tools.stdcells import stdcell_cache_dir, stdcell_root

SEQ_NAME = "asap7sc7p5t_SEQ_RVT_TT_220101.v"


def _vendor_seq():
    for root in (stdcell_root(), os.getcwd()):
        p = os.path.join(stdcell_cache_dir(root, "asap7"), SEQ_NAME)
        if os.path.isfile(p):
            return p
    return None


def _wired_vendor(text: str) -> str:
    out = []
    for line in text.splitlines():
        line = re.sub(r"^(module\s+\w+)_ASAP7_75t_R\b", r"\1_ASAP7_75t_R_V", line)
        out.append(line)
        m = re.match(r"^\s*wire\s+(delayed_\w+(?:\s*,\s*delayed_\w+)*)\s*;", line)
        if m:
            for name in [n.strip() for n in m.group(1).split(",")]:
                out.append(f"\tassign {name} = {name[len('delayed_'):]};")
    return "\n".join(out) + "\n"


def _ports(text: str, cell: str):
    m = re.search(rf"^module\s+{cell}_ASAP7_75t_R\s*\(([^)]*)\)", text, re.M)
    names = [p.strip() for p in m.group(1).split(",")]
    body = text[m.end():text.index("endmodule", m.end())]
    outs = set()
    for decl in re.findall(r"^\s*output\s+([^;]+);", body, re.M):
        outs.update(n.strip() for n in decl.split(","))
    return [n for n in names if n in outs], [n for n in names if n not in outs]


def _equiv_tb(vendor_text: str) -> str:
    lines = ["`timescale 1ns/1ps", "module eq_tb;", "  reg CLK = 0, D = 0, SE = 0, SI = 0, ENA = 0, RESETN = 1, SETN = 1;",
             "  integer errors = 0, i, seed = 7;"]
    checks = []
    for cell in VENDOR_SEQ_CELLS:
        outs, ins = _ports(vendor_text, cell)
        conn = ", ".join(f".{p}({p})" for p in ins)
        for o in outs:
            lines.append(f"  wire {cell}_{o}_m, {cell}_{o}_v;")
        lines.append(f"  {cell}_ASAP7_75t_R   m_{cell}({conn}, " + ", ".join(f".{o}({cell}_{o}_m)" for o in outs) + ");")
        lines.append(f"  {cell}_ASAP7_75t_R_V v_{cell}({conn}, " + ", ".join(f".{o}({cell}_{o}_v)" for o in outs) + ");")
        for o in outs:
            checks.append(f'    if ({cell}_{o}_v !== 1\'bx && {cell}_{o}_m !== {cell}_{o}_v) begin errors = errors + 1; '
                          f'if (errors < 20) $display("MISMATCH {cell}.{o} t=%0t model=%b vendor=%b", $time, {cell}_{o}_m, {cell}_{o}_v); end')
    lines.append("  task check; begin")
    lines += checks
    lines.append("  end endtask")
    lines.append("""  initial begin
    #1 check;
    for (i = 0; i < 4000; i = i + 1) begin
      case ($unsigned($random(seed)) % 8)
        0, 1, 2: CLK = ~CLK;
        3: D = $random(seed);
        4: SE = $random(seed);
        5: SI = $random(seed);
        6: ENA = $random(seed);
        7: begin RESETN = ($unsigned($random(seed)) % 8) != 0; SETN = ($unsigned($random(seed)) % 8) != 0; end
      endcase
      #1 check;
    end
    if (errors == 0) $display("EQUIV PASSED"); else $display("EQUIV FAILED %0d", errors);
    $finish;
  end
endmodule""")
    return "\n".join(lines) + "\n"


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
@pytest.mark.skipif(_vendor_seq() is None, reason="asap7 stdcell cache not populated")
def test_every_model_matches_its_vendor_cell(tmp_path):
    vendor_text = open(_vendor_seq()).read()
    assert sorted(re.findall(r"^module\s+(\w+)_ASAP7_75t_R\b", vendor_text, re.M)) == sorted(VENDOR_SEQ_CELLS)
    (tmp_path / "vendor_wired.v").write_text(_wired_vendor(vendor_text))
    (tmp_path / "eq_tb.v").write_text(_equiv_tb(vendor_text))
    exe = tmp_path / "eq.out"
    comp = subprocess.run(["iverilog", "-g2012", "-o", str(exe), str(tmp_path / "eq_tb.v"),
                           str(tmp_path / "vendor_wired.v"), *get_asap7_compat_model_files()],
                          capture_output=True, text=True)
    assert comp.returncode == 0, comp.stderr[-2000:]
    out = subprocess.run(["vvp", "-n", str(exe)], capture_output=True, text=True, timeout=60).stdout
    assert "EQUIV PASSED" in out, out[-3000:]


TIME_ZERO_TB = r"""
`timescale 1ns/1ps
module tz_tb;
  reg clk = 0;
  wire gclk, q_dll;
  // Tied inputs never change, so an @(*) block alone would never run.
  ICGx1_ASAP7_75t_R g(.GCLK(gclk), .ENA(1'b1), .SE(1'b0), .CLK(clk));
  DLLx1_ASAP7_75t_R l(.Q(q_dll), .D(1'b1), .CLK(clk));
  initial begin
    #1 if (q_dll !== 1'b1) $display("FAIL DLL %b", q_dll);
    clk = 1; #1 if (gclk !== 1'b1) $display("FAIL ICG %b", gclk);
    $display("DONE");
    $finish;
  end
endmodule
"""


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_latches_with_tied_inputs_are_not_x_on_the_first_edge(tmp_path):
    tb = tmp_path / "tz.v"
    tb.write_text(TIME_ZERO_TB)
    exe = tmp_path / "tz.out"
    subprocess.run(["iverilog", "-g2012", "-o", str(exe), str(tb), *get_asap7_compat_model_files()],
                   check=True, capture_output=True, text=True)
    out = subprocess.run(["vvp", "-n", str(exe)], capture_output=True, text=True, timeout=30).stdout
    assert "DONE" in out and "FAIL" not in out, out
