"""Regression tests for the adversarial review of the report redesign (PR 145).

Each test names the finding it pins and fails on the code before its fix.
"""
import json
import os

import pytest

from src.reports.design_report import design_report, run_report
from tests.support import report_seed as seed


def _row(rep, cid, subject=None):
    rows = [r for r in rep["checks"] if r["id"] == cid and r["subject"] == subject]
    assert len(rows) == 1, rep["checks"]
    return rows[0]


# ---- finding 1: an STA of an OLDER netlist never shadows the newest run ----

def test_sta_of_an_older_synth_run_does_not_replace_a_newer_timing_fail(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass"})
    seed.seed_synth(ws, "synth_0002", inputs=["rtl/demo.v"], finish=seed.VIOLATING_FINISH,
                    finished_at=seed.iso(2),
                    auto_checks={"constraints": "pass", "timing": "fail", "signoff": "pass"},
                    meta={"clock_period_ns": 5.0, "effective_clock_period_ns": 5.0})
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=2.4, hold=0.1, stage="finish")
    row = _row(design_report(ws), "timing")
    assert row["verdict"] == "fail" and row["run_id"] == "synth_0002"
    # Said out loud under the row, never silently dropped.
    assert any(n.startswith("synth_0001.sta_0001:") and "synth_0001" in n for n in row["newer"])


def test_sta_of_the_row_holding_run_still_feeds_the_row_with_its_clock(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass"})
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=-0.3, hold=0.1, stage="finish")
    row = _row(design_report(ws), "timing")
    assert row["run_id"] == "synth_0001.sta_0001" and row["verdict"] == "fail"
    assert "at 10 ns" in row["detail"]


def test_sta_settles_timing_when_no_synth_run_ever_gave_a_real_verdict(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finish=seed.CLAMPED_ONLY_FINISH,
                    finished_at=seed.iso(1))
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=1.2, hold=0.1, stage="finish")
    row = _row(design_report(ws), "timing")
    assert row["run_id"] == "synth_0001.sta_0001" and row["verdict"] == "pass"


# ---- finding 9: an STA that fails timing is a failed run ----

def test_sta_run_status_is_failed_when_its_timing_check_fails(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1))
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=-1.25, hold=-0.2)
    assert run_report(ws, "synth_0001.sta_0001")["result"]["status"] == "failed"
    seed.seed_sta(ws, "synth_0001", "sta_0002", setup=1.0, hold=0.2)
    assert run_report(ws, "synth_0001.sta_0002")["result"]["status"] == "passed"


# ---- finding 2: an iverilog syntax-only run is never a lint pass ----

def test_syntax_only_run_is_its_own_check_and_never_hides_the_lint_row(tmp_path, monkeypatch):
    import src.reports.record as record_mod
    from src.reports.producers import emit_lint

    ws = str(tmp_path)
    seed.seed_design(ws)
    monkeypatch.setattr(record_mod, "now_iso", lambda: seed.iso(1))
    v = seed.lint_result(passed=False, engine="verilator", files_read=["rtl/demo.v"])
    emit_lint(ws, v, ["rtl/demo.v"], ["rtl/demo.v"])
    monkeypatch.setattr(record_mod, "now_iso", lambda: seed.iso(2))
    emit_lint(ws, seed.lint_result(passed=True, engine="iverilog"), ["rtl/demo.v"], ["rtl/demo.v"])
    rep = design_report(ws)
    lint = _row(rep, "lint")
    assert lint["verdict"] == "fail" and lint["source"] == "verilator"
    syntax = _row(rep, "syntax")
    assert syntax["verdict"] == "pass" and syntax["label"] == "Syntax"
    assert "syntax" not in {n["id"] for n in rep["not_run"]}


