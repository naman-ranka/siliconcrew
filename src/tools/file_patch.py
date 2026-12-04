import os
import re
import shutil
import subprocess
import tempfile
from typing import Dict, List

from src.utils.paths import GIT_DIR_REFUSAL, in_git_dir


_PATH_RE = re.compile(r"^(?:\+\+\+|---)\s+(?:a/|b/)?([^\t\n\r]+)")


def _extract_patch_paths(unified_diff: str) -> List[str]:
    paths = []
    for line in unified_diff.splitlines():
        m = _PATH_RE.match(line)
        if not m:
            continue
        p = m.group(1).strip()
        if p == "/dev/null":
            continue
        paths.append(p)
    # preserve order, de-dup
    seen = set()
    out = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _validate_workspace_paths(workspace: str, rel_paths: List[str]) -> Dict[str, str]:
    w = os.path.abspath(workspace)
    for rel in rel_paths:
        if os.path.isabs(rel):
            return {"ok": False, "error": f"Absolute patch path is not allowed: {rel}"}
        norm = os.path.normpath(rel)
        target = os.path.abspath(os.path.join(w, norm))
        if not target.startswith(w + os.sep) and target != w:
            return {"ok": False, "error": f"Patch path escapes workspace: {rel}"}
        if in_git_dir(w, target):
            return {"ok": False, "error": GIT_DIR_REFUSAL}
    return {"ok": True}


def apply_unified_patch(workspace: str, unified_diff: str) -> Dict:
    if not unified_diff.strip():
        return {"success": False, "message": "Empty patch."}

    paths = _extract_patch_paths(unified_diff)
    if not paths:
        return {"success": False, "message": "No patch file paths found in unified diff headers."}

    valid = _validate_workspace_paths(workspace, paths)
    if not valid.get("ok"):
        return {"success": False, "message": valid["error"]}

    # git apply works in non-repo directories for patch application.
    #
    # GIT_DIR points at a path that does not exist, so git never discovers a
    # repository around ``workspace``. Without this, applying a patch inside a
    # user's repo (self-host attach) reads that repo's .git/config, and a
    # ``filter.<x>.clean`` named by .gitattributes EXECUTES during git apply
    # with this backend's environment (API keys included). Patch application
    # itself needs no repository.
    # The nonexistent path lives under a fresh private temp dir, so nothing an
    # agent can write (the workspace included) can ever plant a git dir there.
    no_git = tempfile.mkdtemp(prefix="sc-no-git-")
    env = dict(os.environ)
    env["GIT_DIR"] = os.path.join(no_git, "none")
    env.pop("GIT_WORK_TREE", None)
    try:
        return _run_git_apply(workspace, unified_diff, paths, env)
    finally:
        shutil.rmtree(no_git, ignore_errors=True)


def _run_git_apply(workspace: str, unified_diff: str, paths: List[str], env: Dict) -> Dict:
    check_cmd = ["git", "apply", "--check", "--recount", "--whitespace=nowarn", "-"]
    apply_cmd = ["git", "apply", "--recount", "--whitespace=nowarn", "-"]

    try:
        chk = subprocess.run(check_cmd, cwd=workspace, input=unified_diff, text=True, capture_output=True, env=env)
    except Exception as exc:
        return {"success": False, "message": f"Failed to run git apply check: {exc}"}

    if chk.returncode != 0:
        detail = (chk.stderr or chk.stdout or "").strip()
        return {"success": False, "message": f"Patch check failed: {detail}"}

    try:
        res = subprocess.run(apply_cmd, cwd=workspace, input=unified_diff, text=True, capture_output=True, env=env)
    except Exception as exc:
        return {"success": False, "message": f"Failed to run git apply: {exc}"}

    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        return {"success": False, "message": f"Patch apply failed: {detail}"}

    return {
        "success": True,
        "message": "Patch applied successfully.",
        "files_changed": paths,
    }
