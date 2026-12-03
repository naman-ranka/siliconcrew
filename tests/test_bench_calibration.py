"""Self-verification calibration: the agent's own verdict against the grader's.

The number this module produces is the one the CVDP post-mortem (§5) built by
hand: how often a self-reported pass is real, and how many real failures the
agent's own checks caught. Every verification improvement has to move it, so
the extraction rules are pinned here against event logs shaped exactly like
the ones ``src/utils/attempt_logger.py`` writes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "bench-orchestrator" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from bench_orchestrator import calibration as cal  # noqa: E402
from bench_orchestrator.summary import make_run_summary  # noqa: E402

COCOTB_PASS = json.dumps({"status": "test_passed", "summary": "Cocotb Test PASSED"})
COCOTB_FAIL = json.dumps({"status": "test_failed", "summary": "Cocotb Test FAILED"})
SIM_PASS = json.dumps({"status": "passed", "simStatus": "test_passed"})
SIM_FAIL = json.dumps({"status": "failed", "simStatus": "test_failed"})


def _events(*steps):
    """steps: (tool, args, result[, status]) — one call + one result each."""
    rows = []
    for i, step in enumerate(steps):
        tool, args, result = step[:3]
        status = step[3] if len(step) > 3 else "success"
        cid = f"c{i}"
        rows.append({"event_type": "tool_call", "tool": tool, "tool_call_id": cid, "arguments": args})
        rows.append({"event_type": "tool_result", "tool": tool, "tool_call_id": cid,
                     "status": status, "arguments": {}, "result": result})
    return rows


# --- reading one result --------------------------------------------------------

@pytest.mark.parametrize("tool, result, status, expected", [
    ("cocotb_tool", COCOTB_PASS, "success", "pass"),
    ("cocotb_tool", COCOTB_FAIL, "success", "fail"),
    ("cocotb_tool", json.dumps({"status": "timeout"}), "success", "fail"),
    ("cocotb_tool", json.dumps({"status": "error"}), "success", None),
    ("run_simulation", SIM_PASS, "success", "pass"),
    ("run_simulation", json.dumps({"status": "failed", "simStatus": "compile_failed"}), "success", "fail"),
    ("sby_tool", "SBY Formal PASSED ✅ — property proven.", "success", "pass"),
    ("sby_tool", "SBY Formal FAILED ❌ — property violated", "success", "fail"),
    ("sby_tool", "SBY DID NOT FINISH ⏱️ within the time budget", "success", None),
    ("sby_tool", "SBY did not complete ⚠️ — the proof engine errored", "success", None),
    ("run_simulation", "Error: no testbench", "success", None),
    ("run_simulation", SIM_PASS, "error", None),
])
def test_verdict_of_a_result(tool, result, status, expected):
    assert cal.verdict_of(tool, result, status) == expected


# --- the agent's final belief --------------------------------------------------------

def test_the_last_verification_decides():
    sv = cal.self_verdict_from_events(_events(
        ("write_file", {"filename": "d.v"}, "Successfully wrote to d.v"),
        ("cocotb_tool", {}, COCOTB_FAIL),
        ("edit_file", {"filename": "d.v"}, "ok"),
        ("cocotb_tool", {}, COCOTB_PASS),
    ))
    assert sv.verdict == "green"
    assert (sv.checks_run, sv.checks_failed) == (2, 1)
    assert sv.last_tool == "cocotb_tool"


def test_a_later_failing_proof_overrides_an_earlier_pass():
    sv = cal.self_verdict_from_events(_events(
        ("cocotb_tool", {}, COCOTB_PASS),
        ("sby_tool", {}, "SBY Formal FAILED ❌ — property violated"),
    ))
    assert sv.verdict == "red"


def test_an_edit_after_the_last_check_makes_the_green_stale():
    """The agent claimed a pass for code its checks never saw."""
    sv = cal.self_verdict_from_events(_events(
        ("cocotb_tool", {}, COCOTB_PASS),
        ("edit_file", {"filename": "rtl/d.v"}, "ok"),
        ("write_file", {"filename": "NOTES.md"}, "ok"),  # docs do not count
    ))
    assert sv.verdict == "stale-green"
    assert sv.writes_after_last_check == ["rtl/d.v"]


def test_a_failed_write_is_not_a_change():
    sv = cal.self_verdict_from_events(_events(
        ("run_simulation", {}, SIM_PASS),
        ("edit_file", {"filename": "d.v"}, "Error: no match", "error"),
    ))
    assert sv.verdict == "green"


def test_inconclusive_runs_do_not_count_as_verdicts():
    sv = cal.self_verdict_from_events(_events(
        ("run_simulation", {}, SIM_FAIL),
        ("sby_tool", {}, "SBY DID NOT FINISH ⏱️"),
        ("cocotb_tool", {}, json.dumps({"status": "error"})),
    ))
    assert sv.verdict == "red" and sv.checks_run == 1


def test_no_verification_at_all():
    assert cal.self_verdict_from_events(_events(
        ("write_file", {"filename": "d.v"}, "ok"))).verdict == "none"


def test_the_shipped_example_logs_parse():
    """Real recorded logs (with the simulation tool's former name) read."""
    path = REPO / "examples" / "alu4" / "workspace" / "attempt_events.jsonl"
    sv = cal.self_verdict_from_events(cal.read_events(path))
    assert sv.verdict == "green" and sv.checks_run >= 1


# --- over many runs ------------------------------------------------------------------

def _run(tmp_path, name, events, grader=None, difficulty="medium"):
    run_dir = tmp_path / "runs" / name
    ws = tmp_path / "ws" / name
    run_dir.mkdir(parents=True)
    ws.mkdir(parents=True)
    (ws / "attempt_events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    (run_dir / "sc_workspace_ref.json").write_text(json.dumps({"workspace": str(ws)}), encoding="utf-8")
    (run_dir / "run_config.json").write_text(
        json.dumps({"problem": {"id": name, "difficulty": difficulty}}), encoding="utf-8")
    if grader is not None:
        (run_dir / "run_summary.json").write_text(
            json.dumps({"cvdp_replay": {"passed": grader == "pass"}}), encoding="utf-8")
    return run_dir


def test_the_confusion_matrix_and_rates(tmp_path):
    green = _events(("cocotb_tool", {}, COCOTB_PASS))
    red = _events(("cocotb_tool", {}, COCOTB_FAIL))
    stale = _events(("cocotb_tool", {}, COCOTB_PASS), ("edit_file", {"filename": "d.v"}, "ok"))
    dirs = [
        _run(tmp_path, "a", green, "pass", "easy"),
        _run(tmp_path, "b", green, "fail", "hard"),      # false pass
        _run(tmp_path, "c", stale, "fail", "hard"),      # stale green, false pass
        _run(tmp_path, "d", red, "fail", "medium"),      # caught
        _run(tmp_path, "e", red, "pass", "medium"),      # false alarm
        _run(tmp_path, "f", green, None),                # ungraded
        _run(tmp_path, "g", [], "pass"),                 # never verified
    ]
    report = cal.calibrate([cal.record_for_run(d, {}) for d in dirs])
    assert report["matrix"] == {"true_pass": 1, "false_pass": 2, "caught_fail": 1, "false_alarm": 1}
    assert report["scored"] == 5
    assert report["self_pass_precision"] == pytest.approx(1 / 3, abs=1e-3)
    assert report["failures_caught_by_own_checks"] == pytest.approx(1 / 3, abs=1e-3)
    assert report["false_pass_rate_by_difficulty"]["hard"]["rate"] == 1.0
    assert report["false_pass_rate_by_difficulty"]["easy"]["rate"] == 0.0
    assert report["false_passes"] == ["b", "c"]
    assert report["stale_greens"] == ["c"]
    assert report["ungraded"] == ["f"]
    assert report["unverified"] == ["g"]

    md = cal.render_markdown(report)
    assert "| **Agent believed PASS** | 1 | **2** (false pass) |" in md
    assert "Self-pass precision:** 33%" in md


def test_a_verdicts_file_supplies_grader_and_difficulty(tmp_path):
    run = _run(tmp_path, "p1", _events(("cocotb_tool", {}, COCOTB_PASS)), grader=None, difficulty=None)
    vfile = tmp_path / "FINAL_MANIFEST.json"
    vfile.write_text(json.dumps([{"problem": "p1", "verdict": "FAIL", "difficulty": "hard"}]),
                     encoding="utf-8")
    rec = cal.record_for_run(run, cal.load_verdicts(vfile))
    assert (rec.grader, rec.difficulty, rec.outcome) == ("fail", "hard", "false_pass")


def test_the_shipped_final_manifest_loads_as_verdicts():
    verdicts = cal.load_verdicts(REPO / "bench-orchestrator" / "final_runs" / "FINAL_MANIFEST.json")
    assert len(verdicts) == 92
    assert sum(v["verdict"] == "pass" for v in verdicts.values()) == 60


def test_cli_prints_markdown_and_writes_json(tmp_path, capsys):
    run = _run(tmp_path, "x", _events(("cocotb_tool", {}, COCOTB_PASS)), "pass")
    out = tmp_path / "calib.json"
    assert cal.main([str(run), "--json", str(out)]) == 0
    assert "# Self-verification calibration" in capsys.readouterr().out
    assert json.loads(out.read_text(encoding="utf-8"))["matrix"]["true_pass"] == 1


def test_every_run_summary_carries_the_self_verdict(tmp_path):
    run = _run(tmp_path, "s", _events(("cocotb_tool", {}, COCOTB_FAIL)), "fail")
    ws = tmp_path / "ws" / "s"
    summary = make_run_summary(run, {"problem": {"id": "s"}}, "completed", 0, ws, [])
    assert summary["self_verification"]["verdict"] == "red"
    assert make_run_summary(run, {}, "completed", 0, None, [])["self_verification"] is None


# --- review findings -----------------------------------------------------------------

def test_a_truncated_passing_cocotb_record_still_reads_as_a_pass():
    """attempt_logger cuts results at 4,000 chars; the JSON no longer parses,
    and its '"failed": 0' must not be read as a FAILED verdict."""
    payload = json.dumps({"status": "test_passed", "passed": 3, "failed": 0,
                          "output_tail": "x" * 5000})
    logged = payload[:4000] + "\n...(truncated)"
    assert cal.verdict_of("cocotb_tool", logged, "success") == "pass"


@pytest.mark.parametrize("tool", ["run_simulation", "sby_tool", "cocotb_tool"])
def test_a_structured_error_is_never_a_design_verdict(tool):
    assert cal.verdict_of(tool, json.dumps({"status": "error"}), "success") is None


@pytest.mark.parametrize("text, expected", [
    ("Simulation PASSED (0 failed assertions)", "pass"),
    ("SBY Formal PASSED ✅ — property proven.\nOutput:\n... FAILED to open cache, retried", "pass"),
    ("Lint FAILED — 1 error(s)", "fail"),
])
def test_prose_verdicts_are_read_from_the_verdict_line(text, expected):
    assert cal.verdict_of("sby_tool", text, "success") == expected


def test_a_replay_without_a_boolean_verdict_is_ungraded(tmp_path):
    run = _run(tmp_path, "n", _events(("cocotb_tool", {}, COCOTB_PASS)))
    (run / "run_summary.json").write_text(json.dumps({"cvdp_replay": {"passed": None}}), encoding="utf-8")
    assert cal.record_for_run(run, {}).grader is None


def test_a_rejected_edit_does_not_make_a_green_stale():
    sv = cal.self_verdict_from_events(_events(
        ("cocotb_tool", {}, COCOTB_PASS),
        ("edit_file", {"filename": "d.v"}, json.dumps({"success": False, "message": "no match"})),
    ))
    assert sv.verdict == "green"


def test_a_unified_diff_edit_makes_a_green_stale():
    sv = cal.self_verdict_from_events(_events(
        ("cocotb_tool", {}, COCOTB_PASS),
        ("edit_file", {"unified_diff": "--- a/rtl/d.v"},
         json.dumps({"success": True, "files_changed": ["rtl/d.v"]})),
    ))
    assert sv.verdict == "stale-green" and sv.writes_after_last_check == ["rtl/d.v"]


def test_stale_greens_are_a_visible_sub_count(tmp_path):
    stale = _events(("cocotb_tool", {}, COCOTB_PASS), ("edit_file", {"filename": "d.v"}, "ok"))
    report = cal.calibrate([cal.record_for_run(_run(tmp_path, "s1", stale, "fail"), {})])
    assert report["stale_in_matrix"] == {"true_pass": 0, "false_pass": 1}
    assert "of which stale" in cal.render_markdown(report)


def test_the_cli_warns_about_missing_dirs_and_unmatched_verdicts(tmp_path, capsys):
    run = _run(tmp_path, "zz", _events(("cocotb_tool", {}, COCOTB_PASS)))
    vfile = tmp_path / "v.json"
    vfile.write_text(json.dumps([{"problem": "other", "verdict": "PASS"}]), encoding="utf-8")
    cal.main([str(run), str(tmp_path / "nope"), "--verdicts", str(vfile)])
    err = capsys.readouterr().err
    assert "nope is not a directory" in err
    assert "only 0 of 1 runs matched" in err
