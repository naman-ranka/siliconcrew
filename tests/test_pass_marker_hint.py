"""A sim that never printed the pass marker says how to set the designer's own
(persona rounds 1 and 2: a TB printing "== ALL CHECKS PASS ==" failed with
only 'never printed "TEST PASSED"')."""
from src.reports.design_report import read_result
from tests.support import report_seed as seed


def test_missing_marker_detail_names_the_fix(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, passed=False, extra={"failure": {"type": "no_pass_marker"}})
    r = read_result(ws, "sim_0001")
    check = next(c for c in r.checks if c.id == "sim.rtl")
    assert check.verdict == "fail"
    assert check.detail.startswith('never printed "TEST PASSED"')
    assert "set passMarker in the manifest" in check.detail


def test_a_real_failure_line_is_not_buried_under_the_hint(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, passed=False)  # firstFailureLine = MISMATCH at 40ns
    check = next(c for c in read_result(ws, "sim_0001").checks if c.id == "sim.rtl")
    assert check.detail == "MISMATCH at 40ns"
