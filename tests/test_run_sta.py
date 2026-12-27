"""run_sta: standalone OpenSTA on a finished synthesis run.

Three layers:
  * pure: the marker parser, stage selection, the Tcl the tool generates;
  * the dispatch: what command reaches the ToolEngine, where the record goes,
    and the honest refusals (no flow installed, run still running);
  * end to end (requires_eda): the generated script run by a REAL OpenSTA
    through a stand-in ORFS flow directory (a Makefile with ORFS's `run`
    target and a load.tcl), on a hand-checkable netlist: clk->Q 1.0 ns +
    three 1.0 ns inverters + 0.5 ns setup = 4.5 ns minimum period.
"""
import json
import os
import shutil
import textwrap

import pytest

from src.platform_engines.tool_engine import NativeToolEngine
from src.tools import run_sta as rs

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "sta")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _make_run(tmp_path, *, stems=("1_synth",), platform="sky130hd", design="chain"):
    run_dir = tmp_path / "synth_runs" / "run_0001"
    results = run_dir / "orfs_results" / platform / design / "base"
    results.mkdir(parents=True)
    for stem in stems:
        shutil.copy(os.path.join(FIXTURES, "chain.v"), results / f"{stem}.v")
        shutil.copy(os.path.join(FIXTURES, "chain.sdc"), results / f"{stem}.sdc")
    (run_dir / "config.mk").write_text(
        f"export DESIGN_NAME = {design}\nexport PLATFORM = {platform}\n", encoding="utf-8"
    )
    (run_dir / "run_meta.json").write_text(
        json.dumps({"run_id": "run_0001", "status": "completed", "platform": platform}),
        encoding="utf-8",
    )
    return run_dir


class _Recorder:
    mode = "docker"

    def __init__(self, stdout=""):
        self.calls = []
        self.stdout = stdout

    def run(self, **kw):
        self.calls.append(kw)
        return {"success": True, "stdout": self.stdout, "stderr": "", "command": kw["command"],
                "timed_out": False}


_CANNED = textwrap.dedent("""\
    SC_STA clock_count 1
    SC_STA clock_before core_clock 310.000000
    SC_STA clock_after core_clock 250.000000
    SC_STA parasitics estimated
    SC_STA wns_setup -12.5000
    SC_STA wns_hold 3.0000
    SC_STA tns_setup -40.0000
    SC_STA tns_hold 0.0000
    SC_STA min_period core_clock 262.5000
    SC_STA_BEGIN_PATHS
    Startpoint: r0
    SC_STA_END_PATHS
    """)


# ---------------------------------------------------------------------------
# pure
# ---------------------------------------------------------------------------

def test_parser_converts_platform_units_to_ns():
    out = rs.parse_output(_CANNED, "ps")
    assert out["wns_setup_ns"] == pytest.approx(-0.0125)
    assert out["tns_setup_ns"] == pytest.approx(-0.04)
    assert out["wns_hold_ns"] == pytest.approx(0.003)
    assert out["min_period_ns"] == {"core_clock": pytest.approx(0.2625)}
    assert out["clocks"] == [{"name": "core_clock", "period_ns": pytest.approx(0.31),
                              "analyzed_period_ns": pytest.approx(0.25)}]
    assert out["parasitics"] == "estimated"
    assert out["paths_report"] == "Startpoint: r0"


def test_parser_turns_no_path_sentinels_into_none():
    out = rs.parse_output("SC_STA wns_setup 1e+30\nSC_STA tns_setup INF\n", "ns")
    assert out["wns_setup_ns"] is None
    assert out["tns_setup_ns"] is None


def test_auto_picks_the_latest_stage(tmp_path):
    run_dir = _make_run(tmp_path, stems=("1_synth", "4_cts"))
    picked = rs.pick_stage(str(run_dir), "auto")
    assert picked["stage"] == "cts"
    assert picked["design"].endswith("4_cts.v")
    assert picked["sdc"].endswith("4_cts.sdc")


def test_a_missing_stage_is_named(tmp_path):
    run_dir = _make_run(tmp_path, stems=("1_synth",))
    assert "finish" in rs.pick_stage(str(run_dir), "finish")["error"]
    assert "Unknown stage" in rs.pick_stage(str(run_dir), "bogus")["error"]


