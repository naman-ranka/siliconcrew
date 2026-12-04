"""OS-level sandbox for the native EDA toolchain (iverilog/vvp, verilator, yosys,
sby, cocotb, XLS, the Python analysis tool).

Why this exists
---------------
Every one of those tools executes input the *user* controls. A Verilog
testbench can ``$fopen("/proc/self/environ")`` and ``$display`` what it reads; a
cocotb test is arbitrary Python; a ``.sby`` file can embed Python in
``--pycode-begin--`` blocks and its ``[script]`` is a Yosys script. On the hosted
platform (``SIM_ENGINE=native``) those processes used to run directly in the
backend container, as root, with network access. Scrubbing the child's
environment did not help: as root the child can read ``/proc/1/environ`` (the
uvicorn process, holding DATABASE_URL, WorkOS and Gemini keys), reach the GCP
metadata server for the backend service-account token (KMS decrypt of every
BYOK key, objectAdmin on every tenant's workspace bucket), read other tenants'
hydrated scratch workspaces, and overwrite the backend's own source.

What this does
--------------
:func:`wrap_argv` prefixes a command with `bubblewrap
<https://github.com/containers/bubblewrap>`_ so the child runs:

* in fresh user/pid/net/ipc/uts/cgroup namespaces (``--unshare-all``) — **no
  network at all**, so no metadata server and no exfiltration; its own
  ``/proc``, so the backend process is invisible;
* as an unprivileged uid with every capability dropped, so it cannot remount;
* on a **read-only** view of ``/``, with a private ``/tmp`` and tmpfs masks over
  every directory that holds other tenants' data or local credentials
  (workspace roots, the scratch root, the data dir, ``$HOME``);
* with exactly one writable bind: its own workspace.

Configuration (``NATIVE_SANDBOX``):

* ``auto`` (self-host default): use bubblewrap when it is installed and works,
  otherwise run unsandboxed exactly as before (a self-host user runs their own
  code on their own machine).
* ``bwrap`` (hosted default): bubblewrap is REQUIRED. If it is missing or cannot
  create namespaces the tool refuses with :class:`SandboxUnavailable` instead
  of running untrusted code next to the platform's secrets. Fail closed.
* ``off``: never sandbox (explicit opt-out; never use on a multi-tenant host).

The probe result is cached per process; :func:`reset_sandbox_cache` is the test
hook.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from typing import Iterable, List, Optional, Sequence

logger = logging.getLogger(__name__)

MODES = ("auto", "bwrap", "off")

# Environment keys an EDA child legitimately needs. Everything else in the
# backend process env (API keys, DB URLs, WorkOS/GCP/KMS config) is dropped.
_ENV_KEEP = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
    # Windows self-host: interpreters/toolchains need these to start. Not secrets.
    "SYSTEMROOT", "SystemRoot", "WINDIR", "PATHEXT", "TEMP", "TMP", "COMSPEC",
)


class SandboxUnavailable(RuntimeError):
    """Raised when the sandbox is required but cannot be used on this host."""


def untrusted_env(cwd: str, extra: Optional[dict] = None) -> dict:
    """A minimal, explicit environment for a child that runs user-controlled
    input. Never the backend's ``os.environ``: that holds the platform secrets.
    ``HOME`` is the workspace so tools that write caches stay inside it."""
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    env.setdefault("PATH", os.defpath)
    env.setdefault("LANG", "C.UTF-8")
    env["HOME"] = cwd
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update({k: str(v) for k, v in extra.items()})
    return env


def sandbox_mode() -> str:
    """The configured mode, defaulting by deployment (hosted → ``bwrap``)."""
    raw = (os.environ.get("NATIVE_SANDBOX") or "").strip().lower()
    if raw in MODES:
        return raw
    if raw:
        # A typo must not silently disable isolation on a hosted box.
        logger.warning("Unknown NATIVE_SANDBOX=%r; treating it as 'bwrap' (required).", raw)
        return "bwrap"
    try:
        from src.platform_engines.settings import get_settings

        return "bwrap" if get_settings().hosted else "auto"
    except Exception:  # noqa: BLE001 - settings import must never disable the gate
        return "bwrap"


def _bwrap_path() -> Optional[str]:
    return os.environ.get("BWRAP_PATH") or shutil.which("bwrap")


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Credential locations under $HOME, masked one by one when $HOME itself has to
# stay visible (a self-host checkout living under the user's home directory).
_HOME_SECRETS = (".ssh", ".aws", ".config", ".docker", ".gnupg", ".kube", ".codex",
                 ".siliconcrew", ".cache", ".local/share")
_HOME_SECRET_FILES = (".netrc", ".git-credentials", ".pypirc", ".npmrc", ".bash_history")
# Service sockets and secret mounts the backend has but a child must not reach.
# A read-only bind does not stop connect() on a unix socket, and an unshared
# network namespace does not cover filesystem sockets (e.g. the Cloud SQL proxy).
_SERVICE_DIRS = ("/cloudsql", "/secrets", "/var/secrets", "/etc/secrets", "/var/run/secrets")
_REPO_SECRET_FILES = (".env", ".env.docker", ".env.local", ".env.production", "state.db")
_NEVER_MASK = ("/", "/usr", "/bin", "/lib", "/lib64", "/etc", "/opt", "/app", "/proc", "/dev")


def _workspace_roots() -> List[str]:
    """Directories whose children are per-session workspaces (other tenants)."""
    roots = {os.path.join(_REPO_ROOT, "workspace"), "/tmp/siliconcrew-scratch"}
    for var in ("WORKSPACE_SCRATCH_DIR", "RTL_WORKSPACE"):
        if os.environ.get(var):
            roots.add(os.environ[var])
    try:
        from src.platform_engines.settings import get_settings

        roots.add(get_settings().workspace_scratch_dir)
    except Exception:  # noqa: BLE001
        pass
    return [os.path.realpath(r) for r in roots if r]


def session_root(cwd: str) -> str:
    """The directory the child may write: the whole session workspace that
    contains ``cwd`` (a simulation runs in ``<ws>/sim_runs/sim_0001`` but
    compiles sources from ``<ws>``), or ``cwd`` itself outside known roots."""
    # First climb out of per-run dirs (<ws>/sim_runs/sim_0001 -> <ws>).
    p = os.path.realpath(cwd)
    while os.path.basename(os.path.dirname(p)).endswith("_runs") and os.path.dirname(os.path.dirname(p)) != "/":
        p = os.path.dirname(os.path.dirname(p))
    # Then, inside a root that holds per-session dirs, the session is the
    # root's direct child. A workspace that IS a root (single-workspace
    # RTL_WORKSPACE self-host) stays itself.
    for root in sorted(_workspace_roots(), key=len, reverse=True):
        if p.startswith(root + os.sep):
            return os.path.join(root, os.path.relpath(p, root).split(os.sep)[0])
    return p


def _usable(real: str) -> bool:
    if real in _NEVER_MASK or not os.path.isdir(real):
        return False
    # Never hide the install tree: toolchain data (stdcell models) lives there.
    keep = os.path.realpath(_REPO_ROOT)
    return not (real == keep or keep.startswith(real + os.sep))


def _masks() -> tuple:
    """(dirs to cover with an empty tmpfs, files to cover with /dev/null).
    Everything that can hold another tenant's workspace or a credential; the
    child's own workspace is bound back on top afterwards."""
    dirs = set(_workspace_roots())
    for var in ("RTL_DATA_DIR", "CODEX_STATE_DIR", "CODEX_HOME", "SILICONCREW_DATA_DIR"):
        if os.environ.get(var):
            dirs.add(os.path.realpath(os.environ[var]))
    dirs.update(_SERVICE_DIRS)
    dirs.update(x for x in os.environ.get("SANDBOX_EXTRA_MASKS", "").split(os.pathsep) if x)
    files = {os.path.join(_REPO_ROOT, f) for f in _REPO_SECRET_FILES}
    home = os.path.realpath(os.path.expanduser("~"))
    if home and home != "/":
        # Mask all of $HOME unless toolchains live there (oss-cad-suite,
        # ~/.local/bin, a venv): then mask only the credential locations.
        path_in_home = any(os.path.realpath(d).startswith(home + os.sep)
                           for d in os.environ.get("PATH", "").split(os.pathsep) if d)
        if _usable(home) and not path_in_home:
            dirs.add(home)
        else:
            dirs.update(os.path.join(home, d) for d in _HOME_SECRETS)
            files.update(os.path.join(home, f) for f in _HOME_SECRET_FILES)
    out_dirs = sorted({d for d in (os.path.realpath(x) for x in dirs) if _usable(d)}, key=len)
    out_files = sorted(f for f in files if os.path.isfile(f))
    return out_dirs, out_files


