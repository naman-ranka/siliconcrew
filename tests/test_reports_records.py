"""Event-backed records (src/reports/record.py): one ``tool_record`` per lint
on every surface, and every other reader of attempt_events.jsonl ignores them."""
import json
import os
import re

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

import src.api.actions as actions_mod
from src.api.actions import build_actions_router
from src.reports.design_report import design_report, run_report
from src.reports.record import RECORD_EVENT, emit_record, read_records
from src.reports.model import Result
from src.utils.attempt_logger import EVENTS_FILE, log_tool_call, log_tool_result
from tests.support import report_seed as seed

SID = "sess-records"


def _events(ws):
    path = os.path.join(ws, EVENTS_FILE)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def _records(ws):
    return [e for e in _events(ws) if e.get("event_type") == RECORD_EVENT]


def _fake_linter(files, cwd, engine="auto", **kw):
    return seed.lint_result(True, engine="verilator",
                            files_read=[os.path.relpath(f, cwd) for f in files])


@pytest.fixture()
def client(tmp_path):
    base = str(tmp_path)

    def resolve(session_id):
        ws = os.path.join(base, session_id)
        os.makedirs(ws, exist_ok=True)
        return ws

    app = FastAPI()
    app.include_router(build_actions_router(resolve))
    ws = resolve(SID)
    seed.seed_design(ws)
    return TestClient(app), ws


# ------------------------------------------------------- one per surface --

def test_agent_wrapper_lint_emits_one_record_and_names_it(tmp_path, monkeypatch):
    wrappers = pytest.importorskip("src.tools.wrappers")
    ws = str(tmp_path)
    seed.seed_design(ws)
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: ws)
    monkeypatch.setattr(wrappers, "current_session_id", lambda: "s1")
    monkeypatch.setattr(wrappers, "run_linter", _fake_linter)
    out = wrappers.linter_tool.func(verilog_files=["demo.v"])
    recs = _records(ws)
    assert len(recs) == 1
    rid = recs[0]["record_id"]
    assert out.endswith(f"(record: {rid})")
    r = run_report(ws, rid)["result"]
    assert r["kind"] == "lint" and r["tool"] == "linter_tool"
    assert r["checks"][0]["verdict"] == "pass" and r["checks"][0]["scope"] == "design"


def test_rest_lint_emits_one_record(client, monkeypatch):
    c, ws = client
    monkeypatch.setattr(actions_mod, "run_linter", _fake_linter)
    r = c.post(f"/api/workspace/{SID}/lint", json={})
    assert r.status_code == 200, r.text
    recs = _records(ws)
    assert len(recs) == 1
    assert r.json()["recordId"] == recs[0]["record_id"]


def test_invoke_lint_emits_one_record(client, monkeypatch):
    wrappers = pytest.importorskip("src.tools.wrappers")
    c, ws = client
    monkeypatch.setattr(wrappers, "run_linter", _fake_linter)
    r = c.post(f"/api/workspace/{SID}/invoke",
               json={"tool": "linter_tool", "arguments": {"verilog_files": ["demo.v"]}})
    assert r.status_code == 200, r.text
    recs = _records(ws)
    assert len(recs) == 1
    assert f"(record: {recs[0]['record_id']})" in r.json()["result"]


def test_no_engine_emits_nothing(client, monkeypatch):
    c, ws = client
    monkeypatch.setattr(actions_mod, "run_linter", lambda *a, **k: {
        "success": False, "unavailable": True, "engine": None, "stderr": "no lint engine",
        "diagnostics": []})
    c.post(f"/api/workspace/{SID}/lint", json={})
    assert _records(ws) == []


def test_the_record_survives_the_reply_cut(tmp_path):
    """The record is a separate event, not part of the 4000-char reply text."""
    ws = str(tmp_path)
    many = [{"file": "rtl/demo.v", "line": i, "severity": "warning", "message": "w" * 80}
            for i in range(150)]
    res = dict(seed.lint_result(True), diagnostics=many)
    from src.reports.producers import emit_lint

    rid = emit_lint(ws, res, ["rtl/demo.v"])
    r = run_report(ws, rid)["result"]
    assert r["findings"]["total"] == 150 and len(r["findings"]["items"]) == 150


# ------------------------------------------- other readers ignore records --

def _mixed_log(ws):
    log_tool_call(ws, "s1", "agent", "linter_tool", {"verilog_files": ["demo.v"]}, tool_call_id="c1")
    emit_record(ws, Result(id="lint-0000abcd", kind="lint", tool="linter_tool", status="passed",
                           finished_at=seed.iso()))
    log_tool_result(ws, "s1", "agent", "linter_tool", "Lint clean.", status="success", tool_call_id="c1")
    emit_record(ws, Result(id="lint-0000abce", kind="lint", tool="linter_tool", status="failed",
                           finished_at=seed.iso(1)))