def test_tcl_carries_the_whatif_period_in_platform_units():
    tcl = rs.build_tcl(design_file="/w/6_final.odb", sdc_file="/w/6_final.sdc",
                       step="6_final", new_period=250.0, paths=3)
    assert "set sc_new_period {250.0}" in tcl
    assert "load_design" in tcl
    assert "set sc_paths 3" in tcl


def test_routed_stages_ask_for_global_routing_parasitics():
    routed = rs.build_tcl(design_file="a.odb", sdc_file="a.sdc", step="5_route",
                          new_period=None, paths=1, placed=True, routed=True)
    placed = rs.build_tcl(design_file="a.odb", sdc_file="a.sdc", step="3_place",
                          new_period=None, paths=1, placed=True)
    assert "set sc_routed 1" in routed and "set sc_routed 0" in placed
    assert "estimate_parasitics -global_routing" in routed


def test_a_path_tcl_cannot_quote_is_refused_not_mangled():
    with pytest.raises(ValueError):
        rs.build_tcl(design_file="/w/a}b.odb", sdc_file="/w/a.sdc", step="6_final",
                     new_period=None, paths=1)


def test_parser_reads_clock_propagation():
    out = rs.parse_output(_CANNED + "SC_STA clock_propagated core_clock 1\n", "ps")
    assert out["clocks"][0]["propagated"] is True


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------

def test_docker_dispatch_uses_orfs_run_target_and_keeps_a_record(tmp_path, monkeypatch):
    run_dir = _make_run(tmp_path, platform="asap7")
    eng = _Recorder(stdout=_CANNED)
    monkeypatch.setattr(rs, "get_tool_engine", lambda: eng)
    monkeypatch.setattr(rs, "local_image_exists", lambda image: True)

    res = rs.run_sta(str(run_dir), platform="asap7", clock_period_ns=0.25, image="img")

    assert res["status"] == "ok", res
    (call,) = eng.calls
    assert call["image"] == "img"
    assert call["cwd"] == os.path.abspath(run_dir)
    cmd = call["command"]
    assert cmd.startswith("make --no-print-directory -C /OpenROAD-flow-scripts/flow ")
    assert cmd.endswith(" run")
    assert "DESIGN_CONFIG=/workspace/config.mk" in cmd
    assert "RUN_SCRIPT=/workspace/sta/sta_0001/sta.tcl" in cmd
    assert "RESULTS_DIR=/workspace/orfs_results/asap7/chain/base" in cmd
    # 0.25 ns on asap7 is 250 ps in the script.
    tcl = (run_dir / "sta" / "sta_0001" / "sta.tcl").read_text()
    assert "set sc_new_period {250.0}" in tcl
    assert "/workspace/orfs_results/asap7/chain/base/1_synth.v" in tcl
    assert res["record"] == "sta/sta_0001"
    assert json.loads((run_dir / "sta" / "sta_0001" / "sta.json").read_text())["stage"] == "synth"
    assert any("optimistic" in w for w in res["warnings"])
    # The run's own results are untouched.
    assert sorted(os.listdir(run_dir / "orfs_results" / "asap7" / "chain" / "base")) == [
        "1_synth.sdc", "1_synth.v"]


def test_route_stage_dispatch_is_marked_routed(tmp_path, monkeypatch):
    run_dir = _make_run(tmp_path, stems=("1_synth", "5_route"))
    eng = _Recorder(stdout=_CANNED)
    monkeypatch.setattr(rs, "get_tool_engine", lambda: eng)
    monkeypatch.setattr(rs, "local_image_exists", lambda image: True)
    res = rs.run_sta(str(run_dir), platform="sky130hd", stage="route")
    assert res["stage"] == "route"
    tcl = (run_dir / "sta" / "sta_0001" / "sta.tcl").read_text()
    assert "set sc_routed 1" in tcl and "set sc_placed 1" in tcl


def test_a_second_run_gets_its_own_record(tmp_path, monkeypatch):
    run_dir = _make_run(tmp_path)
    eng = _Recorder(stdout=_CANNED)
    monkeypatch.setattr(rs, "get_tool_engine", lambda: eng)
    monkeypatch.setattr(rs, "local_image_exists", lambda image: True)
    rs.run_sta(str(run_dir), platform="sky130hd")
    res = rs.run_sta(str(run_dir), platform="sky130hd")
    assert res["record"] == "sta/sta_0002"


