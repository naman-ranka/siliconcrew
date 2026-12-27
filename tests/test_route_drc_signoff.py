"""Signoff reads the router's own DRC report, whatever ORFS's exit code was.

ORFS exits 0 with violations left after the last routing iteration: they are
listed in 5_route_drc.rpt and the flow still writes a GDS.
"""
import json
import os

import pytest

from src.reports.design_report import design_report
from src.tools import synthesis_manager as sm
from tests.support import report_seed as seed

DIRTY = ("violation type: Short\n  srcs: net:a net:b\n  bbox = (1, 1) - (2, 2) on Layer met2\n"
         "violation type: Metal Spacing\n  srcs: net:c net:d\n  bbox = (3, 3) - (4, 4) on Layer met1\n")
PASS = {"constraints": "pass", "signoff": "pass", "equiv": "skip", "timing": "pass"}


def _run(ws, drc, **kw):
    run_dir = seed.seed_synth(ws, **{"auto_checks": PASS, **kw})
    seed.write(os.path.join(run_dir, "orfs_results", "sky130hd", "demo", "base", "6_final.v"),
               "module demo; endmodule\n")
    if drc is not None:
        seed.write(os.path.join(run_dir, "orfs_reports", "sky130hd", "demo", "base",
                                "5_route_drc.rpt"), drc)
    return run_dir


def _signoff_row(ws):
    return next(r for r in design_report(ws)["checks"] if r["id"] == "signoff")


@pytest.mark.parametrize("exit_ok", [True, False])
def test_leftover_route_violations_fail_signoff(tmp_path, exit_ok):
    run_dir = _run(str(tmp_path), DIRTY)
    seed.write(os.path.join(run_dir, "orfs_results", "sky130hd", "demo", "base", "6_final.gds"), "g")
    out = sm._signoff_guardrail(run_dir, "demo", {"success": exit_ok})
    assert out["status"] == "fail"
    assert "2 violations" in out["note"] and "5_route_drc.rpt" in out["note"]


def test_a_clean_or_absent_report_does_not_fail_signoff(tmp_path):
    for i, drc in enumerate(("", None)):
        run_dir = _run(str(tmp_path / str(i)), drc)
        assert sm._signoff_guardrail(run_dir, "demo", {"success": True})["status"] == "pass"


def test_a_stored_pass_is_corrected_on_read_without_rewriting_the_run(tmp_path):
    ws = str(tmp_path)
    run_dir = _run(ws, DIRTY)
    row = _signoff_row(ws)
    assert row["verdict"] == "fail" and "2 violations" in row["detail"]
    with open(os.path.join(run_dir, "run_meta.json")) as f:
        assert json.load(f)["auto_checks"]["signoff"] == "pass"


def test_the_row_says_clean_only_when_the_report_was_read(tmp_path):
    clean, absent = str(tmp_path / "a"), str(tmp_path / "b")
    _run(clean, "")
    _run(absent, None)
    assert _signoff_row(clean)["detail"].endswith("route DRC clean")
    assert "clean" not in _signoff_row(absent)["detail"]


def test_a_signoff_failure_for_another_reason_keeps_its_own_note(tmp_path):
    ws = str(tmp_path)
    _run(ws, "", status="failed", auto_checks={**PASS, "signoff": "fail"},
         meta={"check_notes": "Fatal pattern detected in synthesis logs"})
    assert _signoff_row(ws)["detail"] == "Fatal pattern detected in synthesis logs"
