"""The layout-checks plugin (Magic DRC, Netgen LVS) and its records.

No EDA tools here: the engine's container calls are answered by a stand-in that
prints what the real tools printed on real layouts. What is under test is what
SiliconCrew concludes from it, above all that nothing but a finished check of a
complete layout ever reads as a pass.
"""
import json
import os
import socket
import struct
import threading
import time

import pytest

from src.platform_engines.settings import get_settings
from src.plugins import plugin_module
from src.reports import adapters
from src.reports.design_report import design_report, read_result
from src.reports.text import design_report_text
from src.tools import layout_records as records
from src.tools.wrappers import ALL_TOOLS
from src.utils.session_context import SessionContext, session_scope
from tests.support import report_seed as seed

engine = plugin_module("layout-checks", "engine")
gds = plugin_module("layout-checks", "gds")
tools = plugin_module("layout-checks", "tools")

TAP, CELL = "sky130_fd_sc_hd__tapvpwrvgnd_1", "sky130_fd_sc_hd__a2111oi_0"
LICON = "poly overlap of poly contact < 0.08um in one direction (licon.8a)"


# ------------------------------------------------------------ a GDS, by hand --

def _rec(kind, dtype, data=b""):
    return struct.pack(">HBB", len(data) + 4, kind, dtype) + data


def _name(text):
    raw = text.encode()
    return raw + b"\0" * (len(raw) % 2)


def _real(v):
    if v == 0:
        return b"\0" * 8
    exp = 64
    while v >= 1:
        v, exp = v / 16, exp + 1
    while v < 1 / 16:
        v, exp = v * 16, exp - 1
    return struct.pack(">Q", (exp << 56) | int(v * (1 << 56)))


def _place(cell, x, y, angle=0, mirrored=False, array=None):
    out = _rec(0x0B if array else 0x0A, 0) + _rec(0x12, 6, _name(cell))
    if mirrored or angle:
        out += _rec(0x1A, 1, struct.pack(">H", 0x8000 if mirrored else 0))
        out += _rec(0x1C, 5, _real(angle))
    xy = (x, y)
    if array:
        cols, rows, px, py = array
        out += _rec(0x13, 2, struct.pack(">2h", cols, rows))
        xy = (x, y, x + cols * px, y, x, y + rows * py)
    return out + _rec(0x10, 3, struct.pack(f">{len(xy)}i", *xy)) + _rec(0x11, 0)


SHAPE = (_rec(0x08, 0) + _rec(0x0D, 2, struct.pack(">h", 68)) + _rec(0x0E, 2, struct.pack(">h", 20))
         + _rec(0x10, 3, struct.pack(">10i", 0, 0, 100, 0, 100, 100, 0, 100, 0, 0)) + _rec(0x11, 0))


def _gds(structs):
    """``{name: element bytes}`` at 1 nm per database unit."""
    times = struct.pack(">12h", *([0] * 12))
    out = _rec(0x00, 2, struct.pack(">h", 600)) + _rec(0x01, 2, times) + _rec(0x02, 6, _name("LIB"))
    out += _rec(0x03, 5, _real(1e-3) + _real(1e-9))
    for name, body in structs.items():
        out += _rec(0x05, 2, times) + _rec(0x06, 6, _name(name)) + body + _rec(0x07, 0)
    return out + _rec(0x04, 0)


def _def(cells):
    lines = [f"    - u{i} {c} + PLACED ( 0 0 ) N ;" for i, c in enumerate(cells)]
    return "\n".join(["DESIGN demo ;", f"COMPONENTS {len(cells)} ;", *lines, "END COMPONENTS", "END DESIGN", ""])


@pytest.fixture
def run(tmp_path, monkeypatch):
    """A finished sky130hd synthesis run with a small, complete layout."""
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001")
    open(os.path.join(ws, "synth_runs", "LATEST"), "w").write("synth_0001")
    run_dir = os.path.join(ws, "synth_runs", "synth_0001")
    meta_path = os.path.join(run_dir, "run_meta.json")
    meta = json.load(open(meta_path))
    meta.update(platform="sky130hd", top_module="demo")
    json.dump(meta, open(meta_path, "w"))
    base = os.path.join(run_dir, "orfs_results", "sky130hd", "demo", "base")
    os.makedirs(base, exist_ok=True)
    layout = _gds({CELL: SHAPE, TAP: SHAPE, "demo": _place(CELL, 10000, 20000) + _place(TAP, 0, 0) + SHAPE})
    open(os.path.join(base, "6_final.gds"), "wb").write(layout)
    open(os.path.join(base, "6_final.def"), "w").write(_def([CELL, TAP]))
    open(os.path.join(base, "6_final.odb"), "w").write("odb")
    monkeypatch.setattr(engine, "local_image_exists", lambda image: True)
    return ws, run_dir, base


