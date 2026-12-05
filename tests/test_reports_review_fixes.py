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


# ---- finding 2: an iverilog syntax-only run is never a lint pass ----

def test_syntax_only_run_is_its_own_check_and_never_hides_the_lint_row(tmp_path, monkeypatch):
    import src.reports.record as record_mod
    from src.reports.producers import emit_lint

    ws = str(tmp_path)
    seed.seed_design(ws)
    monkeypatch.setattr(record_mod, "now_iso", lambda: seed.iso(1))
    v = seed.lint_result(passed=False, engine="verilator", files_read=["rtl/demo.v"])
    emit_lint(ws, v, ["rtl/demo.v"], ["rtl/demo.v"])
    monkeypatch.setattr(record_mod, "now_iso", lambda: seed.iso(2))
    emit_lint(ws, seed.lint_result(passed=True, engine="iverilog"), ["rtl/demo.v"], ["rtl/demo.v"])
    rep = design_report(ws)
    lint = _row(rep, "lint")
    assert lint["verdict"] == "fail" and lint["source"] == "verilator"
    syntax = _row(rep, "syntax")
    assert syntax["verdict"] == "pass" and syntax["label"] == "Syntax"
    assert "syntax" not in {n["id"] for n in rep["not_run"]}


def test_lint_detail_does_not_repeat_the_engine(tmp_path):
    from src.reports.producers import emit_lint

    ws = str(tmp_path)
    seed.seed_design(ws)
    emit_lint(ws, seed.lint_result(passed=True, engine="verilator"), ["rtl/demo.v"], ["rtl/demo.v"])
    row = _row(design_report(ws), "lint")
    assert "verilator" not in row["detail"] and row["source"] == "verilator"


# ---- finding 3: the spec the clock came from is an input; flow params recorded ----

def _fake_synth(workspace, design_rel, top, monkeypatch, **kwargs):
    import time
    from src.tools import synthesis_manager as sm

    def fake_orfs(**kw):
        run_dir = kw["run_dir"]
        reports = os.path.join(run_dir, "orfs_reports", "sky130hd", top, "base")
        results = os.path.join(run_dir, "orfs_results", "sky130hd", top, "base")
        os.makedirs(reports, exist_ok=True)
        os.makedirs(results, exist_ok=True)
        seed.write(os.path.join(reports, "synth_stat.txt"),
                   f"Chip area for module '\\{top}': 12.34\nNumber of cells: 9\n")
        seed.write(os.path.join(results, "1_synth.odb"), "odb")
        seed.write(os.path.join(results, "1_synth.v"), f"module {top}(); endmodule")
        return {"success": True, "stdout": "", "stderr": "", "command": "fake"}

    monkeypatch.setattr(sm, "_run_orfs", fake_orfs)
    monkeypatch.setattr(sm, "_run_orfs_targets", fake_orfs)
    started = sm.start_synthesis_job(workspace=workspace, verilog_files=[os.path.join(workspace, design_rel)],
                                     top_module=top, max_stage="synth", **kwargs)
    for _ in range(400):
        final = sm.get_synthesis_status(started["run_id"], workspace=workspace)
        if final["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)
    return started["run_id"]


def _write_spec(ws, period):
    from src.tools.spec_manager import DesignSpec, PortSpec, save_yaml_file

    save_yaml_file(DesignSpec(module_name="demo", description="d", clock_period_ns=period,
                              ports=[PortSpec(name="clk", direction="input"),
                                     PortSpec(name="q", direction="output")]),
                   os.path.join(ws, "demo_spec.yaml"))


def test_editing_the_spec_clock_target_makes_the_synth_run_stale(tmp_path, monkeypatch):
    from src.reports.design_report import read_result
    from src.reports.inputs import Freshness

    ws = str(tmp_path)
    seed.seed_design(ws)
    _write_spec(ws, 10.0)
    run_id = _fake_synth(ws, "rtl/demo.v", "demo", monkeypatch, core_margin=3.5)
    r = read_result(ws, run_id)
    assert {"path": "demo_spec.yaml", "role": "spec"}.items() <= next(
        f for f in r.model_dump()["inputs"]["files"] if f["path"] == "demo_spec.yaml").items()
    assert r.inputs.params["core_margin"] == 3.5
    assert "aspect_ratio" in r.inputs.params
    assert Freshness(ws).of(r, {})[0] == "current"
    _write_spec(ws, 2.0)
    state, reason = Freshness(ws).of(r, {})
    assert state == "stale" and "demo_spec.yaml changed" in reason


def test_bypass_mode_never_read_the_spec_so_it_is_not_an_input(tmp_path, monkeypatch):
    from src.reports.design_report import read_result

    ws = str(tmp_path)
    seed.seed_design(ws)
    _write_spec(ws, 10.0)
    run_id = _fake_synth(ws, "rtl/demo.v", "demo", monkeypatch, constraints_mode="bypass")
    paths = [f.path for f in read_result(ws, run_id).inputs.files]
    assert paths == ["rtl/demo.v"]
