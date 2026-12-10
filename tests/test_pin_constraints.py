"""Pin constraints (ORFS IO_CONSTRAINTS): a workspace .tcl file is validated
against a closed grammar, staged into the run, and wired into config.mk.

Regression for the GCN course-replay run B: the agent wrote io_pins.tcl and set
IO_CONSTRAINTS=io_pins.tcl as an override; the file never reached the run
("No rule to make target 'io_pins.tcl'") and a path value was refused, so there
was no supported way to place pins by side.
"""
import json
import os
import shutil
import time

import pytest

from src.tools import pin_constraints as pc
from src.tools import synthesis_manager as sm

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "retry_pd_workspace")

# The file run B's agent actually wrote (transcript, 2026-12-07).
RUN_B_PINS = """\
# Pin sides required by the lab: inputs on west/north/south, outputs on east.
set_io_pin_constraint -pin_names {data_in[479:320]} -region left:*
set_io_pin_constraint -pin_names {data_in[319:160]} -region top:*
set_io_pin_constraint -pin_names {data_in[159:0]} -region bottom:*
set_io_pin_constraint -pin_names {clk reset start coo_in[5:0]} -region left:*
set_io_pin_constraint -direction output -region right:*
"""


# ---------------------------------------------------------------- grammar
def test_run_b_file_validates_and_renders_canonically():
    out = pc.validate_pin_constraints(RUN_B_PINS)
    assert out.splitlines() == [
        "set_io_pin_constraint -pin_names {data_in[479:320]} -region left:*",
        "set_io_pin_constraint -pin_names {data_in[319:160]} -region top:*",
        "set_io_pin_constraint -pin_names {data_in[159:0]} -region bottom:*",
        "set_io_pin_constraint -pin_names {clk reset start coo_in[5:0]} -region left:*",
        "set_io_pin_constraint -direction output -region right:*",
    ]


def test_other_ppl_commands_accepted():
    text = (
        "exclude_io_pin_region -region left:0-10 -region top:*\n"
        "place_pin -pin_name clk -layer metal4 -location {10.5 0} -pin_size {0.3 0.6}\n"
        "set_pin_length -hor_length 1 -ver_length 1.5\n"
        "set_io_pin_constraint -pin_names {a b} -region bottom:5.0-40 -group -order\n"
        "set_io_pin_constraint -mirrored_pins {x y} \n"
        "  \n"
    )
    out = pc.validate_pin_constraints(text)
    assert len(out.splitlines()) == 5
    assert "place_pin -pin_name clk -layer metal4 -location {10.5 0} -pin_size {0.3 0.6}" in out


@pytest.mark.parametrize("line, why", [
    ("exec rm -rf /", "not an allowed command"),
    ("source /etc/passwd", "not an allowed command"),
    ("set_io_pin_constraint -pin_names [get_ports a] -region left:*", "not a plain word"),
    ("set_io_pin_constraint -pin_names data_in[3] -region left:*", "Put bus names in braces"),
    ("set_io_pin_constraint -pin_names $p -region left:*", "not a plain word"),
    ("set_io_pin_constraint -pin_names a -region left:*; exec id", "not a plain word"),
    ("set_io_pin_constraint -pin_names {a [exec id]} -region left:*", "not a port name"),
    ("set_io_pin_constraint -pin_names {a $x} -region left:*", "may contain only"),
    ("set_io_pin_constraint -pin_names {a {b}} -region left:*", "may contain only"),
    ("set_io_pin_constraint -pin_names {a\\} -region left:*", "may contain only"),
    ("set_io_pin_constraint -pin_names \"a\" -region left:*", "not a plain word"),
    ("set_io_pin_constraint -pin_names a -region left:* # trailing", "not a plain word"),
    ("set_io_pin_constraint -pin_names a -region north:*", "region"),
    ("set_io_pin_constraint -pin_names a -bogus 1", "has no option"),
    ("set_io_pin_constraint -pin_names a -pin_names b", "given twice"),
    ("set_io_pin_constraint -pin_names", "missing value"),
    ("set_io_pin_constraint -direction sideways", "direction"),
    ("place_pin -pin_name clk -location 10", "two numbers"),
    ("set_pin_length -hor_length 1e9x", "not a number"),
    ("set_io_pin_constraint", "does nothing"),
    ("set_io_pin_constraint -pin_names {a", "unclosed"),
])
def test_rejects_anything_outside_the_grammar(line, why):
    with pytest.raises(pc.PinConstraintsError) as exc:
        pc.validate_pin_constraints("# ok\n" + line + "\n")
    assert "line 2" in str(exc.value) or why in ("does nothing",)
    assert why in str(exc.value)


