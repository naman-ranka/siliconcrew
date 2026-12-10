"""Per-request session / workspace context — the Phase 0 tenancy seam.

Why this exists
---------------
Tools must resolve *which workspace they act on* from an explicit, task-local
context — never from process-global state. The original backend did::

    os.environ["RTL_WORKSPACE"] = workspace   # per incoming request

and every tool read that global via ``get_workspace_path()``. In a single local
user that is fine. Under the deployed UI a single process serves many users
concurrently, so two requests race on the global: user A's tools can end up
writing into user B's workspace. That is cross-tenant corruption, and it is the
prerequisite blocker for multi-tenant deployment.

The served request lifecycle no longer mutates that env var: ``api.py`` binds
each connection's task to a ``SessionContext`` (``set_current_session`` /
``session_scope``) and ``get_workspace_path()`` resolves it task-locally. The
``RTL_WORKSPACE`` env var remains only as a read-only single-tenant override.
Isolation under concurrency is the release gate
(``tests/test_concurrency_isolation.py``).

Design
------
* ``SessionContext`` carries the identity of the current request.
* It lives in a ``contextvars.ContextVar``, which is *task-local*: concurrent
  asyncio tasks and threads each see their own value, with no cross-talk.
* ``get_workspace_path()`` prefers this context, then falls back to the
  ``RTL_WORKSPACE`` env var, then the default — so behavior is unchanged until
  a caller sets a context. This makes adoption incremental and safe.
* ``WorkspaceProvider`` abstracts *how* a workspace is materialized. Phase 1
  uses ``LocalWorkspaceProvider`` (a directory on disk). Phase 2 swaps in a
  cloud-backed provider (object storage staged to local scratch) behind the
  same interface — no tool or API change required.
"""
from __future__ import annotations

import contextvars
import os
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator, Optional, Protocol


@dataclass(frozen=True)
class SessionContext:
    """Identity of the request a tool is currently executing for."""

    session_id: str
    workspace: str
    user_id: Optional[str] = None  # Phase 2 tenancy / auth (None = self-host)
    tier: Optional[str] = None     # "user" | "anonymous"; quota policy selector


_current: contextvars.ContextVar[Optional[SessionContext]] = contextvars.ContextVar(
    "siliconcrew_session_ctx", default=None
)


def get_current_session() -> Optional[SessionContext]:
    """Return the active SessionContext for this task/thread, or None."""
    return _current.get()


def current_workspace() -> Optional[str]:
    """Workspace path for the active session, or None if unset."""
    ctx = _current.get()
    return ctx.workspace if ctx else None


def current_session_id() -> str:
    """Session id for the active session, or ``""`` when there is no context.

    Returns a string (not ``None``) so callers can pass it straight through to
    the manifest's ``session_id`` parameter, whose "unknown" value is ``""``.
    """
    ctx = _current.get()
    return ctx.session_id if ctx else ""


def set_current_session(ctx: SessionContext) -> contextvars.Token:
    """Set the active session; returns a token to pass to reset."""
    return _current.set(ctx)


def reset_current_session(token: contextvars.Token) -> None:
    """Restore the previous session (pair with set_current_session)."""
    _current.reset(token)


@contextmanager
def session_scope(ctx: SessionContext) -> Iterator[SessionContext]:
    """Scope a block of work to a session context.

    Usage::

        with session_scope(SessionContext(session_id, workspace)):
            run_simulation(...)   # get_workspace_path() resolves to `workspace`
    """
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)


class WorkspaceProvider(Protocol):
    """How a workspace path is materialized for a session.

    Implementations are swappable behind this interface so the tool layer never
    needs to know whether storage is local or cloud-backed.
    """

    def workspace_for(self, session_id: str) -> str:
        ...

    def workspace_path_for(self, session_id: str) -> str:
        """Where ``workspace_for`` would put this session — with no side effects.

        ``workspace_for`` materializes (mkdir locally, download+swap in cloud
        mode), so it cannot be called just to *report* or *log* a path. This is
        the same answer without touching the filesystem or object store.
        """
        ...


@dataclass
class LocalWorkspaceProvider:
    """Workspaces are directories under ``base_dir`` (Phase 1 / local / self-host).

    ``attached_root_for`` (optional): ``session_id -> folder | None``. When it
    names a folder, that folder IS the session's workspace (self-host attach,
    see ``src/utils/attached.py``). The answer comes only from the metadata
    store row, never from a file an agent could write. An attached folder is
    re-checked on every resolution and is never created: if it is gone, the
    resolver raises ``AttachedFolderMissing`` instead of falling back to the
    empty ``base_dir/<session_id>`` placeholder.
    """

    base_dir: str
    attached_root_for: Optional[Callable[[str], Optional[str]]] = None

    def _attached(self, session_id: str) -> Optional[str]:
        if not session_id or self.attached_root_for is None:
            return None
        root = self.attached_root_for(session_id)
        if not root:
            return None
        from src.utils.attached import check_resolved_root

        return check_resolved_root(root, self.base_dir)

    def workspace_path_for(self, session_id: str) -> str:
        attached = self._attached(session_id)
        if attached:
            return attached
        # abspath: a relative RTL_WORKSPACE would otherwise make reported
        # paths CWD-dependent (SessionManager abspaths its base; match it).
        return os.path.abspath(os.path.join(self.base_dir, session_id))

    def workspace_for(self, session_id: str) -> str:
        attached = self._attached(session_id)
        if attached:
            return attached  # never makedirs a user's folder (L6)
        path = os.path.abspath(os.path.join(self.base_dir, session_id))
        os.makedirs(path, exist_ok=True)
        return path
