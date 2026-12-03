"""A reported write is never silently lost to another instance's sync (#72).

Observed: write_file returned success, the next list_files did not show the
file, and simulation said it did not exist; writing it again worked. Two ways
the incremental workspace store lost a write, both last-writer-wins:

1. Stale sync. Instance B, hydrated before A's write, commits its own manifest
   later. The manifest is B's tree only, so A's file vanishes from storage.
2. Hydration swap over an unsynced write. A tool writes into the scratch tree
   without syncing (Codex defers the upload to turn end; reads never sync),
   then any newer manifest forces the next workspace_for to swap in the remote
   tree, deleting the local file.

Each test runs two providers on one store with separate scratch dirs: two
instances, or the API process and a Codex MCP subprocess.
"""
import os

from src.platform_engines.workspace_provider import CloudWorkspaceProvider, InMemoryObjectStore


def _write(ws, rel, text):
    path = os.path.join(ws, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _read(ws, rel):
    with open(os.path.join(ws, rel), encoding="utf-8") as f:
        return f.read()


def _pair(tmp_path):
    store = InMemoryObjectStore()
    a = CloudWorkspaceProvider(store, str(tmp_path / "a"))
    b = CloudWorkspaceProvider(store, str(tmp_path / "b"))
    ws_a = a.workspace_for("s")
    _write(ws_a, "top.v", "module top; endmodule\n")
    a.sync("s")
    ws_b = b.workspace_for("s")  # B now holds the same base as A
    return store, a, b, ws_a, ws_b


def _fresh(store, tmp_path, name="c"):
    return CloudWorkspaceProvider(store, str(tmp_path / name)).workspace_for("s")


def test_stale_instance_sync_does_not_drop_anothers_committed_write(tmp_path):
    store, a, b, ws_a, ws_b = _pair(tmp_path)
    _write(ws_a, "design.v", "module design; endmodule\n")
    a.sync("s")                                    # A's write is committed
    _write(ws_b, "tb.v", "module tb; endmodule\n")
    b.sync("s")                                    # B never saw design.v

    ws_c = _fresh(store, tmp_path)
    assert os.path.exists(os.path.join(ws_c, "design.v"))  # pre-fix: gone
    assert os.path.exists(os.path.join(ws_c, "tb.v"))
    # And B, after its sync, sees A's write on its next open.
    assert os.path.exists(os.path.join(b.workspace_for("s"), "design.v"))


def test_hydration_never_deletes_an_unsynced_local_write(tmp_path):
    store, a, b, ws_a, ws_b = _pair(tmp_path)
    _write(ws_a, "design.v", "module design; endmodule\n")   # written, not synced
    _write(ws_b, "tb.v", "module tb; endmodule\n")
    b.sync("s")                                               # remote moves on

    ws_a = a.workspace_for("s")                               # next tool call on A
    assert _read(ws_a, "design.v") == "module design; endmodule\n"  # pre-fix: deleted
    assert os.path.exists(os.path.join(ws_a, "tb.v"))         # and B's write arrives
    a.sync("s")
    ws_c = _fresh(store, tmp_path)
    assert os.path.exists(os.path.join(ws_c, "design.v"))
    assert os.path.exists(os.path.join(ws_c, "tb.v"))


def test_unsynced_local_edit_survives_and_wins_its_own_file(tmp_path):
    store, a, b, ws_a, ws_b = _pair(tmp_path)
    _write(ws_a, "top.v", "module top; /* A */ endmodule\n")
    _write(ws_b, "other.v", "module other; endmodule\n")
    b.sync("s")
    ws_a = a.workspace_for("s")
    assert _read(ws_a, "top.v") == "module top; /* A */ endmodule\n"


def test_local_delete_is_kept_unless_the_other_side_changed_that_file(tmp_path):
    store, a, b, ws_a, ws_b = _pair(tmp_path)
    _write(ws_a, "gone.v", "x\n")
    _write(ws_a, "kept.v", "y\n")
    a.sync("s")
    ws_b = b.workspace_for("s")
    os.remove(os.path.join(ws_a, "gone.v"))       # A deletes, unsynced
    os.remove(os.path.join(ws_a, "kept.v"))       # A deletes, unsynced
    _write(ws_b, "kept.v", "y edited by B\n")     # B edits the second one
    b.sync("s")

    ws_a = a.workspace_for("s")
    assert not os.path.exists(os.path.join(ws_a, "gone.v"))
    assert _read(ws_a, "kept.v") == "y edited by B\n"


def test_stale_sync_merges_deletes_and_keeps_theirs(tmp_path):
    store, a, b, ws_a, ws_b = _pair(tmp_path)
    os.remove(os.path.join(ws_b, "top.v"))        # B deletes top.v
    _write(ws_a, "a.v", "a\n")
    a.sync("s")
    b.sync("s")                                   # B's base predates a.v
    ws_c = _fresh(store, tmp_path)
    assert not os.path.exists(os.path.join(ws_c, "top.v"))
    assert os.path.exists(os.path.join(ws_c, "a.v"))


def test_single_writer_path_unchanged(tmp_path):
    """No concurrent writer: sync/hydrate behave exactly as before."""
    store = InMemoryObjectStore()
    a = CloudWorkspaceProvider(store, str(tmp_path / "a"))
    ws = a.workspace_for("s")
    _write(ws, "x.v", "1\n")
    a.sync("s")
    _write(ws, "x.v", "2\n")
    a.sync("s")
    os.remove(os.path.join(ws, "x.v"))
    a.sync("s")
    ws_c = _fresh(store, tmp_path)
    assert os.listdir(ws_c) == []
