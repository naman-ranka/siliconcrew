"""Report notes: append-only storage, keying by actor kind, the outdated rule
(state at write), unavailable evidence, and file protection."""
import json
import os
import shutil
import threading

import pytest

from src.reports import notes as N
from src.reports.design_report import design_report, run_report
from src.utils.actor_context import actor_scope
from tests.support import report_seed as seed


@pytest.fixture()
def ws(tmp_path):
    w = str(tmp_path / "ws")
    os.makedirs(w)
    seed.seed_design(w)
    seed.seed_synth(w, inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass", "equiv": "skip"})
    seed.seed_sim(w, inputs=["rtl/demo.v", "tb/demo_tb.v"], created_at=seed.iso(2))
    return w


def _write(ws, key, body, kind="analysis", actor="agent", anchor=None):
    with actor_scope(actor, "claude-x" if actor == "agent" else None, "chat" if actor == "agent" else "rest"):
        return N.write_note(ws, key, kind, body, anchor)


def _notes(ws):
    return design_report(ws)["notes"]


def _by(ws, actor, key):
    return next(n for n in _notes(ws) if n["author"]["actor"] == actor and n["key"] == key)


# ------------------------------------------------------------------- keying --

def test_agent_and_user_summaries_coexist_and_the_agents_leads(ws):
    _write(ws, "summary", "user view", kind="summary", actor="user")
    _write(ws, "risk-1", "risk {{synth_0001:check.timing}}", kind="risk")
    _write(ws, "summary", "agent view", kind="summary")
    notes = _notes(ws)
    assert [(n["author"]["actor"], n["key"]) for n in notes] == [
        ("agent", "summary"), ("user", "summary"), ("agent", "risk-1")]


def test_the_same_actor_and_key_replaces(ws):
    _write(ws, "k", "first")
    _write(ws, "k", "second")
    assert [n["body"] for n in _notes(ws)] == ["second"]
    with open(os.path.join(ws, N.NOTES_FILE)) as f:
        assert len(f.read().splitlines()) == 2          # history is kept


def test_removal_is_a_tombstone_for_the_callers_own_note_only(ws):
    _write(ws, "k", "agent", actor="agent")
    _write(ws, "k", "user", actor="user")
    with actor_scope("agent"):
        N.remove_note(ws, "k")
    assert [(n["author"]["actor"], n["body"]) for n in _notes(ws)] == [("user", "user")]
    with actor_scope("agent"), pytest.raises(N.NoteError, match="no note"):
        N.remove_note(ws, "k")
    _write(ws, "k", "again")
    assert {n["body"] for n in _notes(ws)} == {"user", "again"}


def test_unset_context_writes_as_unknown_never_agent(ws):
    e = N.write_note(ws, "k", "analysis", "who am i")
    assert e.author.actor == "unknown" and e.actor_kind == "unknown"
    assert _notes(ws)[0]["author"] == {"actor": "unknown", "model": None, "surface": None}


def test_two_interleaved_writers_both_survive(ws):
    errors = []

    def writer(actor):
        try:
            with actor_scope(actor):
                for i in range(40):
                    N.write_note(ws, f"{actor}-{i}", "analysis", f"{actor} note {i} " + "x" * 2000)
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(a,)) for a in ("agent", "user")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    with open(os.path.join(ws, N.NOTES_FILE)) as f:
        lines = f.read().splitlines()
    assert len(lines) == 80 and all(json.loads(ln) for ln in lines)
    assert len(N.current_notes(ws)) == 80


def test_malformed_and_disagreeing_lines_are_skipped(ws):
    _write(ws, "ok", "fine")
    with open(os.path.join(ws, N.NOTES_FILE), "a") as f:
        f.write("not json\n")
        f.write(json.dumps({"op": "put", "key": "bad", "actor_kind": "user", "kind": "analysis",
                            "body": "x", "author": {"actor": "agent"}, "written_at": "t"}) + "\n")
        f.write(json.dumps({"op": "put", "key": "bad2", "actor_kind": "root", "kind": "analysis",
                            "body": "x", "author": {"actor": "root"}, "written_at": "t"}) + "\n")
        f.write(json.dumps({"op": "put", "key": "bad3", "actor_kind": "user", "kind": "verdict",
                            "body": "x", "author": {"actor": "user"}, "written_at": "t"}) + "\n")
    assert [n["key"] for n in _notes(ws)] == ["ok"]


# ----------------------------------------------------------------- outdated --

def test_a_note_goes_outdated_when_its_current_run_goes_stale(ws):
    _write(ws, "k", "area {{synth_0001:metric.area}}")
    assert _by(ws, "agent", "k")["outdated"] is False
    seed.write(os.path.join(ws, "rtl/demo.v"), seed.DUT + "// edited\n")
    n = _by(ws, "agent", "k")
    assert n["outdated"] is True and "synth_0001 is now stale" in n["outdated_reason"]
    assert n["evidence"] == [{"ref": "synth_0001", "state_at_write": "current", "state_now": "stale"}]
    assert n["resolved"]["synth_0001:metric.area"]["freshness"] == "stale"


