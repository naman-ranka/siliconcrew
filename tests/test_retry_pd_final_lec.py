"""A retry_pd child that reaches finish has what ORFS's final LEC reads.

ORFS's final report checks 1_synth_lec.v (the synthesized netlist) against
6_final_lec.v. A retry child starts after synth, so it never writes the former,
and the parent's copy was not staged. Found on a real RV32I retry (place,
PLACE_DENSITY=0.65): place through route and fill completed, then 6_report died
with "1_synth_lec.v does not exist", and the run said it failed at "place".
"""
import os

from src.tools import synthesis_manager as sm

BASE = ("orfs_results", "sky130hd", "rv32i_core", "base")


def _parent(tmp_path, with_lec=True):
    base = tmp_path.joinpath("parent", *BASE)
    base.mkdir(parents=True)
    for name in ("2_floorplan.odb", "2_floorplan.sdc"):
        (base / name).write_text(name)
    if with_lec:
        (base / "1_synth_lec.v").write_text("module rv32i_core(); endmodule\n")
    return tmp_path / "parent"


def test_child_gets_the_parents_synth_lec_netlist(tmp_path):
    parent = _parent(tmp_path)
    child = tmp_path / "child"
    copied = sm._copy_retry_prerequisites(str(parent), str(child), "place")
    dst = child.joinpath(*BASE, "1_synth_lec.v")
    assert dst.read_text().startswith("module rv32i_core")
    assert copied["1_synth_lec.v"] == str(dst)
    assert child.joinpath(*BASE, "2_floorplan.odb").is_file()


def test_parent_without_lec_netlist_still_retries(tmp_path):
    parent = _parent(tmp_path, with_lec=False)
    copied = sm._copy_retry_prerequisites(str(parent), str(tmp_path / "child"), "place")
    assert "1_synth_lec.v" not in copied and "2_floorplan.odb" in copied


def _touch(run_dir, scope, name):
    p = run_dir.joinpath(scope, "sky130hd", "rv32i_core", "base", name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x")


def test_failed_retry_names_the_stage_that_failed(tmp_path):
    run = tmp_path / "synth_0003"
    stages = sm._stage_range("place", "finish")
    _touch(run, "orfs_results", "3_place.odb")
    assert sm._first_incomplete_stage(str(run), stages) == "cts"
    for scope, name in [("orfs_results", "4_cts.odb"), ("orfs_results", "5_1_grt.odb"),
                        ("orfs_results", "5_route.odb"), ("orfs_results", "6_final.odb")]:
        _touch(run, scope, name)
    # Routed and filled, but 6_report (LEC) died before 6_finish.rpt.
    assert sm._first_incomplete_stage(str(run), stages) == "finish"
