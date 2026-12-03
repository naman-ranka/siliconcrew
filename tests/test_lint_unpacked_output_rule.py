"""Lint warns when a variable unpacked array receives a child's unpacked-array
output port (issue #70).

Icarus 12 never drives such a variable: the child's values are correct, the
parent reads x, and neither compile nor run says anything. Two agents lost
hours to it independently. The fix is to receive into a wire array.
"""
import os
import shutil
import subprocess

import pytest

from src.tools.lint_rules import CODE_UNPACKED_OUTPUT, unpacked_output_to_variable
from src.tools.run_linter import run_linter

DUT = """
module dut(input logic clk, output logic [7:0] arr [0:3]);
  always_ff @(posedge clk) begin
    arr[0] <= 8'd1; arr[1] <= 8'd2; arr[2] <= 8'd3; arr[3] <= 8'd4;
  end
endmodule
"""

TB = """
module tb;
  logic clk = 0;
  logic [7:0] a_logic [0:3];   // broken in Icarus
  wire  [7:0] a_wire  [0:3];   // fine
  dut u1(.clk(clk), .arr(a_logic));
  dut u2(.clk(clk), .arr(a_wire));
  always #5 clk = ~clk;
  initial begin #30; $display("logic=%h wire=%h", a_logic[2], a_wire[2]); $finish; end
endmodule
"""


def _codes(diags):
    return [(d["file"], d["line"], d["code"]) for d in diags]


def test_flags_variable_array_on_named_connection():
    diags = unpacked_output_to_variable({"dut.sv": DUT, "tb.sv": TB})
    assert _codes(diags) == [("tb.sv", 6, CODE_UNPACKED_OUTPUT)]
    d = diags[0]
    assert d["severity"] == "warning"
    assert "'a_logic'" in d["message"] and "'arr'" in d["message"] and "dut" in d["message"]
    assert "wire" in d["message"]


def test_wire_array_is_not_flagged():
    tb = TB.replace("dut u1(.clk(clk), .arr(a_logic));", "")
    assert unpacked_output_to_variable({"dut.sv": DUT, "tb.sv": tb}) == []


@pytest.mark.parametrize("decl", [
    "reg   [7:0] r [0:3];",
    "logic [7:0] r [4];",
    "var logic [7:0] r [0:3];",
    "logic signed [7:0] r [0:3], other [0:1];",
])
def test_every_variable_declaration_form(decl):
    tb = f"module tb; logic clk; {decl} dut u(.clk(clk), .arr(r)); endmodule"
    assert len(unpacked_output_to_variable({"d.sv": DUT, "t.sv": tb})) == 1


def test_positional_connection():
    tb = "module tb; logic clk; logic [7:0] r [0:3];\n dut u(clk, r); endmodule"
    (d,) = unpacked_output_to_variable({"d.sv": DUT, "t.sv": tb})
    assert d["line"] == 2


def test_parameterized_instance_and_wildcard():
    dut = DUT.replace("module dut(", "module dut #(parameter W = 8) (")
    tb = "module tb; logic clk; logic [7:0] arr [0:3];\n dut #(.W(8)) u(.*); endmodule"
    assert len(unpacked_output_to_variable({"d.sv": dut, "t.sv": tb})) == 1


def test_non_ansi_child_port():
    dut = ("module dut(clk, arr);\n input clk; output [7:0] arr [0:3];\n"
           " assign arr[0] = 8'd1; endmodule")
    tb = "module tb; reg clk; reg [7:0] r [0:3]; dut u(.clk(clk), .arr(r)); endmodule"
    assert len(unpacked_output_to_variable({"d.sv": dut, "t.sv": tb})) == 1


def test_not_flagged_when_nothing_matches_the_hazard():
    packed_out = "module p(input clk, output logic [31:0] q); endmodule"
    tb = "module tb; logic clk; logic [31:0] q; logic [7:0] mem [0:3]; p u(.clk(clk), .q(q)); endmodule"
    assert unpacked_output_to_variable({"p.sv": packed_out, "t.sv": tb}) == []
    # Unpacked INPUT port fed from a variable array works in Icarus.
    in_port = "module c(input logic [7:0] arr [0:3]); endmodule"
    tb2 = "module tb; logic [7:0] r [0:3]; c u(.arr(r)); endmodule"
    assert unpacked_output_to_variable({"c.sv": in_port, "t.sv": tb2}) == []


def test_comments_are_ignored():
    tb = ("module tb; logic clk; wire [7:0] r [0:3];\n"
          "// logic [7:0] r [0:3];\n /* dut x(.arr(r)); */\n dut u(.clk(clk), .arr(r)); endmodule")
    assert unpacked_output_to_variable({"d.sv": DUT, "t.sv": tb}) == []


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="needs iverilog")
def test_run_linter_reports_it_without_failing(tmp_path):
    (tmp_path / "dut.sv").write_text(DUT)
    (tmp_path / "tb.sv").write_text(TB)
    out = run_linter(["dut.sv", "tb.sv"], cwd=str(tmp_path), engine="iverilog")
    assert out["success"] is True  # a warning, not a failure
    hits = [d for d in out["diagnostics"] if d.get("code") == CODE_UNPACKED_OUTPUT]
    assert [(d["file"], d["line"]) for d in hits] == [("tb.sv", 6)]


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="needs iverilog")
def test_the_hazard_is_real_in_this_icarus(tmp_path):
    """Pins the premise: if a future Icarus fixes this, this test says so and
    the rule can be retired."""
    (tmp_path / "t.sv").write_text(DUT + TB)
    subprocess.run(["iverilog", "-g2012", "-o", "t", "t.sv"], cwd=tmp_path, check=True)
    out = subprocess.run(["vvp", "t"], cwd=tmp_path, capture_output=True, text=True).stdout
    assert "logic=xx wire=03" in out


# --- review follow-ups: no warning that points at the wrong declaration -------

def test_a_generate_block_wire_shadowing_the_name_is_not_flagged():
    tb = """
module tb;
  logic [7:0] arr [0:3];
  generate begin : g
    wire [7:0] arr [0:3];
    dut u(.clk(1'b0), .arr(arr));
  end endgenerate
endmodule
"""
    assert unpacked_output_to_variable({"dut.sv": DUT, "tb.sv": tb}) == []


def test_ifdef_alternate_definitions_are_not_trusted():
    child = """
`ifdef PRODUCER
module child(output logic [7:0] arr [0:3]); endmodule
`else
module child(input logic [7:0] arr [0:3]); endmodule
`endif
"""
    tb = """
module tb;
  logic [7:0] a [0:3];
  child c(.arr(a));
endmodule
"""
    assert unpacked_output_to_variable({"child.sv": child, "tb.sv": tb}) == []
