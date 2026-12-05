"""The design report, ported from the deleted Markdown generator
(src/tools/design_report.py) to src/reports when reports became computed on read.

Carried over:
  * run-scoped metrics are read from the run's own reports (area, cells, wns);
  * the run's own clock (effective, as requested) is the target, never a
    spec-file clock;
  * simulation verdicts come from the isolated sim_runs: pass, fail, newest of
    several wins, and "not run" only when truly absent (X2U-2);
  * a stray PASS in a loose log is never a verdict (X2A-2: the dishonest
    direction is a false pass) — loose logs are no longer read at all.
Dropped as Markdown-only: headers, spec summary/port tables, file listings,
the saved Markdown file and its path, the legacy design_metrics.json tier
(never read now; see test_report_metric_honesty.py), "spec.md recognised".
"""
import json
import os

import pytest

from src.reports.design_report import design_report, read_result
from src.tools.spec_manager import DesignSpec, PortSpec, save_yaml_file
from tests.support import report_seed as seed


def _sim_row(rep, subject="demo_tb"):
    rows = [r for r in rep["checks"] if r["id"] == "sim.rtl" and r["subject"] == subject]
    return rows[0] if rows else None


# --- run-scoped metrics ---------------------------------------------------

POSITIVE_WNS_FINISH = (
    "tns max 0.00\nwns max 0.25\nsetup violation count 0\nhold violation count 0\n"
    "Total                  1.00e-03   1.00e-03   1.00e-09   2.00e-03 100.0%\n"
)


def test_metrics_for_a_run(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0002", finish=POSITIVE_WNS_FINISH, top="run_demo")
    r = read_result(ws, "synth_0002")
    assert r.metric("area").value == 1234.0
    assert r.metric("cells").value == 100
    assert r.metric("wns").value == 0.25
    assert design_report(ws)["metrics"]["run_id"] == "synth_0002"


def test_the_run_clock_is_preferred_over_any_spec_clock(tmp_path):
    ws = str(tmp_path)
    spec = DesignSpec(module_name="demo", description="d", clock_period_ns=20.0,
                      ports=[PortSpec(name="clk", direction="input")])
    save_yaml_file(spec, os.path.join(ws, "demo_spec.yaml"))
    seed.seed_synth(ws, meta={"requested_clock_period_ns": 6.0, "effective_clock_period_ns": 7.5,
                              "clock_period_ns": 7.5, "clock_source": "requested"},
                    auto_checks={"constraints": "pass"})
    r = read_result(ws, "synth_0001")
    assert r.inputs.params["clock_period_ns"] == 7.5
    # Where the target came from is said, as the old "Timing Target Source" row did.
    assert r.check("constraints").detail == "clock from requested"
    assert "at 7.5 ns" in r.check("timing").detail
    (row,) = design_report(ws)["spec"]
    assert row["target"] == 7.5


# --- simulation from the isolated sim_runs (X2U-2) -------------------------

def test_a_passing_isolated_run_is_a_pass(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, "sim_0001", passed=True)
    rep = design_report(ws)
    row = _sim_row(rep)
    assert row["verdict"] == "pass" and row["run_id"] == "sim_0001"
    assert "sim.rtl" not in {n["id"] for n in rep["not_run"]}


def test_a_failing_isolated_run_is_a_fail(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, "sim_0001", passed=False)
    rep = design_report(ws)
    assert _sim_row(rep)["verdict"] == "fail"
    assert "sim.rtl" not in {n["id"] for n in rep["not_run"]}


def test_the_newest_of_several_runs_wins_and_every_run_is_listed(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, "sim_0001", passed=False, created_at=seed.iso(0))
    seed.seed_sim(ws, "sim_0003", passed=True, created_at=seed.iso(60))
    rep = design_report(ws)
    row = _sim_row(rep)
    assert row["verdict"] == "pass" and row["run_id"] == "sim_0003"
    assert rep["record_count"] == 2
    assert [r["id"] for r in rep["records"]] == ["sim_0003", "sim_0001"]


def test_not_run_only_when_truly_absent(tmp_path):
    ws = str(tmp_path)
    assert "sim.rtl" in {n["id"] for n in design_report(ws)["not_run"]}


@pytest.mark.parametrize("name,text", [
    ("simulation.log", "Running test...\nAll tests PASS\n"),
    ("sim.out", "Test 1: FAIL\n"),
    ("simulation.log", "Ran 3 vectors: 0 passed, 3 failed\n"),
])
def test_loose_logs_are_never_a_verdict(tmp_path, name, text):
    """A word in a stray log is not a simulation run."""
    ws = str(tmp_path)
    seed.write(os.path.join(ws, name), text)
    rep = design_report(ws)
    assert rep["checks"] == []
    assert "sim.rtl" in {n["id"] for n in rep["not_run"]}


def test_the_report_is_json_serialisable(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws)
    seed.seed_sim(ws)
    json.dumps(design_report(ws))