class Tools:
    """Answers each container step by name; records what it was asked."""

    mode = "docker"

    def __init__(self, **answers):
        self.answers, self.calls = answers, []

    def run(self, *, image, command, cwd, env=None, timeout, name_prefix, **_):
        step = ("drc" if "drc.tcl" in command else "netlist" if "netlist.tcl" in command
                else "extract" if "extract.tcl" in command else "lvs")
        self.calls.append((step, image, command, env))
        out = self.answers[step]
        if callable(out):
            out = out(lambda p: os.path.join(cwd, os.path.relpath(p, "/workspace")), env)
        if isinstance(out, dict):
            return out
        return {"success": True, "returncode": 0, "stdout": out, "stderr": "", "timed_out": False}


def _use(monkeypatch, **answers):
    t = Tools(**answers)
    monkeypatch.setattr(engine, "get_tool_engine", lambda: t)
    return t


def _call(name, ws, **args):
    with session_scope(SessionContext(session_id="s", workspace=ws)):
        return json.loads({t.name: t for t in ALL_TOOLS}[name].invoke(args))


def _drc_log(*lines, tech="sky130A", style="drc(full)", done=True):
    return "\n".join([f"SC_DRC|tech|{tech}", f"SC_DRC|style|{style}", *lines] + (["SC_DRC|done"] if done else [])) + "\n"


# ------------------------------------------------------------ the layout file --

def _write(tmp_path, data, cells):
    g, d = tmp_path / "a.gds", tmp_path / "a.def"
    g.write_bytes(data)
    d.write_text(_def(cells))
    return str(g), str(d)


@pytest.mark.parametrize("data, cells, says", [
    (_gds({"A": SHAPE, "demo": _place("A", 0, 0)})[:-4], ["A"], "cut short"),
    (_gds({"A": SHAPE, "demo": _place("A", 0, 0)})[:-40], ["A"], "cut short"),
    (b"", ["A"], "cut short"),
    (_gds({"A": SHAPE, "other": _place("A", 0, 0)}), ["A"], "no cell named 'demo'"),
    (_gds({"A": SHAPE, "demo": b""}), ["A"], "places 0 of A"),
    (_gds({"A": b"", "demo": _place("A", 0, 0)}), ["A"], "A is empty"),
    (_gds({"demo": _place("A", 0, 0)}), ["A"], "A is empty"),
    (_gds({"A": SHAPE, "B": SHAPE, "demo": _place("B", 0, 0)}), ["A"], "places 0 of A"),
])
def test_a_layout_file_that_is_not_the_layout_is_refused(tmp_path, data, cells, says):
    with pytest.raises(gds.LayoutError, match=says):
        gds.check_layout(*_write(tmp_path, data, cells), "demo")


def test_arrays_are_counted_place_by_place(tmp_path):
    data = _gds({"A": SHAPE, "demo": _place("A", 1000, 2000, array=(3, 2, 500, 700))})
    layout, _ = gds.check_layout(*_write(tmp_path, data, ["A"] * 6), "demo")
    assert (layout.placements["A"][-1].x, layout.placements["A"][-1].y) == pytest.approx((2.0, 2.7))


@pytest.mark.parametrize("angle, mirrored, want", [
    (0, False, (11, 22, 13, 25)), (0, True, (11, 15, 13, 18)),
    (90, False, (5, 21, 8, 23)), (180, False, (7, 15, 9, 18)),
    (270, False, (12, 17, 15, 19)), (90, True, (12, 21, 15, 23)),
    (180, True, (7, 22, 9, 25)), (270, True, (5, 17, 8, 19)),
])
def test_boxes_follow_their_cell_in_all_eight_orientations(tmp_path, angle, mirrored, want):
    data = _gds({"A": SHAPE, "demo": _place("A", 10000, 20000, angle, mirrored)})
    layout, _ = gds.check_layout(*_write(tmp_path, data, ["A"]), "demo")
    assert layout.placements["A"][0].box((1, 2, 3, 5)) == pytest.approx(want)


