"""One safe way to extract a tarball the backend did not build itself.

Three places extract tars: workspace hydration (a session tarball from object
storage, built from a workspace the user's tools can write symlinks into), the
remote ORFS client (results built by a job that ran the user's design), and the
sky130 stdcell bootstrap (a GitHub tarball). The old guard checked each
member's *name* with ``realpath`` before extracting, which misses the classic
symlink pivot: member ``lnk -> /app`` passes (its name is inside), then member
``lnk/evil.py`` also passes (``lnk`` does not exist yet when it is checked),
and ``extractall`` writes ``/app/evil.py``. A symlink pointing outside the
destination is also a later read primitive (``spec.md -> /proc/1/environ``).

:func:`safe_extractall` uses the stdlib ``data`` filter (PEP 706) per member,
at extraction time, so a link is checked against the links already created:

* a member whose NAME escapes ``dest`` raises ``ValueError`` before anything is
  written (the contract the old guard had);
* a symlink/hardlink whose TARGET escapes ``dest``, or a device/FIFO, is
  skipped and logged — one bad link in a user's workspace must not make the
  whole workspace unloadable;
* setuid/setgid/world-writable bits and ownership are dropped.
"""
from __future__ import annotations

import logging
import os
import tarfile
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

_HAS_DATA_FILTER = hasattr(tarfile, "data_filter")


def _name_escapes(dest_real: str, name: str) -> bool:
    if os.path.isabs(name) or name.startswith(("/", "\\")):
        return True
    target = os.path.realpath(os.path.join(dest_real, name))
    return not (target == dest_real or target.startswith(dest_real + os.sep))


def _link_escapes(dest_real: str, member: tarfile.TarInfo) -> bool:
    link = member.linkname or ""
    if os.path.isabs(link):
        return True
    base = dest_real if member.islnk() else os.path.dirname(os.path.join(dest_real, member.name))
    target = os.path.realpath(os.path.join(base, link))
    return not (target == dest_real or target.startswith(dest_real + os.sep))


def _filter(member: tarfile.TarInfo, dest: str):
    try:
        return tarfile.data_filter(member, dest)
    except (tarfile.AbsolutePathError, tarfile.OutsideDestinationError) as exc:
        raise ValueError(f"Refusing path-traversal tar member: {member.name}") from exc
    except tarfile.FilterError as exc:  # link outside dest, device/FIFO, ...
        logger.warning("Skipping unsafe tar member %r: %s", member.name, exc)
        return None


def safe_extractall(tar: tarfile.TarFile, dest: str,
                    members: Optional[Iterable[tarfile.TarInfo]] = None) -> None:
    """Extract ``members`` (default: all) of ``tar`` into ``dest`` safely."""
    os.makedirs(dest, exist_ok=True)
    dest_real = os.path.realpath(dest)
    members = list(tar.getmembers() if members is None else members)
    # Refuse a traversal NAME before writing anything (all-or-nothing).
    for m in members:
        if _name_escapes(dest_real, m.name):
            raise ValueError(f"Refusing path-traversal tar member: {m.name}")

    if _HAS_DATA_FILTER:
        tar.extractall(dest, members=members, filter=_filter)
        return

    # Python without PEP 706 (< 3.11.4 / 3.10.12): keep regular files and dirs,
    # and only links that resolve inside dest; drop everything else.
    kept = []
    for m in members:
        if m.isfile() or m.isdir():
            m.mode &= 0o755
            kept.append(m)
        elif (m.issym() or m.islnk()) and not _link_escapes(dest_real, m):
            kept.append(m)
        else:
            logger.warning("Skipping unsafe tar member %r", m.name)
    for m in kept:
        # Re-check against links created so far (the pivot attack).
        if _name_escapes(dest_real, m.name):
            raise ValueError(f"Refusing path-traversal tar member: {m.name}")
        tar.extract(m, dest)