def test_lint_detail_does_not_repeat_the_engine(tmp_path):
    from src.reports.producers import emit_lint

    ws = str(tmp_path)
    seed.seed_design(ws)
    emit_lint(ws, seed.lint_result(passed=True, engine="verilator"), ["rtl/demo.v"], ["rtl/demo.v"])
    row = _row(design_report(ws), "lint")
    assert "verilator" not in row["detail"] and row["source"] == "verilator"


# ---- finding 3: the spec the clock came from is an input; flow params recorded ----

def _fake_synth(workspace, design_rel, top, monkeypatch, **kwargs):
    import time
    from src.tools import synthesis_manager as sm

    def fake_orfs(**kw):
        run_dir = kw["run_dir"]
        reports = os.path.join(run_dir, "orfs_reports", "sky130hd", top, "base")
        results = os.path.join(run_dir, "orfs_results", "sky130hd", top, "base")
        os.makedirs(reports, exist_ok=True)
        os.makedirs(results, exist_ok=True)
        seed.write(os.path.join(reports, "synth_stat.txt"),
                   f"Chip area for module '\\{top}': 12.34\nNumber of cells: 9\n")
        seed.write(os.path.join(results, "1_synth.odb"), "odb")
        seed.write(os.path.join(results, "1_synth.v"), f"module {top}(); endmodule")
        return {"success": True, "stdout": "", "stderr": "", "command": "fake"}

    monkeypatch.setattr(sm, "_run_orfs", fake_orfs)
    monkeypatch.setattr(sm, "_run_orfs_targets", fake_orfs)
    started = sm.start_synthesis_job(workspace=workspace, verilog_files=[os.path.join(workspace, design_rel)],
                                     top_module=top, max_stage="synth", **kwargs)
    for _ in range(400):
        final = sm.get_synthesis_status(started["run_id"], workspace=workspace)
        if final["status"] in {"completed", "failed"}:
            break
        time.sleep(0.05)
    return started["run_id"]


def _write_spec(ws, period):
    from src.tools.spec_manager import DesignSpec, PortSpec, save_yaml_file

    save_yaml_file(DesignSpec(module_name="demo", description="d", clock_period_ns=period,
                              ports=[PortSpec(name="clk", direction="input"),
                                     PortSpec(name="q", direction="output")]),
                   os.path.join(ws, "demo_spec.yaml"))


def test_editing_the_spec_clock_target_makes_the_synth_run_stale(tmp_path, monkeypatch):
    from src.reports.design_report import read_result
    from src.reports.inputs import Freshness

    ws = str(tmp_path)
    seed.seed_design(ws)
    _write_spec(ws, 10.0)
    run_id = _fake_synth(ws, "rtl/demo.v", "demo", monkeypatch, core_margin=3.5)
    r = read_result(ws, run_id)
    assert {"path": "demo_spec.yaml", "role": "spec"}.items() <= next(
        f for f in r.model_dump()["inputs"]["files"] if f["path"] == "demo_spec.yaml").items()
    assert r.inputs.params["core_margin"] == 3.5
    assert "aspect_ratio" in r.inputs.params
    assert Freshness(ws).of(r, {})[0] == "current"
    _write_spec(ws, 2.0)
    state, reason = Freshness(ws).of(r, {})
    assert state == "stale" and "demo_spec.yaml changed" in reason


def test_bypass_mode_never_read_the_spec_so_it_is_not_an_input(tmp_path, monkeypatch):
    from src.reports.design_report import read_result

    ws = str(tmp_path)
    seed.seed_design(ws)
    _write_spec(ws, 10.0)
    run_id = _fake_synth(ws, "rtl/demo.v", "demo", monkeypatch, constraints_mode="bypass")
    paths = [f.path for f in read_result(ws, run_id).inputs.files]
    assert paths == ["rtl/demo.v"]


# ---- findings 4 and 13: a record pairs with its OWN call ----

