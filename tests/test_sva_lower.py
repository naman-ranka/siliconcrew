"""SVA lowering for open Yosys (src/tools/sva_lower.py, wired into run_sby).

Open Yosys rejects every clocked concurrent assertion — `assert property
(@(posedge clk) a |-> b);` is a syntax error at '@' (measured on 0.71) — and
that was most of the formal friction in the CVDP runs. These tests pin:

  * the rewrite itself (pure): shapes, line numbers kept, notes for what is
    NOT lowered, the agent's files untouched by run_sby;
  * that Yosys reads the result (requires_eda);
  * that the rewrite means what the SVA meant: SymbiYosys PROVES the true
    properties and finds a counterexample for the false ones, on a design
    whose behaviour is known exactly (requires_eda).
"""
import os
import re
import shutil
import subprocess

import pytest

from src.plugins import plugin_module
from src.tools.sva_lower import lower_sva, needs_lowering

rsby = plugin_module("sby", "engine")   # the sby plugin's engine (was src/tools/run_sby.py)


def _mod(body: str) -> str:
    return (
        "module top(input clk, input rst, input req);\n"
        "  wire ack;\n"
        "  hs u(.clk(clk), .rst(rst), .req(req), .ack(ack));\n"
        f"  {body}\n"
        "endmodule\n"
    )


HS = (
    "module hs(input clk, input rst, input req, output reg ack);\n"
    "  initial ack = 0;\n"
    "  always @(posedge clk) ack <= rst ? 1'b0 : req;\n"
    "endmodule\n"
)


# ---------------------------------------------------------------------------
# pure
# ---------------------------------------------------------------------------

def test_overlapping_implication_becomes_a_guarded_immediate_assert():
    out = lower_sva(_mod("assert property (@(posedge clk) req |-> ack);"))
    assert out.changed
    assert "always @(posedge clk) begin if ((req)) assert (ack); end" in out.text
    assert "property" not in out.text.split("*/", 1)[1]


def test_non_overlapping_implication_shifts_the_antecedent_and_guards_the_window():
    out = lower_sva(_mod("assert property (@(posedge clk) disable iff (rst) req |=> ack);"))
    t = out.text
    assert "_sc_sva_cycles_posedge_clk >= 1" in t
    assert "!(rst)" in t and "!$past((rst), 1)" in t
    assert "$past((req), 1)" in t
    assert "reg [7:0] _sc_sva_cycles_posedge_clk = 8'd0;" in t


def test_sequences_and_consequent_delays():
    out = lower_sva(_mod("assert property (@(posedge clk) req ##1 req |-> ##2 ack ##1 ack);"))
    t = out.text
    # consequent elements at +2 and +3 after the antecedent's end (offset 1)
    assert "if (_sc_sva_cycles_posedge_clk >= 3 && $past((req), 3) && $past((req), 2)) assert (ack);" in t
    assert "if (_sc_sva_cycles_posedge_clk >= 4 && $past((req), 4) && $past((req), 3)) assert (ack);" in t


def test_sampled_functions_are_spelled_out_inside_past():
    out = lower_sva(_mod("assert property (@(posedge clk) $rose(req) |=> ack);"))
    assert "$rose" not in out.text
    assert "((req) & 1'b1) != 1'b0) && ((($past(req)) & 1'b1) == 1'b0)" in out.text


def test_default_clocking_named_property_label_and_action_block():
    src = _mod(
        "default clocking @(posedge clk); endclocking\n"
        "  default disable iff (rst);\n"
        "  property p_ack; req |=> ack; endproperty\n"
        "  a_ack: assert property (p_ack) else $error(\"no ack\");"
    )
    out = lower_sva(src)
    t = out.text
    assert "endclocking" not in t and "endproperty" not in t and "$error" not in t
    assert "/* sc-sva a_ack line 7 */" in t
    assert "!(rst)" in t


def test_procedural_form_takes_the_always_clock():
    out = lower_sva(_mod("always @(posedge clk) assert property (req |-> ack);"))
    assert out.text.count("always @(posedge clk)") == 1
    assert "assert (ack)" in out.text


def test_cover_of_a_sequence():
    out = lower_sva(_mod("cover property (@(posedge clk) req ##1 !req);"))
    assert "cover ($past((req), 1) && (!req));" in out.text


def test_immediate_assert_else_is_dropped_but_kept_otherwise():
    src = _mod("always @(posedge clk) assert (req || !ack) else $error(\"x\");")
    out = lower_sva(src)
    assert "$error" not in out.text
    assert "assert (req || !ack)" in out.text


@pytest.mark.parametrize("body, what", [
    ("assert property (@(posedge clk) req |-> ##[1:3] ack);", "ranged delay"),
    ("assert property (@(posedge clk) req[*2] |-> ack);", "repetition"),
    ("assert property (@(posedge clk) req |-> s_eventually ack);", "eventually"),
    ("assert property (@(posedge clk) req |-> ack until rst);", "until"),
    ("assert property (@(posedge clk) req |-> (ack throughout rst));", "throughout"),
])
def test_unsupported_constructs_are_left_alone_and_named(body, what):
    out = lower_sva(_mod(body), "f.sv")
    assert body in out.text
    assert len(out.notes) == 1
    assert what in out.notes[0] and "f.sv:4" in out.notes[0]