def test_a_note_goes_outdated_when_a_newer_run_takes_its_row(ws):
    _write(ws, "k", "sim {{sim_0001:check.sim.rtl}}")
    seed.seed_sim(ws, "sim_0002", passed=False, inputs=["rtl/demo.v", "tb/demo_tb.v"], created_at=seed.iso(5))
    n = _by(ws, "agent", "k")
    assert n["outdated"] is True and "sim_0002 now holds the sim.rtl row" in n["outdated_reason"]


def test_a_note_about_history_is_never_outdated_by_this_rule(ws):
    seed.write(os.path.join(ws, "rtl/demo.v"), seed.DUT + "// v2\n")   # synth_0001 is stale now
    e = _write(ws, "k", "back then {{synth_0001:metric.area}}")
    assert e.evidence[0].state_at_write == "stale"
    seed.write(os.path.join(ws, "rtl/demo.v"), seed.DUT + "// v3\n")
    n = _by(ws, "agent", "k")
    assert n["outdated"] is False and n["evidence"][0]["state_now"] == "stale"


def test_a_cited_file_that_changes_outdates_the_note(ws):
    _write(ws, "k", "see ![[rtl/demo.v]]", anchor="rtl/demo.v:1")
    seed.write(os.path.join(ws, "rtl/demo.v"), seed.DUT + "// edited\n")
    n = _by(ws, "agent", "k")
    assert n["outdated"] and n["outdated_reason"] == "rtl/demo.v changed"
    assert {"file": "rtl/demo.v", "line": 1, "state_at_write": "current", "state_now": "changed"} in n["evidence"]


def test_evidence_that_no_longer_resolves_is_unavailable_not_an_error(ws):
    _write(ws, "k", "{{sim_0001:check.sim.rtl}} ![[sim_0001:checks]] ![[tb/demo_tb.v]]")
    shutil.rmtree(os.path.join(ws, "sim_runs"))
    os.remove(os.path.join(ws, "tb/demo_tb.v"))
    n = _by(ws, "agent", "k")
    assert n["outdated"] is False
    assert {e.get("state_now") for e in n["evidence"]} == {"unavailable"}
    assert all(v["available"] is False for v in n["resolved"].values())


# ------------------------------------------------------------ payload shape --

def test_measured_payload_is_identical_with_and_without_notes(ws):
    before = design_report(ws)
    _write(ws, "summary", "{{synth_0001:metric.area}}", kind="summary")
    after = design_report(ws)
    before.pop("notes"), after.pop("notes")
    assert json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True)


def test_run_report_carries_the_notes_anchored_to_it(ws):
    _write(ws, "a", "about synth", anchor="synth_0001")
    _write(ws, "b", "about the sim check", anchor="sim_0001:check.sim.rtl")
    _write(ws, "c", "unanchored {{synth_0001:metric.area}}")
    assert [n["key"] for n in run_report(ws, "synth_0001")["notes"]] == ["a"]
    assert [n["key"] for n in run_report(ws, "sim_0001")["notes"]] == ["b"]


NOTE_KEYS = {"key", "kind", "body", "anchor", "author", "written_at", "outdated", "outdated_reason",
             "no_evidence", "evidence", "resolved"}


def test_note_payload_shape_and_no_overall_verdict_anywhere(ws):
    _write(ws, "summary", "At risk: {{synth_0001:check.timing}} ![[synth_0001:findings]]", kind="summary")
    rep = design_report(ws)
    (n,) = rep["notes"]
    assert set(n) == NOTE_KEYS
    assert set(n["author"]) == {"actor", "model", "surface"}
    assert n["resolved"]["synth_0001:check.timing"]["type"] == "check"
    assert n["resolved"]["synth_0001:findings"]["type"] == "findings"
    for banned in ("verdict", "status", "overall", "health", "score", "ready"):
        assert banned not in rep and banned not in n


# --------------------------------------------------------------- protection --

def test_every_file_write_path_refuses_the_notes_file(ws):
    from src.tools import file_ops

    _write(ws, "k", "x")
    for fn in (lambda: file_ops.write_file(ws, N.NOTES_FILE, "{}"),
               lambda: file_ops.delete_file(ws, N.NOTES_FILE)):
        with pytest.raises(ValueError, match="report notes"):
            fn()
    from src.tools.file_patch import apply_unified_patch

    out = apply_unified_patch(ws, f"--- a/{N.NOTES_FILE}\n+++ b/{N.NOTES_FILE}\n@@ -1 +1 @@\n-x\n+y\n")
    assert out["success"] is False and "report notes" in out["message"]
    assert N.NOTES_FILE in file_ops.PLATFORM_LOG_FILES


def test_template_export_redacts_host_paths_in_notes(tmp_path):
    from src.utils import templates

    w = str(tmp_path / "w")
    os.makedirs(w)
    host = "/home/alice/secret"
    with open(os.path.join(w, N.NOTES_FILE), "w") as f:
        f.write(json.dumps({"body": f"see {host}/x.v"}) + "\n")
    templates._sanitize_exported_workspace(w, redact_paths=[host])
    with open(os.path.join(w, N.NOTES_FILE)) as f:
        assert host not in f.read()