def _lint_calls(records_between):
    call = lambda c, f: {"event_type": "tool_call", "tool": "linter_tool", "tool_call_id": c,
                         "ts": "2026-01-01T00:00:00+00:00", "source": "agent",
                         "arguments": {"verilog_files": [f]}}
    return [call("A", "a.v"), call("B", "b.v")] + records_between


def test_concurrent_calls_of_one_tool_each_get_the_record_their_reply_names():
    from src.api.activity import build_activity_events

    recs = _lint_calls([
        {"event_type": "tool_record", "tool": "linter_tool", "record_id": "lint-bbbbbbbb", "ts": "t"},
        {"event_type": "tool_record", "tool": "linter_tool", "record_id": "lint-aaaaaaaa", "ts": "t"},
        {"event_type": "tool_result", "tool": "linter_tool", "tool_call_id": "B", "status": "success",
         "result": "Lint PASSED (b.v)\n(record: lint-bbbbbbbb)", "ts": "t"},
        {"event_type": "tool_result", "tool": "linter_tool", "tool_call_id": "A", "status": "error",
         "result": "Lint FAILED (a.v)\n(record: lint-aaaaaaaa)", "ts": "t"},
    ])
    got = {e["id"]: e["recordId"] for e in build_activity_events(recs)}
    assert got == {"A": "lint-aaaaaaaa", "B": "lint-bbbbbbbb"}


def test_a_record_that_names_its_call_id_pairs_by_id_even_with_a_cut_reply():
    from src.api.activity import build_activity_events

    recs = _lint_calls([
        {"event_type": "tool_record", "tool": "linter_tool", "record_id": "lint-aaaaaaaa",
         "tool_call_id": "A", "ts": "t"},
        {"event_type": "tool_record", "tool": "linter_tool", "record_id": "lint-bbbbbbbb",
         "tool_call_id": "B", "ts": "t"},
        {"event_type": "tool_result", "tool": "linter_tool", "tool_call_id": "A", "result": "x" * 5000, "ts": "t"},
        {"event_type": "tool_result", "tool": "linter_tool", "tool_call_id": "B", "result": "y" * 5000, "ts": "t"},
    ])
    got = {e["id"]: e["recordId"] for e in build_activity_events(recs)}
    assert got == {"A": "lint-aaaaaaaa", "B": "lint-bbbbbbbb"}


def test_a_scraped_record_id_must_exist_and_belong_to_the_same_tool():
    from src.api.activity import build_activity_events

    recs = [
        {"event_type": "tool_record", "tool": "linter_tool", "record_id": "lint-aaaaaaaa", "ts": "t"},
        {"event_type": "tool_result", "tool": "read_file", "tool_call_id": "R",
         "result": "file says (record: lint-aaaaaaaa)", "ts": "t"},
        {"event_type": "tool_result", "tool": "linter_tool", "tool_call_id": "L",
         "result": "(record: lint-ffffffff)", "ts": "t"},
    ]
    got = {e["id"]: e["recordId"] for e in build_activity_events(recs)}
    assert got == {"R": None, "L": None}


def test_emit_record_carries_the_running_tool_call_id(tmp_path):
    from src.reports.producers import emit_lint
    from src.utils.actor_context import tool_call_scope
    from src.utils.attempt_logger import _read_events

    ws = str(tmp_path)
    seed.seed_design(ws)
    with tool_call_scope("call-42"):
        rid = emit_lint(ws, seed.lint_result(True), ["rtl/demo.v"], ["rtl/demo.v"])
    ev = [e for e in _read_events(os.path.join(ws, "attempt_events.jsonl"))
          if e.get("event_type") == "tool_record"]
    assert ev[-1]["record_id"] == rid and ev[-1]["tool_call_id"] == "call-42"


