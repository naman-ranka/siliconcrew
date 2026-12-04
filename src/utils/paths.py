"""Path-containment guard shared by every workspace file handler.

One correct implementation of "does this resolved path stay inside this base
directory?" so the read endpoints, the write path, and uploads all enforce the
same tenant boundary.

A bare ``os.path.realpath(target).startswith(os.path.realpath(base))`` is subtly
wrong: it accepts a *sibling* whose name shares a prefix. With base
``/scratch/abc`` it would accept ``/scratch/abc-evil/secret`` — a cross-tenant
escape. The fix is to require an exact match or a real path separator boundary.
"""
from __future__ import annotations

import os


def is_within(base: str, target: str) -> bool:
    """True iff ``target`` resolves to ``base`` itself or a path strictly inside.

    Both paths are resolved with ``realpath`` (following symlinks and collapsing
    ``..``) before comparison, so traversal and symlink escapes are caught.
    """
    real_base = os.path.realpath(base)
    real_target = os.path.realpath(target)
    return real_target == real_base or real_target.startswith(real_base + os.sep)


def in_git_dir(base: str, target: str) -> bool:
    """True iff ``target`` (lexically OR after resolving symlinks) lies at or
    under a ``.git`` path component inside ``base``.

    The file tools (write, edit, patch, upload) refuse such paths in every
    session: a written ``.git/hooks/pre-commit`` or ``.git/config`` is code
    execution on the user's next git command. Case-insensitive, because the
    common macOS/Windows file systems are. This fences the FILE tools only;
    a tool that executes code can still write there, as any program run in
    the repo can.
    """
    pairs = (
        (os.path.normpath(os.path.abspath(base)), os.path.normpath(os.path.abspath(target))),
        (os.path.realpath(base), os.path.realpath(target)),
    )
    for b, t in pairs:
        rel = os.path.relpath(t, b)
        if rel == "." or rel.startswith(".." + os.sep) or rel == "..":
            continue
        if any(part.lower() == ".git" for part in rel.split(os.sep)):
            return True
    return False


GIT_DIR_REFUSAL = (
    "Refusing to write inside .git/: the file tools never change git's own "
    "files (a hook or config written there would run on your next git command)."
)
