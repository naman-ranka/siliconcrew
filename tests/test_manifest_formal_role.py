"""The `formal` role (D2, dev#77 half 2 / dev#80 error 2).

A formal harness roled `rtl` poisons every compile set: iverilog refuses the
whole compile over one concurrent assertion. The derivation is filename-primary
with content as a NEGATIVE gate only — inline SVA in production RTL is normal
practice and must stay `rtl`, because dropping a real module from synthesis is
far worse than leaving a harness in.
"""
import os
import shutil
import subprocess

import pytest

from src.tools import manifest as m
from src.tools.run_simulation import run_simulation


FIFO = """
module fifo (input clk, input rst, input push, input [7:0] din, output reg [7:0] dout);
    always @(posedge clk) dout <= rst ? 8'h00 : (push ? din : dout);
endmodule
"""

# A formal harness: name says so AND it carries properties.
FIFO_PROPS = """
module fifo_props (input clk, input rst, input push, input [7:0] din, input [7:0] dout);
    assert property (@(posedge clk) rst |-> 1'b1);
    assume property (@(posedge clk) !(rst && push));
    cover property (@(posedge clk) push);
endmodule
"""

# Production RTL that happens to carry an inline concurrent assertion. THE
# critical fence: this must stay `rtl` and must still simulate.
ARBITER_WITH_INLINE_SVA = """
module arbiter (input clk, input rst, input req, output reg gnt);
    always @(posedge clk) begin
        if (rst) gnt <= 1'b0;
        else     gnt <= req;
    end
    assert property (@(posedge clk) !(rst && gnt));
endmodule
"""

ARBITER_TB = """
module arbiter_tb;
    reg clk = 0, rst = 1, req = 0;
    wire gnt;
    arbiter dut(.clk(clk), .rst(rst), .req(req), .gnt(gnt));
    always #5 clk = ~clk;
    initial begin #12 rst = 0; req = 1; #20 $display("TEST PASSED"); $finish; end
endmodule
"""


