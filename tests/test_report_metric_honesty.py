"""Wave C (dev#80 error 3, C4-C7): metric honesty, ported to the report record.

Carried over from the Markdown report (src/tools/design_report.py, deleted by
the report redesign) onto src/reports:
  * the timing verdict reads the REAL worst slack, never ORFS's clamped wns;
  * the achieved frequency/period is measured, never the clock target echoed
    back as an achievement; corner labels travel with the timing numbers;
  * a hand-saved ``design_metrics.json`` never outranks (or even appears next
    to) numbers parsed from the run's own reports, and nothing fills a gap the
    parse could not measure;
  * a number's provenance is part of the number (``Metric.source``).
Dropped as Markdown-only: table cell wording, the "Saved metrics disagree"
disclosure (the saved-file tier no longer exists, so there is nothing to
disagree with).
"""
import importlib
import json
import os

import pytest

from src.reports.design_report import design_report, read_result
from src.tools import synthesis_manager as sm
from tests.support import report_seed as seed


def _seed(ws, finish, platform="sky130hd", **kw):
    seed.seed_synth(ws, finish=finish, platform=platform, **kw)
    return read_result(ws, "synth_0001")


def test_timing_check_reads_the_real_slack(tmp_path):
    r = _seed(str(tmp_path), seed.VIOLATING_FINISH)
    # Pre-fix: the clamped 0.000 rendered "Met" for a design 2.5 ns short.
    assert r.check("timing").verdict == "fail"
    assert r.metric("worst_slack").value == pytest.approx(-2.5)
    assert r.metric("wns") is None   # the clamped 0.00 is not shown as the slack
    # Achieved frequency is measured (12.5 ns period), not 1000/target.
    assert r.metric("fmax").value == pytest.approx(80.0)
    assert r.metric("min_period").value == pytest.approx(12.5)


def test_met_path_states_the_achieved_frequency_not_the_target(tmp_path):
    ws = str(tmp_path)
    r = _seed(ws, seed.MET_FINISH, platform="asap7")
    assert r.check("timing").verdict == "pass"
    # The lie: 1000/target_period = 100.0 MHz, printed as an achievement.
    assert r.metric("fmax").value == pytest.approx(133.33)
    assert all(m.value != pytest.approx(100.0) for m in r.metrics if m.unit == "MHz")
    # asap7's default ORFS corner is best-case: an unlabelled figure would be
    # its own overstatement.
    assert r.metric("fmax").qualifier == "BC/FF (best-case)"
    assert "BC/FF (best-case)" in r.check("timing").detail
    (spec,) = design_report(ws)["spec"]
    assert spec["target"] == 10.0 and spec["measured"] != 10.0
    assert spec["qualifier"] == "BC/FF (best-case)"


def test_typical_corner_is_labelled_too(tmp_path):
    r = _seed(str(tmp_path), seed.MET_FINISH)
    assert r.metric("worst_slack").value == pytest.approx(2.5)
    assert r.metric("fmax").value == pytest.approx(133.33)
    assert r.metric("worst_slack").qualifier == "TT (typical)"


def test_the_dead_ppa_parsers_are_gone():
    """C4/C5: two more WNS parsers with crude regexes."""
    with pytest.raises(ImportError):
        importlib.import_module("src.tools.get_ppa")
    assert not hasattr(sm, "_extract_summary_metrics")
    # And the Markdown report generator with its own metric tiers is gone.
    with pytest.raises(ImportError):
        importlib.import_module("src.tools.design_report")


def _save_metrics_file(ws, payload, run_id="synth_0001"):
    seed.write(os.path.join(ws, "synth_runs", run_id, "design_metrics.json"), json.dumps(payload))


def test_hand_saved_metrics_never_outrank_parsed_ones(tmp_path):
    """Pre-fix (P0): a saved 999.0 / 42 / -7.5 was returned verbatim."""
    ws = str(tmp_path)
    seed.seed_synth(ws)
    _save_metrics_file(ws, {"area_um2": 999.0, "cell_count": 42, "worst_slack_ns": -7.5})
    r = read_result(ws, "synth_0001")
    assert r.metric("area").value == pytest.approx(1234.0)
    assert r.metric("cells").value == 100
    assert r.metric("worst_slack").value == pytest.approx(2.5)
    assert "999" not in json.dumps(design_report(ws))


def test_a_gap_the_parse_cannot_measure_stays_a_gap(tmp_path):
    """No synth_stat.txt: nothing measured area or cells, so the record has
    no area or cells — a hand-typed number does not fill the hole."""
    ws = str(tmp_path)
    seed.seed_synth(ws, stat=None)
    _save_metrics_file(ws, {"area_um2": 999.0, "cell_count": 42})
    r = read_result(ws, "synth_0001")
    assert r.metric("area") is None and r.metric("cells") is None
    assert r.metric("worst_slack").value == pytest.approx(2.5)   # parsed fields untouched


def test_a_saved_file_with_no_run_reports_nothing(tmp_path):
    """A legacy workspace holding only design_metrics.json has no measured
    metrics at all — and the report says none rather than crediting saved data."""
    ws = str(tmp_path)
    seed.write(os.path.join(ws, "design_metrics.json"), json.dumps({"area_um2": 999.0}))
    rep = design_report(ws)
    assert rep["metrics"] is None and rep["spec"] == []
    assert "999" not in json.dumps(rep)


def test_a_run_whose_reports_are_gone_shows_no_invented_numbers(tmp_path):
    ws = str(tmp_path)
    run_dir = seed.seed_synth(ws)
    import shutil

    shutil.rmtree(os.path.join(run_dir, "orfs_reports"))
    _save_metrics_file(ws, {"area_um2": 999.0, "cell_count": 42})
    r = read_result(ws, "synth_0001")
    assert r.metrics == []
    assert r.check("timing").verdict == "none"


def test_every_metric_names_its_source(tmp_path):
    """P2 (dev#91 F1): a number's provenance is part of the number."""
    r = _seed(str(tmp_path), seed.MET_FINISH)
    assert r.metrics and all(m.source for m in r.metrics)
    assert {m.id: m.source for m in r.metrics if m.id in ("area", "cells")} == {
        "area": "synth_stat.txt", "cells": "synth_stat.txt"}
    assert r.metric("power").source == "6_finish.rpt"