def test_rejects_empty_and_oversized():
    with pytest.raises(pc.PinConstraintsError, match="no commands"):
        pc.validate_pin_constraints("# only a comment\n\n")
    with pytest.raises(pc.PinConstraintsError, match="larger than"):
        pc.validate_pin_constraints("set_pin_length -hor_length 1\n" * 5000)


# ---------------------------------------------------------------- overrides
def test_io_constraints_override_is_refused_with_a_pointer():
    for value in ("io_pins.tcl", "/workspace/inputs/io_pins.tcl"):
        with pytest.raises(ValueError, match="pin_constraints_file"):
            sm._check_orfs_override("IO_CONSTRAINTS", value)


# ---------------------------------------------------------------- dispatch
def _ws(tmp_path, pins_text=RUN_B_PINS, name="io_pins.tcl"):
    ws = tmp_path / "ws"; ws.mkdir()
    (ws / "a.v").write_text("module top(input clk); endmodule\n")
    if pins_text is not None:
        (ws / name).write_text(pins_text)
    return ws


def _wait(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_dispatch_stages_validated_file_and_config_uses_it(monkeypatch, tmp_path):
    ws = _ws(tmp_path)
    seen = {}

    def fake_runner(**kw):
        seen["config"] = open(os.path.join(kw["run_dir"], "config.mk")).read()
        seen["pins"] = open(os.path.join(kw["run_dir"], pc.PIN_CONSTRAINTS_FILENAME)).read()
        return {"success": False, "stdout": "", "stderr": "", "command": kw["command"]}

    monkeypatch.setattr(sm, "_run_orfs_via_runner", fake_runner)
    res = sm.start_synthesis_job(str(ws), [str(ws / "a.v")], "top", constraints_mode="bypass",
                                 max_stage="floorplan", pin_constraints_file="io_pins.tcl")
    assert res["status"] == "queued", res
    run_dir = ws / "synth_runs" / res["run_id"]
    # Staged at dispatch, before the worker runs.
    assert (run_dir / pc.PIN_CONSTRAINTS_FILENAME).is_file()
    assert _wait(lambda: "config" in seen)
    assert "export IO_CONSTRAINTS = /workspace/io_constraints.tcl" in seen["config"]
    assert "set_io_pin_constraint -direction output -region right:*" in seen["pins"]
    assert "# Pin sides required" not in seen["pins"]  # comments dropped, re-rendered

    assert _wait(lambda: json.loads((run_dir / "run_meta.json").read_text()).get("status") == "failed")
    meta = json.loads((run_dir / "run_meta.json").read_text())
    assert meta["pin_constraints"]["source"] == "io_pins.tcl"
    assert meta["pin_constraints"]["commands"] == 5
    assert len(meta["pin_constraints"]["sha256"]) == 64


def test_no_pin_file_means_no_io_constraints(monkeypatch, tmp_path):
    seen = {}

    def fake_runner(**kw):
        seen["config"] = open(os.path.join(kw["run_dir"], "config.mk")).read()
        return {"success": False, "stdout": "", "stderr": "", "command": kw["command"]}

    monkeypatch.setattr(sm, "_run_orfs_via_runner", fake_runner)
    rd = tmp_path / "run"; rd.mkdir()
    sm._run_orfs(run_dir=str(rd), top_module="top", platform="sky130hd", input_files=["/x/a.v"],
                 clock_period_ns=5.0, utilization=35, aspect_ratio=1.0, core_margin=2.0, timeout=10)
    assert "IO_CONSTRAINTS" not in seen["config"]


@pytest.mark.parametrize("value, text, msg", [
    ("io_pins.tcl", "exec id\n", "line 1"),
    ("missing.tcl", None, "does not exist"),
    ("../outside.tcl", None, "escapes the workspace"),
    ("/etc/passwd", None, "escapes the workspace"),
])
def test_bad_pin_file_is_an_error_before_dispatch(tmp_path, value, text, msg):
    ws = _ws(tmp_path, pins_text=text)
    (tmp_path / "outside.tcl").write_text("set_pin_length -hor_length 1\n")
    res = sm.start_synthesis_job(str(ws), [str(ws / "a.v")], "top", pin_constraints_file=value)
    assert res["status"] == "error" and msg in res["message"], res
    assert not (ws / "synth_runs").exists()


def test_symlink_out_of_workspace_is_refused(tmp_path):
    ws = _ws(tmp_path, pins_text=None)
    target = tmp_path / "secret.tcl"; target.write_text("set_pin_length -hor_length 1\n")
    os.symlink(target, ws / "io_pins.tcl")
    res = sm.start_synthesis_job(str(ws), [str(ws / "a.v")], "top", pin_constraints_file="io_pins.tcl")
    assert res["status"] == "error", res


# ---------------------------------------------------------------- sink
def test_sink_revalidates_a_tampered_staged_file(tmp_path):
    rd = tmp_path / "run"; rd.mkdir()
    (rd / pc.PIN_CONSTRAINTS_FILENAME).write_text(
        "set_io_pin_constraint -direction output -region right:*\nexec id\n")
    with pytest.raises(ValueError, match="no longer validate"):
        sm._write_orfs_config(run_dir=str(rd), top_module="top", platform="sky130hd",
                              input_files=["/x/a.v"], utilization=40, aspect_ratio=1.0, core_margin=2.0)


def test_sink_refuses_a_header_that_could_swallow_a_command(tmp_path):
    rd = tmp_path / "run"; rd.mkdir()
    # A trailing backslash would continue the Tcl comment onto the command.
    (rd / pc.PIN_CONSTRAINTS_FILENAME).write_text(
        "# Pin constraints staged by Silicon Crew from x \\\n"
        "set_io_pin_constraint -direction output -region right:*\n")
    with pytest.raises(ValueError, match="backslash"):
        sm._write_orfs_config(run_dir=str(rd), top_module="top", platform="sky130hd",
                              input_files=["/x/a.v"], utilization=40, aspect_ratio=1.0, core_margin=2.0)


def test_sink_rewrites_with_a_fixed_header_when_the_first_line_is_not_ours(tmp_path):
    rd = tmp_path / "run"; rd.mkdir()
    (rd / pc.PIN_CONSTRAINTS_FILENAME).write_text(
        "# hand edited\nset_io_pin_constraint -direction output -region right:*\n")
    sm._write_orfs_config(run_dir=str(rd), top_module="top", platform="sky130hd",
                          input_files=["/x/a.v"], utilization=40, aspect_ratio=1.0, core_margin=2.0)
    lines = (rd / pc.PIN_CONSTRAINTS_FILENAME).read_text().splitlines()
    assert lines == ["# Pin constraints (re-validated at flow start)",
                     "set_io_pin_constraint -direction output -region right:*"]


# ---------------------------------------------------------------- retry
def test_retry_inherits_parent_pin_file(monkeypatch, tmp_path):
    ws = str(tmp_path / "ws"); shutil.copytree(FIXTURE, ws)
    parent = os.path.join(ws, "synth_runs", "synth_0001")
    staged = pc.render_staged_file(pc.validate_pin_constraints(RUN_B_PINS), "io_pins.tcl")
    open(os.path.join(parent, pc.PIN_CONSTRAINTS_FILENAME), "w").write(staged)
    meta_path = os.path.join(parent, "run_meta.json")
    meta = json.load(open(meta_path))
    meta["pin_constraints"] = {"source": "io_pins.tcl", "sha256": "0" * 64, "commands": 5}
    json.dump(meta, open(meta_path, "w"))
    seen = {}

    def fake_runner(**kw):
        seen["config"] = open(os.path.join(kw["run_dir"], "config.mk")).read()
        seen["run_dir"] = kw["run_dir"]
        return {"success": False, "stdout": "", "stderr": "", "command": kw["command"]}

    monkeypatch.setattr(sm, "_run_orfs_via_runner", fake_runner)
    started = sm.retry_pd_job(workspace=ws, source_run_id="synth_0001", start_stage="cts",
                              max_stage="finish")
    assert started["status"] == "queued", started
    assert _wait(lambda: "config" in seen)
    assert "export IO_CONSTRAINTS = /workspace/io_constraints.tcl" in seen["config"]
    child_pins = open(os.path.join(seen["run_dir"], pc.PIN_CONSTRAINTS_FILENAME)).read()
    assert "data_in[479:320]" in child_pins
    child_meta_path = os.path.join(seen["run_dir"], "run_meta.json")
    assert _wait(lambda: json.load(open(child_meta_path)).get("pin_constraints") is not None)
    assert json.load(open(child_meta_path))["pin_constraints"]["source"] == "io_pins.tcl"


# ---------------------------------------------------------------- review fixes
def test_comment_ending_in_backslash_is_refused():
    # Tcl continues the comment onto the next line, so the command below it
    # would not run in the author's Tcl; never silently run it here.
    with pytest.raises(pc.PinConstraintsError, match="backslash"):
        pc.validate_pin_constraints("# old: \\\nset_io_pin_constraint -direction input -region left:*\n")


def test_non_tcl_file_is_refused_without_echoing_it(tmp_path):
    ws = _ws(tmp_path, pins_text=None)
    (ws / ".env").write_text("API_KEY=sk-123\n")
    res = sm.start_synthesis_job(str(ws), [str(ws / "a.v")], "top", pin_constraints_file=".env")
    assert res["status"] == "error" and ".tcl" in res["message"]
    assert "sk-123" not in res["message"]


def test_long_bad_token_is_truncated_in_the_error():
    with pytest.raises(pc.PinConstraintsError) as exc:
        pc.validate_pin_constraints("set_pin_length -hor_length " + "$" + "x" * 200 + "\n")
    assert len(str(exc.value)) < 300


def test_retry_records_pins_from_the_staged_file_not_the_parent_claim(tmp_path):
    rd = tmp_path / "child"; rd.mkdir()
    assert sm._staged_pin_record(str(rd), {"source": "io_pins.tcl"}) is None  # claimed, not staged
    (rd / pc.PIN_CONSTRAINTS_FILENAME).write_text("set_io_pin_constraint -direction output -region right:*\n")
    rec = sm._staged_pin_record(str(rd), None)  # staged, not claimed
    assert rec["source"] == "inherited from parent run" and rec["commands"] == 1
    assert rec["staged_sha256"] == pc.sha256_text("set_io_pin_constraint -direction output -region right:*\n")


def test_file_at_the_line_limit_survives_the_sink(tmp_path):
    # Codex review: the two provenance header lines pushed a file accepted at
    # dispatch over MAX_LINES at the sink.
    text = "set_pin_length -hor_length 1\n" * pc.MAX_LINES
    staged = pc.render_staged_file(pc.validate_pin_constraints(text), "io_pins.tcl")
    rd = tmp_path / "run"; rd.mkdir()
    (rd / pc.PIN_CONSTRAINTS_FILENAME).write_text(staged)
    assert sm._restage_pin_constraints(str(rd)) is True