# ------------------------------------------------------------------------ DRC --

def test_a_clean_layout_passes(run, monkeypatch):
    ws, _, _ = run
    t = _use(monkeypatch, drc=_drc_log())
    out = _call("run_drc", ws)
    assert (out["status"], out["verdict"], out["violations"]) == ("completed", "pass", 0)
    assert out["id"] == "synth_0001.drc_0001" and out["summary"] == "no violations"
    step, image, command, env = t.calls[0]
    assert image == "siliconcrew-layout-checks:latest" and "sky130A.magicrc" in command
    assert env == {"GDS": "/workspace/orfs_results/sky130hd/demo/base/6_final.gds", "TOP": "demo"}


def test_only_the_library_cells_own_error_in_its_own_place_is_set_aside(run, monkeypatch):
    ws, _, _ = run
    # a2111oi_0 sits at (10, 20) and by itself breaks licon.8a at (1.975, 1.15).
    _use(monkeypatch, drc=_drc_log(
        f"SC_DRC|rule|3|{LICON}", "SC_DRC|box|11.9750 21.1500 11.9850 21.2300",
        "SC_DRC|box|11.9750 21.1500 11.9850 21.2300",      # Magic lists a place twice
        "SC_DRC|box|11.9750 22.1500 11.9850 22.2300",      # same rule, same cell, elsewhere
        "SC_DRC|rule|1|Metal1 spacing < 0.14um (met1.2)", "SC_DRC|box|11.9750 21.1500 11.9850 21.2300"))
    out = _call("run_drc", ws)
    assert out["verdict"] == "fail" and out["violations"] == 2
    assert {r["rule"]: r["count"] for r in out["rules"]} == {LICON: 1, "Metal1 spacing < 0.14um (met1.2)": 1}
    assert out["library"] == [{"rule": LICON, "cell": CELL, "count": 1}]


def test_set_aside_errors_pass_but_are_said(run, monkeypatch):
    ws, _, _ = run
    _use(monkeypatch, drc=_drc_log(f"SC_DRC|rule|1|{LICON}", "SC_DRC|box|11.9750 21.1500 11.9850 21.2300"))
    out = _call("run_drc", ws)
    assert out["verdict"] == "pass" and "1 inside library cells, set aside" in out["summary"]
    rec = read_result(ws, out["id"])
    assert any(CELL in f.message and "set aside" in f.message for f in rec.findings.items)


def test_a_shape_off_the_manufacturing_grid_is_a_violation(run, monkeypatch):
    """Magic snaps it to the grid, says so on stderr, and reports no errors."""
    ws, _, base = run
    off = SHAPE.replace(struct.pack(">2i", 0, 0), struct.pack(">2i", 3, 0))
    path = os.path.join(base, "6_final.gds")
    place = _place(CELL, 10000, 20000) + _place(TAP, 0, 0)
    _use(monkeypatch, drc=_drc_log())
    open(path, "wb").write(_gds({CELL: SHAPE, TAP: SHAPE, "demo": place + off}))
    out = _call("run_drc", ws)
    assert out["verdict"] == "fail" and "off the 5 nm manufacturing grid x1" in out["summary"]
    # The library's own cells do this on marker layers; that is not the design's.
    open(path, "wb").write(_gds({CELL: off, TAP: SHAPE, "demo": place}))
    assert _call("run_drc", ws)["verdict"] == "pass"


def test_off_grid_shapes_count_only_in_cells_the_design_places(run, monkeypatch):
    ws, _, base = run
    off = SHAPE.replace(struct.pack(">2i", 0, 0), struct.pack(">2i", 3, 0))
    path = os.path.join(base, "6_final.gds")
    place = _place(CELL, 10000, 20000) + _place(TAP, 0, 0)
    _use(monkeypatch, drc=_drc_log())
    cells = {CELL: SHAPE, TAP: SHAPE, "outer": _place("inner", 0, 0), "inner": off}
    open(path, "wb").write(_gds({**cells, "demo": place}))
    assert _call("run_drc", ws)["verdict"] == "pass"
    # Placed two levels down, the same shape is part of the chip.
    open(path, "wb").write(_gds({**cells, "demo": place + _place("outer", 0, 0)}))
    out = _call("run_drc", ws)
    assert out["verdict"] == "fail" and out["violations"] == 1