def test_the_rest_path_binds_the_logged_call_id_for_the_tool(tmp_path, monkeypatch):
    import contextvars

    from src.api import actions
    from src.utils.actor_context import current_tool_call_id

    seen = {}
    monkeypatch.setattr(actions, "log_tool_call", lambda *a, **k: seen.setdefault("logged", k.get("tool_call_id")))

    def run():
        cid = actions._ui_log_call(str(tmp_path), "s", "linter_tool", {})
        return cid, current_tool_call_id()

    cid, bound = contextvars.copy_context().run(run)
    assert bound == cid == seen["logged"]
    assert current_tool_call_id() is None  # a per-call copy: nothing leaked


# ---- extra (c): one record = one bounded line, one write ----

def test_a_huge_record_stays_one_line_well_under_64k(tmp_path):
    from src.reports.model import Finding
    from src.reports.producers import emit_generic
    from src.reports.record import read_records

    ws = str(tmp_path)
    rid = emit_generic(ws, kind="command", tool="t", status="failed",
                       findings=[Finding(severity="error", message="m" * 5000) for _ in range(200)],
                       output_tail="o" * 10000)
    with open(os.path.join(ws, "attempt_events.jsonl"), "rb") as f:
        lines = f.read().splitlines()
    assert len(lines) == 1 and len(lines[0]) < 50_000
    (rec,) = read_records(ws)
    assert rec.id == rid and rec.findings.total == 200
    assert all(len(f.message) <= 500 for f in rec.findings.items)


def test_event_append_is_a_single_write_syscall(tmp_path, monkeypatch):
    from src.utils import attempt_logger

    writes = []
    real = os.write
    monkeypatch.setattr(attempt_logger.os, "write", lambda fd, b: writes.append(len(b)) or real(fd, b))
    attempt_logger._append_jsonl(str(tmp_path / "e.jsonl"), {"x": "y" * 100_000})
    assert len(writes) == 1


# ---- finding 5: plugin checks live under plugin.<name>.<id>; core names reserved ----

_SIM_PLUGIN = """schema_version: 1
name: {name}
version: 0.1.0
description: helper
license: MIT
runtime: {{native_binaries: ["true"]}}
tools:
  - name: quick_check
    description: a quick check
    command: "true"
    timeout: 10
    report:
      check: {{id: rtl, label: RTL sim}}
"""


def test_a_command_plugin_named_sim_cannot_assert_the_rtl_sim_row(tmp_path):
    from pathlib import Path

    from src.plugins.command_tool import _emit_record
    from src.plugins.manifest import load_manifest

    pdir = Path(tmp_path) / "p" / "sim"
    pdir.mkdir(parents=True)
    (pdir / "siliconcrew-plugin.yaml").write_text(_SIM_PLUGIN.format(name="sim"))
    pm = load_manifest(pdir)
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    seed.seed_design(ws)
    seed.seed_sim(ws, "sim_0001", passed=False, created_at=seed.iso(1), inputs=["rtl/demo.v", "tb/demo_tb.v"])
    _emit_record(pm, pm.command_tools[0], {}, ws, "true", {"stdout": "", "stderr": "", "returncode": 0}, "ok")
    rep = design_report(ws)
    assert [(r["id"], r["verdict"]) for r in rep["checks"] if r["id"].startswith("sim.")] == [("sim.rtl", "fail")]
    assert any(r["id"] == "plugin.sim.rtl" for r in rep["checks"])


@pytest.mark.parametrize("name", ["sim", "lint", "sby", "timing", "plugin"])
def test_a_user_plugin_may_not_take_a_core_check_namespace(tmp_path, name):
    from src.plugins import load_registry, write_enabled

    user = tmp_path / "user"
    d = user / name
    d.mkdir(parents=True)
    (d / "siliconcrew-plugin.yaml").write_text(_SIM_PLUGIN.format(name=name))
    write_enabled({"enabled": [name]}, root=user)
    reg = load_registry(user_root=user)
    assert not [p for p in reg.plugins if p.name == name and p.source == "user"]
    assert any("reserved" in e or "duplicates" in e for e in reg.errors)


