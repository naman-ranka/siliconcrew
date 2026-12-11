"""Run summaries say whether their waveform / layout really exists (UI review
P0 #1-2: no "Open waveform"/"Open layout" that leads to a missing file).

The availability is computed on READ from the run directory (the run dir is
the database), so it is honest for fresh runs, for forked example bundles
(which never ship VCDs and keep their GDS in the public templates bucket), and
for anything deleted since.
"""
import json
import os
import shutil

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.actions import build_actions_router
from src.utils.templates import PROVENANCE_FILE

SID = "proj/sess"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UART = os.path.join(REPO, "examples", "uart_core", "workspace")


def _client(tmp_path):
    base = str(tmp_path)

    def resolve(session_id: str) -> str:
        ws = os.path.join(base, session_id)
        os.makedirs(ws, exist_ok=True)
        return ws

    app = FastAPI()
    app.include_router(build_actions_router(resolve))
    return TestClient(app), resolve(SID)


def _write_sim_run(ws, run_id, vcd_rel, status="passed"):
    run_dir = os.path.join(ws, "sim_runs", run_id)
    os.makedirs(run_dir, exist_ok=True)
    meta = {"id": run_id, "kind": "sim", "status": status, "createdAt": "2026-12-01T00:00:00+00:00",
            "top": "tb", "pinned": False, "vcdPath": vcd_rel}
    with open(os.path.join(run_dir, "run_meta.json"), "w") as f:
        json.dump(meta, f)
    idx_path = os.path.join(ws, "sim_runs", "index.json")
    idx = {"runs": []}
    if os.path.exists(idx_path):
        with open(idx_path) as f:
            idx = json.load(f)
    idx["runs"].append({"run_id": run_id, "status": status, "created_at": meta["createdAt"]})
    with open(idx_path, "w") as f:
        json.dump(idx, f)


def _by_id(runs):
    return {r["id"]: r for r in runs}


def test_sim_waveform_availability_reasons(tmp_path):
    c, ws = _client(tmp_path)
    # Recorded and present.
    _write_sim_run(ws, "sim_0001", "sim_runs/sim_0001/dump.vcd")
    with open(os.path.join(ws, "sim_runs", "sim_0001", "dump.vcd"), "w") as f:
        f.write("$enddefinitions $end\n")
    # The run wrote no VCD (no $dumpvars, or a compile failure).
    _write_sim_run(ws, "sim_0002", "", status="failed")
    # The record names a VCD that is gone.
    _write_sim_run(ws, "sim_0003", "sim_runs/sim_0003/dump.vcd")

    runs = _by_id(c.get(f"/api/workspace/{SID}/runs").json()["runs"])
    assert runs["sim_0001"]["waveform"] == {"available": True, "reason": None}
    assert runs["sim_0002"]["waveform"] == {"available": False, "reason": "not_recorded"}
    assert runs["sim_0003"]["waveform"] == {"available": False, "reason": "missing"}

    # The single-run read carries the same answer.
    one = c.get(f"/api/workspace/{SID}/runs/sim_0003").json()["run"]
    assert one["waveform"] == {"available": False, "reason": "missing"}
    # And so does the one-shot workbench hydration.
    snap = c.get(f"/api/workspace/{SID}/workbench").json()
    assert _by_id(snap["runs"])["sim_0002"]["waveform"]["reason"] == "not_recorded"


def test_vcd_path_escaping_the_workspace_is_not_available(tmp_path):
    c, ws = _client(tmp_path)
    outside = os.path.join(str(tmp_path), "outside.vcd")
    with open(outside, "w") as f:
        f.write("x")
    _write_sim_run(ws, "sim_0001", "../../outside.vcd")
    runs = _by_id(c.get(f"/api/workspace/{SID}/runs").json()["runs"])
    assert runs["sim_0001"]["waveform"]["available"] is False


