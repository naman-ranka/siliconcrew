"""GET /api/run-facts: owner-scoped, strictly read-only per-run facts for the
home page (plans/bench-ui.md PR 1, amendments A1/A3/A4/A5).

Also pins the ``past_ceiling`` extraction: the pure ceiling arithmetic is
shared by ``_reconcile_stale_status`` (behaviour unchanged) and run-facts
(which reports a dead-looking run as "unknown", never "running").
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.utils.session_manager import SessionManager
from src.platform_engines.identity import Identity
from src.tools import synthesis_manager as smod
from src.api.run_facts import run_facts_for_workspace

pytest.importorskip("fastapi")
from starlette.testclient import TestClient  # noqa: E402

import api  # noqa: E402


def _iso(dt):
    return dt.isoformat()


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        if isinstance(obj, str):
            fh.write(obj)
        else:
            json.dump(obj, fh)


def _seed_workspace(ws, *, synth_status="completed", created=None, schema=smod.METRICS_SCHEMA_VERSION):
    created = created or datetime.now(timezone.utc) - timedelta(days=2)
    _write(os.path.join(ws, "manifest.json"), {"synthTop": "manifest_top", "clockPeriodNs": 12.0})
    _write(
        os.path.join(ws, "sim_runs", "index.json"),
        {
            "runs": [
                {"run_id": "sim_0002", "status": "passed", "mode": "post_synth",
                 "created_at": "2026-12-03T05:05:00+00:00", "top": "tb"},
                {"run_id": "sim_0001", "status": "failed", "mode": "rtl",
                 "created_at": "2026-12-03T05:00:00+00:00", "top": "tb"},
            ]
        },
    )
    runs = os.path.join(ws, "synth_runs")
    for rid in ("synth_0001", "synth_0002"):
        _write(
            os.path.join(runs, rid, "run_meta.json"),
            {
                "run_id": rid,
                "status": synth_status if rid == "synth_0002" else "failed",
                "created_at": _iso(created),
                "timeout_sec": 600,
                "top_module": f"top_{rid}",
                "effective_clock_period_ns": 10.0,
                "summary_metrics": {
                    "worst_slack_ns": 7.54, "cell_count": 303, "area_um2": 2827.7,
                    "power_mw": 0.564, "metrics_schema_version": schema,
                },
            },
        )
    _write(os.path.join(runs, "LATEST"), "synth_0002")


def _snapshot(root):
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            st = os.stat(p)
            out[p] = (st.st_mtime_ns, st.st_size)
    return out


# ---------------------------------------------------------------- pure reads


def test_facts_shape_from_files(tmp_path):
    ws = str(tmp_path / "ws")
    _seed_workspace(ws)
    facts = run_facts_for_workspace(ws)
    assert facts["top"] == "top_synth_0002"  # newest run's top beats the manifest
    assert facts["clockNs"] == 10.0
    assert facts["lastSim"] == {
        "runId": "sim_0002", "status": "passed", "mode": "post_synth",
        "createdAt": "2026-12-03T05:05:00+00:00",
    }
    synth = facts["lastSynth"]
    assert synth["runId"] == "synth_0002"
    assert synth["status"] == "completed"
    assert synth["worstSlackNs"] == 7.54
    assert synth["cells"] == 303
    assert synth["areaUm2"] == 2827.7
    assert synth["powerMw"] == 0.564


def test_newest_synth_without_latest_is_highest_run_number(tmp_path):
    ws = str(tmp_path / "ws")
    _seed_workspace(ws)
    os.remove(os.path.join(ws, "synth_runs", "LATEST"))
    # A higher run number written with an OLDER timestamp still wins (index
    # updated_at / created_at are not the recency key for synth).
    _write(
        os.path.join(ws, "synth_runs", "synth_0010", "run_meta.json"),
        {"run_id": "synth_0010", "status": "failed", "created_at": "2020-01-01T00:00:00+00:00"},
    )
    assert run_facts_for_workspace(ws)["lastSynth"]["runId"] == "synth_0010"


def test_empty_workspace_falls_back_to_manifest(tmp_path):
    ws = str(tmp_path / "ws")
    _write(os.path.join(ws, "manifest.json"), {"synthTop": "fifo", "clockPeriodNs": 5})
    facts = run_facts_for_workspace(ws)
    assert facts == {"top": "fifo", "clockNs": 5, "lastSim": None, "lastSynth": None}


def test_corrupt_json_gives_null_fields(tmp_path):
    ws = str(tmp_path / "ws")
    _seed_workspace(ws)
    _write(os.path.join(ws, "manifest.json"), "{not json")
    _write(os.path.join(ws, "sim_runs", "index.json"), "{not json")
    _write(os.path.join(ws, "synth_runs", "synth_0002", "run_meta.json"), "{not json")
    facts = run_facts_for_workspace(ws)
    assert facts["lastSim"] is None
    assert facts["top"] is None and facts["clockNs"] is None
    # The run exists but is unreadable: reported as unknown, not as "no run".
    synth = facts["lastSynth"]
    assert synth["runId"] == "synth_0002" and synth["status"] == "unknown"
    assert synth["worstSlackNs"] is None and synth["cells"] is None


def test_old_metrics_schema_nulls_timing_only(tmp_path):
    ws = str(tmp_path / "ws")
    _seed_workspace(ws, schema=1)
    synth = run_facts_for_workspace(ws)["lastSynth"]
    assert synth["worstSlackNs"] is None
    assert synth["cells"] == 303


def test_running_past_ceiling_reports_unknown(tmp_path):
    ws = str(tmp_path / "ws")
    _seed_workspace(ws, synth_status="running", created=datetime.now(timezone.utc) - timedelta(days=1))
    assert run_facts_for_workspace(ws)["lastSynth"]["status"] == "unknown"


def test_running_within_ceiling_reports_running(tmp_path):
    ws = str(tmp_path / "ws")
    _seed_workspace(ws, synth_status="running", created=datetime.now(timezone.utc))
    assert run_facts_for_workspace(ws)["lastSynth"]["status"] == "running"


def test_read_changes_nothing_on_disk(tmp_path):
    ws = str(tmp_path / "ws")
    # A past-ceiling running run is exactly what a reconciling read WOULD
    # tombstone (write run_meta + completion.event); run-facts must not.
    _seed_workspace(ws, synth_status="running", created=datetime.now(timezone.utc) - timedelta(days=1))
    before = _snapshot(ws)
    run_facts_for_workspace(ws)
    assert _snapshot(ws) == before


# ------------------------------------------------------------- past_ceiling


def test_past_ceiling_pure_arithmetic():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    meta = {"status": "running", "created_at": _iso(start), "timeout_sec": 100}
    t0 = start.timestamp()
    grace = smod.STALE_RUN_GRACE_SEC
    assert smod.past_ceiling(meta, t0 + 100 + grace - 1) is False
    assert smod.past_ceiling(meta, t0 + 100 + grace) is True
    # Queued: a full extra timeout from dispatch.
    queued = {"status": "queued", "dispatched_at": _iso(start), "timeout_sec": 100}
    assert smod.past_ceiling(queued, t0 + 100 + grace) is False
    assert smod.past_ceiling(queued, t0 + 200 + grace) is True
    # Naive timestamps read as UTC, never local time.
    naive = {"status": "running", "created_at": "2026-01-01T00:00:00", "timeout_sec": 100}
    assert smod.past_ceiling(naive, t0 + 100 + grace) is True
    # No timestamps / garbage: never guess.
    assert smod.past_ceiling({"status": "running"}, t0 + 10**9) is False
    assert smod.past_ceiling({"status": "running", "created_at": "nope"}, t0 + 10**9) is False


def test_reconcile_still_tombstones_past_ceiling(tmp_path):
    run_dir = str(tmp_path / "synth_runs" / "synth_0001")
    os.makedirs(run_dir)
    old = datetime.now(timezone.utc) - timedelta(days=1)
    meta = {"run_id": "synth_0001", "status": "running", "created_at": _iso(old), "timeout_sec": 60}
    _write(os.path.join(run_dir, "run_meta.json"), meta)
    # Age the file so the docker-heartbeat leg doesn't read it as alive.
    past = time.time() - 3600
    os.utime(os.path.join(run_dir, "run_meta.json"), (past, past))
    out = smod._reconcile_stale_status(run_dir, dict(meta), has_live_future=False)
    assert out["status"] == "failed"
    assert "60s ceiling" in out["check_notes"]


def test_reconcile_leaves_run_within_ceiling(tmp_path):
    run_dir = str(tmp_path / "synth_runs" / "synth_0001")
    os.makedirs(run_dir)
    meta = {"run_id": "synth_0001", "status": "running",
            "created_at": _iso(datetime.now(timezone.utc)), "timeout_sec": 600}
    out = smod._reconcile_stale_status(run_dir, dict(meta), has_live_future=False)
    assert out["status"] == "running"


# ---------------------------------------------------------------- endpoint


@pytest.fixture
def sm(tmp_path):
    return SessionManager(base_dir=str(tmp_path / "workspace"), db_path=str(tmp_path / "state.db"))


@pytest.fixture
def client(sm, monkeypatch):
    monkeypatch.setattr(api, "session_manager", sm)
    yield TestClient(api.app)
    api.app.dependency_overrides.pop(api.get_identity, None)


def _as(user, monkeypatch):
    api.app.dependency_overrides[api.get_identity] = lambda: Identity(user_id=user)
    monkeypatch.setattr(api.auth_engine, "scoped_user_id", lambda identity, settings=None: identity.user_id)


def test_endpoint_is_owner_scoped(client, sm, monkeypatch):
    a = sm.create_session("alice_ws", user_id="alice")
    b = sm.create_session("bob_ws", user_id="bob")
    _seed_workspace(sm.get_workspace_path(a))
    _seed_workspace(sm.get_workspace_path(b))
    _as("alice", monkeypatch)
    r = client.get("/api/run-facts")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {a}
    assert body[a]["lastSynth"]["runId"] == "synth_0002"


def test_endpoint_is_read_only(client, sm, tmp_path):
    sid = sm.create_session("ws1")
    ws = sm.get_workspace_path(sid)
    _seed_workspace(ws, synth_status="running", created=datetime.now(timezone.utc) - timedelta(days=1))
    rows_before = sm.list_session_rows()
    files_before = _snapshot(str(tmp_path / "workspace"))
    r = client.get("/api/run-facts")
    assert r.status_code == 200, r.text
    assert r.json()[sid]["lastSynth"]["status"] == "unknown"
    assert _snapshot(str(tmp_path / "workspace")) == files_before
    rows_after = sm.list_session_rows()
    assert [x["session_id"] for x in rows_after] == [x["session_id"] for x in rows_before]
    assert [x.get("updated_at") for x in rows_after] == [x.get("updated_at") for x in rows_before]


def test_endpoint_cloud_workspace_returns_empty(client, sm, monkeypatch):
    sid = sm.create_session("ws1")
    _seed_workspace(sm.get_workspace_path(sid))
    monkeypatch.setattr(api, "get_settings", lambda: SimpleNamespace(is_cloud_workspace=True))
    r = client.get("/api/run-facts")
    assert r.status_code == 200
    assert r.json() == {}


def test_session_routes_unaffected(client, sm):
    # A session literally named "run-facts" still resolves through the
    # sessions routes; the facts route lives outside /api/sessions/.
    sid = sm.create_session("run-facts")
    assert client.get(f"/api/sessions/{sid}").status_code == 200
    assert client.get("/api/sessions").status_code == 200
    assert sid in client.get("/api/run-facts").json()


# ------------------------------------------------- attached folders (fail closed)


def _attached_setup(tmp_path, monkeypatch, sm):
    projects = tmp_path / "projects"
    repo = projects / "uart"
    repo.mkdir(parents=True)
    _seed_workspace(str(repo))
    monkeypatch.setenv("SILICONCREW_ATTACH_ROOTS", str(projects))
    sid = sm.create_session("attached_ws")
    sm.set_attached_root(sid, os.path.realpath(str(repo)))
    return sid, repo


_NULL_FACTS = {"top": None, "clockNs": None, "lastSim": None, "lastSynth": None}


def test_endpoint_reads_a_valid_attached_folder(client, sm, tmp_path, monkeypatch):
    sid, _ = _attached_setup(tmp_path, monkeypatch, sm)
    r = client.get("/api/run-facts")
    assert r.status_code == 200, r.text
    assert r.json()[sid]["lastSynth"]["runId"] == "synth_0002"


def test_endpoint_refuses_attached_folder_outside_allow_list(client, sm, tmp_path, monkeypatch):
    sid, _ = _attached_setup(tmp_path, monkeypatch, sm)
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.setenv("SILICONCREW_ATTACH_ROOTS", str(other))  # allow-list narrowed
    r = client.get("/api/run-facts")
    assert r.status_code == 200, r.text
    assert r.json()[sid] == _NULL_FACTS


def test_endpoint_refuses_attached_folder_swapped_for_symlink(client, sm, tmp_path, monkeypatch):
    sid, repo = _attached_setup(tmp_path, monkeypatch, sm)
    decoy = tmp_path / "projects" / "decoy"
    decoy.mkdir()
    _seed_workspace(str(decoy))
    import shutil
    shutil.rmtree(repo)
    os.symlink(str(decoy), str(repo))
    r = client.get("/api/run-facts")
    assert r.status_code == 200, r.text
    assert r.json()[sid] == _NULL_FACTS


def test_endpoint_refuses_missing_attached_folder(client, sm, tmp_path, monkeypatch):
    sid, repo = _attached_setup(tmp_path, monkeypatch, sm)
    import shutil
    shutil.rmtree(repo)
    r = client.get("/api/run-facts")
    assert r.status_code == 200, r.text
    assert r.json()[sid] == _NULL_FACTS
    assert not repo.exists()  # never created