# ---- finding 6: the event log cannot be forged through a file write ----

@pytest.mark.parametrize("name", ["attempt_events.jsonl", "attempt_log.json"])
def test_write_file_refuses_the_platform_logs(tmp_path, name):
    from src.tools import file_ops

    ws = str(tmp_path)
    with pytest.raises(ValueError, match="platform"):
        file_ops.write_file(ws, name, "{}\n")
    with pytest.raises(ValueError, match="platform"):
        file_ops.write_file(ws, f"./sub/../{name}", "{}\n")
    os.symlink(os.path.join(ws, name), os.path.join(ws, "innocent.txt"))
    with pytest.raises(ValueError, match="platform"):
        file_ops.write_file(ws, "innocent.txt", "{}\n")
    assert not os.path.exists(os.path.join(ws, name))


def test_delete_refuses_the_event_log_and_manifest_refusal_is_unchanged(tmp_path):
    from src.tools import file_ops

    ws = str(tmp_path)
    seed.write(os.path.join(ws, "attempt_events.jsonl"), "")
    seed.write(os.path.join(ws, "manifest.json"), "{}")
    with pytest.raises(ValueError, match="platform"):
        file_ops.delete_file(ws, "attempt_events.jsonl")
    with pytest.raises(ValueError, match="update_manifest"):
        file_ops.delete_file(ws, "manifest.json")
    # manifest.json stays writable (update_manifest and the editor write it).
    file_ops.write_file(ws, "manifest.json", "{}")


def test_edit_file_refuses_the_event_log_in_both_forms(tmp_path):
    from src.tools import wrappers
    from src.utils.session_context import SessionContext, session_scope

    ws = str(tmp_path)
    seed.write(os.path.join(ws, "attempt_events.jsonl"), '{"a": 1}\n')
    with session_scope(SessionContext(session_id="s", workspace=ws)):
        out = json.loads(wrappers.edit_file.func(filename="attempt_events.jsonl",
                                                 target_text='{"a": 1}', replacement_text='{"a": 2}'))
        assert out["success"] is False and "platform" in out["message"]
        diff = ("--- a/attempt_events.jsonl\n+++ b/attempt_events.jsonl\n@@ -1 +1 @@\n"
                '-{"a": 1}\n+{"a": 2}\n')
        out = json.loads(wrappers.edit_file.func(unified_diff=diff))
        assert out["success"] is False and "platform" in out["message"]
    with open(os.path.join(ws, "attempt_events.jsonl")) as f:
        assert f.read() == '{"a": 1}\n'


def test_event_backed_records_cannot_claim_a_run_dir_kind_or_id_or_the_future(tmp_path):
    from src.reports.record import RECORD_EVENT, read_records

    ws = str(tmp_path)
    base = {"label": "x", "verdict": "pass"}
    lines = []
    for rid, kind in (("sim_9999", "lint"), ("lint-aaaaaaaa", "sim"), ("synth_0001.sta_0001", "command"),
                      ("x-bbbbbbbb", "synth"), ("lint-cccccccc", "lint")):
        lines.append({"ts": "2026-12-01T00:00:00+00:00", "event_type": RECORD_EVENT, "tool": "linter_tool",
                      "record_id": rid,
                      "record": {"id": rid, "kind": kind, "tool": "linter_tool", "status": "passed",
                                 "finished_at": "2099-01-01T00:00:00+00:00",
                                 "checks": [dict(base, id="lint")]}})
    seed.write(os.path.join(ws, "attempt_events.jsonl"), "".join(json.dumps(l) + "\n" for l in lines))
    (rec,) = read_records(ws)
    assert rec.id == "lint-cccccccc"
    assert rec.finished_at == "2026-12-01T00:00:00+00:00"


