"""REST: GET /api/workspace/{sid}/report and /runs/{run_id}/report
(src/api/actions.py). Read-only, owner-scoped, and not shadowed by the greedy
``{session_id:path}`` routes — proved through the real app."""
import os

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from src.api.actions import build_actions_router
from src.reports.producers import emit_lint
from tests.support import report_seed as seed


def _seed_all(ws):
    seed.seed_design(ws)
    seed.seed_synth(ws, inputs=["rtl/demo.v"])
    seed.seed_sta(ws)
    seed.seed_sim(ws, inputs=["rtl/demo.v", "tb/demo_tb.v"])
    return emit_lint(ws, seed.lint_result(), ["rtl/demo.v"], ["rtl/demo.v"])


@pytest.fixture()
def real_app(monkeypatch, tmp_path):
    api = pytest.importorskip("api")
    ws = tmp_path / "owned"
    ws.mkdir()
    resolved = []

    class _Provider:
        def workspace_for(self, sid):
            resolved.append(sid)
            d = tmp_path / sid
            d.mkdir(parents=True, exist_ok=True)
            return str(d)

    monkeypatch.setattr(api.session_manager, "owns_session", lambda sid, uid=None: sid == "owned")
    monkeypatch.setattr(api, "get_workspace_provider", lambda: _Provider())
    return TestClient(api.app), str(ws), resolved


def test_both_routes_through_the_real_app(real_app):
    c, ws, _ = real_app
    lint_id = _seed_all(ws)

    r = c.get("/api/workspace/owned/report")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    rep = body["report"]
    assert {"design", "checks", "not_run", "in_flight", "spec", "metrics", "records"} <= set(rep)
    assert {row["id"] for row in rep["checks"]} >= {"lint", "sim.rtl", "timing"}

    # Not swallowed by /report (session_id would bind "owned/runs/synth_0001").
    for rid, kind in (("synth_0001", "synth"), ("synth_0001.sta_0001", "sta"),
                      ("sim_0001", "sim"), (lint_id, "lint")):
        r = c.get(f"/api/workspace/owned/runs/{rid}/report")
        assert r.status_code == 200, (rid, r.text)
        body = r.json()
        assert body["result"]["id"] == rid and body["result"]["kind"] == kind
        assert body["freshness"] in ("current", "stale", "unverified")
        assert "freshness_reason" in body and "baseline_run_id" in body


def test_unknown_run_is_404_and_a_bad_id_400(real_app):
    c, ws, _ = real_app
    _seed_all(ws)
    r = c.get("/api/workspace/owned/runs/synth_0099/report")
    assert r.status_code == 404
    assert r.json()["detail"]["error"]["code"] == "not_found"
    r = c.get("/api/workspace/owned/runs/bad%20id/report")
    assert r.status_code == 400


def test_a_stranger_gets_404_before_any_workspace_resolution(real_app):
    c, _ws, resolved = real_app
    for path in ("/api/workspace/someone-else/report",
                 "/api/workspace/someone-else/runs/synth_0001/report"):
        assert c.get(path).status_code == 404, path
    assert "someone-else" not in resolved


def test_the_routes_are_read_only(real_app):
    c, ws, _ = real_app
    lint_id = _seed_all(ws)
    # Reads reconcile run state (invariant 5); settle that once, then prove
    # the report reads themselves change nothing.
    c.get("/api/workspace/owned/report")
    before = seed.tree(ws)
    for path in ("/api/workspace/owned/report",
                 "/api/workspace/owned/runs/synth_0001/report",
                 "/api/workspace/owned/runs/synth_0001.sta_0001/report",
                 "/api/workspace/owned/runs/sim_0001/report",
                 f"/api/workspace/owned/runs/{lint_id}/report",
                 "/api/workspace/owned/runs/synth_0099/report"):
        c.get(path)
    after = seed.tree(ws)
    assert sorted(after) == sorted(before)
    assert after == before   # attempt_events.jsonl included: a read logs nothing


def test_owner_scoping_matches_the_neighbouring_routes(tmp_path):
    """Same require_owned hook as /runs/{id}/status: refused before the
    workspace is resolved, with the hook's own status."""
    resolved = []

    def resolve(sid):
        resolved.append(sid)
        d = os.path.join(str(tmp_path), sid)
        os.makedirs(d, exist_ok=True)
        return d

    def require_owned(sid, identity):
        if sid != "mine":
            raise HTTPException(status_code=404, detail="Session not found")
        return "u1"

    app = FastAPI()
    app.include_router(build_actions_router(resolve, require_owned=require_owned))
    c = TestClient(app)
    for path in ("/report", "/runs/synth_0001/report", "/runs/synth_0001/status"):
        assert c.get(f"/api/workspace/theirs{path}").status_code == 404, path
    assert resolved == []
    assert c.get("/api/workspace/mine/report").status_code == 200
