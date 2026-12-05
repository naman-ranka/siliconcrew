"""I8: saving an attached session as a template is refused in v1.

``export_session_bundle`` (also reached by scripts/export_bundle.py) copies
the session workspace; for an attached session that is the user's whole
folder. It must refuse before copying anything.
"""
import os

import pytest

from src.utils import templates as T
from src.utils.session_manager import SessionManager


def test_export_refuses_an_attached_session(tmp_path):
    sm = SessionManager(base_dir=str(tmp_path / "ws"), db_path=str(tmp_path / "state.db"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "top.v").write_text("module top; endmodule\n")
    sid = sm.create_session("repo")
    sm.set_attached_root(sid, str(repo))
    out = tmp_path / "examples" / "x"
    with pytest.raises(ValueError, match="attached"):
        T.export_session_bundle(sm, sid, str(out), db_path=sm.db_path, name="X")
    assert not out.exists()


def test_export_of_a_normal_session_is_unchanged(tmp_path):
    sm = SessionManager(base_dir=str(tmp_path / "ws"), db_path=str(tmp_path / "state.db"))
    sid = sm.create_session("plain")
    with open(os.path.join(sm.get_workspace_path(sid), "top.v"), "w") as f:
        f.write("module top; endmodule\n")
    res = T.export_session_bundle(sm, sid, str(tmp_path / "examples" / "plain"), db_path=sm.db_path,
                                  name="Plain")
    assert os.path.exists(tmp_path / "examples" / "plain" / "workspace" / "top.v")
    assert res is not None
