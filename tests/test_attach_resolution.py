"""Self-host attach, part 1: the ``attached_root`` column and the two resolvers.

An attached session is an ordinary session row with a nullable
``attached_root``. ``SessionManager.get_workspace_path`` and
``LocalWorkspaceProvider`` return that folder; ``base_dir/<session_id>`` stays
an empty placeholder so deleting a session can never reach the user's files.
"""
import asyncio
import datetime
import hashlib
import os
import sqlite3

import pytest

from src.platform_engines import workspace_provider as wp
from src.platform_engines.metadata_store import PostgresMetadataStore, SqliteMetadataStore
from src.utils.attached import (
    AttachedFolderMissing,
    check_resolved_root,
    make_store_lookup,
)
from src.utils.session_context import LocalWorkspaceProvider
from src.utils.session_manager import SessionManager


def _tree_digest(root):
    """Byte-level fingerprint of every file under ``root`` (path + content)."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for f in sorted(filenames):
            p = os.path.join(dirpath, f)
            h.update(os.path.relpath(p, root).encode())
            with open(p, "rb") as fh:
                h.update(fh.read())
    return h.hexdigest()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A self-host layout under tmp: base, data dir, and a user's repo."""
    base = tmp_path / "workspace"
    data = tmp_path / "data"
    repo = tmp_path / "projects" / "uart"
    (repo / "rtl").mkdir(parents=True)
    (repo / "rtl" / "uart.v").write_text("module uart; endmodule\n")
    (repo / "README.md").write_text("my repo\n")
    data.mkdir()
    monkeypatch.setenv("RTL_WORKSPACE", str(base))
    monkeypatch.setenv("RTL_DATA_DIR", str(data))
    monkeypatch.setenv("SILICONCREW_ATTACH_ROOTS", str(tmp_path / "projects"))
    monkeypatch.setattr(wp, "_PROVIDER", None)
    sm = SessionManager(base_dir=str(base), db_path=str(data / "state.db"))
    return {"base": base, "data": data, "repo": repo, "sm": sm, "tmp": tmp_path}


def _attach(sm, sid, root):
    sm.create_session(sid)
    sm.set_attached_root(sid, os.path.realpath(str(root)))
    return sid


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

def test_store_attached_root_round_trips_and_is_owner_scoped(tmp_path):
    s = SqliteMetadataStore(str(tmp_path / "state.db"))
    s.init_schema()
    now = datetime.datetime.now()
    s.upsert_session("a1", "alice", "a1", "m", None, now)
    assert s.get_session("a1").get("attached_root") is None
    s.set_attached_root("a1", "/x/y", user_id="bob")  # wrong tenant: no-op
    assert s.get_session("a1").get("attached_root") is None
    s.set_attached_root("a1", "/x/y", user_id="alice")
    assert s.get_session("a1", user_id="alice")["attached_root"] == "/x/y"
    assert [r["attached_root"] for r in s.get_all_session_rows()] == ["/x/y"]


