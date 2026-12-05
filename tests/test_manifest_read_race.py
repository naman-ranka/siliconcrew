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
