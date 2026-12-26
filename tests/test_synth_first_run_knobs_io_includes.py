"""start_synthesis: ORFS overrides on a first run (inherited by retries),
optional I/O delay constraints, and auto-staged `include headers."""
import json
import os
import shutil
import time

import pytest

from src.tools import synthesis_manager as sm

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "retry_pd_workspace")


# ---------------------------------------------------------------- SDC / I/O
def test_default_sdc_has_no_io_delays_unless_asked(tmp_path):
    p = tmp_path / "c.sdc"
    sm._write_default_sdc(str(p), 5.0, "clk", "sky130hd")
    text = p.read_text()
    assert "create_clock -period 5.0" in text
    assert "set_input_delay" not in text and "set_output_delay" not in text


def test_io_delay_pct_constrains_inputs_and_outputs(tmp_path):
    p = tmp_path / "c.sdc"
    sm._write_default_sdc(str(p), 5.0, "clk", "sky130hd", io_delay_pct=20)
    text = p.read_text()
    assert "set_input_delay 1.0 -clock $_sc_clk [all_inputs -no_clocks]" in text
    assert "set_output_delay 1.0 -clock $_sc_clk [all_outputs]" in text
    # still inside the clock-port guard: no clock, no I/O constraints
    assert text.index("set_input_delay") > text.index("if {[llength $_sc_clk_ports] > 0}")


def test_io_delay_uses_platform_time_unit(tmp_path):
    p = tmp_path / "c.sdc"
    sm._write_default_sdc(str(p), 1.0, "clk", "asap7", io_delay_pct=25)
    assert "set_input_delay 250.0 " in p.read_text()  # asap7 SDC is in ps


def test_guardrail_passes_io_delay_through(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir(); rd = tmp_path / "run"; rd.mkdir()
    res = sm._constraints_guardrail(str(ws), str(rd), "top", 4.0, constraints_mode="bypass",
                                    platform="sky130hd", io_delay_pct=10)
    assert res["status"] == "pass"
    assert "set_output_delay 0.4 " in (rd / "constraints.sdc").read_text()


# ---------------------------------------------------------------- validation
@pytest.mark.parametrize("kwargs, msg", [
    ({"orfs_overrides_json": '{"SDC_FILE": "x"}'}, "SDC_FILE"),
    ({"orfs_overrides_json": "[1]"}, "JSON object"),
    ({"io_delay_pct": 100}, "io_delay_pct"),
    ({"io_delay_pct": -1}, "io_delay_pct"),
    ({"io_delay_pct": "lots"}, "io_delay_pct"),
])
def test_start_synthesis_job_rejects_bad_knobs_before_dispatch(tmp_path, kwargs, msg):
    ws = tmp_path / "ws"; ws.mkdir()
    res = sm.start_synthesis_job(str(ws), [str(ws / "a.v")], "top", **kwargs)
    assert res["status"] == "error" and msg in res["message"]
    assert not (ws / "synth_runs").exists()


# ---------------------------------------------------------------- overrides on first run
def test_full_first_run_writes_overrides_into_config(monkeypatch, tmp_path):
    seen = {}

    def fake_runner(**kw):
        seen["config"] = open(os.path.join(kw["run_dir"], "config.mk")).read()
        seen["command"] = kw["command"]
        return {"success": False, "stdout": "", "stderr": "", "command": kw["command"]}

    monkeypatch.setattr(sm, "_run_orfs_via_runner", fake_runner)
    rd = tmp_path / "run"; rd.mkdir()
    sm._run_orfs(run_dir=str(rd), top_module="top", platform="sky130hd", input_files=["/x/a.v"],
                 clock_period_ns=5.0, utilization=35, aspect_ratio=1.0, core_margin=2.0, timeout=10,
                 orfs_overrides={"PLACE_DENSITY_LB_ADDON": 0.2, "TNS_END_PERCENT": 100})
    assert "export PLACE_DENSITY_LB_ADDON = 0.2" in seen["config"]
    assert "export TNS_END_PERCENT = 100" in seen["config"]
    assert "export CORE_UTILIZATION = 35" in seen["config"]
    assert seen["command"] == "make -B DESIGN_CONFIG=/workspace/config.mk"
    assert "VERILOG_INCLUDE_DIRS" not in seen["config"]


def test_retry_inherits_parent_overrides_and_layers_its_own(monkeypatch, tmp_path):
    ws = str(tmp_path / "ws"); shutil.copytree(FIXTURE, ws)
    meta_path = os.path.join(ws, "synth_runs", "synth_0001", "run_meta.json")
    meta = json.load(open(meta_path))
    meta["orfs_overrides"] = {"PLACE_DENSITY_LB_ADDON": 0.2, "CTS_BUF_DISTANCE": 50}
    json.dump(meta, open(meta_path, "w"))
    calls = {}

    def fake_targets(**kw):
        calls["orfs_overrides"] = kw["orfs_overrides"]
        return {"success": False, "stdout": "", "stderr": "", "command": "fake"}

    monkeypatch.setattr(sm, "_run_orfs_targets", fake_targets)
    started = sm.retry_pd_job(workspace=ws, source_run_id="synth_0001", start_stage="cts",
                              max_stage="finish", orfs_overrides_json='{"CTS_BUF_DISTANCE": 100}')
    assert started["status"] == "queued"
    for _ in range(100):
        if "orfs_overrides" in calls:
            break
        time.sleep(0.05)
    assert calls["orfs_overrides"] == {"PLACE_DENSITY_LB_ADDON": 0.2, "CTS_BUF_DISTANCE": 100}


# ---------------------------------------------------------------- includes
def _w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)


