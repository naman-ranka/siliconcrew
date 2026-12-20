"""get_synthesis_metrics reports routed area separately from the synth estimate."""
import json
import os

from src.tools import synthesis_manager as sm


def _make_run(tmp_path, report=None):
    run = tmp_path / "synth_runs" / "synth_0001"
    rep = run / "orfs_reports" / "asap7" / "top" / "base"
    rep.mkdir(parents=True)
    (rep / "synth_stat.txt").write_text(
        "Chip area for module '\\top': 1426.17\n   13173 cells\n"
    )
    if report is not None:
        logs = run / "orfs_logs" / "asap7" / "top" / "base"
        logs.mkdir(parents=True)
        (logs / "6_report.json").write_text(json.dumps(report))
    (run / "run_meta.json").write_text(json.dumps(
        {"run_id": "synth_0001", "status": "completed", "platform": "asap7",
         "top_module": "top", "clock_period_ns": 0.36}))
    return str(run)


def test_parse_post_route_area_reads_stdcell_totals(tmp_path):
    run = _make_run(tmp_path, {
        "finish__design__instance__area__stdcell": 1662.98,
        "finish__design__instance__count__stdcell": 15444,
        "finish__design__instance__area": 1662.98,
        "finish__design__die__area": 4059.09,
    })
    got = sm._parse_post_route_area(run)
    assert got["area_um2"] == 1662.98
    assert got["cell_count"] == 15444
    assert got["die_area_um2"] == 4059.09


def test_parse_post_route_area_absent_is_empty(tmp_path):
    assert sm._parse_post_route_area(_make_run(tmp_path)) == {}
    assert sm._parse_post_route_area(_make_run(tmp_path / "b", {"other": 1})) == {}


def test_metrics_and_snapshot_expose_post_route_area(tmp_path):
    run = _make_run(tmp_path, {
        "finish__design__instance__area__stdcell": 1662.98,
        "finish__design__instance__count__stdcell": 15444,
        "finish__design__die__area": 4059.09,
    })
    snap = sm._compute_summary_metrics(run, json.load(open(os.path.join(run, "run_meta.json"))))
    assert snap["post_route_area_um2"] == 1662.98
    assert snap["post_route_cell_count"] == 15444
    assert snap["die_area_um2"] == 4059.09
