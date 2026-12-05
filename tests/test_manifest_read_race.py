"""A manifest read must never be what erases the user's overrides.

Found on a real run: every read reconciles and writes manifest.json back. The
write truncated the file first, so a concurrent reader saw an empty file, took
it for "no manifest yet", rebuilt one from scratch and saved it. The session's
simTop, pass marker and a testbench's role were gone.
"""
import json
import os
import threading

from src.tools import manifest as m


def _seed(ws):
    (ws / "top.v").write_text("module top(input clk); endmodule\n")
    (ws / "check_gate.v").write_text("`include \"x.vh\"\n")  # no module: derives as rtl
    m.read_manifest(str(ws), session_id="s")
    m.write_manifest(str(ws), {
        "simTop": "my_tb", "passMarker": "TEST PASSED",
        "files": [{"path": "check_gate.v", "role": "tb"}],
    }, session_id="s")


def _overrides(ws):
    raw = json.loads((ws / "manifest.json").read_text())
    return raw["simTop"], raw["passMarker"], {f["path"]: f["role"] for f in raw["files"]}["check_gate.v"]


def test_an_unreadable_manifest_is_not_rebuilt_over(tmp_path):
    _seed(tmp_path)
    good = (tmp_path / "manifest.json").read_text()
    (tmp_path / "manifest.json").write_text("")  # what a reader saw mid-write
    got = m.read_manifest(str(tmp_path), session_id="s")
    assert got.synthTop == "top"  # still answers
    assert (tmp_path / "manifest.json").read_text() == ""  # and wrote nothing back
    (tmp_path / "manifest.json").write_text(good)
    assert _overrides(tmp_path) == ("my_tb", "TEST PASSED", "tb")


def test_a_read_that_changes_nothing_does_not_rewrite_the_file(tmp_path):
    _seed(tmp_path)
    path = tmp_path / "manifest.json"
    m.read_manifest(str(tmp_path), session_id="s")  # settle
    os.utime(path, (1, 1))
    m.read_manifest(str(tmp_path), session_id="s")
    assert path.stat().st_mtime == 1


def test_concurrent_reads_and_writes_keep_the_overrides(tmp_path):
    _seed(tmp_path)
    stop = threading.Event()
    errors = []

    def reader():
        while not stop.is_set():
            try:
                m.read_manifest(str(tmp_path), session_id="s")
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)

    threads = [threading.Thread(target=reader) for _ in range(6)]
    for t in threads:
        t.start()
    try:
        for i in range(150):
            # a real change each time, so every iteration rewrites the file
            m.write_manifest(str(tmp_path), {"clockPeriodNs": 5.0 + i}, session_id="s")
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert not errors
    assert _overrides(tmp_path) == ("my_tb", "TEST PASSED", "tb")
    assert not [p for p in os.listdir(tmp_path) if p.endswith(".tmp")]


# ---- review 2 (PR 145), finding 7: an explicit write never persists over an unreadable file ----

def test_write_over_an_unreadable_manifest_raises_and_keeps_the_file(tmp_path):
    import pytest

    _seed(tmp_path)
    good = (tmp_path / "manifest.json").read_text()
    (tmp_path / "manifest.json").write_text(good[:40])  # an older writer mid-truncate
    with pytest.raises(m.ManifestUnreadable, match="nothing was saved"):
        m.write_manifest(str(tmp_path), {"clockPeriodNs": 7.5}, session_id="s")
    assert (tmp_path / "manifest.json").read_text() == good[:40]
    (tmp_path / "manifest.json").write_text(good)
    assert _overrides(tmp_path) == ("my_tb", "TEST PASSED", "tb")


def test_update_manifest_tool_and_rest_turn_unreadable_into_a_clean_error(tmp_path):
    import pytest

    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api.actions import build_actions_router
    from src.tools import wrappers
    from src.utils.session_context import SessionContext, session_scope

    ws = tmp_path / "s"
    ws.mkdir()
    _seed(ws)
    (ws / "manifest.json").write_text("{")
    with session_scope(SessionContext("s", str(ws))):
        out = wrappers.update_manifest.func(json.dumps({"clockPeriodNs": 7.5}))
    assert out.startswith("Error: manifest.json exists but could not be read")
    app = FastAPI()
    app.include_router(build_actions_router(lambda sid: str(tmp_path / sid)))
    r = TestClient(app).put("/api/workspace/s/manifest", json={"clockPeriodNs": 7.5})
    assert r.status_code == 409 and "could not be read" in json.dumps(r.json())
    assert (ws / "manifest.json").read_text() == "{"


# ---- finding 12: a read whose write-back the filesystem refuses still answers ----

def test_read_skips_the_write_back_when_replace_keeps_failing(tmp_path, monkeypatch):
    import pytest

    _seed(tmp_path)
    (tmp_path / "extra.v").write_text("module extra; endmodule\n")  # the read must reconcile + save
    before = (tmp_path / "manifest.json").read_text()

    def locked(src, dst):  # Windows: a reader holds manifest.json open
        raise PermissionError(13, "The process cannot access the file", dst)

    monkeypatch.setattr(m.os, "replace", locked)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    got = m.read_manifest(str(tmp_path), session_id="s")
    assert any(f.path == "extra.v" for f in got.files)  # answered
    assert (tmp_path / "manifest.json").read_text() == before
    assert not [p for p in os.listdir(tmp_path) if p.startswith(".manifest.")]  # no temp left
    with pytest.raises(PermissionError):
        m.write_manifest(str(tmp_path), {"clockPeriodNs": 7.5}, session_id="s")


def test_replace_succeeds_after_a_brief_lock(tmp_path, monkeypatch):
    _seed(tmp_path)
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError(13, "locked", dst)
        return real(src, dst)

    monkeypatch.setattr(m.os, "replace", flaky)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    m.write_manifest(str(tmp_path), {"clockPeriodNs": 7.5}, session_id="s")
    assert json.loads((tmp_path / "manifest.json").read_text())["clockPeriodNs"] == 7.5