def _write(ws, rel, text):
    path = os.path.join(ws, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def test_named_and_propertied_file_is_formal(tmp_path):
    assert m.derive_role("fifo_props.sv", FIFO_PROPS) == "formal"
    assert m.derive_role("fifo_properties.sv", FIFO_PROPS) == "formal"
    assert m.derive_role("fifo_fpv.sv", FIFO_PROPS) == "formal"
    assert m.derive_role("fifo_bind_fpv.sv", FIFO_PROPS) == "formal"
    assert m.derive_role("fifo_formal.v", FIFO_PROPS) == "formal"


def test_formal_name_without_properties_stays_rtl(tmp_path):
    """Content is a negative gate: the name alone never demotes a file."""
    assert m.derive_role("fifo_props.sv", FIFO) == "rtl"


def test_inline_assertions_in_rtl_stay_rtl(tmp_path):
    """The fence. Misreading this file as formal DROPS the module from synthesis."""
    assert m.derive_role("arbiter.v", ARBITER_WITH_INLINE_SVA) == "rtl"
    assert m.derive_role("arbiter.sv", ARBITER_WITH_INLINE_SVA) == "rtl"


def test_formal_is_excluded_from_every_stage_set(tmp_path):
    ws = str(tmp_path)
    _write(ws, "fifo.v", FIFO)
    _write(ws, "fifo_props.sv", FIFO_PROPS)
    _write(ws, "fifo_tb.v", "module fifo_tb; fifo d(); initial #1 $finish; endmodule\n")

    manifest = m.read_manifest(ws, session_id="s1")
    roles = {f.path: f.role for f in manifest.files}
    assert roles["fifo_props.sv"] == "formal"

    for stage in ("lint", "simulate", "synthesize"):
        assert "fifo_props.sv" not in m.files_for_stage(manifest, stage)
    assert "fifo.v" in m.files_for_stage(manifest, "synthesize")


def test_stored_role_override_survives_reconcile(tmp_path):
    """A user who says a formal-named file is rtl keeps that (invariant 1)."""
    ws = str(tmp_path)
    _write(ws, "fifo.v", FIFO)
    _write(ws, "fifo_props.sv", FIFO_PROPS)
    m.read_manifest(ws, session_id="s1")

    m.write_manifest(ws, {"files": [{"path": "fifo_props.sv", "role": "rtl"}]})
    reread = m.read_manifest(ws, session_id="s1")
    assert {f.path: f.role for f in reread.files}["fifo_props.sv"] == "rtl"

    # ...and the reverse override is accepted now that "formal" is a real role.
    m.write_manifest(ws, {"files": [{"path": "fifo.v", "role": "formal"}]})
    assert {f.path: f.role for f in m.read_manifest(ws).files}["fifo.v"] == "formal"


def test_role_list_reaches_the_agent_from_one_source(tmp_path):
    from src.tools import wrappers

    for role in m.ROLES:
        assert role in wrappers.update_manifest.description
    assert "formal" in wrappers.update_manifest.description


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_rtl_with_inline_sva_still_simulates(tmp_path):
    """The -gsupported-assertions companion fix, end to end with the real toolchain.

    Without the flag iverilog aborts the compile: "sorry: concurrent_assertion_item
    not supported" — so the fence's own critical case couldn't be simulated.
    """
    ws = str(tmp_path)
    _write(ws, "arbiter.v", ARBITER_WITH_INLINE_SVA)
    _write(ws, "arbiter_tb.v", ARBITER_TB)

    result = run_simulation(
        verilog_files=[os.path.join(ws, "arbiter.v"), os.path.join(ws, "arbiter_tb.v")],
        top_module="arbiter_tb",
        cwd=ws,
    )
    assert "-gsupported-assertions" in result["compile_command"]
    assert result["status"] == "test_passed", result

    # Proof the flag is what did it: the same compile without it fails.
    bare = subprocess.run(
        ["iverilog", "-g2012", "-s", "arbiter_tb", "-o", os.path.join(ws, "bare.out"),
         os.path.join(ws, "arbiter.v"), os.path.join(ws, "arbiter_tb.v")],
        capture_output=True, text=True,
    )
    assert bare.returncode != 0
    assert "concurrent_assertion_item" in (bare.stderr + bare.stdout)


WRONG_ADDER = """
module adder(input [3:0] a, input [3:0] b, output [3:0] y);
    assign y = a & b;
endmodule
"""

# The self-checking style prompts/architect.py tells agents to write.
ADDER_TB_IMMEDIATE_ASSERT = """
module adder_tb;
    reg [3:0] a, b;
    wire [3:0] y;
    adder dut(.a(a), .b(b), .y(y));
    initial begin
        a = 4'd4; b = 4'd5; #1;
        assert (y == 4'd9) else $fatal(1, "MISMATCH got=%0d expected=9", y);
        $display("TEST PASSED");
        $finish;
    end
endmodule
"""


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_immediate_assertions_still_fail_a_wrong_dut(tmp_path):
    """A self-checking TB must still be able to FAIL.

    -gno-assertions (the first attempt at the concurrent-assertion problem) also
    disabled immediate `assert (expr) else $fatal(...)`: this exact wrong adder
    exited 0 and printed TEST PASSED. -gsupported-assertions skips only what
    iverilog cannot elaborate.
    """
    ws = str(tmp_path)
    _write(ws, "adder.v", WRONG_ADDER)
    _write(ws, "adder_tb.sv", ADDER_TB_IMMEDIATE_ASSERT)

    result = run_simulation(
        verilog_files=[os.path.join(ws, "adder.v"), os.path.join(ws, "adder_tb.sv")],
        top_module="adder_tb",
        cwd=ws,
    )
    assert result["status"] == "sim_failed", result
    assert result["failure_type"] == "fatal"
    assert "MISMATCH got=4" in (result["stdout_tail"] + result["stderr_tail"])


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_inline_sva_rtl_also_passes_lint(tmp_path):
    """Lint carried the same defect: RTL with an inline property hard-failed."""
    from src.tools.run_linter import run_linter

    ws = str(tmp_path)
    _write(ws, "arbiter.v", ARBITER_WITH_INLINE_SVA)

    result = run_linter([os.path.join(ws, "arbiter.v")], cwd=ws, engine="iverilog")
    assert result["success"], result
    assert "concurrent_assertion_item" not in (result["stderr"] or "")


# The three report cases below were ported from the deleted Markdown report
# (src/tools/design_report.py) to src/reports. Carried over: no fabricated
# lint pass when no lint ran; lint evidence comes from the event log, newest
# wins, and the row says when; nested RTL is part of the design. Dropped as
# Markdown-only: the per-role file table (the design report lists checks, and
# the manifest — which this file already tests — owns roles).

def test_report_is_honest_about_lint_that_never_ran(tmp_path):
    from src.reports.design_report import design_report

    ws = str(tmp_path)
    _write(ws, "fifo.v", FIFO)
    _write(ws, "fifo_props.sv", FIFO_PROPS)
    assert m.read_manifest(ws).files  # roles derived: fifo_props.sv is formal

    rep = design_report(ws)
    # The fabricated pass is gone: no lint ran, so the report cannot claim one.
    assert not [r for r in rep["checks"] if r["id"] == "lint"]
    assert "lint" in {n["id"] for n in rep["not_run"]}


def test_report_lint_row_reads_the_event_log(tmp_path, monkeypatch):
    """Lint evidence IS durable — every actor's lint leaves a record in the
    event log (src/reports/record.py)."""
    import src.reports.record as record_mod
    from src.reports.design_report import design_report
    from src.reports.producers import emit_lint

    ws = str(tmp_path)
    _write(ws, "fifo.v", FIFO)
    ok = {"success": True, "engine": "verilator", "stderr": "", "diagnostics": []}
    bad = dict(ok, success=False, diagnostics=[
        {"file": "fifo.v", "line": 2, "severity": "error", "message": "syntax error"}])

    monkeypatch.setattr(record_mod, "now_iso", lambda: "2026-03-01T12:00:00+00:00")
    first = emit_lint(ws, bad, ["fifo.v"], ["fifo.v"])
    (row,) = [r for r in design_report(ws)["checks"] if r["id"] == "lint"]
    assert row["verdict"] == "fail" and row["run_id"] == first

    monkeypatch.setattr(record_mod, "now_iso", lambda: "2026-03-01T12:05:00+00:00")
    second = emit_lint(ws, ok, ["fifo.v"], ["fifo.v"])
    (row,) = [r for r in design_report(ws)["checks"] if r["id"] == "lint"]
    # Newest wins, and the row says WHEN — the RTL may have moved since.
    assert row["verdict"] == "pass" and row["run_id"] == second
    assert row["finished_at"] == "2026-03-01T12:05:00+00:00"


def test_report_sees_nested_files(tmp_path):
    """The old root-only listdir filed a nested RTL file nowhere at all."""
    from src.reports.design_report import design_report

    ws = str(tmp_path)
    _write(ws, "rtl/alu.v", "module alu(input a, output b); assign b = a; endmodule\n")
    design = design_report(ws)["design"]
    assert design["file_count"] == 1 and design["files_changed_at"]
