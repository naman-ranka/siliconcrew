"""Tools get_design_report / get_run_report (src/tools/wrappers.py) and the
text renderings (src/reports/text.py); plus the src/reports timezone rule."""
import os
import re

import pytest

pytest.importorskip("langchain_core")
pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.actions import build_actions_router
from tests.support import report_seed as seed

TOOLS = ("get_design_report", "get_run_report")


@pytest.fixture()
def wrappers(tmp_path, monkeypatch):
    w = pytest.importorskip("src.tools.wrappers")
    ws = str(tmp_path)
    monkeypatch.setattr(w, "get_workspace_path", lambda: ws)
    return w, ws


def test_registered_once_with_read_only_policy():
    from src.tools.wrappers import ALL_TOOLS, tool_policy

    names = [t.name for t in ALL_TOOLS]
    for name in TOOLS:
        assert names.count(name) == 1, name
        p = tool_policy(next(t for t in ALL_TOOLS if t.name == name))
        assert p.category == "reporting"
        assert p.protected is False and p.mutates is False and p.async_job is False
        assert p.requires_session is True and p.attempt_role is None
    assert "generate_report_tool" not in names


def test_catalog_lists_them_with_the_same_policy():
    from src.api import tool_catalog

    entries = {e["name"]: e for e in tool_catalog.build_catalog()}
    for name in TOOLS:
        assert name in entries
        assert name not in tool_catalog.PROTECTED_TOOLS
        flags = tool_catalog.tool_flags(name)
        assert flags["mutates"] is False and flags["requiresSignIn"] is False
    assert name in tool_catalog.TOOL_CATEGORIES["reporting"]


def test_callable_through_invoke_and_read_only(tmp_path):
    ws = os.path.join(str(tmp_path), "s1")
    os.makedirs(ws)
    seed.seed_synth(ws)
    app = FastAPI()
    app.include_router(build_actions_router(lambda sid: os.path.join(str(tmp_path), sid)))
    c = TestClient(app)
    r = c.post("/api/workspace/s1/invoke", json={"tool": "get_design_report", "arguments": {}})
    assert r.status_code == 200, r.text
    assert "timing" in r.json()["result"]
    r = c.post("/api/workspace/s1/invoke", json={"tool": "get_run_report",
                                                 "arguments": {"run_id": "synth_0001"}})
    assert r.status_code == 200, r.text
    assert r.json()["result"].startswith("synth_0001 · passed · start_synthesis")


def test_design_report_text_has_no_overall_verdict_and_marks_stale(wrappers):
    w, ws = wrappers
    seed.seed_design(ws)
    seed.seed_synth(ws, inputs=["rtl/demo.v"])
    seed.seed_sim(ws, inputs=["rtl/demo.v", "tb/demo_tb.v"])
    seed.write(os.path.join(ws, "rtl/demo.v"), "// edited\n" + seed.DUT)
    out = w.get_design_report.func()
    assert "There is no overall verdict" in out
    for banned in ("OVERALL", "Overall:", "READY", "ALL PASS", "✅", "❌"):
        assert banned not in out, banned
    timing = next(ln for ln in out.splitlines() if " timing " in f" {ln} ")
    assert "STALE" in timing and "synth_0001" in timing
    assert "synth_0001: stale — rtl/demo.v changed" in out
    # Core checks that never ran are listed as such, not as passes.
    assert re.search(r"--\s+lint\s+not run", out)


def test_run_report_text(wrappers):
    w, ws = wrappers
    seed.seed_synth(ws, finish=seed.VIOLATING_FINISH)
    out = w.get_run_report.func(run_id="synth_0001")
    assert "FAIL  timing" in out or re.search(r"FAIL\s+timing", out)
    assert "worst slack -2.5 ns" in out
    assert "freshness: unverified" in out


def test_run_report_text_names_partial_checks(wrappers):
    w, ws = wrappers
    seed.seed_synth(ws)
    seed.seed_sta(ws, requested_period_ns=6.0, setup=-1.0)
    out = w.get_run_report.func(run_id="synth_0001.sta_0001")
    assert "partial: not a whole-design verdict" in out


@pytest.mark.parametrize("rid,needle", [
    ("synth_0099", "no run or record 'synth_0099'"),
    ("../etc/passwd", "is not a run or record id"),
    ("", "is not a run or record id"),
])
def test_run_report_refusals(wrappers, rid, needle):
    w, _ws = wrappers
    assert needle in w.get_run_report.func(run_id=rid)


# --------------------------------------------------------------- timezones --

def test_naive_timestamps_are_utc():
    from datetime import timezone

    from src.reports.design_report import parse_ts

    naive = parse_ts("2026-03-01T12:00:00")
    aware = parse_ts("2026-03-01T12:00:00+00:00")
    zulu = parse_ts("2026-03-01T12:00:00Z")
    assert naive == aware == zulu and naive.tzinfo == timezone.utc
    assert parse_ts("2026-03-01T14:00:00+02:00") == aware
    assert parse_ts("garbage") is None and parse_ts(None) is None


def test_naive_and_aware_runs_order_by_real_time(tmp_path, monkeypatch):
    """A naive '12:30' (UTC) is newer than an aware '12:00Z' wherever the
    server's local timezone is."""
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    import time

    if hasattr(time, "tzset"):
        time.tzset()
    try:
        from src.reports.design_report import design_report

        ws = str(tmp_path)
        seed.seed_sim(ws, "sim_0001", passed=True, created_at=seed.iso(0))
        seed.seed_sim(ws, "sim_0002", passed=False, created_at=seed.iso(30, naive=True))
        row = next(r for r in design_report(ws)["checks"] if r["id"] == "sim.rtl")
        assert row["run_id"] == "sim_0002"
    finally:
        monkeypatch.delenv("TZ")
        if hasattr(time, "tzset"):
            time.tzset()


def test_no_timestamp_call_on_naive_datetimes_in_src_reports():
    root = os.path.join(os.path.dirname(__file__), "..", "src", "reports")
    for name in os.listdir(root):
        if name.endswith(".py"):
            with open(os.path.join(root, name), encoding="utf-8") as f:
                text = f.read()
            assert ".timestamp()" not in text, name
            assert "utcnow(" not in text, name
            assert "datetime.now()" not in text, name
            # fromtimestamp only with an explicit timezone.
            for line in text.splitlines():
                if "fromtimestamp(" in line:
                    assert "timezone.utc" in line, (name, line)