def test_native_without_the_flow_says_so(tmp_path, monkeypatch):
    run_dir = _make_run(tmp_path)
    monkeypatch.setattr(rs, "get_tool_engine", lambda: NativeToolEngine())
    monkeypatch.setenv("ORFS_FLOW_HOME", str(tmp_path / "no_flow_here"))
    _orfs_engine(monkeypatch, "cloud_job")
    res = rs.run_sta(str(run_dir), platform="sky130hd")
    assert res["status"] == "error"
    assert "not installed on this server" in res["message"]


def _orfs_engine(monkeypatch, value):
    import dataclasses

    from src.platform_engines import settings as st

    patched = dataclasses.replace(st.get_settings(), orfs_engine=value)
    monkeypatch.setattr(st, "get_settings", lambda: patched)


def test_native_sim_with_docker_synthesis_times_in_the_orfs_image(tmp_path, monkeypatch):
    """SIM_ENGINE=native is about simulators; the flow is still in the image."""
    run_dir = _make_run(tmp_path)
    docker = _Recorder(stdout=_CANNED)
    monkeypatch.setattr(rs, "get_tool_engine", lambda: NativeToolEngine())
    monkeypatch.setattr(rs, "DockerToolEngine", lambda: docker)
    monkeypatch.setattr(rs, "local_image_exists", lambda image: True)
    monkeypatch.setenv("ORFS_FLOW_HOME", str(tmp_path / "no_flow_here"))
    _orfs_engine(monkeypatch, "local_docker")
    res = rs.run_sta(str(run_dir), platform="sky130hd", image="img")
    assert res["status"] == "ok", res
    assert len(docker.calls) == 1 and "/workspace/" in docker.calls[0]["command"]


def test_output_without_markers_is_an_error_not_a_zero(tmp_path, monkeypatch):
    run_dir = _make_run(tmp_path)
    eng = _Recorder(stdout="[ERROR STA-0001] something broke\n")
    monkeypatch.setattr(rs, "get_tool_engine", lambda: eng)
    monkeypatch.setattr(rs, "local_image_exists", lambda image: True)
    res = rs.run_sta(str(run_dir), platform="sky130hd")
    assert res["status"] == "error"
    assert "something broke" in res["message"]


def test_bad_period_is_refused_before_anything_runs(tmp_path, monkeypatch):
    run_dir = _make_run(tmp_path)
    eng = _Recorder()
    monkeypatch.setattr(rs, "get_tool_engine", lambda: eng)
    assert rs.run_sta(str(run_dir), platform="sky130hd", clock_period_ns=0)["status"] == "error"
    assert eng.calls == []


# --- the tool wrapper ---------------------------------------------------------

@pytest.fixture
def workspace(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("RTL_WORKSPACE", str(ws))
    return ws


def test_tool_refuses_a_running_run(workspace):
    from src.tools import wrappers

    run_dir = _make_run(workspace)
    meta = json.loads((run_dir / "run_meta.json").read_text())
    meta["status"] = "running"
    (run_dir / "run_meta.json").write_text(json.dumps(meta))
    res = json.loads(wrappers.run_sta.invoke({"run_id": "run_0001"}))
    assert res["status"] == "error"
    assert "still running" in res["message"]


@pytest.mark.parametrize("run_id", ["../../etc", ".", "..", "a/b"])
def test_tool_rejects_a_path_shaped_run_id(workspace, run_id):
    from src.tools import wrappers

    res = json.loads(wrappers.run_sta.invoke({"run_id": run_id}))
    assert res["status"] == "error"
    assert "Invalid run_id" in res["message"]


@pytest.mark.parametrize("source, warned", [("spec_fallback_port", True), ("spec", False)])
def test_tool_carries_the_unverified_clock_warning(workspace, monkeypatch, source, warned):
    from src.tools import wrappers

    run_dir = _make_run(workspace)
    meta = json.loads((run_dir / "run_meta.json").read_text())
    meta.update(clock_source=source, constraints_note="Clock port 'rst' was guessed.")
    (run_dir / "run_meta.json").write_text(json.dumps(meta))
    monkeypatch.setattr(rs, "run_sta", lambda *a, **k: {"status": "ok", "warnings": ["w"]})
    res = json.loads(wrappers.run_sta.invoke({"run_id": "run_0001"}))
    assert (res["warnings"][0] == "Clock port 'rst' was guessed.") is warned


# ---------------------------------------------------------------------------
# end to end with a real OpenSTA
# ---------------------------------------------------------------------------

_FAKE_MAKEFILE = """\
export SCRIPTS_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))scripts
include $(DESIGN_CONFIG)
export RESULTS_DIR
.PHONY: run
run:
\t@mkdir -p $(LOG_DIR)
\tsta -no_init -no_splash -exit $(RUN_SCRIPT)
"""

# Same contract as ORFS's: a file NAME, resolved against RESULTS_DIR.
_FAKE_LOAD_TCL = """\
proc load_design { design_file } {
  if {[file pathtype $design_file] ne "relative"} { error "load_design wants a name" }
  set design_file $::env(RESULTS_DIR)/$design_file
  read_liberty $::env(SC_TEST_LIB)
  read_verilog $design_file
  link_design $::env(DESIGN_NAME)
  regsub {\\.[^/]*$} $design_file .sdc sdc
  read_sdc $sdc
}
"""


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("sta") is None or shutil.which("make") is None,
                    reason="needs the OpenSTA `sta` binary and make")