def test_line_numbers_are_preserved():
    src = _mod(
        "assert property (@(posedge clk)\n"
        "      disable iff (rst)\n"
        "      req |=> ack);\n"
        "  // a comment mentioning assert property (@(posedge clk) x |-> y);\n"
        "  wire later_line;"
    )
    out = lower_sva(src)
    assert out.text.count("\n") == src.count("\n")
    assert out.text.splitlines()[7].strip() == "wire later_line;"
    # the comment is not rewritten
    assert "// a comment mentioning assert property" in out.text


def test_long_windows_get_a_counter_wide_enough_to_reach_them():
    # An 8-bit counter saturates at 255: a ##300 check behind it never fires
    # and the property would be proven vacuously.
    out = lower_sva(_mod("assert property (@(posedge clk) req |-> ##300 ack);"))
    assert "reg [8:0] _sc_sva_cycles_posedge_clk = 9'd0;" in out.text
    assert "_sc_sva_cycles_posedge_clk >= 300" in out.text
    assert "!= {9{1'b1}}" in out.text


def test_string_literals_survive_into_the_emitted_expression():
    out = lower_sva(_mod('assert property (@(posedge clk) req |-> (8\'d0 != "a|->b and"));'))
    assert out.changed and not out.notes
    assert '"a|->b and"' in out.text
    assert "_sc_sva_str_" not in out.text


def test_named_property_under_an_outer_clock_and_disable_is_inlined():
    src = _mod("property p_ack; req |=> ack; endproperty\n"
               "  assert property (@(posedge clk) disable iff (rst) p_ack);")
    out = lower_sva(src)
    assert not out.notes
    assert "endproperty" not in out.text
    assert "$past((req), 1)" in out.text and "!(rst)" in out.text


def test_a_property_whose_use_cannot_be_lowered_keeps_its_declaration():
    src = _mod("property p_bad; req |-> ##[1:2] ack; endproperty\n"
               "  assert property (@(posedge clk) p_bad);")
    out = lower_sva(src)
    assert "endproperty" in out.text and "ranged delay" in out.notes[0]


def test_else_begin_end_action_blocks_are_dropped_whole():
    out = lower_sva(_mod('assert property (@(posedge clk) req |=> ack) else begin $error("x"); end'))
    body = out.text.split("*/", 1)[1]
    assert "$error" not in body and body.count(" end") == body.count("begin ")
    imm = lower_sva(_mod('always @(posedge clk) assert (req || !ack) else begin $error("x"); end'))
    assert "$error" not in imm.text
    assert re.search(r"assert \(req \|\| !ack\)\s*;", imm.text)


def test_non_literal_delays_are_named_not_mangled():
    out = lower_sva(_mod("assert property (@(posedge clk) req |-> ##DLY ack);"), "f.sv")
    assert "##DLY" in out.text
    assert "not a literal number" in out.notes[0]


def test_assertion_inside_a_clocked_block_is_lowered_in_place():
    src = _mod("default clocking @(posedge clk); endclocking\n"
               "  always @(posedge clk) begin\n    assert property (req |=> ack);\n  end")
    out = lower_sva(src)
    # the counter goes in front of the always, the checks stay inside it
    assert out.text.count("always @(posedge clk) begin") == 1
    assert "begin if (_sc_sva_cycles_posedge_clk >= 1" in out.text
    assert out.text.count("\n") == src.count("\n")


def test_plain_immediate_assertions_need_no_lowering():
    assert not needs_lowering("module m(input clk, a); always @(posedge clk) assert (a); endmodule")
    assert needs_lowering(_mod("assert property (@(posedge clk) req |-> ack);"))


def test_run_sby_points_files_at_a_lowered_copy_and_leaves_the_original(tmp_path, monkeypatch):
    ws = tmp_path
    (ws / "hs.sv").write_text(HS)
    original = _mod("assert property (@(posedge clk) disable iff (rst) req |=> ack);")
    (ws / "top.sv").write_text(original)
    (ws / "p.sby").write_text(
        "[options]\nmode prove\n[engines]\nsmtbmc z3\n[script]\n"
        "read -formal hs.sv top.sv\nprep -top top\n[files]\nhs.sv\ntop.sv\n"
    )
    seen = {}

    class Eng:
        mode = "native"

        def run(self, **kw):
            norm = [f for f in os.listdir(ws) if f.startswith("_sc_sby_")][0]
            seen["sby"] = (ws / norm).read_text()
            lowered_line = [ln for ln in seen["sby"].splitlines() if ln.startswith("_sc_sva_")][0]
            seen["lowered"] = (ws / lowered_line).read_text()
            return {"success": True, "stdout": "DONE (PASS, rc=0)", "stderr": ""}

    monkeypatch.setattr(rsby, "get_tool_engine", lambda: Eng())
    res = rsby.run_sby(str(ws / "p.sby"), cwd=str(ws))

    assert res["status"] == "PASS"
    assert "_sc_sva_" in seen["sby"] and "\nhs.sv\n" in seen["sby"]
    assert "/* sc-sva line 4 */" in seen["lowered"]
    assert (ws / "top.sv").read_text() == original
    assert not [p for p in os.listdir(ws) if p.startswith("_sc_sva_")], "scratch dir cleaned up"
    assert any("rewritten for open Yosys" in n for n in res["notes"])


