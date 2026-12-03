"""A failed stdcell download says why.

The bootstrap swallowed the download error: the sky130hd source recorded only
"tarball_download_failed" in the manifest, and the user saw "Bootstrap completed
but found no .v files" — which reads like a packaging bug, not "this host has
no route to codeload.github.com". Found by the UART spec-to-GDS demo run.
"""
import urllib.error

import pytest

from src.tools import stdcells


def _offline(monkeypatch, exc):
    def urlopen(*a, **k):
        raise exc

    monkeypatch.setattr(stdcells.urllib.request, "urlopen", urlopen)


def test_sky130_failure_names_the_network_error(tmp_path, monkeypatch):
    _offline(monkeypatch, urllib.error.URLError("[Errno -3] Temporary failure in name resolution"))
    with pytest.raises(FileNotFoundError) as ei:
        stdcells.bootstrap_stdcells(str(tmp_path), "sky130hd")
    msg = str(ei.value)
    assert "tarball_download_failed" in msg          # pre-fix: only "found no .v files"
    assert "name resolution" in msg
    assert "codeload.github.com" in msg


def test_asap7_failure_names_the_http_status(tmp_path, monkeypatch):
    _offline(monkeypatch, urllib.error.HTTPError("https://x", 403, "Forbidden", None, None))
    with pytest.raises(FileNotFoundError) as ei:
        stdcells.bootstrap_stdcells(str(tmp_path), "asap7")
    msg = str(ei.value)
    assert "403" in msg and "asap7sc7p5t_" in msg


def test_download_file_reports_why(tmp_path, monkeypatch):
    _offline(monkeypatch, TimeoutError("timed out"))
    why = []
    assert stdcells._download_file("https://x", str(tmp_path / "f"), errors=why) is False
    assert why == ["TimeoutError: timed out"]
