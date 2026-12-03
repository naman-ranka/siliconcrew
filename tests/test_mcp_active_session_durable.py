"""The MCP active session survives instances and stays per user (#69).

Hosted runs one stateless streamable-HTTP server per instance, multiplexing
every tenant. ``current_session`` was a plain attribute on it: one pointer for
all users (the last selection won), held in process memory (lost on every
revision roll or cross-instance request, so tools failed with "No active
session" until the user re-selected).

Two servers over the same metadata DB stand in for two instances (or one
instance before and after a roll).
"""
import asyncio
import importlib
import sqlite3

import pytest

from src.platform_engines.metadata_store import PostgresMetadataStore, SqliteMetadataStore


def _text(results):
    return " ".join(getattr(r, "text", "") for r in results)


@pytest.fixture
def make_server(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("RTL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RTL_WORKSPACE", str(tmp_path / "ws"))
    import mcp_server as mcp_mod

    importlib.reload(mcp_mod)

    def make(hosted: bool, actor: dict):
        server = mcp_mod.RTLDesignMCPServer(codex_tools=False)
        server._hosted = hosted
        server.scoped_user_id = lambda: actor["uid"]
        return server

    return make


def test_hosted_active_session_survives_another_instance(make_server):
    actor = {"uid": "alice"}
    a = make_server(True, actor)
    sid = a.session_manager.create_session("d1", user_id="alice")
    a.current_session = sid

    b = make_server(True, actor)  # a fresh instance / the next revision
    assert b.current_session == sid  # pre-fix: None → "No active session"
    out = _text(asyncio.run(b.call_tool("write_file", {"filename": "x.v", "content": "module x; endmodule\n"})))
    assert "no active session" not in out.lower()


def test_hosted_active_session_is_per_user(make_server):
    actor = {"uid": "alice"}
    server = make_server(True, actor)
    alice_sid = server.session_manager.create_session("a", user_id="alice")
    bob_sid = server.session_manager.create_session("b", user_id="bob")

    server.current_session = alice_sid
    actor["uid"] = "bob"
    server.current_session = bob_sid
    assert server.current_session == bob_sid
    actor["uid"] = "alice"
    assert server.current_session == alice_sid  # pre-fix: bob_sid (the last writer)


def test_switching_on_one_instance_is_seen_by_the_other(make_server):
    actor = {"uid": "alice"}
    a = make_server(True, actor)
    b = make_server(True, actor)
    s1 = a.session_manager.create_session("d1", user_id="alice")
    s2 = a.session_manager.create_session("d2", user_id="alice")
    a.current_session = s1
    assert b.current_session == s1
    b.current_session = s2
    assert a.current_session == s2  # no stale per-instance cache wins


def test_deleted_session_is_no_longer_active(make_server):
    actor = {"uid": "alice"}
    server = make_server(True, actor)
    sid = server.session_manager.create_session("d1", user_id="alice")
    server.current_session = sid
    server.session_manager.delete_session(sid, user_id="alice")
    assert server.current_session is None


def test_store_outage_falls_back_to_this_users_last_value(make_server, monkeypatch):
    actor = {"uid": "alice"}
    server = make_server(True, actor)
    sid = server.session_manager.create_session("d1", user_id="alice")
    server.current_session = sid

    def boom(*a, **k):
        raise sqlite3.OperationalError("db down")

    monkeypatch.setattr(server.session_manager, "get_active_session", boom)
    assert server.current_session == sid
    actor["uid"] = "bob"
    assert server.current_session is None  # never another user's value


def test_a_switch_the_store_did_not_save_is_not_confirmed(make_server, monkeypatch):
    """Review follow-up: a failed write used to be swallowed, so the tool said
    "Switched" while the durable pointer still named the old session — and the
    next successful read (here, or on another instance) silently went back."""
    actor = {"uid": "alice"}
    server = make_server(True, actor)
    old = server.session_manager.create_session("old", user_id="alice")
    new = server.session_manager.create_session("new", user_id="alice")
    server.current_session = old

    real_set = server.session_manager.set_active_session

    def boom(*a, **k):
        raise sqlite3.OperationalError("db down")

    monkeypatch.setattr(server.session_manager, "set_active_session", boom)
    out = _text(asyncio.run(server.call_tool("set_active_session", {"session_id": new})))
    assert "Switched" not in out and "Did not switch" in out, out
    assert server.current_session == old  # what every instance agrees on

    monkeypatch.setattr(server.session_manager, "set_active_session", real_set)
    out = _text(asyncio.run(server.call_tool("set_active_session", {"session_id": new})))
    assert "Switched" in out
    assert server.current_session == new


def test_self_host_keeps_one_active_session_per_process(make_server):
    """Two local stdio clients each keep their own selection (unchanged)."""
    actor = {"uid": None}
    a = make_server(False, actor)
    b = make_server(False, actor)
    s1 = a.session_manager.create_session("d1", user_id=None)
    a.current_session = s1
    assert a.current_session == s1
    assert b.current_session is None


def test_sqlite_store_round_trip(tmp_path):
    store = SqliteMetadataStore(str(tmp_path / "state.db"))
    store.init_schema()
    assert store.get_active_session("alice") is None
    store.set_active_session("alice", "s1", None)
    store.set_active_session("alice", "s2", None)  # upsert, not a second row
    store.set_active_session("bob", "s3", None)
    assert store.get_active_session("alice") == "s2"
    assert store.get_active_session("bob") == "s3"
    store.set_active_session("alice", None, None)
    assert store.get_active_session("alice") is None
    assert store.get_active_session("bob") == "s3"


def test_postgres_store_sql_shape():
    sink = []

    class Cur:
        description = [("session_id",)]

        def execute(self, sql, params=()):
            sink.append((sql, params))

        def fetchone(self):
            return ("s1",)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Conn:
        def cursor(self):
            return Cur()

        def commit(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    store = PostgresMetadataStore("postgres://x", connect=lambda dsn: Conn())
    store.init_schema()
    assert any("CREATE TABLE IF NOT EXISTS mcp_active_session" in sql for sql, _ in sink)
    store.set_active_session("alice", "s1", "now")
    sql, params = sink[-1]
    assert "ON CONFLICT (user_key) DO UPDATE" in sql and params == ("alice", "s1", "now")
    assert store.get_active_session("alice") == "s1"
    store.set_active_session("alice", None, "now")
    assert sink[-1] == ("DELETE FROM mcp_active_session WHERE user_key = %s", ("alice",))