# ---------------------------------------------------------------------------
# real tools
# ---------------------------------------------------------------------------

def _bin(*names):
    return next((shutil.which(n) for n in names if shutil.which(n)), None)


YOSYS = _bin("yosys", "yowasp-yosys")
SBY = _bin("sby", "yowasp-sby")


@pytest.mark.requires_eda
@pytest.mark.skipif(YOSYS is None, reason="needs yosys")
@pytest.mark.parametrize("body", [
    "assert property (@(posedge clk) req |-> ack);",
    "assert property (@(posedge clk) disable iff (rst) req ##1 req |=> $stable(ack));",
    "assume property (@(posedge clk) $fell(req) |-> ##1 !req);",
    "cover property (@(posedge clk) req ##2 !req);",
    "default clocking @(posedge clk); endclocking\n property p; req |=> ack; endproperty\n"
    "  assert property (p) else $error(\"x\");",
    "assert property (@(posedge clk) req |=> ack) else begin $error(\"x\"); end",
    "property p; req |=> ack; endproperty\n  assert property (@(posedge clk) disable iff (rst) p);",
    "default clocking @(posedge clk); endclocking\n"
    "  always @(posedge clk) begin\n    assert property (req |=> ack);\n  end",
    "assert property (@(posedge clk) req |-> ##300 (ack || !ack));",
])
def test_yosys_reads_the_lowered_text(tmp_path, body):
    (tmp_path / "hs.sv").write_text(HS)
    src = _mod(body)
    (tmp_path / "top.sv").write_text(src)
    raw = subprocess.run([YOSYS, "-q", "-p", "read -formal hs.sv top.sv; prep -top top"],
                         cwd=tmp_path, capture_output=True, text=True)
    assert raw.returncode != 0, "precondition: open Yosys rejects the original"
    (tmp_path / "top.sv").write_text(lower_sva(src).text)
    p = subprocess.run([YOSYS, "-q", "-p", "read -formal hs.sv top.sv; prep -top top"],
                       cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr + p.stdout


@pytest.mark.requires_eda
@pytest.mark.slow
@pytest.mark.skipif(SBY is None or shutil.which("z3") is None, reason="needs sby and z3")
@pytest.mark.parametrize("body, expected", [
    ("assert property (@(posedge clk) disable iff (rst) req |=> ack);", "PASS"),
    ("assert property (@(posedge clk) req |=> ack);", "FAIL"),            # reset breaks it
    ("assert property (@(posedge clk) disable iff (rst) req |-> ack);", "FAIL"),
    ("assert property (@(posedge clk) disable iff (rst) req ##1 req |-> ack ##1 ack);", "PASS"),
    ("assert property (@(posedge clk) disable iff (rst) $rose(req) |=> $rose(ack));", "PASS"),
    ("assert property (@(posedge clk) disable iff (rst) req |-> ##2 ack);", "FAIL"),
    ("default clocking @(posedge clk); endclocking\n default disable iff (rst);\n"
     "  property p_ack; req |=> ack; endproperty\n"
     "  a_ack: assert property (p_ack) else $error(\"no ack\");", "PASS"),
    ("property p_ack; req |=> ack; endproperty\n"
     "  assert property (@(posedge clk) disable iff (rst) p_ack);", "PASS"),
    ("default clocking @(posedge clk); endclocking\n"
     "  always @(posedge clk) begin\n    assert property (disable iff (rst) req |=> ack);\n  end",
     "PASS"),
])
def test_the_rewrite_means_what_the_sva_meant(tmp_path, body, expected):
    """ack is req delayed one cycle and cleared by rst — every verdict is known."""
    (tmp_path / "hs.sv").write_text(HS)
    (tmp_path / "top.sv").write_text(lower_sva(_mod(body)).text)
    (tmp_path / "p.sby").write_text(
        "[options]\nmode prove\ndepth 8\n[engines]\nsmtbmc z3\n[script]\n"
        "read -formal hs.sv top.sv\nprep -top top\n[files]\nhs.sv\ntop.sv\n"
    )
    out = subprocess.run([SBY, "-f", "p.sby"], cwd=tmp_path, capture_output=True, text=True,
                         timeout=300).stdout
    got = "PASS" if "DONE (PASS" in out else "FAIL" if "DONE (FAIL" in out else "ERROR"
    assert got == expected, out[-1500:]
