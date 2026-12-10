import os
import re
import subprocess
from typing import Dict, List

from src.utils.paths import GIT_DIR_REFUSAL, in_git_dir


_PATH_RE = re.compile(r"^(?:\+\+\+|---)\s+(?:a/|b/)?([^\t\n\r]+)")
# git-style rename/copy targets name a file the patch writes, too.
_MOVE_RE = re.compile(r"^(?:rename|copy) (?:from|to) ([^\t\n\r]+)")


def _extract_patch_paths(unified_diff: str) -> List[str]:
    paths = []
    for line in unified_diff.splitlines():
        m = _PATH_RE.match(line) or _MOVE_RE.match(line)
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
        try:
            from src.tools.file_ops import refuse_platform_file, refuse_unsafe_name

            refuse_unsafe_name(rel)
            refuse_platform_file(w, norm)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    return {"ok": True}


_GIT_FLAGS = ["--recount", "--whitespace=nowarn"]
#: ``git apply --summary`` lines that make a path a symlink. A patch may not
#: create one: a link is how a cited file becomes /dev/zero or a platform file
#: under another name, and no design flow needs an agent to make links.
_SYMLINK_RE = re.compile(r"^\s*(?:create mode 120000|mode change \d+ => 120000)\s", re.M)
_C_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}


def _c_unquote(name: str) -> str:
    """git's C-style quoting (``"a/\\156ame"``) undone; unquoted names as is."""
    name = name.rstrip("\n\r")
    if not (len(name) >= 2 and name.startswith('"') and name.endswith('"')):
        return name
    body, out, i = name[1:-1], bytearray(), 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in "0123" and re.match(r"[0-7]{3}", body[i + 1:i + 4]):
                out.append(int(body[i + 1:i + 4], 8))
                i += 4
                continue
            if nxt in _C_ESCAPES:
                out.append(_C_ESCAPES[nxt])
                i += 2
                continue
        out += ch.encode("utf-8")
        i += 1
    return out.decode("utf-8", "surrogateescape")


def _git_env(workspace: str) -> Dict[str, str]:
    # Never discover an enclosing repository: inside one, git rewrites every
    # patch path relative to that repository's top level, so the paths it
    # reports would not be the workspace-relative paths it writes.
    env = dict(os.environ)
    env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(os.path.abspath(workspace))
    for k in ("GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(k, None)
    # The ceiling stops discovery of an ENCLOSING repository, but a workspace
    # that is itself a repository (self-host attach) would still be found: git
    # would read its .git/config, and a ``filter.<x>.clean`` named by
    # .gitattributes EXECUTES during git apply with this backend's environment
    # (API keys included). GIT_DIR at a path that cannot exist (a child of the
    # null device, which nothing can create) makes git see no repository at
    # all; patch application needs none.
    env["GIT_DIR"] = os.path.join(os.devnull, "none")
    return env


def _git_paths(workspace: str, unified_diff: str) -> Dict:
    """Every path ``git apply`` itself would touch, as git parses the patch
    (its ``-p1`` stripping and C-unquoting, not ours), or the refusal.

    ``--numstat -z`` names each file written, created or deleted (the new name
    of a rename); a rename's source is removed too, so its ``rename from``
    header (C-quoted, never prefix-stripped) is added. ``--summary`` shows
    created symlinks and mode changes to one."""
    env = _git_env(workspace)
    try:
        num = subprocess.run(["git", "apply", "--numstat", "-z", *_GIT_FLAGS, "-"], cwd=workspace,
                             input=unified_diff.encode("utf-8", "surrogateescape"),
                             capture_output=True, env=env)
        summ = subprocess.run(["git", "apply", "--summary", *_GIT_FLAGS, "-"], cwd=workspace,
                              input=unified_diff, text=True, capture_output=True, env=env)
    except Exception as exc:
        return {"ok": False, "error": f"Failed to run git apply check: {exc}"}
    if num.returncode != 0 or summ.returncode != 0:
        detail = (num.stderr.decode("utf-8", "replace") or summ.stderr or "").strip()
        return {"ok": False, "error": f"Patch check failed: {detail}"}
    if _SYMLINK_RE.search(summ.stdout or ""):
        return {"ok": False, "error": "Refusing a patch that creates a symbolic link "
                                      "(new file mode 120000): write the file's content instead."}
    paths: List[str] = []
    for rec in num.stdout.split(b"\0"):
        if not rec:
            continue
        parts = rec.split(b"\t", 2)
        if len(parts) == 3 and parts[2]:
            paths.append(parts[2].decode("utf-8", "surrogateescape"))
    for line in unified_diff.splitlines():
        m = re.match(r"^rename from (.+)$", line)
        if m:
            paths.append(_c_unquote(m.group(1)))
    return {"ok": True, "paths": paths}


def apply_unified_patch(workspace: str, unified_diff: str) -> Dict:
    if not unified_diff.strip():
        return {"success": False, "message": "Empty patch."}

    paths = _extract_patch_paths(unified_diff)
    if not paths:
        return {"success": False, "message": "No patch file paths found in unified diff headers."}

    valid = _validate_workspace_paths(workspace, paths)
    if not valid.get("ok"):
        return {"success": False, "message": valid["error"]}

    # The refusal must judge the paths git will write, not our reading of the
    # headers: git strips any one leading component (``x/attempt_events.jsonl``)
    # and C-unquotes (``"a/report_\\156otes.jsonl"``), which a header regex
    # would let past.
    touched = _git_paths(workspace, unified_diff)
    if not touched.get("ok"):
        return {"success": False, "message": touched["error"]}
    valid = _validate_workspace_paths(workspace, touched["paths"])
    if not valid.get("ok"):
        return {"success": False, "message": valid["error"]}

    # git apply works in non-repo directories for patch application.
    check_cmd = ["git", "apply", "--check", *_GIT_FLAGS, "-"]
    apply_cmd = ["git", "apply", *_GIT_FLAGS, "-"]
    env = _git_env(workspace)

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
        "files_changed": list(dict.fromkeys(touched["paths"])) or paths,
    }
