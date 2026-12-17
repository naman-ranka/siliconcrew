"""A synthesis flow that ran to completion but failed one of its own checks is
a FAILED run in the report and the Runs list, not a green "passed" one with a
red row (persona round 2: synth_0003 at 0.7 ns, slack -0.12 ns, read
"synth_0003 passed" with a green dot). The tool layer keeps its locked
semantics: the run index still says "completed"."""
import json
import os

from src.api.actions import _synth_to_run
from src.reports.adapters import synth_result, synth_verdict_status


def _item(auto_checks, status="completed"):
    return {
        "run_id": "synth_0003",
        "status": status,
        "current_stage": "finish",
        "top_module": "alu4",
        "auto_checks": auto_checks,
        "check_notes": "timing not met: setup slack -0.12 ns",
        "summary_metrics": {"cell_count": 237, "worst_slack_ns": -0.12, "timing_met": False},
    }


def _workspace(tmp_path):
    run_dir = tmp_path / "synth_runs" / "synth_0003"
    run_dir.mkdir(parents=True)
    (run_dir / "run_meta.json").write_text(json.dumps({"max_stage": "finish"}))
    return str(tmp_path)


def test_verdict_status_rule():
    assert synth_verdict_status("passed", {"timing": "fail", "signoff": "pass"}) == "failed"
    assert synth_verdict_status("passed", {"timing": "pass", "equiv": "skip"}) == "passed"
    assert synth_verdict_status("passed", None) == "passed"
    assert synth_verdict_status("running", {"timing": "fail"}) == "running"
    assert synth_verdict_status("failed", {"timing": "pass"}) == "failed"


def test_report_result_fails_and_names_the_check(tmp_path):
    ws = _workspace(tmp_path)
    r = synth_result(ws, _item({"constraints": "pass", "timing": "fail", "signoff": "pass"}), {})
    assert r is not None
    assert r.status == "failed"
    assert r.note == "flow completed; failed check: timing"
    # The checks still describe the finished flow: timing is the red row, and
    # nothing is relabelled as "run failed at finish".
    by_id = {c.id: c for c in r.checks}
    assert by_id["timing"].verdict == "fail"
    assert by_id["signoff"].verdict == "pass"
    assert r.metrics  # a finished flow keeps its numbers


def test_report_result_passes_when_checks_pass(tmp_path):
    ws = _workspace(tmp_path)
    r = synth_result(ws, _item({"constraints": "pass", "timing": "pass", "signoff": "pass"}), {})
    assert r is not None and r.status == "passed" and r.note is None


def test_runs_list_status_agrees(tmp_path):
    ws = _workspace(tmp_path)
    failed = _synth_to_run(ws, _item({"timing": "fail"}))
    assert failed["status"] == "failed" and failed["failedChecks"] == ["timing"]
    # A flow that CRASHED is failed too, but not because of a check: the
    # Runs row must keep "failed @ <stage>" (no failedChecks).
    assert _synth_to_run(ws, _item({"timing": "skip"}, status="failed"))["failedChecks"] == []
    assert _synth_to_run(ws, _item({"timing": "pass"}))["status"] == "passed"
    assert _synth_to_run(ws, _item({"timing": "fail"}, status="running"))["status"] == "running"


def test_equivalence_fail_alone_does_not_flip_the_run():
    # Equivalence stays a red row, not a failed run (its sky130 failures have
    # often been tool problems). Pinned so a change here is deliberate.
    assert synth_verdict_status("passed", {"equiv": "fail", "timing": "pass"}) == "passed"
    assert synth_verdict_status("passed", {"signoff": "fail"}) == "failed"


def test_frontend_refresh_rule_matches_the_backend_list():
    # frontend/lib/runVerdict.ts mirrors _RUN_FAILING_CHECKS for the row
    # Refresh path; the two lists must not drift.
    import re
    from pathlib import Path

    from src.reports.adapters import _RUN_FAILING_CHECKS

    ts = (Path(__file__).resolve().parents[1] / "frontend" / "lib" / "runVerdict.ts").read_text()
    m = re.search(r"RUN_FAILING_CHECKS = \[([^\]]*)\]", ts)
    assert m, "RUN_FAILING_CHECKS not found in runVerdict.ts"
    assert tuple(re.findall(r'"([a-z_]+)"', m.group(1))) == tuple(_RUN_FAILING_CHECKS)
