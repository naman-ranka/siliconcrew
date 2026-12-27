"""The design report (src/reports/design_report.py): row selection, not-run,
in-flight, metrics — and never an overall verdict."""
import json

import pytest

from src.reports.design_report import CORE_CHECKS, design_report
from src.reports.producers import emit_generic, emit_lint
from src.reports.model import Check
from tests.support import report_seed as seed


def _rows(rep, cid):
    return [r for r in rep["checks"] if r["id"] == cid]


def _row(rep, cid, subject=None):
    rows = [r for r in _rows(rep, cid) if r["subject"] == subject]
    assert len(rows) == 1, rep["checks"]
    return rows[0]


def _lint(ws, passed, *, partial=False, minutes=0.0, monkeypatch=None):
    """One lint record finished at a chosen time."""
    import src.reports.record as record_mod

    if monkeypatch is not None:
        monkeypatch.setattr(record_mod, "now_iso", lambda: seed.iso(minutes))
    manifest_files = ["rtl/demo.v", "rtl/other.v"] if partial else ["rtl/demo.v"]
    return emit_lint(ws, seed.lint_result(passed), ["rtl/demo.v"], manifest_files)


def test_newest_design_scope_verdict_wins(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, "sim_0001", passed=True, created_at=seed.iso(0))
    seed.seed_sim(ws, "sim_0002", passed=False, created_at=seed.iso(10))
    row = _row(design_report(ws), "sim.rtl", "demo_tb")
    assert row["verdict"] == "fail" and row["run_id"] == "sim_0002"


def test_a_newer_partial_lint_does_not_hide_a_design_fail(tmp_path, monkeypatch):
    ws = str(tmp_path)
    failed = _lint(ws, False, minutes=0, monkeypatch=monkeypatch)
    newer = _lint(ws, True, partial=True, minutes=10, monkeypatch=monkeypatch)
    row = _row(design_report(ws), "lint")
    assert row["verdict"] == "fail" and row["run_id"] == failed
    # ...but it is said out loud under the row.
    assert any(n.startswith(f"{newer}:") and "partial" in n for n in row["newer"])


def test_a_newer_early_stopped_flow_does_not_hide_a_timing_pass(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(0))
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(30), finish=None,
                    meta={"max_stage": "place"},
                    auto_checks={"constraints": "pass", "signoff": "skip", "equiv": "skip",
                                 "timing": "skip"})
    row = _row(design_report(ws), "timing")
    assert row["verdict"] == "pass" and row["run_id"] == "synth_0001"
    assert any(n.startswith("synth_0002:") and "flow stopped at place" in n for n in row["newer"])


def test_a_newer_synth_verdict_none_holds_the_row_and_the_older_pass_is_history(tmp_path):
    # Review 2, finding 4 changed this test's intent: it used to pin the old
    # fallback (an older synthesis run's pass stayed "current" over the newest
    # netlist's undecidable timing). The newest synthesis run that reached the
    # check holds the row; the older pass is listed as an earlier result.
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(0))
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(30), finish=seed.CLAMPED_ONLY_FINISH)
    row = _row(design_report(ws), "timing")
    assert row["run_id"] == "synth_0002" and row["verdict"] == "none" and "clamp" in row["detail"]
    assert any(n.startswith("synth_0001: pass") for n in row["earlier"])


def test_with_no_real_verdict_the_newest_none_is_shown_with_its_reason(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.CLAMPED_ONLY_FINISH)
    row = _row(design_report(ws), "timing")
    assert row["verdict"] == "none" and "clamp" in row["detail"]


def test_a_what_if_sta_does_not_turn_the_timing_row_red(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws)
    seed.seed_sta(ws, requested_period_ns=6.0, setup=-1.0)
    rep = design_report(ws)
    assert _row(rep, "timing")["verdict"] == "pass"
    assert _row(rep, "timing")["run_id"] == "synth_0001"
    assert all(r["verdict"] != "fail" for r in rep["checks"])


def test_two_testbenches_are_two_rows(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, "sim_0001", top="alu_tb", passed=True)
    seed.seed_sim(ws, "sim_0002", top="fifo_tb", passed=False, created_at=seed.iso(5))
    rep = design_report(ws)
    assert _row(rep, "sim.rtl", "alu_tb")["verdict"] == "pass"
    assert _row(rep, "sim.rtl", "fifo_tb")["verdict"] == "fail"
    assert "sim.rtl" not in {n["id"] for n in rep["not_run"]}


