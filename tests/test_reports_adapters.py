"""Adapters (src/reports/adapters.py): synthesis, simulation and STA run
directories read as ``Result`` records, through the same reconciling readers
the Runs pane uses."""
import os

import pytest

from src.reports.design_report import read_result, run_report
from tests.support import report_seed as seed


def _check(result, cid, subject=None):
    c = result.check(cid, subject)
    assert c is not None, [x.id for x in result.checks]
    return c


# ----------------------------------------------------------------- synthesis --

def test_synth_auto_checks_become_checks(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, auto_checks={"constraints": "pass", "signoff": "pass", "equiv": "fail"},
                    meta={"clock_source": "spec"})
    r = read_result(ws, "synth_0001")
    assert r.kind == "synth" and r.status == "passed" and r.tool == "start_synthesis"
    assert _check(r, "constraints").verdict == "pass"
    assert _check(r, "constraints").detail == "clock from spec"
    assert _check(r, "signoff").verdict == "pass"
    assert _check(r, "timing").verdict == "pass"       # filled read-side from 6_finish.rpt
    assert "+2.500 ns" in _check(r, "timing").detail
    assert all(c.scope == "design" for c in r.checks)


def test_a_failed_check_never_borrows_the_pass_wording(tmp_path):
    """Pre-fix, a failing equivalence check read "netlist equivalent to RTL"."""
    ws = str(tmp_path)
    seed.seed_synth(ws, auto_checks={"constraints": "pass", "signoff": "pass", "equiv": "fail"},
                    meta={"check_notes": "equivalence: 2 unmatched outputs"})
    eq = _check(read_result(ws, "synth_0001"), "equiv")
    assert eq.verdict == "fail"
    assert "equivalent" not in eq.detail
    assert eq.detail == "equivalence: 2 unmatched outputs"


def test_a_hold_failure_says_hold(tmp_path):
    """Pre-fix, a timing FAIL caused by hold violations showed only the
    (positive) setup slack — a red row whose text read as met."""
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.HOLD_ONLY_FINISH)
    t = _check(read_result(ws, "synth_0001"), "timing")
    assert t.verdict == "fail"
    assert "3 hold violations" in t.detail


def test_skipped_checks_are_verdict_none_with_a_reason(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, auto_checks={"constraints": "skip", "signoff": "skip", "equiv": "skip"})
    r = read_result(ws, "synth_0001")
    for cid in ("constraints", "signoff", "equiv"):
        c = _check(r, cid)
        assert c.verdict == "none", cid
        assert c.detail, f"{cid}: a 'none' always carries its reason"


def test_clamped_wns_gives_no_timing_verdict_and_says_why(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.CLAMPED_ONLY_FINISH)
    r = read_result(ws, "synth_0001")
    t = _check(r, "timing")
    assert t.verdict == "none"
    assert "clamp" in t.detail
    # The clamped number is kept, labelled for what it is; no fmax is invented.
    assert r.metric("worst_slack") is None and r.metric("fmax") is None
    wns = r.metric("wns")
    assert wns is not None and wns.value == 0.0 and "clamped" in (wns.qualifier or "")


def test_negative_slack_is_a_fail(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.VIOLATING_FINISH)
    r = read_result(ws, "synth_0001")
    assert _check(r, "timing").verdict == "fail"
    assert r.metric("worst_slack").value == pytest.approx(-2.5)


def test_metric_qualifiers_carry_the_corner_and_the_source(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, platform="asap7")
    r = read_result(ws, "synth_0001")
    # asap7's default ORFS corner is best-case: an unlabelled figure would be
    # its own overstatement.
    for mid in ("worst_slack", "fmax", "min_period"):
        assert "best-case" in (r.metric(mid).qualifier or ""), mid
    # Provenance is part of the number: area and cells come from yosys stat.
    assert r.metric("area").source == "synth_stat.txt"
    assert r.metric("cells").source == "synth_stat.txt"
    assert r.metric("fmax").source == "6_finish.rpt"


def test_max_stage_short_of_finish_is_partial_scope(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=None, meta={"max_stage": "place"},
                    auto_checks={"constraints": "pass", "signoff": "skip", "equiv": "skip",
                                 "timing": "skip"})
    r = read_result(ws, "synth_0001")
    assert _check(r, "constraints").scope == "design"   # resolved before any stage
    for cid in ("timing", "signoff", "equiv"):
        c = _check(r, cid)
        assert c.scope == "partial" and c.verdict == "none"
        assert "flow stopped at place" in c.detail


def test_a_running_synth_run_has_no_checks_and_no_metrics(tmp_path):
    ws = str(tmp_path)
    now = seed.now_iso()
    seed.seed_synth(ws, status="running", finished_at=now, finish=None, stat=None,
                    meta={"finished_at": None, "dispatched_at": now, "updated_at": now})
    r = read_result(ws, "synth_0001")
    assert r.status == "running"
    assert r.checks == [] and r.metrics == []


def test_a_failed_run_names_where_it_failed(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, status="failed", finish=None, stat=None, meta={"current_stage": "cts"})
    r = read_result(ws, "synth_0001")
    assert r.status == "failed"
    assert r.note == "failed at cts"
    assert r.metrics == []   # nothing measured, nothing shown


