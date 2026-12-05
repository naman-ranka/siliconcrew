"""Regression tests for bugs surfaced during live end-to-end Sky130HD design flows."""
from __future__ import annotations

import json
from pathlib import Path

from src.plugins.export import export_package
from src.tools import edit_file as ef
from src.tools import run_python as rp
from src.tools import synthesis_manager as sm
from src.tools.read_waveform import scan_vcd_for_x


VCD_STUCK_X = """$date today $end
$timescale 1ns $end
$scope module tb $end
$var wire 1 ! clk $end
$var wire 8 " stuck_q $end
$var wire 8 # reset_q $end
$upscope $end
$enddefinitions $end
#0
$dumpvars
0!
bxxxxxxxx "
bxxxxxxxx #
$end
#5
1!
b00000000 #
#10
0!
#15
1!
"""


def test_scan_vcd_for_x_catches_signal_stuck_x_from_t0(tmp_path):
    """A register initialized to X at t=0 and never cleared emits zero post-#0
    value-change lines, yet stays X for the entire simulation."""
    vcd = tmp_path / "stuck.vcd"
    vcd.write_text(VCD_STUCK_X, encoding="utf-8")
    res = scan_vcd_for_x(str(vcd))
    assert res["status"] == "scanned"
    assert res["xDetected"] is True
    assert res["stuckXCount"] == 1
    assert res["stuckXSignals"] == ["tb.stuck_q"]
    assert res["xSignals"] == ["tb.stuck_q"]


def test_scan_vcd_for_x_ignores_function_scope_locals(tmp_path):
    """Elaboration-only function scopes like `function integer clog2` dump
    variables as X at t=0 and never toggle at runtime; they must not trigger
    a false-positive x-blind-pass warning."""
    vcd = tmp_path / "clog2.vcd"
    vcd.write_text(
        "$timescale 1ns $end\n"
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$scope function clog2 $end\n"
        "$var integer 32 \" value $end\n"
        "$upscope $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "#0\n$dumpvars\n0!\nbx \"\n$end\n"
        "#5\n1!\n",
        encoding="utf-8",
    )
    res = scan_vcd_for_x(str(vcd))
    assert res["status"] == "scanned"
    assert res["xDetected"] is False
    assert res["xSignals"] == []


def test_scan_vcd_for_x_ignores_wires_staying_high_z_from_t0(tmp_path):
    """Undriven inout/tristate pins start at z and remain z for the whole run;
    they must not trigger a false-positive stuck-at-X warning."""
    vcd = tmp_path / "inout_z.vcd"
    vcd.write_text(
        "$timescale 1ns $end\n"
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var wire 1 \" pad_io $end\n"
        "$var wire 8 # bus_io $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "#0\n$dumpvars\n0!\nz\"\nbzzzzzzzz #\n$end\n"
        "#5\n1!\n"
        "#10\n0!\n",
        encoding="utf-8",
    )
    res = scan_vcd_for_x(str(vcd))
    assert res["status"] == "scanned"
    assert res["xDetected"] is False
    assert res["xSignals"] == []
    assert "stuckXCount" not in res


def test_scan_vcd_for_x_suppresses_stuck_x_when_dumpoff_unfinished(tmp_path):
    """If $dumpoff disables dumping before reset initializes a t=0 X signal and
    never re-enables with $dumpon, EOF does not prove the signal stayed X."""
    vcd = tmp_path / "dumpoff_eof.vcd"
    vcd.write_text(
        "$timescale 1ns $end\n"
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var reg 8 \" q $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "#0\n$dumpvars\n0!\nbxxxxxxxx \"\n$end\n"
        "#5\n$dumpoff\nx!\nbx \"\n$end\n"
        "#20\n",
        encoding="utf-8",
    )
    res = scan_vcd_for_x(str(vcd))
    assert res["status"] == "scanned"
    assert res["xDetected"] is False
    assert "stuckXCount" not in res

    # Also handle single-line `$dumpoff $end` without a subsequent `$dumpon`.
    vcd_single = tmp_path / "dumpoff_single.vcd"
    vcd_single.write_text(
        "$timescale 1ns $end\n"
        "$scope module tb $end\n"
        "$var wire 1 ! clk $end\n"
        "$var reg 8 \" q $end\n"
        "$upscope $end\n"
        "$enddefinitions $end\n"
        "#0\n$dumpvars\n0!\nbxxxxxxxx \"\n$end\n"
        "#5\n$dumpoff $end\n"
        "#20\n",
        encoding="utf-8",
    )
    res_single = scan_vcd_for_x(str(vcd_single))
    assert res_single["status"] == "scanned"
    assert res_single["xDetected"] is False
    assert "stuckXCount" not in res_single


