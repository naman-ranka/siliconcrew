"""Self-host attach, A1 / I7: nothing may infer the base dir from an attached
workspace's parent.

Attach /home/u/uart with session id ``uart``: a ``dirname``-style inference
yields /home/u, and ``SessionManager(base_dir=/home/u)`` makes
``base_dir/<session_id>`` == the user's repo, which ``delete_session`` would
rmtree. These pin that the Codex-bound MCP subprocess and the subagent
accounting both get the provider's TRUE base.
"""
import os

import pytest

from src.agents import subagents
from src.agents.codex.codex_engine import CodexEngine, CodexTurn
from src.platform_engines import workspace_provider as wp
from src.utils.attached import make_store_lookup
from src.utils.session_context import LocalWorkspaceProvider, SessionContext, session_scope
from src.utils.session_manager import SessionManager


def _env_overrides(overrides):
    import json

    prefix = "mcp_servers.siliconcrew.env."
    out = {}
    for line in overrides:
        if line.startswith(prefix):
            key, _, raw = line[len(prefix):].partition("=")
            out[key] = json.loads(raw)
    return out


@pytest.fixture
def attached(tmp_path, monkeypatch):
    base = tmp_path / "workspace"
    data = tmp_path / "data"
    data.mkdir()
    parent = tmp_path / "home_u"
    repo = parent / "uart"
    repo.mkdir(parents=True)
    (repo / "uart.v").write_text("module uart; endmodule\n")
    monkeypatch.setenv("RTL_DATA_DIR", str(data))
    monkeypatch.setenv("RTL_WORKSPACE", str(base))
    sm = SessionManager(base_dir=str(base), db_path=str(data / "state.db"))
    sm.create_session("uart")
    sm.set_attached_root("uart", os.path.realpath(str(repo)))
    provider = LocalWorkspaceProvider(str(base), attached_root_for=make_store_lookup(str(data / "state.db")))
    monkeypatch.setattr(wp, "_PROVIDER", provider)
    return {"base": base, "data": data, "repo": repo, "parent": parent, "sm": sm}


def test_codex_bound_subprocess_gets_the_true_base_for_an_attached_session(attached, tmp_path):
    engine = CodexEngine(enabled=True, state_dir=str(tmp_path / "state"),
                         local_sqlite_dir=str(tmp_path / "sqlite"),
                         mcp_data_dir=str(attached["data"]), repo_root=str(tmp_path))
    turn = CodexTurn(session_id="uart", thread_id="t1", message="hi",
                     workspace=os.path.realpath(str(attached["repo"])),
                     user_id=None, model_name="gpt-5")
    engine._prepare_paths(turn)
    env = _env_overrides(engine._config_overrides(turn))
    assert env["RTL_WORKSPACE"] == os.path.abspath(str(attached["base"]))
    # And therefore the subprocess's base_dir/<session_id> is the empty
    # placeholder, never the user's repo.
    assert os.path.join(env["RTL_WORKSPACE"], "uart") != os.path.realpath(str(attached["repo"]))


def test_codex_base_for_a_normal_session_is_unchanged(attached, tmp_path):
    engine = CodexEngine(enabled=True, state_dir=str(tmp_path / "state"),
                         local_sqlite_dir=str(tmp_path / "sqlite"),
                         mcp_data_dir=str(attached["data"]), repo_root=str(tmp_path))
    attached["sm"].create_session("plain")
    turn = CodexTurn(session_id="plain", thread_id="t1", message="hi",
                     workspace=str(attached["base"] / "plain"), user_id=None, model_name="gpt-5")
    engine._prepare_paths(turn)
    assert _env_overrides(engine._config_overrides(turn))["RTL_WORKSPACE"] == os.path.abspath(
        str(attached["base"]))


def test_subagent_accounting_on_an_attached_session_writes_nothing_in_the_parent(attached, monkeypatch):
    """_charge builds a SessionManager; it must not be rooted at the repo's parent."""
    parent = attached["parent"]
    before = sorted(os.listdir(parent))
    # Unset RTL_WORKSPACE so only the base inference decides (the Codex/bound
    # subprocess case where the env is whatever the parent passed).
    monkeypatch.delenv("RTL_WORKSPACE", raising=False)
    built = []
    real_init = SessionManager.__init__

    def spy(self, *a, **k):
        real_init(self, *a, **k)
        built.append(self.base_dir)

    monkeypatch.setattr(SessionManager, "__init__", spy)
    ctx = SessionContext(session_id="uart", workspace=os.path.realpath(str(attached["repo"])))
    with session_scope(ctx):
        subagents._charge(ctx, "gemini-3.1-flash-lite", 100, 20)
    assert built == [os.path.abspath(str(attached["base"]))]
    assert sorted(os.listdir(parent)) == before
    meta = attached["sm"].get_session_metadata("uart")
    assert meta["input_tokens"] == 100