def test_store_migrates_a_pre_attach_database(tmp_path):
    """A state.db from before this column gains it on init_schema."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE session_metadata (session_id TEXT PRIMARY KEY, model_name TEXT, "
                 "created_at TIMESTAMP, input_tokens INTEGER, output_tokens INTEGER, "
                 "cached_tokens INTEGER, total_tokens INTEGER, total_cost REAL)")
    conn.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, created_at TIMESTAMP)")
    conn.commit()
    conn.close()
    s = SqliteMetadataStore(str(db))
    s.init_schema()
    cols = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(session_metadata)")}
    assert "attached_root" in cols


def test_postgres_set_attached_root_emits_owner_scoped_update():
    class FakeCursor:
        def __init__(self, sink):
            self.sink = sink

        def execute(self, sql, params=()):
            self.sink.append((sql, params))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class FakeConn:
        def __init__(self, sink):
            self.sink = sink

        def cursor(self):
            return FakeCursor(self.sink)

        def commit(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    sink = []
    store = PostgresMetadataStore("postgres://x", connect=lambda dsn: FakeConn(sink))
    store.set_attached_root("s1", "/home/u/uart", user_id="alice")
    sql, params = sink[-1]
    assert "UPDATE session_metadata SET attached_root = %s" in sql
    assert "WHERE session_id = %s AND user_id = %s" in sql
    assert params == ("/home/u/uart", "s1", "alice")


def test_postgres_schema_adds_the_column():
    sink = []

    class Cur:
        def execute(self, sql, params=()):
            sink.append(sql)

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

    PostgresMetadataStore("postgres://x", connect=lambda dsn: Conn()).init_schema()
    assert any("ADD COLUMN IF NOT EXISTS attached_root TEXT" in s for s in sink)


# ---------------------------------------------------------------------------
# Resolution through both functions
# ---------------------------------------------------------------------------

def test_attached_session_resolves_to_the_folder_through_both_resolvers(env):
    sm, repo, base = env["sm"], env["repo"], env["base"]
    _attach(sm, "uart", repo)
    real = os.path.realpath(str(repo))
    assert sm.get_workspace_path("uart") == real
    provider = wp.get_workspace_provider()
    assert provider.workspace_path_for("uart") == real
    assert provider.workspace_for("uart") == real
    # The placeholder exists and stays empty.
    assert os.listdir(base / "uart") == []


def test_normal_session_is_unchanged(env):
    sm, base = env["sm"], env["base"]
    sm.create_session("plain")
    assert sm.get_workspace_path("plain") == os.path.join(str(base), "plain")
    provider = wp.get_workspace_provider()
    assert provider.workspace_path_for("plain") == os.path.abspath(str(base / "plain"))


def test_tmp_dir_managers_do_not_cross_talk(env, tmp_path):
    """Two managers on two DBs: an attach in one never redirects the other."""
    sm1 = env["sm"]
    _attach(sm1, "uart", env["repo"])
    sm2 = SessionManager(base_dir=str(tmp_path / "other_base"), db_path=str(tmp_path / "other.db"))
    sm2.create_session("uart")
    assert sm2.get_workspace_path("uart") == os.path.join(str(tmp_path / "other_base"), "uart")
    other = LocalWorkspaceProvider(str(tmp_path / "other_base"),
                                   attached_root_for=make_store_lookup(str(tmp_path / "other.db")))
    assert other.workspace_path_for("uart") == os.path.abspath(str(tmp_path / "other_base" / "uart"))


def test_hosted_never_consults_the_column(env, monkeypatch):
    sm = env["sm"]
    _attach(sm, "uart", env["repo"])

    class S:
        hosted = True

    import src.platform_engines.settings as settings_mod
    monkeypatch.setattr(settings_mod, "get_settings", lambda: S())
    assert sm.get_workspace_path("uart") == os.path.join(str(env["base"]), "uart")


def test_list_keeps_an_attached_row_whose_placeholder_was_removed(env):
    sm, base = env["sm"], env["base"]
    _attach(sm, "uart", env["repo"])
    sm.create_session("plain")
    os.rmdir(base / "uart")
    os.rmdir(base / "plain")
    assert sm.get_all_sessions() == ["uart"]


def test_missing_lookup_db_means_nothing_attached(tmp_path):
    lookup = make_store_lookup(str(tmp_path / "nope.db"))
    assert lookup("x") is None
    assert not (tmp_path / "nope.db").exists()  # nothing created


# ---------------------------------------------------------------------------
# Delete = detach (L4), same id after delete
# ---------------------------------------------------------------------------

def test_delete_session_leaves_the_folder_byte_identical(env):
    sm, repo, base = env["sm"], env["repo"], env["base"]
    _attach(sm, "uart", repo)
    before = _tree_digest(repo)
    sm.delete_session("uart")
    assert _tree_digest(repo) == before
    assert not (base / "uart").exists()
    assert sm.get_session_metadata("uart") is None


def test_clear_all_sessions_leaves_the_folder_byte_identical(env):
    sm, repo = env["sm"], env["repo"]
    _attach(sm, "uart", repo)
    before = _tree_digest(repo)
    sm.clear_all_sessions()
    assert _tree_digest(repo) == before


def test_same_id_after_delete_resolves_to_the_placeholder(env):
    sm, repo, base = env["sm"], env["repo"], env["base"]
    _attach(sm, "uart", repo)
    sm.delete_session("uart")
    sm.create_session("uart")
    assert sm.get_workspace_path("uart") == os.path.join(str(base), "uart")
    assert wp.get_workspace_provider().workspace_for("uart") == os.path.abspath(str(base / "uart"))


# ---------------------------------------------------------------------------
# Fail closed (L6), forged pointers, resolution-time re-check (A10)
# ---------------------------------------------------------------------------

def test_missing_folder_raises_and_is_not_recreated(env):
    import shutil

    sm, repo = env["sm"], env["repo"]
    _attach(sm, "uart", repo)
    shutil.rmtree(repo)
    provider = wp.get_workspace_provider()
    with pytest.raises(AttachedFolderMissing):
        provider.workspace_for("uart")
    with pytest.raises(AttachedFolderMissing):
        provider.workspace_path_for("uart")
    assert not repo.exists()


def test_store_error_propagates_as_a_refusal(tmp_path):
    def boom(sid):
        raise sqlite3.OperationalError("disk I/O error")

    p = LocalWorkspaceProvider(str(tmp_path), attached_root_for=boom)
    with pytest.raises(sqlite3.OperationalError):
        p.workspace_for("s")
    assert not (tmp_path / "s").exists()  # no fallback placeholder materialized


def test_a_normal_session_cannot_forge_a_pointer(env, tmp_path):
    sm, base = env["sm"], env["base"]
    sm.create_session("plain")
    ws = base / "plain"
    (ws / ".attached").write_text(str(env["repo"]))
    (ws / "attached_root").write_text(str(env["repo"]))
    (ws / "manifest.json").write_text('{"attached_root": "%s"}' % env["repo"])
    assert sm.get_workspace_path("plain") == str(ws)
    assert wp.get_workspace_provider().workspace_for("plain") == os.path.abspath(str(ws))


def test_root_under_the_workspace_base_is_refused_at_resolution(env):
    base = env["base"]
    inner = base / "sneaky"
    inner.mkdir(parents=True)
    with pytest.raises(AttachedFolderMissing):
        check_resolved_root(str(inner), str(base))
    p = LocalWorkspaceProvider(str(base), attached_root_for=lambda sid: str(inner))
    with pytest.raises(AttachedFolderMissing):
        p.workspace_for("x")


def test_containment_from_an_attached_root(env, tmp_path):
    from src.utils.workspace import resolve_in_workspace

    repo = env["repo"]
    outside = tmp_path / "secret.txt"
    outside.write_text("s")
    os.symlink(str(outside), str(repo / "link_out"))
    for bad in ("../x", "/etc/passwd", "link_out", "rtl/../../x"):
        with pytest.raises(ValueError):
            resolve_in_workspace(bad, workspace=str(repo))
    assert resolve_in_workspace("rtl/uart.v", workspace=str(repo)) == os.path.realpath(
        str(repo / "rtl" / "uart.v"))


# ---------------------------------------------------------------------------
# Handlers for a missing folder (A9)
# ---------------------------------------------------------------------------

def test_rest_maps_a_missing_folder_to_409(env, tmp_path, monkeypatch):
    import api as api_mod
    from starlette.testclient import TestClient

    gone = str(tmp_path / "projects" / "gone")
    env["sm"].create_session("uart")
    monkeypatch.setattr(api_mod, "session_manager", env["sm"])
    provider = LocalWorkspaceProvider(str(env["base"]), attached_root_for=lambda sid: gone)
    monkeypatch.setattr(wp, "_PROVIDER", provider)
    r = TestClient(api_mod.app).get("/api/workspace/uart/manifest")
    assert r.status_code == 409
    assert "missing" in r.json()["detail"]
    assert not os.path.exists(gone)


def test_mcp_reports_a_missing_folder_instead_of_the_placeholder(env, monkeypatch):
    import shutil

    from mcp_server import RTLDesignMCPServer

    sm = env["sm"]
    _attach(sm, "uart", env["repo"])
    server = RTLDesignMCPServer()
    server.current_session = "uart"
    shutil.rmtree(env["repo"])
    with pytest.raises(AttachedFolderMissing):
        server.workspace_path("uart")
    out = asyncio.run(server.call_tool("list_files_tool", {}))
    assert "missing" in out[0].text
    assert not env["repo"].exists()


def test_mcp_resource_read_names_the_missing_folder(env):
    import shutil

    from mcp_server import RTLDesignMCPServer

    _attach(env["sm"], "uart", env["repo"])
    server = RTLDesignMCPServer()
    shutil.rmtree(env["repo"])
    with pytest.raises(ValueError, match="missing"):
        server._materialize_for_read("uart")
    assert not env["repo"].exists()
