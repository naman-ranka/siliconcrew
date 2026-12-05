"""Wave C adversarial review: the consumer surfaces the metrics fix didn't reach.

B-1 was the blocking one: the design report kept its own copy of the target
echo in an arithmetic fallback, so a run that get_synthesis_metrics honestly
reports as "no slack data" still rendered "Met ... 100.0 MHz".

Ported to the report record (src/reports) when the Markdown report was
deleted. Carried over: a clamped-only report gives NO timing verdict, NO
frequency, keeps the clamped number labelled as clamped, and states why; an
unconstrained design says so instead of claiming met; a real-slack run is not
muted by the gate. The attempt-logger cases below are unchanged. Dropped as
Markdown-only: the "Timing requirement MET" sentence and table wording.
"""
import json

import pytest

from src.reports.design_report import design_report, read_result
from src.utils.attempt_logger import _extract_synth_metrics
from tests.support import report_seed as seed


# --- B-1: the report's own copy of the target echo ---------------------------

def test_clamped_only_report_states_no_verdict_and_no_frequency(tmp_path):
    """1000/(target - 0.0) IS the target. The report must not state a timing
    verdict or a frequency it cannot justify — get_synthesis_metrics already
    returns fmax null for this exact run."""
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.CLAMPED_ONLY_FINISH)
    r = read_result(ws, "synth_0001")
    timing = r.check("timing")
    assert timing.verdict == "none"
    assert r.metric("fmax") is None and r.metric("min_period") is None
    assert all(m.value != pytest.approx(100.0) for m in r.metrics if m.unit == "MHz")
    # The clamped number is still shown — labelled for what it is.
    assert "clamped" in r.metric("wns").qualifier
    # ...and the reason there is no verdict is stated, not left blank.
    assert "clamp" in timing.detail.lower()
    rep = design_report(ws)
    assert rep["spec"] == []   # no measured period, so no spec comparison
    assert not [m for m in rep["metrics"]["items"] if m["unit"] in ("MHz",) or m["id"] == "min_period"]


def test_unconstrained_report_says_so_instead_of_claiming_met(tmp_path):
    """Pre-fix (src/reports) the reason given was the clamp, which is not why."""
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.UNCONSTRAINED_FINISH)
    r = read_result(ws, "synth_0001")
    timing = r.check("timing")
    assert timing.verdict == "none"
    assert "no constrained timing paths" in timing.detail.lower()
    assert r.metric("fmax") is None


def test_met_report_is_unchanged_by_the_gate(tmp_path):
    """The B-1 fix must not mute a run that DOES have real slack."""
    ws = str(tmp_path)
    seed.seed_synth(ws, finish=seed.MET_FINISH)
    r = read_result(ws, "synth_0001")
    assert r.check("timing").verdict == "pass"
    assert r.metric("fmax").value == pytest.approx(133.33)


# --- S-5: the same nesting bug as C6, in the attempt summary -----------------

def test_attempt_logger_reads_nested_ppa():
    """get_synthesis_metrics' JSON nests PPA under "metrics"; reading the
    wrapper's top level logged None for every attempt."""
    payload = json.dumps({
        "status": "ok",
        "run_id": "synth_0001",
        "metrics": {"wns_ns": -0.25, "tns_ns": -1.5, "worst_slack_ns": -0.25},
    })
    wns, tns = _extract_synth_metrics(payload)
    assert wns == pytest.approx(-0.25)
    assert tns == pytest.approx(-1.5)


def test_attempt_logger_still_reads_a_flat_payload():
    """Older logged results (and the hand-saved metrics file) are flat — keep
    reading them."""
    wns, tns = _extract_synth_metrics(json.dumps({"wns_ns": 0.5, "tns_ns": 0.0}))
    assert wns == pytest.approx(0.5)
    assert tns == pytest.approx(0.0)


def test_attempt_logger_reads_the_isolated_run_verdict():
    """An isolated sim's top-level ``status`` is the RUN verdict (passed/failed);
    the simulation verdict is ``simStatus``. Reading only the top level scored a
    passing run as "unknown" — the run happened and the attempt log said nothing
    about it. Both shapes must resolve."""
    from src.utils.attempt_logger import _extract_sim_status

    assert _extract_sim_status(json.dumps({
        "status": "passed", "simStatus": "test_passed", "mode": "rtl",
    })) == ("rtl", "pass")
    assert _extract_sim_status(json.dumps({
        "status": "failed", "simStatus": "compile_failed", "mode": "post_synth",
    })) == ("post_synth", "fail")
    # The pre-isolation shape (status IS the sim verdict) still reads.
    assert _extract_sim_status(json.dumps({"status": "test_passed", "mode": "rtl"})) == ("rtl", "pass")