# --------------------------------------------------------------- simulation --

def test_rtl_and_gate_sims_have_distinct_check_ids(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, "sim_0001", mode="rtl")
    seed.seed_sim(ws, "sim_0002", mode="post_synth", created_at=seed.iso(5),
                  extra={"resolvedRunId": "synth_0001"})
    rtl = read_result(ws, "sim_0001")
    gate = read_result(ws, "sim_0002")
    assert [c.id for c in rtl.checks] == ["sim.rtl"]
    assert [c.id for c in gate.checks] == ["sim.gate"]
    assert rtl.checks[0].subject == "demo_tb"
    assert rtl.parent_id is None
    assert gate.parent_id == "synth_0001"   # the netlist's run
    assert rtl.tool == "run_simulation"


def test_a_failing_sim_is_a_fail_with_its_first_failure(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, passed=False)
    r = read_result(ws, "sim_0001")
    assert r.status == "failed"
    c = r.checks[0]
    assert c.verdict == "fail" and "MISMATCH" in c.detail
    assert r.findings.items and "MISMATCH" in r.findings.items[0].message


def test_a_real_compile_failure_is_a_verdict(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, passed=False, sim_status="compile_failed", compile_command="iverilog -o x a.v")
    r = read_result(ws, "sim_0001")
    assert r.status == "failed"
    assert r.checks[0].verdict == "fail" and r.checks[0].detail == "did not compile"


@pytest.mark.parametrize("outcome", ["netlist_missing", "stdcell_cache_missing", "compile_failed"])
def test_resolution_failure_has_no_verdict_and_status_error(tmp_path, outcome):
    """No netlist, no stdcell models: the toolchain never ran, so nothing was
    said about the design. Stored as simStatus compile_failed, no command."""
    ws = str(tmp_path)
    seed.seed_sim(ws, passed=False, mode="post_synth", sim_status="compile_failed",
                  compile_command="", extra={"outcome": outcome,
                                             "failure": {"type": outcome, "firstFailureLine": "no netlist"}})
    r = read_result(ws, "sim_0001")
    assert r.status == "error"
    assert r.checks == []
    assert r.note == "no netlist"


def test_a_test_failure_is_a_verdict_even_without_a_recorded_command(tmp_path):
    """test_failed means the simulator ran the testbench."""
    ws = str(tmp_path)
    seed.seed_sim(ws, passed=False, compile_command="")
    r = read_result(ws, "sim_0001")
    assert r.status == "failed" and r.checks[0].verdict == "fail"


def test_x_blind_pass_is_disclosed(tmp_path):
    ws = str(tmp_path)
    seed.seed_sim(ws, extra={"warnings": ["x-blind-pass"]})
    c = read_result(ws, "sim_0001").checks[0]
    assert c.verdict == "pass" and "x/z" in c.detail


# ---------------------------------------------------------------------- STA --

def test_sta_id_is_qualified_by_its_synth_run(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001")
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(10))
    seed.seed_sta(ws, "synth_0001", "sta_0001")
    seed.seed_sta(ws, "synth_0002", "sta_0001", setup=-0.3)
    a = read_result(ws, "synth_0001.sta_0001")
    b = read_result(ws, "synth_0002.sta_0001")
    assert a.kind == "sta" and a.parent_id == "synth_0001"
    assert b.parent_id == "synth_0002"
    assert a.check("timing").verdict == "pass"
    assert b.check("timing").verdict == "fail"
    assert a.check("timing").scope == "design"
    # The synth run report links its STA records.
    arts = run_report(ws, "synth_0001")["result"]["artifacts"]
    assert {"role": "run", "label": "sta_0001", "path": "synth_0001.sta_0001"} in arts


def test_what_if_sta_is_partial_scope(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws)
    seed.seed_sta(ws, requested_period_ns=6.0, setup=-1.0)
    c = read_result(ws, "synth_0001.sta_0001").check("timing")
    assert c.scope == "partial" and c.verdict == "fail"
    assert c.subject == "what-if 6 ns"


def test_pre_route_sta_is_partial_scope(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws)
    seed.seed_sta(ws, stage="synth")
    assert read_result(ws, "synth_0001.sta_0001").check("timing").scope == "partial"


def test_hold_violation_fails_sta(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws)
    seed.seed_sta(ws, setup=0.5, hold=-0.05)
    c = read_result(ws, "synth_0001.sta_0001").check("timing")
    assert c.verdict == "fail" and "hold -0.050 ns" in c.detail


def test_every_fixture_run_reads_to_a_valid_result(tmp_path):
    """The checked-in run fixtures adapt without raising (on a copy: reads
    reconcile, and the fixtures are checked in)."""
    import shutil

    from src.reports.design_report import collect_results

    root = os.path.join(os.path.dirname(__file__), "fixtures")
    seen = 0
    for name in ("retry_pd_workspace", "cts_workspace", "congestion_workspace",
                 "route_drc_workspace", "stage_status_workspace", "stage_report_workspace"):
        src = os.path.join(root, name)
        if os.path.isdir(src):
            ws = shutil.copytree(src, str(tmp_path / name))
            seen += len(collect_results(ws))
    assert seen >= 1