def test_core_checks_never_run_are_listed_as_not_run(tmp_path):
    ws = str(tmp_path)
    rep = design_report(ws)
    assert rep["checks"] == []
    assert [n["id"] for n in rep["not_run"]] == [cid for cid, _ in CORE_CHECKS]
    seed.seed_sim(ws)
    ids = [n["id"] for n in design_report(ws)["not_run"]]
    assert "sim.rtl" not in ids and "lint" in ids and "sim.gate" in ids


def test_lint_with_no_engine_adds_no_row(tmp_path):
    ws = str(tmp_path)
    assert emit_lint(ws, {"unavailable": True, "stderr": "no engine"}, ["rtl/demo.v"]) is None
    rep = design_report(ws)
    assert rep["checks"] == [] and "lint" in {n["id"] for n in rep["not_run"]}


def test_an_errored_run_adds_no_row(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, passed=False, mode="post_synth", sim_status="compile_failed",
                  compile_command="", extra={"outcome": "netlist_missing"})
    rep = design_report(ws)
    assert rep["checks"] == [] and "sim.gate" in {n["id"] for n in rep["not_run"]}
    assert rep["records"][0]["status"] == "error"


def test_running_runs_are_in_flight_never_a_verdict(tmp_path):
    ws = str(tmp_path)
    now = seed.now_iso()
    seed.seed_synth(ws, status="running", finished_at=now, finish=None, stat=None,
                    meta={"finished_at": None, "dispatched_at": now, "updated_at": now})
    rep = design_report(ws)
    assert [r["id"] for r in rep["in_flight"]] == ["synth_0001"]
    assert rep["checks"] == [] and rep["metrics"] is None


def _all_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _all_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _all_keys(v)


@pytest.mark.parametrize("key", ["verdict", "status", "overall", "ready", "score", "passed"])
def test_there_is_no_overall_verdict(tmp_path, key):
    ws = str(tmp_path)
    seed.seed_synth(ws)
    seed.seed_sim(ws)
    rep = design_report(ws)
    # Only rows, records and spec entries carry verdicts — never the report.
    assert key not in rep
    assert key not in rep["design"]
    assert "overall" not in set(_all_keys(rep))
    assert "score" not in json.dumps(rep)


def test_metrics_come_from_the_newest_synth_run_with_a_delta(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(0),
                    stat="      100 1.23E+03 cells\nChip area for module '\\demo': 1000.000000\n")
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(10))
    m = design_report(ws)["metrics"]
    assert m["run_id"] == "synth_0002" and m["baseline_run_id"] == "synth_0001"
    area = next(x for x in m["items"] if x["id"] == "area")
    assert area["value"] == pytest.approx(1234.0)
    assert area["delta"] == pytest.approx(234.0)
    assert area["delta_pct"] == pytest.approx(23.4)
    assert area["improved"] is False   # lower is better


def test_a_retry_is_compared_with_its_parent(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(0))
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(5))
    seed.seed_synth(ws, "synth_0003", finished_at=seed.iso(10),
                    meta={"parent_run_id": "synth_0001", "mode": "pd_retry"})
    m = design_report(ws)["metrics"]
    assert m["run_id"] == "synth_0003" and m["baseline_run_id"] == "synth_0001"


def test_a_failed_run_does_not_show_stale_metrics_as_current(tmp_path):
    """The newest synthesis failed and measured nothing: the metrics block is
    the older run's, and it says so by run id — never the failure's."""
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(0))
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(10), status="failed",
                    finish=None, stat=None, meta={"current_stage": "cts"})
    rep = design_report(ws)
    assert rep["metrics"]["run_id"] == "synth_0001"
    assert rep["records"][0]["id"] == "synth_0002"
    assert rep["records"][0]["status"] == "failed"
    assert rep["records"][0]["note"] == "failed at cts"


def test_spec_row_is_the_run_target_against_the_measurement(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.VIOLATING_FINISH)
    (spec,) = design_report(ws)["spec"]
    # Achieved period comes from the report (12.5 ns), not the 10 ns target.
    assert spec["target"] == 10.0 and spec["measured"] == pytest.approx(12.5)
    assert spec["verdict"] == "fail" and spec["derived"] is False