def test_forked_example_offers_no_dead_waveform_or_layout(tmp_path):
    """The flagship UART bundle: its run records name VCDs the bundle never
    ships and GDS files that live in the public templates bucket."""
    c, ws = _client(tmp_path)
    shutil.rmtree(ws)
    shutil.copytree(UART, ws)
    with open(os.path.join(ws, PROVENANCE_FILE), "w") as f:
        json.dump({"id": "uart_core", "name": "UART", "forked_at": "2026-12-01T00:00:00+00:00"}, f)

    runs = c.get(f"/api/workspace/{SID}/runs").json()["runs"]
    sims = [r for r in runs if r["kind"] == "sim"]
    synths = [r for r in runs if r["kind"] == "synth"]
    assert sims and synths
    for r in sims:
        assert r["waveform"]["available"] is False, r["id"]
        assert r["waveform"]["reason"] in ("not_included", "not_recorded"), r["id"]
    # sim_0007 names a gate-level VCD that was never committed.
    assert _by_id(sims)["sim_0007"]["waveform"]["reason"] == "not_included"
    # synth_0002/0003 completed: their GDS is listed in .sc_binaries.json but
    # not fetched; synth_0001 failed and is listed too.
    for r in synths:
        assert r["layout"] == {"available": False, "reason": "not_fetched"}, r["id"]

    # Once the example binaries are fetched, the layout is real and offered.
    gds = os.path.join(ws, "synth_runs", "synth_0003", "orfs_results", "sky130hd",
                       "uart_core", "base", "6_final.gds")
    os.makedirs(os.path.dirname(gds), exist_ok=True)
    with open(gds, "wb") as f:
        f.write(b"\x00")
    synths = _by_id([r for r in c.get(f"/api/workspace/{SID}/runs").json()["runs"] if r["kind"] == "synth"])
    assert synths["synth_0003"]["layout"] == {"available": True, "reason": None}
    assert synths["synth_0002"]["layout"]["reason"] == "not_fetched"


def test_synth_run_without_gds_is_not_produced(tmp_path):
    c, ws = _client(tmp_path)
    run_dir = os.path.join(ws, "synth_runs", "synth_0001")
    os.makedirs(run_dir)
    with open(os.path.join(run_dir, "run_meta.json"), "w") as f:
        json.dump({"run_id": "synth_0001", "status": "failed", "top_module": "x"}, f)
    with open(os.path.join(ws, "synth_runs", "index.json"), "w") as f:
        json.dump({"runs": [{"run_id": "synth_0001", "status": "failed",
                             "updated_at": "2026-12-01T00:00:00+00:00"}], "jobs": []}, f)
    runs = c.get(f"/api/workspace/{SID}/runs").json()["runs"]
    synth = [r for r in runs if r["id"] == "synth_0001"]
    assert synth and synth[0]["layout"] == {"available": False, "reason": "not_produced"}


def test_run_layout_and_layouts_endpoint_agree_on_gds_case(tmp_path, monkeypatch):
    """One rule for "is a GDS": a run whose only layout is `top.GDS` must not be
    'available' in the run list yet absent from GET /layouts (dead Open)."""
    import asyncio
    import api

    c, ws = _client(tmp_path)
    run_dir = os.path.join(ws, "synth_runs", "synth_0001")
    os.makedirs(run_dir)
    with open(os.path.join(run_dir, "run_meta.json"), "w") as f:
        json.dump({"run_id": "synth_0001", "status": "completed", "top_module": "x"}, f)
    with open(os.path.join(run_dir, "top.GDS"), "w") as f:
        f.write("GDS")
    with open(os.path.join(ws, "synth_runs", "index.json"), "w") as f:
        json.dump({"runs": [{"run_id": "synth_0001", "status": "completed",
                             "updated_at": "2026-12-01T00:00:00+00:00"}], "jobs": []}, f)
    runs = c.get(f"/api/workspace/{SID}/runs").json()["runs"]
    synth = [r for r in runs if r["id"] == "synth_0001"][0]

    monkeypatch.setattr(api, "_resolve_workspace", lambda sid: ws)
    body = asyncio.run(api.list_layout_files(SID, None))
    listed = "synth_runs/synth_0001/top.GDS" in [p.replace(os.sep, "/") for p in body["layouts"]]
    assert synth["layout"]["available"] is True
    assert listed is True


def test_run_report_lists_a_waveform_only_when_the_vcd_exists(tmp_path):
    """The run report's Artifacts row is another "Open waveform" entry point."""
    from src.reports.adapters import sim_result

    ws = str(tmp_path)
    run = {"id": "sim_0001", "kind": "sim", "status": "passed", "createdAt": "2026-12-01T00:00:00+00:00",
           "top": "tb", "vcdPath": "sim_runs/sim_0001/dump.vcd", "passMarkerFound": True,
           "simStatus": "test_passed", "failure": None}
    roles = [a.role for a in sim_result(ws, run).artifacts]
    assert "waveform" not in roles

    os.makedirs(os.path.join(ws, "sim_runs", "sim_0001"))
    with open(os.path.join(ws, "sim_runs", "sim_0001", "dump.vcd"), "w") as f:
        f.write("x")
    roles = [a.role for a in sim_result(ws, run).artifacts]
    assert "waveform" in roles
