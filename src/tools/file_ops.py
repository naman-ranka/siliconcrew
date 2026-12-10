"""Single source of truth for writing a file into a workspace.

Both callers funnel through here so there is exactly one write path (api-contract
rule #2): the human editor's Save (REST ``POST /file``) and the agent's
``write_file`` ``@tool``. Centralizing it also makes this the one chokepoint
where a future git auto-commit / history hook can be dropped in without touching
either caller.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

from src.utils.paths import GIT_DIR_REFUSAL, in_git_dir, is_within


def _safe_join(workspace: str, path: str) -> str:
    """Join + guard against path traversal escaping the workspace."""
    # Normalize and forbid absolute paths / parent escapes.
    rel = path.replace("\\", "/").lstrip("/")
    abspath = os.path.normpath(os.path.join(workspace, rel))
    if not is_within(workspace, abspath):
        raise ValueError(f"Refusing to write outside the workspace: {path}")
    return abspath


def refuse_git_path(workspace: str, abspath: str) -> None:
    """The shared .git fence for write, edit, patch and upload (L8/A6)."""
    if in_git_dir(workspace, abspath):
        raise ValueError(GIT_DIR_REFUSAL)


_DESIGN_SUFFIXES = (".v", ".sv", ".vh", ".svh", ".sdc")


def reconcile_roles(workspace: str, rel_paths: Any) -> None:
    """Re-read (and persist) the manifest when a design source changed.

    A new/renamed/edited source file can change roles/tops, so the next stage
    selection (lint/sim/synth) is only correct if the manifest saw the change.
    Every writer calls this — whole-file writes below, and the editing tool for
    both an exact replacement and a patch — so no write path is the one that
    leaves the manifest stale. Best-effort: reconciliation never fails a write.
    """
    paths = [rel_paths] if isinstance(rel_paths, str) else list(rel_paths or [])
    if not any(str(p).lower().endswith(_DESIGN_SUFFIXES) for p in paths):
        return
    try:
        from src.tools import manifest as manifest_mod
        from src.utils.session_context import current_session_id

        # read = reconcile + persist
        manifest_mod.read_manifest(workspace, session_id=current_session_id())
    except Exception:
        pass


#: Files the platform writes and no actor may write, edit or delete: the event
#: log is the record of who ran what (report records ride on it), its summary
#: is derived from it, and the report notes carry an author the platform set.
#: A file write there would forge a verdict or an author. They are written
#: only through their own appenders (notes: write_report_note / remove_report_note).
PLATFORM_LOG_FILES = frozenset({"attempt_events.jsonl", "attempt_log.json", "report_notes.jsonl"})


_PLATFORM_FOLDED = {n.casefold(): n for n in PLATFORM_LOG_FILES}


def _platform_name(name: str) -> Optional[str]:
    """The platform file ``name`` would open on a forgiving filesystem: case
    folded (macOS/Windows default volumes), trailing dots and spaces dropped
    (Win32 strips them), an NTFS stream suffix (``name:stream``) ignored."""
    return _PLATFORM_FOLDED.get(name.split(":", 1)[0].rstrip(". ").casefold())


def platform_file_at(workspace: str, abspath: str) -> Optional[str]:
    """The platform file ``abspath`` is, or would write to, else ``None``.

    Platform files live only at the workspace ROOT; a ``sub/report_notes.jsonl``
    that is a different file is an ordinary file. Two rules:

    * identity: an existing path that IS a platform file (``os.path.samefile``:
      a symlink, a hardlink, an 8.3 short name or another case of the name);
    * name: a path whose directory is the root (as spelled or resolved) and
      whose name folds to a platform name (catches not-yet-existing spellings
      such as ``REPORT_NOTES.jsonl`` or ``report_notes.jsonl.`` that a
      case-insensitive or Win32 filesystem would open as the real file).
    """
    root = os.path.normpath(os.path.abspath(workspace))
    real_root = os.path.realpath(workspace)
    for cand, base in ((abspath, root), (os.path.realpath(abspath), real_root)):
        parent = os.path.dirname(cand)
        if parent == base or os.path.realpath(parent) == real_root:
            hit = _platform_name(os.path.basename(cand))
            if hit:
                return hit
    if os.path.exists(abspath):
        for name in PLATFORM_LOG_FILES:
            try:
                if os.path.samefile(abspath, os.path.join(root, name)):
                    return name
            except OSError:
                continue
    return None


def refuse_platform_file(workspace: str, path: str) -> None:
    """Raise ``ValueError`` when ``path`` names a platform-written file, as
    spelled, through a symlink or hardlink, or as another spelling the
    filesystem would resolve to it (:func:`platform_file_at`). Every write path
    calls this: ``write_file`` (agent, MCP, REST editor save), ``edit_file``
    (both forms), uploads and ``delete_file``."""
    abspath = _safe_join(workspace, path)
    hit = platform_file_at(workspace, abspath)
    if hit:
        raise ValueError(
            f"Refusing to change {hit}: the platform writes this file itself (the tool-run "
            "record, or report notes: use write_report_note / remove_report_note)."
        )


#: Never in a file name written through the platform: line separators (all
#: that ``str.splitlines`` breaks on), other C0/C1 controls, bidi overrides.
#: A name is echoed into reports, events and agent text; a CR in one forges a line.
_NAME_CONTROL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


def refuse_unsafe_name(path: str) -> None:
    m = _NAME_CONTROL_RE.search(path or "")
    if m:
        raise ValueError(
            f"Refusing file name {path!r}: it holds a control or line-separator character "
            f"(U+{ord(m.group()):04X})."
        )


def write_file(workspace: str, path: str, content: str) -> Dict[str, Any]:
    """Write ``content`` to ``path`` (workspace-relative) and reconcile roles.

    Returns a small dict describing the write. Used by the REST save action and
    the agent ``write_file`` tool alike.
    """
    refuse_unsafe_name(path)
    abspath = _safe_join(workspace, path)
    refuse_git_path(workspace, abspath)
    refuse_platform_file(workspace, path)
    os.makedirs(os.path.dirname(abspath) or workspace, exist_ok=True)
    with open(abspath, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    rel = os.path.relpath(abspath, workspace)
    reconcile_roles(workspace, rel)
    return {"path": rel, "bytes": len(content)}


# Paths delete_file refuses, and why. Run directories are provenance: a sim or
# synthesis run is a record the UI, reports and compare tools read back, and
# deleting one of its files would leave a record that lies about what ran. The
# manifest is edited through update_manifest, never removed (a removed manifest
# is silently re-derived, which would discard every role the user set).
_PROTECTED_DIRS = frozenset({
    "synth_runs", "sim_runs", "orfs_reports", "orfs_logs", "results",
})
_PROTECTED_PREFIXES = ("orfs_",)
_PROTECTED_FILES = frozenset({"manifest.json"})


def _refuse_protected(rel: str) -> None:
    parts = rel.split("/")
    if rel in _PROTECTED_FILES:
        raise ValueError(
            f"Refusing to delete {rel}: edit roles and tops with update_manifest instead."
        )
    # Any depth, on purpose: a run tree copied or nested under another folder
    # is still a run record, and a false refusal costs one manual delete.
    if any(p in _PROTECTED_DIRS or p.startswith(_PROTECTED_PREFIXES) for p in parts[:-1]):
        raise ValueError(
            f"Refusing to delete {rel}: files under run directories are the record of "
            "a past run, not design files."
        )
    if any(p.startswith(".") for p in parts[:-1]):
        raise ValueError(f"Refusing to delete {rel}: it is inside a hidden directory.")


def delete_file(workspace: str, path: str) -> Dict[str, Any]:
    """Delete ONE regular file (workspace-relative) and reconcile roles.

    The typed counterpart of :func:`write_file`: the only place a file in a
    workspace is removed on purpose, so every caller gets the same refusals.

    Raises ``ValueError`` (nothing is removed) when the path:
      * escapes the workspace, lexically or through a symlink;
      * does not exist, or names a directory (one file per call, no rmtree);
      * is ``manifest.json``, or lies in a run-artifact or dot directory.

    A symlink inside the workspace is removed as a link; its target is never
    touched. Returns ``{"path", "bytes", "role"}`` where ``role`` is the
    manifest role the file had before deletion (``None`` for a non-design file).
    """
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Nothing to delete: empty filename.")
    abspath = _safe_join(workspace, path)  # lexical containment
    ws_abs = os.path.normpath(os.path.abspath(workspace))
    if abspath == ws_abs:
        raise ValueError("Refusing to delete the workspace itself.")
    # The PARENT must really be inside the workspace too: a symlinked directory
    # would otherwise let "link/x.v" remove a file elsewhere on the host.
    parent_real = os.path.realpath(os.path.dirname(abspath))
    if not is_within(os.path.realpath(workspace), parent_real):
        raise ValueError(f"Refusing to delete outside the workspace: {path}")

    rel = os.path.relpath(abspath, ws_abs).replace(os.sep, "/")
    refuse_platform_file(workspace, path)
    _refuse_protected(rel)
    # A `.git` FILE (worktree / submodule gitfile) or symlink is the repo's
    # link to its history: the dot-directory refusal above only sees parents.
    refuse_git_path(workspace, abspath)
    # The same refusals on the RESOLVED location: a symlinked directory inside
    # the workspace ("runs -> sim_runs", "root -> .") must not turn a
    # protected file into an unprotected-looking path.
    real_rel = os.path.relpath(
        os.path.join(parent_real, os.path.basename(abspath)), os.path.realpath(workspace)
    ).replace(os.sep, "/")
    if real_rel != rel:
        _refuse_protected(real_rel)

    if not os.path.lexists(abspath):
        raise ValueError(f"File {rel} does not exist.")
    if os.path.isdir(abspath) and not os.path.islink(abspath):
        raise ValueError(f"Refusing to delete {rel}: it is a directory. Delete files one at a time.")

    role = None
    if rel.lower().endswith(_DESIGN_SUFFIXES):
        try:
            from src.tools import manifest as manifest_mod
            from src.utils.session_context import current_session_id

            m = manifest_mod.read_manifest(workspace, session_id=current_session_id())
            role = next((f.role for f in m.files if f.path == rel), None)
        except Exception:
            role = None

    try:
        size = os.lstat(abspath).st_size
        os.unlink(abspath)
    except OSError as exc:
        raise ValueError(f"Could not delete {rel}: {exc.strerror or exc}") from exc
    reconcile_roles(workspace, rel)
    return {"path": rel, "bytes": size, "role": role}