def test_included_headers_are_staged_not_compiled(tmp_path):
    ws = tmp_path / "ws"; rd = tmp_path / "run"; rd.mkdir()
    _w(str(ws / "top.v"), '`include "timescale.v"\n`include "inc/defs.vh"\nmodule top; endmodule\n')
    _w(str(ws / "timescale.v"), "`timescale 1ns/1ps\n")
    _w(str(ws / "inc" / "defs.vh"), '`include "more.vh"\n`define W 8\n')
    _w(str(ws / "inc" / "more.vh"), "`define D 2\n")
    staged, conflicts = sm._stage_included_files(str(ws), [str(ws / "top.v")], str(rd))
    assert sorted(staged) == ["inc/defs.vh", "inc/more.vh", "timescale.v"] and conflicts == []
    assert (rd / "includes" / "timescale.v").is_file()
    assert (rd / "includes" / "inc" / "defs.vh").is_file()
    assert (rd / "includes" / "more.vh").is_file()  # nested include, relative to its includer
    assert sm._has_staged_includes(str(rd))
    cfg = open(sm._write_orfs_config(str(rd), "top", "sky130hd", [str(ws / "top.v")], 40, 1.0, 2.0)).read()
    assert "export VERILOG_INCLUDE_DIRS = /workspace/includes" in cfg
    assert "export VERILOG_FILES = /workspace/inputs/top.v\n" in cfg


def test_includes_never_escape_the_workspace(tmp_path):
    ws = tmp_path / "ws"; rd = tmp_path / "run"; rd.mkdir()
    _w(str(tmp_path / "secret.vh"), "x")
    _w(str(ws / "top.v"), '`include "../secret.vh"\n`include "/etc/passwd"\n`include "missing.vh"\n')
    assert sm._stage_included_files(str(ws), [str(ws / "top.v")], str(rd)) == ([], [])
    assert not sm._has_staged_includes(str(rd))


def test_include_symlink_out_of_workspace_is_refused(tmp_path):
    ws = tmp_path / "ws"; rd = tmp_path / "run"; rd.mkdir()
    _w(str(tmp_path / "secret.vh"), "x")
    _w(str(ws / "top.v"), '`include "link.vh"\n')
    os.symlink(str(tmp_path / "secret.vh"), str(ws / "link.vh"))
    assert sm._stage_included_files(str(ws), [str(ws / "top.v")], str(rd)) == ([], [])