def bwrap_prefix(cwd: str, *, ro_binds: Iterable[str] = (), rw_binds: Iterable[str] = ()) -> List[str]:
    """The bubblewrap argv prefix for a child confined to its session workspace."""
    bwrap = _bwrap_path() or "bwrap"
    cwd_real = os.path.realpath(cwd)
    writable = session_root(cwd_real)
    argv = [
        bwrap,
        "--unshare-all",          # user, pid, net, ipc, uts, cgroup namespaces
        "--die-with-parent",
        "--new-session",          # no TIOCSTI into the parent's terminal
        "--uid", "65534", "--gid", "65534",
        "--cap-drop", "ALL",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--tmpfs", "/run",
        "--tmpfs", "/var/tmp",
    ]
    dirs, files = _masks()
    for d in dirs:
        argv += ["--tmpfs", d]
    for f in files:
        argv += ["--ro-bind", "/dev/null", f]
    for p in ro_binds:
        if p and os.path.exists(p):
            real = os.path.realpath(p)
            argv += ["--ro-bind", real, real]
    for p in rw_binds:
        if p and os.path.exists(p):
            real = os.path.realpath(p)
            argv += ["--bind", real, real]
    argv += ["--bind", writable, writable]
    # A workspace that is a git repo (self-host attach): its .git stays
    # read-only for the child, so a simulation or analysis script cannot plant
    # a hook or config that runs on the user's next git command. A .git that
    # is a symlink already points outside the writable bind (read-only).
    git_dir = os.path.join(writable, ".git")
    if os.path.lexists(git_dir) and not os.path.islink(git_dir):
        argv += ["--ro-bind", git_dir, git_dir]
    argv += ["--chdir", cwd_real]
    return argv