def test_magics_warnings_reach_the_record(run, monkeypatch):
    ws, _, _ = run
    _use(monkeypatch, drc={"stdout": _drc_log(), "timed_out": False, "stderr": (
        "Warning: Calma reading is not undoable!  I hope that's OK.\nError: unknown layer 99/0\n")})
    assert _call("run_drc", ws)["warnings"] == ["Error: unknown layer 99/0"]


def test_boxes_beyond_the_printed_ones_still_count():
    parsed = engine.parse_drc("SC_DRC|rule|500|r\nSC_DRC|box|0 0 1 1\nSC_DRC|box|2 2 3 3\n")
    assert parsed["r"][0] == 500 and len(parsed["r"][1]) == 2


@pytest.mark.parametrize("answer, says", [
    (_drc_log(done=False), "did not finish"),
    ("", "did not finish"),
    (_drc_log(tech="minimum"), "not sky130A"),
    (_drc_log(style="drc(fast)"), "not sky130A drc(full)"),
    ({"stdout": _drc_log(), "stderr": "", "timed_out": True}, "minute limit"),
])
def test_a_drc_that_did_not_run_right_has_no_verdict(run, monkeypatch, answer, says):
    ws, _, _ = run
    _use(monkeypatch, drc=answer)
    out = _call("run_drc", ws)
    assert out["status"] == "error" and "verdict" not in out
    assert says in out["message"]
    rep = design_report(ws)
    assert "drc" in {n["id"] for n in rep["not_run"]} and not [c for c in rep["checks"] if c["id"] == "drc"]


