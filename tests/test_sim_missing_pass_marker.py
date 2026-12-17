"""A clean run that never prints the pass marker says so, and points at a real failure line.

Regression (CVDP rerun, 2026-12-17): 11 of 20 agents hit run_simulation reporting
``test_failed`` with ``firstFailureLine: null`` on benches whose every check printed
PASS (they print "PASS" / "ALL TESTS PASSED", not "TEST PASSED"), or with a
"failure" line that was a pass line containing the word "error"
("PASS DATA_REG write no error", "*** Test 5: Error Handling ***"). The verdict
stays test_failed (no marker, no pass); the record now says why.
"""
import shutil

import pytest

from src.tools import run_simulation as rs
from src.tools import sim_manager


@pytest.mark.parametrize("text", [
    "PASS DATA_REG write no error: 00000000\nALL TESTS PASSED\n",
    "*** Test 5: Error Handling ***\nTest 5 passed\n",
    "errors = 0\nfailures: 0\n0 mismatches\n",
    "=== error injection ===\nresult ok\n",
])
def test_pass_lines_and_headers_are_not_failure_lines(text):
    info = rs._detect_failure_info("test_failed", text, "")
    assert info["failure_type"] == "test_failed"
    assert info["first_failure_line"] is None


@pytest.mark.parametrize("text,line", [
    ("ok 1\nFAIL: expected 3 got 4\n", "FAIL: expected 3 got 4"),
    ("Mismatch at t=40: dout=0x12\n", "Mismatch at t=40: dout=0x12"),
    ("ERROR: data mismatch\nTEST FAILED\n", "ERROR: data mismatch"),
    ("check 7 failed\n", "check 7 failed"),
    # mixed summaries with a nonzero failure count stay failures (Codex review on #162)
    ("Ran 3 vectors: 0 passed, 3 failed\n", "Ran 3 vectors: 0 passed, 3 failed"),
    ("errors=0, mismatches=4\n", "errors=0, mismatches=4"),
    ("PASS: 5  FAIL: 2\n", "PASS: 5  FAIL: 2"),
])
def test_real_failure_lines_are_still_found(text, line):
    assert rs._detect_failure_info("test_failed", text, "")["first_failure_line"] == line


def test_other_statuses_unchanged():
    # compile/runtime matching is untouched by this fix
    info = rs._detect_failure_info("compile_failed", "", "tb.v:3: error: syntax error\n")
    assert info["first_failure_line"] == "tb.v:3: error: syntax error"


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="needs iverilog")
def test_clean_run_without_marker_explains_verdict(tmp_path):
    (tmp_path / "tb.v").write_text(
        "module tb; initial begin $display(\"PASS check 1\"); $display(\"ALL TESTS PASSED\"); $finish; end endmodule\n")
    run = sim_manager.run_sim_isolated(str(tmp_path), ["tb.v"], "tb")
    assert run["status"] == "failed"
    f = run["failure"]
    assert f["type"] == "test_failed"
    assert f["firstFailureLine"] is None
    assert "TEST PASSED" in f["hint"] and "no line reported a failure" in f["hint"]


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="needs iverilog")
def test_passing_run_has_no_hint(tmp_path):
    (tmp_path / "tb.v").write_text(
        "module tb; initial begin $display(\"TEST PASSED\"); $finish; end endmodule\n")
    run = sim_manager.run_sim_isolated(str(tmp_path), ["tb.v"], "tb")
    assert run["status"] == "passed" and not run.get("failure")