def test_get_congestion_summary_falls_back_from_empty_rpt_and_parses_cugr(tmp_path):
    """Clean OpenROAD runs write a 0-byte congestion.rpt and put the CUGR table
    plus wirelength/routed-nets in 5_1_grt.log."""
    run_dir = tmp_path / "synth_runs" / "synth_0001"
    rpt_dir = run_dir / "orfs_reports" / "sky130hd" / "dut" / "base"
    log_dir = run_dir / "orfs_logs" / "sky130hd" / "dut" / "base"
    rpt_dir.mkdir(parents=True)
    log_dir.mkdir(parents=True)
    (run_dir / "run_meta.json").write_text(
        json.dumps({"run_id": "synth_0001", "top_module": "dut", "platform": "sky130hd"}),
        encoding="utf-8",
    )
    (rpt_dir / "congestion.rpt").write_text("", encoding="utf-8")
    grt_log = log_dir / "5_1_grt.log"
    grt_log.write_text(
        "Routing statistics\n"
        "Total congestion:      0.00\n"
        "[INFO GRT-0130] CUGR congestion report:\n"
        "Layer   Dir     Resource     Wire Dmd      Via Dmd    Total Dmd  Usage (%)\n"
        "---------------------------------------------------------------------------\n"
        "met1      H      2265.92       384.00        79.54       463.54      20.46\n"
        "met2      V      2407.91       503.00        61.96       564.96      23.46\n"
        "---------------------------------------------------------------------------\n"
        "Total            4673.83       887.00       141.50      1028.50      22.01\n"
        "[INFO GRT-0018] Total wirelength: 11385 um\n"
        "[INFO GRT-0014] Routed nets: 321\n",
        encoding="utf-8",
    )

    out = sm.get_congestion_summary(workspace=str(tmp_path), run_id="synth_0001")
    assert out["status"] == "ok"
    assert out["artifact_scope"] == "orfs_logs"
    assert out["layer_count"] == 2
    assert out["layers"][0]["layer"] == "met1"
    assert out["layers"][0]["usage_pct"] == 20.46
    assert out["total"]["usage_pct"] == 22.01
    assert out["total"]["total_overflow"] == 0
    assert out["wirelength_um"] == 11385.0
    assert out["routed_nets"] == 321
    assert out["has_overflow"] is False

    # Fractional non-zero CUGR congestion must not round down to 0 / clean.
    grt_log.write_text(grt_log.read_text(encoding="utf-8").replace("0.00", "0.35"), encoding="utf-8")
    out2 = sm.get_congestion_summary(workspace=str(tmp_path), run_id="synth_0001")
    assert out2["has_overflow"] is True
    assert out2["total"]["total_overflow"] == 1


def test_parse_orfs_lec_log_pass_keeps_skip_and_fail_propagates(tmp_path):
    """6_final_lec_check.log only compares 1_synth_lec.v vs 6_final_lec.v (not
    RTL vs netlist), so passing must keep status='skip' while failing must
    propagate status='fail'."""
    log_dir = tmp_path / "orfs_logs" / "sky130hd" / "dut" / "base"
    log_dir.mkdir(parents=True)
    lec = log_dir / "6_final_lec_check.log"

    lec.write_text("[miter_logger] [info] SAT solver finished: UNSAT\n"
                   "[miter_logger] [info] Circuits are IDENTICAL\n", encoding="utf-8")
    res = sm._parse_orfs_lec_log(str(tmp_path))
    assert res is not None and res["status"] == "skip"
    assert "1_synth_lec.v vs 6_final_lec.v" in res["note"]

    merged_skip = sm._merge_orfs_lec_fallback(
        {"status": "skip", "note": "unmodelled PDK cell sky130_fd_sc_hd__dfxtp_1"},
        str(tmp_path),
    )
    assert merged_skip["status"] == "skip"
    assert "sky130_fd_sc_hd__dfxtp_1" in merged_skip["note"]
    assert "ORFS post-synth-to-final LEC passed" in merged_skip["note"]

    lec.write_text("[miter_logger] [info] SAT solver finished: SAT\n"
                   "[miter_logger] [info] Circuits are NOT identical\n", encoding="utf-8")
    res = sm._parse_orfs_lec_log(str(tmp_path))
    assert res is not None and res["status"] == "fail"

    merged_fail = sm._merge_orfs_lec_fallback(
        {"status": "skip", "note": "unmodelled PDK cell"},
        str(tmp_path),
    )
    assert merged_fail["status"] == "fail"


def test_post_synth_sim_does_not_warn_about_omitted_rtl(tmp_path, monkeypatch):
    from src.tools import wrappers

    (tmp_path / "dut.v").write_text("module dut; endmodule\n", encoding="utf-8")
    (tmp_path / "dut_tb.v").write_text("module dut_tb; endmodule\n", encoding="utf-8")
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(tmp_path))
    monkeypatch.setattr(wrappers, "current_session_id", lambda: "")
    monkeypatch.setattr(
        wrappers,
        "run_sim_isolated",
        lambda **kw: {"status": "passed", "mode": kw["mode"], "top": kw["top_module"]},
    )

    raw = wrappers.run_simulation.invoke({
        "verilog_files": ["dut_tb.v"],
        "sim_top": "dut_tb",
        "mode": "post_synth",
    })
    data = json.loads(raw)
    assert "manifestWarnings" not in data


def test_edit_file_rejects_empty_target_text(tmp_path):
    f = tmp_path / "a.v"
    f.write_text("module a; endmodule\n", encoding="utf-8")
    res = ef.replace_in_file(str(f), "", "x")
    assert res["success"] is False
    assert "non-empty" in res["message"]


def test_run_python_docker_missing_image_gives_build_hint(tmp_path, monkeypatch):
    script = tmp_path / "check.py"
    script.write_text("print('hi')\n", encoding="utf-8")
    monkeypatch.setattr(rp.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(
        rp,
        "_run_argv",
        lambda *a, **k: (125, "", "Unable to find image 'siliconcrew/python-analysis:1' locally\npull access denied", False),
    )
    res = rp.run_python_analysis(str(tmp_path), "check.py", engine="docker")
    assert res["ok"] is False
    assert res["engine"] == "docker"
    assert "Dockerfile.python-analysis" in res["stderr_tail"]


def test_export_package_uses_mit_license(tmp_path):
    out = export_package("claude-code", tmp_path / "pkg")
    meta = json.loads((out / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert meta["license"] == "MIT"


def test_sby_dockerfile_puts_yosys_on_path_and_verifies_stack():
    txt = Path("plugins/sby/Dockerfile").read_text(encoding="utf-8")
    assert "/OpenROAD-flow-scripts/tools/install/yosys/bin" in txt
    assert "sby --version" in txt
    assert "yosys -V" in txt
    assert "z3 --version" in txt
