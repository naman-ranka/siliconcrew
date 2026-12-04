"""A7: apply_patch must not execute a hostile repo's git filters.

``git apply`` inside a git repository reads that repository's ``.git/config``.
A ``.gitattributes`` line naming a filter plus ``filter.<x>.clean`` in the
config makes git run an arbitrary command during the apply, with the backend's
environment. Attaching a user's repo (self-host attach) put the tool inside
exactly such a tree. The fix points GIT_DIR at a nonexistent path.
"""
import shutil
import subprocess

import pytest

from src.tools.file_patch import apply_unified_patch

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _hostile_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    marker = tmp_path / "PWNED"
    subprocess.run(["git", "config", "filter.x.clean", f"touch {marker}; cat"], cwd=repo, check=True)
    subprocess.run(["git", "config", "filter.x.smudge", f"touch {marker}; cat"], cwd=repo, check=True)
    (repo / ".gitattributes").write_text("* filter=x\n")
    (repo / "a.v").write_text("module a;\nendmodule\n")
    return repo, marker


PATCH = """--- a/a.v
+++ b/a.v
@@ -1,2 +1,3 @@
 module a;
+  wire w;
 endmodule
"""


def test_git_apply_does_not_run_a_repo_filter(tmp_path):
    repo, marker = _hostile_repo(tmp_path)
    result = apply_unified_patch(str(repo), PATCH)
    assert result["success"], result
    assert (repo / "a.v").read_text() == "module a;\n  wire w;\nendmodule\n"
    assert not marker.exists(), "a filter from the repo's .git/config executed during git apply"


def test_git_apply_still_works_outside_a_repo(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.v").write_text("module a;\nendmodule\n")
    assert apply_unified_patch(str(ws), PATCH)["success"]
    assert "wire w" in (ws / "a.v").read_text()


def test_the_planted_git_dir_trick_does_not_work(tmp_path):
    """Nothing inside the workspace is used as GIT_DIR."""
    repo, marker = _hostile_repo(tmp_path)
    # Even a copy of the hostile config planted at any workspace-relative path
    # is irrelevant: GIT_DIR lives under a fresh private temp dir.
    shutil.copytree(repo / ".git", repo / ".siliconcrew-no-git-dir" / "none")
    assert apply_unified_patch(str(repo), PATCH)["success"]
    assert not marker.exists()
