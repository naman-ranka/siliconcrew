"""Attach an existing folder as a session's workspace (self-host only).

An attached session is an ordinary session row whose ``attached_root`` column
names a folder the user already has. The two session-id-to-directory resolvers
(``SessionManager.get_workspace_path`` and ``LocalWorkspaceProvider``) return
that folder instead of ``base_dir/<session_id>``. The ``base_dir/<session_id>``
directory still exists and stays empty, so every code path that deletes a
session removes only that empty placeholder: delete is detach by construction.

This module is the input gate and the resolution-time re-check. It is
dependency-light on purpose (the workspace provider imports it): stdlib only,
plus lazy imports of the plugin/skill dir helpers inside ``_deny_list``.
"""
from __future__ import annotations

import os
from typing import Iterable, List, Optional

from src.utils.paths import is_within

ATTACH_ROOTS_ENV = "SILICONCREW_ATTACH_ROOTS"

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class AttachRefused(ValueError):
    """The folder cannot be attached. The message is plain and user-facing."""


class AttachedFolderMissing(RuntimeError):
    """An attached session's folder is gone (or no longer allowed).

    Tools fail closed: they never fall back to the empty placeholder and never
    recreate the user's folder."""


def data_dir() -> str:
    """Silicon Crew's own data dir (state.db, keys, skills). Not created here.

    The one derivation of what api.py, mcp_server.py and the subagent
    accounting each used to spell out by hand."""
    return os.path.abspath(
        os.environ.get("RTL_DATA_DIR") or os.path.join(os.path.expanduser("~"), ".siliconcrew")
    )


def default_workspace_base() -> str:
    """The base dir whose children are per-session workspaces (self-host)."""
    return os.path.abspath(os.environ.get("RTL_WORKSPACE") or os.path.join(_REPO_ROOT, "workspace"))


def attach_roots() -> List[str]:
    """The operator's allow-list (``SILICONCREW_ATTACH_ROOTS``), realpath'd.
    Empty means attach is off."""
    raw = os.environ.get(ATTACH_ROOTS_ENV, "")
    out = []
    for part in raw.split(os.pathsep):
        part = part.strip()
        if part and os.path.isabs(os.path.expanduser(part)):
            out.append(os.path.realpath(os.path.expanduser(part)))
    return out


def in_container() -> bool:
    """True when Silicon Crew itself runs inside a container (v1 refuses)."""
    return os.path.exists("/.dockerenv")


def _overlaps(a: str, b: str) -> bool:
    """``a`` equals, is inside, or is an ancestor of ``b`` (both realpath'd)."""
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep) or b.startswith(a.rstrip(os.sep) + os.sep)


def _deny_list(workspace_base: str) -> List[tuple]:
    """(path, label) pairs an attached folder must not equal, contain, or sit in."""
    out = [
        (workspace_base, "the Silicon Crew workspace base"),
        (data_dir(), "the Silicon Crew data dir"),
        (_REPO_ROOT, "the Silicon Crew install"),
    ]
    try:
        from src.plugins.loader import user_plugins_dir

        out.append((str(user_plugins_dir()), "the Silicon Crew plugins dir"))
    except Exception:  # noqa: BLE001 - a missing loader must not open the gate
        out.append((os.path.join(os.path.expanduser("~"), ".siliconcrew", "plugins"),
                    "the Silicon Crew plugins dir"))
    for var in ("SILICONCREW_CODEX_STATE_DIR", "SILICONCREW_CODEX_SQLITE_DIR",
                "SILICONCREW_USER_SKILLS_DIR", "SILICONCREW_PLUGINS_DIR"):
        if os.environ.get(var):
            out.append((os.path.expanduser(os.environ[var]), var))
    return [(os.path.realpath(p), label) for p, label in out if p]


def _check_shape(real: str, workspace_base: str) -> None:
    """The checks that hold at attach time AND at every resolution."""
    if real == os.sep or real == os.path.realpath(os.sep):
        raise AttachRefused("Refusing to attach '/'.")
    home = os.path.realpath(os.path.expanduser("~"))
    if real == home:
        raise AttachRefused("Refusing to attach your home directory itself; attach a project folder inside it.")
    for path, label in _deny_list(workspace_base):
        if _overlaps(real, path):
            raise AttachRefused(f"Refusing to attach {real}: it overlaps {label} ({path}).")
    if os.path.basename(os.path.dirname(real)).endswith("_runs"):
        # sandbox.session_root climbs out of *_runs parents; the writable bind
        # would become the grandparent.
        raise AttachRefused(
            f"Refusing to attach {real}: its parent folder name ends in '_runs' "
            "(that is how Silicon Crew names its own run directories)."
        )