_PROBE_RETRY_SEC = 60.0
_probe_state = {"ok": None, "at": 0.0}


def _bwrap_works() -> bool:
    """Cached probe. A success is cached for the process; a failure is retried
    after a minute, so one slow cold-start probe can't disable tools for the
    instance's whole life (it fails closed meanwhile)."""
    import time

    if _probe_state["ok"] or (_probe_state["ok"] is False
                              and time.monotonic() - _probe_state["at"] < _PROBE_RETRY_SEC):
        return bool(_probe_state["ok"])
    ok = _probe_bwrap()
    _probe_state.update(ok=ok, at=time.monotonic())
    return ok


def _probe_bwrap() -> bool:
    """Probe once: can this host actually create the namespaces we ask for?
    (Docker's default seccomp profile, or a kernel with user namespaces off,
    makes ``bwrap`` exist but fail.)"""
    if not _bwrap_path():
        return False
    probe_dir = os.path.realpath(os.environ.get("TMPDIR") or "/tmp")
    try:
        out = subprocess.run(
            bwrap_prefix(probe_dir) + ["true"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("bubblewrap probe failed to start: %s", exc)
        return False
    if out.returncode != 0:
        logger.warning("bubblewrap is installed but unusable here: %s", (out.stderr or "").strip()[:300])
        return False
    return True


def sandbox_active() -> bool:
    """True when native children will run inside the sandbox."""
    mode = sandbox_mode()
    return mode != "off" and _bwrap_works()


def wrap_argv(argv: Sequence[str], cwd: str, *, ro_binds: Iterable[str] = (),
              rw_binds: Iterable[str] = ()) -> List[str]:
    """Return ``argv`` confined to ``cwd`` according to ``NATIVE_SANDBOX``.

    Raises :class:`SandboxUnavailable` when the sandbox is required (hosted
    default) and bubblewrap cannot run here.
    """
    mode = sandbox_mode()
    if mode == "off":
        return list(argv)
    if _bwrap_works():
        return bwrap_prefix(cwd, ro_binds=ro_binds, rw_binds=rw_binds) + list(argv)
    if mode == "bwrap":
        raise SandboxUnavailable(
            "This server requires the native tool sandbox (NATIVE_SANDBOX=bwrap) but bubblewrap "
            "is not installed or cannot create namespaces here, so the tool was not run. "
            "Install bubblewrap in the image, or run on a host that allows user namespaces."
        )
    return list(argv)


def reset_sandbox_cache() -> None:
    """Test hook: re-probe bubblewrap on the next call."""
    _probe_state.update(ok=None, at=0.0)