@pytest.mark.parametrize("period, wns, tns", [(None, 5.5, 0.0), (4.0, -0.5, -0.5), (4.5, 0.0, 0.0)])
def test_real_opensta_through_a_stand_in_flow(tmp_path, monkeypatch, period, wns, tns):
    flow = tmp_path / "flow"
    (flow / "scripts").mkdir(parents=True)
    (flow / "Makefile").write_text(_FAKE_MAKEFILE)
    (flow / "scripts" / "load.tcl").write_text(_FAKE_LOAD_TCL)
    run_dir = _make_run(tmp_path)
    monkeypatch.setenv("ORFS_FLOW_HOME", str(flow))
    monkeypatch.setenv("SC_TEST_LIB", os.path.join(FIXTURES, "tiny.lib"))
    monkeypatch.setattr(rs, "get_tool_engine", lambda: NativeToolEngine())

    res = rs.run_sta(str(run_dir), platform="sky130hd", clock_period_ns=period, paths=2)

    assert res["status"] == "ok", res
    assert res["stage"] == "synth"
    assert res["wns_setup_ns"] == pytest.approx(wns)
    assert res["tns_setup_ns"] == pytest.approx(tns)
    assert res["wns_hold_ns"] == pytest.approx(3.9)
    assert res["min_period_ns"]["core_clock"] == pytest.approx(4.5)
    assert res["parasitics"] == "none"
    clk = res["clocks"][0]
    assert clk["period_ns"] == pytest.approx(10.0)
    if period is not None:
        assert clk["analyzed_period_ns"] == pytest.approx(period)
    assert "r1/D" in res["paths_report"]


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("sta") is None or shutil.which("make") is None,
                    reason="needs the OpenSTA `sta` binary and make")
def test_real_opensta_keeps_a_propagated_clock_through_the_whatif(tmp_path, monkeypatch):
    flow = tmp_path / "flow"
    (flow / "scripts").mkdir(parents=True)
    (flow / "Makefile").write_text(_FAKE_MAKEFILE)
    (flow / "scripts" / "load.tcl").write_text(_FAKE_LOAD_TCL)
    run_dir = _make_run(tmp_path)
    sdc = run_dir / "orfs_results" / "sky130hd" / "chain" / "base" / "1_synth.sdc"
    sdc.write_text(sdc.read_text() + "set_propagated_clock [all_clocks]\n")
    monkeypatch.setenv("ORFS_FLOW_HOME", str(flow))
    monkeypatch.setenv("SC_TEST_LIB", os.path.join(FIXTURES, "tiny.lib"))
    monkeypatch.setattr(rs, "get_tool_engine", lambda: NativeToolEngine())

    res = rs.run_sta(str(run_dir), platform="sky130hd", clock_period_ns=4.0)

    assert res["status"] == "ok", res
    assert res["clocks"][0]["propagated"] is True
    assert res["wns_setup_ns"] == pytest.approx(-0.5)
