"""L8 / A6: the file tools refuse .git/ in every session; under the native
sandbox a workspace's .git is bound read-only.

A written ``.git/hooks/pre-commit`` or ``.git/config`` is code execution on the
user's next git command. Honest scope: this fences the FILE tools (write,
edit, patch, upload). The bwrap read-only bind covers native children when the
sandbox is active; docker-run tools are NOT fenced (deferred).
"""
import json
import os
import shutil
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.actions import build_actions_router
from src.platform_engines import sandbox as sb
from src.tools import file_ops, wrappers
from src.tools.file_patch import apply_unified_patch
from src.utils.paths import in_git_dir


@pytest.fixture
def repo(tmp_path, monkeypatch):
    ws = tmp_path / "repo"
    (ws / ".git" / "hooks").mkdir(parents=True)
    (ws / ".git" / "config").write_text("[core]\n")
    (ws / "a.v").write_text("module a;\nendmodule\n")
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(ws))
    return ws


@pytest.mark.parametrize("path", [
    ".git/hooks/pre-commit", ".git/config", ".GIT/config", "sub/.git/hooks/x", ".git",
    "./.git/config", "rtl/../.git/config",
])
def test_write_refuses_git_paths(repo, path):
    with pytest.raises(ValueError, match=r"\.git"):
        file_ops.write_file(str(repo), path, "x")
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()
    assert (repo / ".git" / "config").read_text() == "[core]\n"


@pytest.mark.parametrize("path", [".gitignore", ".github/workflows/ci.yml", "git/x.v", "a.git.v"])
def test_write_allows_lookalikes(repo, path):
    file_ops.write_file(str(repo), path, "x")
    assert (repo / path).read_text() == "x"


def test_write_refuses_through_a_symlink_into_git(repo):
    os.symlink(str(repo / ".git"), str(repo / "meta"))
    with pytest.raises(ValueError, match=r"\.git"):
        file_ops.write_file(str(repo), "meta/hooks/pre-commit", "x")
    assert in_git_dir(str(repo), str(repo / "meta" / "config"))


def test_write_file_tool_refuses(repo):
    out = wrappers.write_file.invoke({"filename": ".git/hooks/pre-commit", "content": "#!/bin/sh\n"})
    assert ".git" in out
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()


def test_edit_file_tool_refuses(repo):
    out = json.loads(wrappers.edit_file.invoke({
        "filename": ".git/config", "target_text": "[core]", "replacement_text": "[core]\n\thooksPath=/tmp",
    }))
    assert out["success"] is False and ".git" in out["message"]
    assert (repo / ".git" / "config").read_text() == "[core]\n"


def test_patch_refuses(repo):
    patch = ("--- a/.git/config\n+++ b/.git/config\n@@ -1 +1,2 @@\n [core]\n+\thooksPath=/tmp\n")
    res = apply_unified_patch(str(repo), patch)
    assert res["success"] is False and ".git" in res["message"]
    assert (repo / ".git" / "config").read_text() == "[core]\n"


def test_upload_refuses(repo):
    app = FastAPI()
    app.include_router(build_actions_router(lambda sid: str(repo)))
    c = TestClient(app)
    r = c.post("/api/workspace/s/files", files=[("files", ("pre-commit", b"#!/bin/sh\n", "text/plain"))],
               data={"dir": ".git/hooks"})
    assert r.status_code == 400
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()
    r = c.post("/api/workspace/s/files", files=[("files", ("x", b"y", "text/plain"))],
               data={"dir": "sub/.git"})
    assert r.status_code == 400
    assert not (repo / "sub").exists()  # refused before any mkdir


def test_bwrap_prefix_binds_git_read_only_after_the_writable_bind(repo):
    argv = sb.bwrap_prefix(str(repo))
    w = os.path.realpath(str(repo))
    git = os.path.join(w, ".git")
    i_rw = argv.index("--bind")
    assert argv[i_rw + 1:i_rw + 3] == [w, w]
    j = max(k for k, a in enumerate(argv) if a == "--ro-bind")
    assert argv[j + 1:j + 3] == [git, git] and j > i_rw  # mounted on top


def test_bwrap_prefix_without_git_is_unchanged(tmp_path):
    argv = sb.bwrap_prefix(str(tmp_path))
    assert os.path.join(os.path.realpath(str(tmp_path)), ".git") not in argv


@pytest.mark.skipif(not (shutil.which("bwrap") and sb._probe_bwrap()), reason="bubblewrap not usable here")
def test_real_bwrap_child_cannot_write_git_but_can_write_the_workspace(repo):
    argv = sb.bwrap_prefix(str(repo)) + [
        "sh", "-c", "touch ok.txt; touch .git/hooks/pre-commit 2>/dev/null; exit 0"]
    subprocess.run(argv, check=True, capture_output=True, timeout=30)
    assert (repo / "ok.txt").exists()
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()


def test_delete_refuses_a_git_file_and_nested_gitfile(tmp_path):
    """Adversarial review #1: a worktree or submodule has `.git` as a FILE.
    The dot-directory refusal only looked at parents, so delete removed it and
    the checkout stopped being a repository."""
    ws = tmp_path / "wt"
    (ws / "sub").mkdir(parents=True)
    (ws / ".git").write_text("gitdir: /elsewhere/.git/worktrees/wt\n")
    (ws / "sub" / ".git").write_text("gitdir: ../.git/modules/sub\n")
    for rel in (".git", "sub/.git"):
        with pytest.raises(ValueError):
            file_ops.delete_file(str(ws), rel)
    assert (ws / ".git").exists() and (ws / "sub" / ".git").exists()