@pytest.fixture()
def real_app(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    api = pytest.importorskip("api")
    ws = tmp_path / "owned"
    ws.mkdir()

    class _Provider:
        def workspace_for(self, sid):
            d = tmp_path / sid
            d.mkdir(parents=True, exist_ok=True)
            return str(d)

    monkeypatch.setattr(api.session_manager, "owns_session", lambda sid, uid=None: sid == "owned")
    monkeypatch.setattr(api, "get_workspace_provider", lambda: _Provider())
    return TestClient(api.app), str(ws)


@pytest.mark.parametrize("name", ["attempt_events.jsonl", "attempt_log.json"])
def test_editor_save_and_upload_refuse_the_platform_logs(real_app, name):
    c, ws = real_app
    r = c.put(f"/api/workspace/owned/code/{name}", json={"content": "{}\n"})
    assert r.status_code == 400 and "platform" in r.text
    r = c.post("/api/workspace/owned/files", files={"files": (name, b"{}\n")})
    assert r.status_code == 400 and "platform" in r.text
    assert not os.path.exists(os.path.join(ws, name)) or open(os.path.join(ws, name)).read() != "{}\n"


# ---- finding 7: sby records the files the engine actually resolved ----

def test_sby_record_lists_the_basename_resolved_source(tmp_path, monkeypatch):
    import src.platform_engines.tool_engine as te
    from src.plugins import plugin_module
    from src.reports.design_report import read_result
    from src.utils.session_context import SessionContext, session_scope

    class _Eng:
        mode = "native"

        def run(self, **kw):
            return {"success": True, "stdout": "DONE (PASS, rc=0)", "stderr": "", "command": kw["command"],
                    "timed_out": False}

    ws = str(tmp_path)
    seed.write(os.path.join(ws, "rtl/fifo.v"), "module fifo; endmodule\n")
    seed.write(os.path.join(ws, "formal/fifo.sby"),
               "[options]\nmode prove\n[engines]\nsmtbmc z3\n[script]\nread -formal fifo.v\n"
               "prep -top fifo\n[files]\nrtl/fifo_wrong/fifo.v\n")
    tools = plugin_module("sby", "tools")
    # The plugin module binds get_workspace_path at import; another test may
    # have imported it under a monkeypatch. Bind this workspace explicitly.
    monkeypatch.setattr(tools, "get_workspace_path", lambda: ws, raising=False)
    te.set_tool_engine(_Eng())
    try:
        with session_scope(SessionContext(session_id="s", workspace=ws)):
            out = tools.sby_tool.func(sby_file="formal/fifo.sby")
    finally:
        te.set_tool_engine(None)
    assert "(record: " in out, out
    rid = out.rsplit("(record: ", 1)[1].rstrip(")\n ")
    paths = [f.path for f in read_result(ws, rid).inputs.files]
    assert paths == ["formal/fifo.sby", "rtl/fifo.v"]


# ---- finding 8: a catastrophic report regex cannot hang the server ----

def _redos_spec(timeout=10):
    from pathlib import Path

    from src.plugins.manifest import _parse_report

    class S:
        name = "t"
    S.timeout = timeout
    S.report = _parse_report(Path("x.yaml"), "tools[0].report", {
        "findings": {"regex": r"^(?P<severity>Warning|ERROR): (?P<message>(\w+\s?)*)$"},
        "metrics": [{"id": "n", "regex": r"N=(\d+)", "pick": "last"}]})
    return S


def test_a_catastrophic_regex_is_killed_and_reported(tmp_path):
    import time

    from src.plugins.command_tool import parse_report_bounded

    t = time.time()
    metrics, findings, problem = parse_report_bounded(_redos_spec(), "N=3\nWarning: " + "a" * 40 + "!",
                                                      timeout=1.0)
    assert time.time() - t < 4
    assert metrics == [] and findings == [] and "timed out" in problem


def test_bounded_parse_matches_the_in_process_parse(tmp_path):
    from src.plugins.command_tool import parse_report, parse_report_bounded

    spec = _redos_spec()
    out = "N=3\nN=7\nWarning: fine words\n"
    m1, f1, problem = parse_report_bounded(spec, out)
    m2, f2 = parse_report(spec, out)
    assert problem is None and m1 == m2 and f1 == f2 and m1[0].value == 7


def test_the_deadline_is_never_longer_than_the_tool_timeout(monkeypatch):
    import subprocess

    from src.plugins import command_tool

    seen = {}

    def fake_run(*a, **k):
        seen["timeout"] = k["timeout"]
        raise subprocess.TimeoutExpired(a[0], k["timeout"])

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert command_tool.parse_report_bounded(_redos_spec(timeout=2), "x")[2]
    assert seen["timeout"] == 2
    command_tool.parse_report_bounded(_redos_spec(timeout=600), "x")
    assert seen["timeout"] == command_tool.REPORT_PARSE_TIMEOUT_SEC


def test_a_timed_out_parse_leaves_a_record_with_a_note_and_no_metrics(tmp_path, monkeypatch):
    from src.plugins import command_tool
    from src.reports.design_report import read_result

    monkeypatch.setattr(command_tool, "REPORT_PARSE_TIMEOUT_SEC", 1.0)
    spec = _redos_spec()
    spec.args = []
    spec.description = ""

    class P:
        name, version = "p", "1"

    ws = str(tmp_path)
    rid = command_tool._emit_record(P, spec, {}, ws, "x",
                                    {"stdout": "N=3\nWarning: " + "a" * 40 + "!", "stderr": ""}, "ok")
    r = read_result(ws, rid)
    assert r.status == "passed" and r.metrics == []
    assert [f.message for f in r.findings.items][0].startswith("report parsing timed out")


# ---- finding 10: a worker that died is an error with no checks ----

@pytest.mark.parametrize("meta", [
    {"infra_error": "job execution error: [Errno 2] No such file"},
    {"check_notes": "Job execution error: [Errno 2] No such file or directory: 'rtl/demo.v'"},
    {"check_notes": "Synthesis in progress. | orchestrator lost (backend restarted or instance "
                    "recycled); no progress past the 3600s ceiling"},
])
def test_an_infra_failure_is_an_error_record_and_never_a_fail_row(tmp_path, meta):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass", "equiv": "skip"})
    seed.seed_synth(ws, "synth_0002", finish=None, stat=None, status="failed", finished_at=seed.iso(2),
                    auto_checks={"constraints": "fail", "signoff": "fail", "equiv": "skip", "timing": "skip"},
                    meta=meta)
    rep = design_report(ws)
    assert {r["run_id"] for r in rep["checks"]} == {"synth_0001"}
    assert all(r["verdict"] != "fail" for r in rep["checks"])
    rec = run_report(ws, "synth_0002")["result"]
    assert rec["status"] == "error" and rec["checks"] == [] and rec["note"]


def test_the_status_path_writes_the_infra_marker_when_the_worker_raises(tmp_path, monkeypatch):
    import time

    from src.tools import synthesis_manager as sm

    ws = str(tmp_path)
    seed.seed_design(ws)

    def boom(*a, **k):
        raise RuntimeError("worker exploded")

    monkeypatch.setattr(sm, "_job_worker", boom)
    started = sm.start_synthesis_job(workspace=ws, verilog_files=[os.path.join(ws, "rtl/demo.v")],
                                     top_module="demo", clock_period_ns=10.0)
    for _ in range(200):
        st = sm.get_synthesis_status(started["run_id"], workspace=ws)
        if st["status"] == "failed":
            break
        time.sleep(0.02)
    with open(os.path.join(ws, "synth_runs", started["run_id"], "run_meta.json")) as f:
        assert "worker exploded" in json.load(f)["infra_error"]
    assert run_report(ws, started["run_id"])["result"]["status"] == "error"


# ---- finding 12: a symlinked design file keeps its own name ----

def test_a_symlinked_design_file_is_current_right_after_the_run(tmp_path):
    from src.reports.inputs import Freshness, snapshot_files
    from src.reports.model import InputFile, Inputs

    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.write(os.path.join(ws, "lib/alu_v2.v"), "module alu; endmodule\n")
    os.symlink("../lib/alu_v2.v", os.path.join(ws, "rtl/alu.v"))
    from src.tools import manifest as mm
    mm.read_manifest(ws)
    snap = snapshot_files(ws, [os.path.join(ws, "rtl/demo.v"), os.path.join(ws, "rtl/alu.v")])
    assert [s["path"] for s in snap] == ["rtl/demo.v", "rtl/alu.v"]
    inputs = Inputs(files=[InputFile(**s) for s in snap])
    assert Freshness(ws).of_inputs(inputs, whole_design=True) == ("current", "")
    # Editing the TARGET makes the link's input stale, by the link's name.
    seed.write(os.path.join(ws, "lib/alu_v2.v"), "module alu; wire x; endmodule\n")
    assert Freshness(ws).of_inputs(inputs, whole_design=True) == ("stale", "rtl/alu.v changed")


def test_paths_that_escape_the_workspace_are_still_dropped(tmp_path):
    from src.reports.inputs import _rel

    ws = tmp_path / "ws"
    (ws / "rtl").mkdir(parents=True)
    outside = tmp_path / "secret.v"
    outside.write_text("x")
    os.symlink(str(outside), str(ws / "rtl" / "out.v"))
    assert _rel(str(ws), "../secret.v") is None
    assert _rel(str(ws), str(outside)) is None
    assert _rel(str(ws), "rtl/out.v") is None          # link target outside
    assert _rel(str(ws), "rtl/../rtl/x.v") == "rtl/x.v"


# ---- extras: honest spec label, area unit, no freshness on a no-verdict row ----

def test_spec_row_says_min_period_not_achieved(tmp_path):
    from src.reports.text import design_report_text

    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, inputs=["rtl/demo.v"], finish=seed.VIOLATING_FINISH)
    rep = design_report(ws)
    (spec,) = rep["spec"]
    assert spec["measured_label"] == "min period"
    assert "min period 12.5 ns" in design_report_text(rep)


