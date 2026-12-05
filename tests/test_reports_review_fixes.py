"""Regression tests for the adversarial review of the report redesign (PR 145).

Each test names the finding it pins and fails on the code before its fix.
"""
import json
import os

import pytest

from src.reports.design_report import design_report, run_report
from tests.support import report_seed as seed


def _row(rep, cid, subject=None):
    rows = [r for r in rep["checks"] if r["id"] == cid and r["subject"] == subject]
    assert len(rows) == 1, rep["checks"]
    return rows[0]


# ---- finding 1: an STA of an OLDER netlist never shadows the newest run ----

def test_sta_of_an_older_synth_run_does_not_replace_a_newer_timing_fail(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass"})
    seed.seed_synth(ws, "synth_0002", inputs=["rtl/demo.v"], finish=seed.VIOLATING_FINISH,
                    finished_at=seed.iso(2),
                    auto_checks={"constraints": "pass", "timing": "fail", "signoff": "pass"},
                    meta={"clock_period_ns": 5.0, "effective_clock_period_ns": 5.0})
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=2.4, hold=0.1, stage="finish")
    row = _row(design_report(ws), "timing")
    assert row["verdict"] == "fail" and row["run_id"] == "synth_0002"
    # Said out loud under the row, never silently dropped.
    assert any(n.startswith("synth_0001.sta_0001:") and "synth_0001" in n for n in row["newer"])


def test_sta_of_the_row_holding_run_still_feeds_the_row_with_its_clock(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass"})
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=-0.3, hold=0.1, stage="finish")
    row = _row(design_report(ws), "timing")
    assert row["run_id"] == "synth_0001.sta_0001" and row["verdict"] == "fail"
    assert "at 10 ns" in row["detail"]


def test_sta_settles_timing_when_no_synth_run_ever_gave_a_real_verdict(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finish=seed.CLAMPED_ONLY_FINISH,
                    finished_at=seed.iso(1))
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=1.2, hold=0.1, stage="finish")
    row = _row(design_report(ws), "timing")
    assert row["run_id"] == "synth_0001.sta_0001" and row["verdict"] == "pass"


# ---- finding 9: an STA that fails timing is a failed run ----

def test_sta_run_status_is_failed_when_its_timing_check_fails(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1))
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=-1.25, hold=-0.2)
    assert run_report(ws, "synth_0001.sta_0001")["result"]["status"] == "failed"
    seed.seed_sta(ws, "synth_0001", "sta_0002", setup=1.0, hold=0.2)
    assert run_report(ws, "synth_0001.sta_0002")["result"]["status"] == "passed"