def test_retry_copies_parent_includes(tmp_path):
    parent = tmp_path / "p"; child = tmp_path / "c"
    _w(str(parent / "inputs" / "top.v"), "module top; endmodule")
    _w(str(parent / "includes" / "timescale.v"), "`timescale 1ns/1ps")
    inputs, _ = sm._copy_retry_inputs(str(parent), str(child))
    assert [os.path.basename(x) for x in inputs] == ["top.v"]
    assert (child / "includes" / "timescale.v").is_file()


def test_include_name_collision_is_reported(tmp_path):
    ws = tmp_path / "ws"; rd = tmp_path / "run"; rd.mkdir()
    _w(str(ws / "a" / "x.v"), '`include "defs.vh"\n'); _w(str(ws / "a" / "defs.vh"), "`define W 8\n")
    _w(str(ws / "b" / "y.v"), '`include "defs.vh"\n'); _w(str(ws / "b" / "defs.vh"), "`define W 16\n")
    staged, conflicts = sm._stage_included_files(str(ws), [str(ws / "a" / "x.v"), str(ws / "b" / "y.v")], str(rd))
    assert staged == ["a/defs.vh"] and conflicts == ["b/defs.vh"]


def test_commented_out_includes_are_ignored(tmp_path):
    ws = tmp_path / "ws"; rd = tmp_path / "run"; rd.mkdir()
    _w(str(ws / "h.vh"), "x"); _w(str(ws / "g.vh"), "y")
    _w(str(ws / "top.v"), '// `include "h.vh"\n/* `include "g.vh" */\nmodule top; endmodule\n')
    assert sm._stage_included_files(str(ws), [str(ws / "top.v")], str(rd)) == ([], [])


def test_first_run_core_override_is_what_gets_recorded(monkeypatch, tmp_path):
    ws = tmp_path / "ws"; ws.mkdir(); _w(str(ws / "a.v"), "module top(input clk); endmodule")
    captured = {}

    def fake_submit(reservation, fn, workspace, run_dir, args, **_lane):
        captured.update(args)

        class F:
            def done(self): return True
        return F()

    monkeypatch.setattr(sm, "_submit_with_quota_release", fake_submit)
    res = sm.start_synthesis_job(str(ws), [str(ws / "a.v")], "top", utilization=5,
                                 orfs_overrides_json='{"CORE_UTILIZATION": 30, "CORE_MARGIN": 4}')
    assert res["status"] == "queued"
    assert captured["utilization"] == 30 and captured["core_margin"] == 4.0
    assert captured["orfs_overrides"] == {"CORE_UTILIZATION": 30, "CORE_MARGIN": 4}


def test_include_collision_fails_the_run_before_orfs(monkeypatch, tmp_path):
    ws = tmp_path / "ws"
    _w(str(ws / "a" / "x.v"), '`include "defs.vh"\nmodule x(input clk); endmodule\n'); _w(str(ws / "a" / "defs.vh"), "`define W 8\n")
    _w(str(ws / "b" / "y.v"), '`include "defs.vh"\nmodule y; endmodule\n'); _w(str(ws / "b" / "defs.vh"), "`define W 16\n")
    ran = []
    monkeypatch.setattr(sm, "_run_orfs", lambda **kw: ran.append(1))
    rd = tmp_path / "run"; rd.mkdir()
    meta = sm._job_worker(str(ws), str(rd), {
        "run_id": "synth_0001", "verilog_files": [str(ws / "a" / "x.v"), str(ws / "b" / "y.v")],
        "top_module": "x", "platform": "sky130hd", "clock_period_ns": 5.0, "utilization": 40,
        "aspect_ratio": 1.0, "core_margin": 2.0, "timeout": 60, "constraints_mode": "bypass",
        "max_stage": "finish"})
    assert meta["status"] == "failed" and not ran
    assert "collision" in meta["check_notes"] and meta["include_conflicts"] == ["b/defs.vh"]