def test_activity_feed_ignores_records(tmp_path):
    from src.api.activity import read_activity

    ws = str(tmp_path)
    _mixed_log(ws)
    events = read_activity(ws)["events"]
    assert len(events) == 1
    assert events[0]["tool"] == "linter_tool" and events[0]["status"] == "ok"


def test_activity_endpoint_ignores_records(client):
    c, ws = client
    _mixed_log(ws)
    r = c.get(f"/api/workspace/{SID}/activity")
    assert r.status_code == 200, r.text
    body = r.json()
    events = body.get("events", body.get("data", {}).get("events") if isinstance(body.get("data"), dict) else None)
    assert events is not None, body
    assert [e["tool"] for e in events] == ["linter_tool"]


def test_attempt_summary_ignores_records(tmp_path):
    ws = str(tmp_path)
    _mixed_log(ws)
    with open(os.path.join(ws, "attempt_log.json"), encoding="utf-8") as f:
        summary = json.load(f)
    # One attempt, the lint call counted once, and the failed record did not
    # turn it into a failure.
    assert summary["attempt_count"] == 1
    assert summary["attempts"][0]["rtl_lint"] != "fail"


def test_loop_guard_and_attempt_readers_tolerate_a_record_only_log(tmp_path):
    from src.utils.attempt_logger import _write_summary

    ws = str(tmp_path)
    emit_record(ws, Result(id="lint-0000abcd", kind="lint", tool="linter_tool", status="passed"))
    _write_summary(ws, "s1")
    with open(os.path.join(ws, "attempt_log.json"), encoding="utf-8") as f:
        assert json.load(f)["attempt_count"] == 0


# ----------------------------------------------------------- robustness --

def test_malformed_record_lines_are_skipped_not_fatal(tmp_path):
    ws = str(tmp_path)
    good = emit_record(ws, Result(id="lint-0000abcd", kind="lint", tool="linter_tool",
                                  status="passed", finished_at=seed.iso()))
    with open(os.path.join(ws, EVENTS_FILE), "a", encoding="utf-8") as f:
        f.write("{not json\n")
        f.write(json.dumps({"event_type": RECORD_EVENT, "record": "a string"}) + "\n")
        f.write(json.dumps({"event_type": RECORD_EVENT, "record": {"id": "../bad", "kind": "x",
                                                                   "tool": "t", "status": "passed"}}) + "\n")
        f.write(json.dumps({"event_type": RECORD_EVENT, "record": {"id": "ok", "kind": "x",
                                                                   "tool": "t", "status": "weird"}}) + "\n")
        f.write(json.dumps({"event_type": RECORD_EVENT}) + "\n")
    assert [r.id for r in read_records(ws)] == [good]
    design_report(ws)   # does not raise
    from src.api.activity import read_activity

    read_activity(ws)


def test_emit_never_raises_and_returns_none_without_a_workspace(tmp_path):
    r = Result(id="lint-0000abcd", kind="lint", tool="linter_tool", status="passed")
    assert emit_record(str(tmp_path / "gone"), r) is None
    assert emit_record("", r) is None


def test_record_ids_in_replies_are_citable():
    from src.reports.record import record_line

    assert re.fullmatch(r"\n\(record: lint-[0-9a-f]{8}\)", record_line("lint-0123abcd"))
    assert record_line(None) == ""


def test_activity_event_names_its_record_even_when_the_reply_is_cut():
    """The reply text is truncated in the log; the row must still open its report."""
    from src.api.activity import build_activity_events

    events = build_activity_events([
        {"event_type": "tool_call", "tool": "linter_tool", "ts": "2026-01-01T00:00:00+00:00", "tool_call_id": "c1"},
        {"event_type": "tool_record", "tool": "linter_tool", "ts": "2026-01-01T00:00:01+00:00",
         "record_id": "lint-0a1b2c3d", "record": {}},
        {"event_type": "tool_result", "tool": "linter_tool", "ts": "2026-01-01T00:00:02+00:00",
         "tool_call_id": "c1", "result": "x" * 5000},
        {"event_type": "tool_record", "tool": "cocotb_tool", "ts": "2026-01-01T00:00:02+00:00",
         "record_id": "sim.cocotb-11223344", "record": {}},
        {"event_type": "tool_result", "tool": "cocotb_tool", "ts": "2026-01-01T00:00:03+00:00",
         "result": '{"ok": true, "record": "sim.cocotb-11223344"}'},
    ])
    assert [e["recordId"] for e in events] == ["lint-0a1b2c3d", "sim.cocotb-11223344"]