def test_area_unit_is_square_micrometres(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, inputs=["rtl/demo.v"])
    area = next(m for m in design_report(ws)["metrics"]["items"] if m["id"] == "area")
    assert area["unit"] == "µm²"


def test_a_no_verdict_row_carries_no_freshness(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, inputs=["rtl/demo.v"],
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass", "equiv": "skip"})
    rep = design_report(ws)
    equiv = _row(rep, "equiv")
    assert equiv["verdict"] == "none" and equiv["freshness"] is None and equiv["freshness_reason"] is None
    assert _row(rep, "timing")["freshness"] == "current"


# ---- extra (c): a read-only /invoke that left a record reaches durable storage ----

def test_read_only_invoke_marks_the_workspace_for_the_background_flush(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api.actions import build_actions_router
    from src.platform_engines import workspace_flusher
    from src.tools import wrappers

    marked = []

    class _F:
        def mark_dirty(self, sid):
            marked.append(sid)

    monkeypatch.setattr(workspace_flusher, "get_workspace_flusher", lambda: _F())
    monkeypatch.setattr(wrappers, "run_linter", lambda *a, **k: seed.lint_result(True, files_read=["rtl/demo.v"]))
    ws = str(tmp_path / "s1")
    os.makedirs(ws)
    seed.seed_design(ws)
    app = FastAPI()
    app.include_router(build_actions_router(lambda sid: ws))
    r = TestClient(app).post("/api/workspace/s1/invoke",
                             json={"tool": "linter_tool", "arguments": {"verilog_files": ["demo.v"]}})
    assert r.status_code == 200, r.text
    assert marked == ["s1"]