def validate_attach_path(path: str, *, workspace_base: str,
                         attached: Iterable[str] = ()) -> str:
    """Return the realpath of a folder that may be attached, or raise AttachRefused.

    ``attached``: the roots of sessions that are already attached (L3).
    """
    roots = attach_roots()
    if not roots:
        raise AttachRefused(
            "Attaching folders is off. To turn it on, start the Silicon Crew server with "
            f"{ATTACH_ROOTS_ENV} set to the absolute folder(s) you allow "
            f"(separated by '{os.pathsep}'), e.g. {ATTACH_ROOTS_ENV}=$HOME/projects"
        )
    if in_container():
        raise AttachRefused(
            "Attach is not supported while Silicon Crew itself runs inside a container "
            "(v1). Run the server natively to attach a folder."
        )
    if not isinstance(path, str) or not path.strip():
        raise AttachRefused("Give the absolute path of the folder to attach.")
    expanded = os.path.expanduser(path.strip())
    if not os.path.isabs(expanded):
        raise AttachRefused(f"'{path}' is not an absolute path. Give the folder's absolute path.")
    real = os.path.realpath(expanded)
    if not os.path.exists(real):
        raise AttachRefused(f"{real} does not exist.")
    if not os.path.isdir(real):
        raise AttachRefused(f"{real} is not a folder.")
    if not any(is_within(r, real) for r in roots):
        raise AttachRefused(
            f"{real} is outside the folders this server allows ({ATTACH_ROOTS_ENV}="
            f"{os.pathsep.join(roots)})."
        )
    _check_shape(real, os.path.realpath(workspace_base))
    for other in attached:
        if not other:
            continue
        other_real = os.path.realpath(other)
        if _overlaps(real, other_real):
            if real == other_real:
                raise AttachRefused(f"{real} is already attached to another session.")
            raise AttachRefused(
                f"{real} overlaps a folder that is already attached ({other_real}). "
                "One folder, one session."
            )
    return real


def check_resolved_root(root: str, workspace_base: str) -> str:
    """Re-check a stored root when a session resolves (fail closed, L6).

    Raises :class:`AttachedFolderMissing` if the folder is gone or no longer
    passes the shape checks (e.g. it now sits under the workspace base).
    Returns the realpath. Never creates anything."""
    real = os.path.realpath(root)
    # The stored root was a realpath at attach. If it now resolves elsewhere,
    # the folder was swapped for a symlink: refuse rather than follow it out.
    if real != os.path.normpath(root):
        raise AttachedFolderMissing(
            f"Attached folder refused: {root} now resolves to {real}. "
            "Delete this session and attach the real folder."
        )
    # Turning the allow-list off (or narrowing it) turns existing attachments off.
    if not any(is_within(os.path.realpath(r), real) for r in attach_roots()):
        raise AttachedFolderMissing(
            f"Attached folder refused: {real} is not inside a folder this server "
            "allows any more (SILICONCREW_ATTACH_ROOTS). Allow it again, or delete "
            "this session (deleting an attached session never touches the folder)."
        )
    try:
        _check_shape(real, os.path.realpath(workspace_base))
    except AttachRefused as exc:
        raise AttachedFolderMissing(f"Attached folder refused: {exc}") from exc
    if not os.path.isdir(real):
        raise AttachedFolderMissing(
            f"The attached folder {real} is missing. Restore it, or delete this session "
            "(deleting an attached session never touches the folder)."
        )
    return real


def attached_roots_in(rows: Iterable[dict]) -> List[str]:
    """The non-empty ``attached_root`` values of session rows."""
    return [r.get("attached_root") for r in rows if r and r.get("attached_root")]


def make_store_lookup(db_path: Optional[str] = None):
    """``session_id -> attached_root | None`` backed by the self-host metadata store.

    Lazily opens the store on first use. A missing state.db means no session
    has ever been created here, so nothing is attached (and nothing is created
    on disk). Any other store error propagates: a resolver that cannot answer
    refuses rather than guessing a placeholder.
    """
    stores: dict = {}

    def lookup(session_id: str) -> Optional[str]:
        if not session_id:
            return None
        path = db_path or os.path.join(data_dir(), "state.db")
        store = stores.get(path)
        if store is None:
            from src.platform_engines.metadata_store import build_metadata_store

            store = stores[path] = build_metadata_store(path)
        sqlite_path = getattr(store, "db_path", None)
        if sqlite_path and not os.path.exists(sqlite_path):
            return None
        row = store.get_session(session_id)
        return (row or {}).get("attached_root") or None

    return lookup