def test_no_spec_row_without_a_measurement(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.CLAMPED_ONLY_FINISH)
    assert design_report(ws)["spec"] == []


def test_plugin_and_record_checks_render_by_their_own_ids(tmp_path):
    ws = str(tmp_path)
    emit_generic(ws, kind="formal", tool="sby_tool", plugin="sby", status="passed",
                 checks=[Check(id="sby.formal", label="Formal", subject="fifo.sby",
                               verdict="pass", detail="properties proven")])
    row = _row(design_report(ws), "sby.formal", "fifo.sby")
    assert row["verdict"] == "pass" and row["kind"] == "formal"


# --- a check of an older layout does not speak for a newer one -------------

def _gate_sim(ws, sim_id, synth_id, minutes, passed=True):
    seed.seed_sim(ws, sim_id, mode="post_synth", passed=passed, created_at=seed.iso(minutes),
                  inputs=["tb/demo_tb.v"], extra={"resolvedRunId": synth_id})


def _two_layouts(ws, **second):
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(0), inputs=["rtl/demo.v"])
    _gate_sim(ws, "sim_0001", "synth_0001", 5)
    before = _row(design_report(ws), "sim.gate", "demo_tb")
    assert (before["verdict"], before["freshness"]) == ("pass", "current")
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(30), inputs=["rtl/demo.v"], **second)


def test_a_gate_sim_of_an_older_layout_is_stale_once_a_newer_one_finishes(tmp_path):
    ws = str(tmp_path)
    _two_layouts(ws)
    row = _row(design_report(ws), "sim.gate", "demo_tb")
    assert row["verdict"] == "pass" and row["freshness"] == "stale"
    assert "synth_0001" in row["freshness_reason"] and "synth_0002" in row["freshness_reason"]


def test_a_layout_check_record_follows_the_same_rule(tmp_path):
    ws = str(tmp_path)
    _two_layouts(ws)
    for parent, state in (("synth_0001", "stale"), ("synth_0002", "current")):
        rid = seed.seed_layout_check(ws, parent, minutes=40)
        row = _row(design_report(ws), "drc")
        assert (row["run_id"], row["freshness"]) == (rid, state)


def test_the_event_log_cannot_speak_for_a_layout_check(tmp_path):
    from src.reports.model import Inputs, Result
    from src.reports.record import emit_record

    ws = str(tmp_path)
    _two_layouts(ws)
    for rid, kind in (("drc-1", "drc"), ("synth_0002.lvs_0001", "plugin")):
        emit_record(ws, Result(id=rid, kind=kind, tool="x", status="passed", parent_id="synth_0002",
                               finished_at=seed.iso(40), inputs=Inputs(files=[]),
                               checks=[Check(id=c, label=c, verdict="pass") for c in ("drc", "lvs")]))
    assert {"drc", "lvs"} <= {n["id"] for n in design_report(ws)["not_run"]}


def test_rechecking_an_older_layout_later_does_not_replace_the_newest_layouts_check(tmp_path):
    ws = str(tmp_path)
    _two_layouts(ws)
    _gate_sim(ws, "sim_0002", "synth_0002", 35, passed=False)
    _gate_sim(ws, "sim_0003", "synth_0001", 60)
    row = _row(design_report(ws), "sim.gate", "demo_tb")
    assert (row["run_id"], row["verdict"], row["freshness"]) == ("sim_0002", "fail", "current")
    assert any(e.startswith("sim_0003: pass") for e in row["earlier"])


@pytest.mark.parametrize("second", [
    {"finish": None, "meta": {"max_stage": "place"}},   # stopped before a layout
    {"finish": None, "status": "failed"},               # died before a layout
    {"top": "other_block"},                             # a layout of something else
])
def test_a_newer_run_without_a_layout_of_this_top_changes_nothing(tmp_path, second):
    ws = str(tmp_path)
    _two_layouts(ws, **second)
    assert _row(design_report(ws), "sim.gate", "demo_tb")["freshness"] == "current"


def test_a_layout_of_another_top_does_not_revive_a_superseded_check(tmp_path):
    ws = str(tmp_path)
    _two_layouts(ws)
    seed.seed_synth(ws, "synth_0003", finished_at=seed.iso(60), top="other_block", inputs=["rtl/demo.v"])
    row = _row(design_report(ws), "sim.gate", "demo_tb")
    assert row["freshness"] == "stale" and "synth_0002" in row["freshness_reason"]
