"""Uploads and editor saves are Activity events (issue #87, invariant 3).

Every actor's workspace mutation must land in attempt_events.jsonl. Uploads and
the editor's save went straight to disk, so the Activity dock showed "No activity
yet" right after a user added RTL — and an agent reading the log could not see
where those files came from.
"""
import os

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.actions import build_actions_router

SID = "proj/sess"
DUT = "module counter(input clk, output reg [7:0] q); always @(posedge clk) q<=q+1; endmodule\n"
TB = "module counter_tb; endmodule\n"


@pytest.fixture()
def client(tmp_path):
    base = str(tmp_path)

    def resolve(session_id: str) -> str:
        ws = os.path.join(base, session_id)
        os.makedirs(ws, exist_ok=True)
        return ws

    app = FastAPI()
    app.include_router(build_actions_router(resolve))
    return TestClient(app), resolve(SID)


def _activity(c):
    r = c.get(f"/api/workspace/{SID}/activity")
    assert r.status_code == 200
    return r.json()["events"]


def test_multi_file_upload_is_exactly_one_user_event(client):
    c, _ws = client
    files = [("files", ("counter.v", DUT, "text/plain")), ("files", ("counter_tb.v", TB, "text/plain"))]
    assert c.post(f"/api/workspace/{SID}/files", files=files).status_code == 200

    events = _activity(c)
    assert len(events) == 1, events
    ev = events[0]
    assert ev["source"] == "user"
    assert ev["tool"] == "write_file"
    assert ev["status"] == "ok"
    assert ev["args"]["origin"] == "upload"
    assert sorted(ev["args"]["files"]) == ["counter.v", "counter_tb.v"]
    assert ev["args"]["dir"] == "."
    assert "path" not in ev["args"]  # several files: no single artifact to open
    assert "Uploaded 2 files" in ev["resultSummary"]
    assert "counter_tb.v" in ev["resultSummary"]


def test_subdirectory_upload_names_target_dir_and_path(client):
    c, _ws = client
    r = c.post(
        f"/api/workspace/{SID}/files",
        files=[("files", ("counter.v", DUT, "text/plain"))],
        data={"dir": "rtl/core"},
    )
    assert r.status_code == 200
    (ev,) = _activity(c)
    assert ev["args"]["dir"] == "rtl/core"
    assert ev["args"]["files"] == ["rtl/core/counter.v"]
    assert ev["args"]["path"] == "rtl/core/counter.v"


def test_event_never_carries_file_content(client):
    c, ws = client
    big = "// " + "x" * 50_000 + "\n" + DUT
    c.post(f"/api/workspace/{SID}/files", files=[("files", ("big.v", big, "text/plain"))])
    with open(os.path.join(ws, "attempt_events.jsonl"), encoding="utf-8") as f:
        log = f.read()
    assert "x" * 1000 not in log
    (ev,) = _activity(c)
    assert f"({len(big)} bytes)" in ev["resultSummary"]


def test_refused_upload_records_nothing(client):
    c, _ws = client
    r = c.post(
        f"/api/workspace/{SID}/files",
        files=[("files", ("x.v", DUT, "text/plain"))],
        data={"dir": "../escape"},
    )
    assert r.status_code == 400
    assert _activity(c) == []


def test_editor_save_is_a_user_write_event(client):
    c, _ws = client
    r = c.put(f"/api/workspace/{SID}/code/rtl/counter.v", json={"content": DUT})
    assert r.status_code == 200
    (ev,) = _activity(c)
    assert ev["source"] == "user"
    assert ev["tool"] == "write_file"
    assert ev["args"]["origin"] == "editor"
    assert ev["args"]["path"] == "rtl/counter.v"
    assert "Saved 1 file" in ev["resultSummary"]


def test_refused_editor_save_records_nothing(client):
    c, _ws = client
    r = c.put(f"/api/workspace/{SID}/code/..%2F..%2Fescape.v", json={"content": DUT})
    assert r.status_code in (400, 404)
    assert _activity(c) == []


def test_upload_refused_part_way_writes_nothing(client, tmp_path):
    """Review follow-up: the second file's destination is a symlink out of the
    workspace. The refusal used to come after the first file was already on
    disk, with no Activity event for it."""
    c, ws = client
    outside = tmp_path / "outside.v"
    outside.write_text("// not yours\n")
    os.symlink(str(outside), os.path.join(ws, "evil.v"))
    files = [("files", ("counter.v", DUT, "text/plain")), ("files", ("evil.v", TB, "text/plain"))]
    r = c.post(f"/api/workspace/{SID}/files", files=files)
    assert r.status_code == 400
    assert not os.path.exists(os.path.join(ws, "counter.v"))
    assert outside.read_text() == "// not yours\n"
    assert _activity(c) == []