def test_a_damaged_layout_never_reaches_magic(run, monkeypatch):
    ws, _, base = run
    path = os.path.join(base, "6_final.gds")
    data = open(path, "rb").read()
    open(path, "wb").write(data[: len(data) // 2])
    t = _use(monkeypatch, drc=_drc_log())
    out = _call("run_drc", ws)
    assert out["status"] == "error" and "cut short" in out["message"] and not t.calls


def test_every_known_library_error_names_a_supported_platform_and_a_real_library():
    data = json.load(open(os.path.join(engine.HERE, "known_drc.json")))
    assert set(data["platforms"]) <= set(engine.PROCESS) == set(records.PLATFORMS)
    for platform, rules in data["platforms"].items():
        for cells in rules.values():
            assert {c.partition("__")[0] for c in cells} <= set(engine.PROCESS[platform][1])


# ------------------------------------------------------------------------ LVS --

MATCH = "Final result: \nCircuits match uniquely.\n.\nLogging to file \"compare.rpt\" disabled\nLVS Done.\nSC_LVS|done\n"
SIDE = {"name": ["demo", "demo"], "devices": [[["a", 2]], [["a", 2]]], "nets": [5, 5], "badnets": [],
        "badelements": [], "pins": [["A", "Y"], ["A", "Y"]]}


def _lvs(monkeypatch, log=MATCH, compare=None, cells=(CELL, TAP), **over):
    def netlist(host, env):
        open(host(env["OUT"]), "w").write("module demo;\nendmodule\n")
        return "SC_NETLIST|done\n"

    def extract(host, env):
        open(host(env["OUT"]), "w").write(".subckt demo\n.ends\n")
        return "".join(f"SC_EXT|cell|{c}\n" for c in cells) + "SC_EXT|tech|sky130A\nSC_EXT|done\n"

    def lvs(host, env):
        json.dump([{**SIDE, **(compare or {})}], open(host(env["REPORT"])[:-4] + ".json", "w"))
        return log

    return _use(monkeypatch, **{"netlist": netlist, "extract": extract, "lvs": lvs, **over})


def test_a_matching_layout_passes_and_its_record_survives_netgens_json(run, monkeypatch):
    ws, _, _ = run
    t = _lvs(monkeypatch)
    out = _call("run_lvs", ws, run_id="synth_0001")
    assert out["verdict"] == "pass" and out["devices"] == [2, 2] and out["id"] == "synth_0001.lvs_0001"
    assert [c[0] for c in t.calls] == ["netlist", "extract", "lvs"]
    assert t.calls[0][1] == get_settings().orfs_image


def _final(*lines):
    return "Final result: \n" + "\n".join(lines) + "\n.\nLogging to file \"x\" disabled\nLVS Done.\nSC_LVS|done\n"


@pytest.mark.parametrize("log, compare, says", [
    # Netgen says "match uniquely" first and the wrong transistor size after.
    (_final("Circuits match uniquely.", "Property errors were found."),
     {"properties": [[["m1", [["w", "0.52"]]], ["m2", [["w", "1.3"]]]]]}, "1 transistors differ in size"),
    (_final("Circuits match uniquely.", "Property errors were found."), {}, "Property errors"),
    (_final("Top level cell failed pin matching."),
     {"nets": [4, 5], "pins": [["A", "(no matching pin)"], ["A", "Y"]]}, "a short joins nets"),
    (_final("Netlists do not match."), {"nets": [6, 5]}, "an open splits a net"),
    (_final("Netlists do not match."), {"badnets": [[[["n1", []]], [["_001_", []]]]]}, "connections differ"),
    # The words say match, the comparison does not: the comparison wins.
    (MATCH, {"devices": [[["a", 2]], [["a", 3]]]}, "2 cells in the layout, 3 in the netlist"),
    (_final("Circuits match with 2 symmetries."), {}, "symmetries"),
])
def test_anything_but_an_exact_match_is_a_mismatch(run, monkeypatch, log, compare, says):
    ws, _, _ = run
    _lvs(monkeypatch, log, compare)
    out = _call("run_lvs", ws)
    assert out["verdict"] == "fail" and says in out["reason"]


@pytest.mark.parametrize("change, says", [
    ({"log": "LVS Done.\nSC_LVS|done\n"}, "no final result"),
    ({"log": MATCH.replace("SC_LVS|done\n", "")}, "did not finish"),
    ({"compare": {"name": ["demo", "other"]}}, "did not compare the top cell"),
    ({"cells": (CELL,)}, "no transistor netlist for: " + TAP),
    ({"extract": "SC_EXT|tech|sky130A\n"}, "did not finish"),
    ({"extract": "SC_EXT|tech|scmos\nSC_EXT|done\n"}, "not sky130A"),
])
def test_an_lvs_that_did_not_run_right_has_no_verdict(run, monkeypatch, change, says):
    ws, _, _ = run
    _lvs(monkeypatch, **change)
    out = _call("run_lvs", ws)
    assert out["status"] == "error" and "verdict" not in out and says in out["message"]


def test_a_design_with_a_macro_is_told_so(run, monkeypatch):
    ws, _, base = run
    macro = "fakeram_64x32"
    open(os.path.join(base, "6_final.gds"), "wb").write(
        _gds({CELL: SHAPE, macro: SHAPE, "demo": _place(CELL, 0, 0) + _place(macro, 0, 0)}))
    open(os.path.join(base, "6_final.def"), "w").write(_def([CELL, macro]))
    t = _lvs(monkeypatch)
    out = _call("run_lvs", ws)
    assert out["status"] == "error" and macro in out["message"] and not t.calls


def test_gf180_wells_are_tied_to_each_cells_own_supply():
    v = (" gf180mcu_fd_sc_mcu9t5v0__and2_2 _1_ (.A1(a),\n    .VDD(VDD),\n    .VSS(VSS));\n"
         " gf180mcu_fd_sc_mcu7t5v0__inv_1 \\u.x[0] (.I(b), .VDD(VDDA), .VSS(VSS));\n"
         " other _2_ (.VDD(VDD), .VSS(VSS));\n")
    out, n = engine.tie_wells(v)
    assert n == 2 and "_1_ (.VNW(VDD), .VPW(VSS), .A1(a)" in out and ".VNW(VDDA)" in out
    assert " other _2_ (.VDD(VDD)" in out
    assert engine.tie_wells(out) == (out, 0)


def test_only_sky130_diode_lines_are_respelled():
    diode = "X0 VNB DIODE sky130_fd_pr__diode_pw2nd_05v5 perim=2.64e+06 area=4.347e+11\n"
    fet = "X1 a b c d sky130_fd_pr__nfet_01v8 ad=0 pd=0 w=0.42 l=0.15\n"
    out, n = engine.fix_diodes(diode + fet)
    assert n == 1 and out == diode.replace("X0", "D0").replace("perim=", "pj=") + fet


# -------------------------------------------------------------------- records --

def _start(ws, run_dir, work, kind="drc"):
    return records.start(ws, run_dir, kind, {"platform": "sky130hd", "top": "demo"}, work)


def test_a_long_check_answers_running_then_can_be_waited_for(run, monkeypatch):
    ws, _, _ = run
    gate = threading.Event()
    _use(monkeypatch, drc=lambda host, env: (gate.wait(20), _drc_log())[1])
    monkeypatch.setattr(tools, "WAIT_SEC", 0)
    out = _call("run_drc", ws)
    assert out["status"] in ("queued", "running") and out["poll_after_sec"] and "verdict" not in out
    # A second ask while it runs is the same check, not another hour of Magic.
    assert _call("run_drc", ws)["id"] == out["id"]
    assert [r["id"] for r in design_report(ws)["in_flight"]] == [out["id"]]
    gate.set()
    done = _call("get_synthesis_status", ws, run_id=out["id"], wait_sec=20)
    assert done["status"] == "completed" and done["verdict"] == "pass" and done["timed_out"] is False
    # Ended, so the next ask is a new check.
    monkeypatch.setattr(tools, "WAIT_SEC", 20)
    assert _call("run_drc", ws)["id"] == "synth_0001.drc_0002"


def _link(ws, tmp_path_factory):
    link = str(tmp_path_factory.mktemp("other") / "ws")
    os.symlink(ws, link)
    return link


def test_a_symlinked_workspace_still_gives_the_container_paths_it_has(run, monkeypatch, tmp_path_factory):
    ws, _, _ = run
    t = _lvs(monkeypatch)
    assert _call("run_lvs", _link(ws, tmp_path_factory))["verdict"] == "pass"
    paths = [v for _, _, _, env in t.calls for v in env.values() if "/" in v]
    assert paths and all(p.startswith(("/workspace/", "/opt/pdk/")) and ".." not in p for p in paths)


def test_a_live_check_is_live_by_any_spelling_of_the_workspace(run, tmp_path_factory):
    ws, run_dir, _ = run
    link = _link(ws, tmp_path_factory)
    gate = threading.Event()
    rid = _start(ws, run_dir, lambda d: (gate.wait(20), {"status": "completed", "verdict": "pass"})[1])
    seen = [records.status(p, rid)["status"] for p in (link, ws + "/", ws)]
    gate.set()
    assert all(x in ("queued", "running") for x in seen)
    assert records.status(link, rid, wait_sec=20)["verdict"] == "pass"


def test_one_completion_event_names_the_record_and_its_run(run, monkeypatch):
    ws, run_dir, _ = run
    rid = _start(ws, run_dir, lambda d: {"status": "completed", "verdict": "pass", "violations": 0})
    records.status(ws, rid, wait_sec=20)
    for _ in range(100):
        events = [json.loads(ln) for ln in open(os.path.join(ws, "attempt_events.jsonl"))] \
            if os.path.exists(os.path.join(ws, "attempt_events.jsonl")) else []
        ends = [e for e in events if e.get("tool_call_id") == f"completion:{rid}"]
        if ends:
            break
        time.sleep(0.05)
    assert len(ends) == 1 and ends[0]["arguments"]["run_id"] == "synth_0001" and rid in ends[0]["result"]


@pytest.mark.parametrize("work", [
    lambda d: 1 / 0,
    lambda d: {},
    lambda d: {"status": "completed"},
    lambda d: {"status": "completed", "verdict": "maybe"},
])
def test_a_check_that_crashes_or_gives_no_verdict_ends_as_an_error(run, work):
    ws, run_dir, _ = run
    out = records.status(ws, _start(ws, run_dir, work), wait_sec=20)
    assert out["status"] == "error" and "verdict" not in out and out["message"]


def _orphan(run_dir, **over):
    d = os.path.join(run_dir, "drc", "drc_0001")
    os.makedirs(d)
    rec = {"id": "synth_0001.drc_0001", "kind": "drc", "run_id": "synth_0001", "status": "running",
           "created_at": records._now(), "started_at": records._now(), "timeout_sec": 3600,
           "pid": os.getpid(), "host": socket.gethostname(), **over}
    json.dump(rec, open(os.path.join(d, "drc.json"), "w"))


@pytest.mark.parametrize("over, ended", [
    ({}, True),                                             # our pid, no such thread: the server restarted
    ({"pid": 2 ** 22 + 1}, True),                           # that process is gone
    ({"pid": 1, "host": "elsewhere"}, False),               # another machine, still in time
    ({"pid": 1, "host": "elsewhere", "started_at": "2020-01-01T00:00:00+00:00"}, True),
    ({"pid": 1, "host": "elsewhere", "started_at": "2020-01-01T00:00:00"}, True),
])
def test_no_check_reads_as_running_forever(run, over, ended):
    ws, run_dir, _ = run
    _orphan(run_dir, **over)
    out = records.status(ws, "synth_0001.drc_0001")
    assert (out["status"] == "error") is ended
    assert (json.load(open(os.path.join(run_dir, "drc", "drc_0001", "drc.json")))["status"] == "error") is ended


# ------------------------------------------------------- the tools' own refusals --

def test_refusals_say_why(run, monkeypatch):
    ws, run_dir, _ = run
    t = _use(monkeypatch, drc=_drc_log())
    assert "Invalid run_id" in _call("run_drc", ws, run_id="../x")["message"]
    assert "not found" in _call("run_drc", ws, run_id="synth_0009")["message"]
    monkeypatch.setattr(engine, "local_image_exists", lambda image: False)
    assert "src.plugins build layout-checks" in _call("run_drc", ws)["message"]
    path = os.path.join(run_dir, "run_meta.json")
    meta = json.load(open(path))
    json.dump({**meta, "platform": "asap7"}, open(path, "w"))
    assert "not set up for asap7" in _call("run_lvs", ws)["message"]
    json.dump({**meta, "status": "running"}, open(path, "w"))
    assert "still running" in _call("run_lvs", ws)["message"]
    assert not t.calls and not os.path.exists(os.path.join(run_dir, "drc"))


def test_a_server_without_local_docker_says_so(monkeypatch):
    from types import SimpleNamespace

    for hosted, orfs in ((True, "cloud_run"), (False, "cloud_run")):
        monkeypatch.setattr(engine, "get_settings", lambda h=hosted, o=orfs: SimpleNamespace(hosted=h, orfs_engine=o))
        assert "local Docker" in engine.unavailable()


# ----------------------------------------------------------------- the report --

def _row(rep, cid):
    return next(r for r in rep["checks"] if r["id"] == cid)


def test_the_report_shows_both_checks_and_reads_them_with_the_plugin_off(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(0))
    assert {"drc", "lvs"} <= {n["id"] for n in design_report(ws)["not_run"]}
    seed.seed_layout_check(ws, "synth_0001", verdict="fail", minutes=5, violations=2, rules=[{"rule": "M3.2a", "count": 2}])
    seed.seed_layout_check(ws, "synth_0001", "lvs", minutes=6, devices=[9, 9], nets=[7, 7])
    rep = design_report(ws)
    assert _row(rep, "drc")["verdict"] == "fail" and "M3.2a x2" in _row(rep, "drc")["detail"]
    assert _row(rep, "lvs")["verdict"] == "pass" and _row(rep, "lvs")["run_id"] == "synth_0001.lvs_0001"
    assert _row(rep, "lvs")["freshness"] == _row(rep, "timing")["freshness"]
    assert {a.path for a in read_result(ws, "synth_0001").artifacts} >= {"synth_0001.drc_0001", "synth_0001.lvs_0001"}


def test_a_check_of_an_older_layout_is_stale(tmp_path):
    ws = str(tmp_path)
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(0))
    seed.seed_layout_check(ws, "synth_0001", minutes=5, violations=0)
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(30))
    row = _row(design_report(ws), "drc")
    assert row["freshness"] == "stale" and "synth_0002 is a newer layout" in row["freshness_reason"]


def test_not_run_says_when_it_cannot_run(tmp_path):
    ws = str(tmp_path)
    from src.tools import manifest

    manifest.write_manifest(ws, {"platform": "asap7"})
    rep = design_report(ws)
    assert {n["id"]: n.get("reason") for n in rep["not_run"]}["lvs"] == "not available for asap7"
    assert "not run (not available for asap7)" in design_report_text(rep)


def test_an_unreadable_record_is_skipped_not_guessed(tmp_path):
    assert adapters.layout_check_result(str(tmp_path), {"id": "synth_0001.drc_0001", "status": "completed"}) is None
