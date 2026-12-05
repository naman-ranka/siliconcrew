"""Input snapshots and freshness.

A run records, at dispatch, the sha256 of each file it consumed. On read we
compare against today's files and say ``current``, ``stale`` (and why) or
``unverified``. Freshness is always computed on read and never stored: a
finished run's record is immutable, the workspace under it is not.
"""
from __future__ import annotations

import hashlib
import os
import stat
from typing import Dict, Iterable, List, Optional, Tuple

from src.reports.model import InputFile, Inputs, Result

CURRENT = "current"
STALE = "stale"
UNVERIFIED = "unverified"

# Kinds whose verdict claims the whole design (see Freshness.of_inputs).
WHOLE_DESIGN_KINDS = frozenset({"synth", "lint"})


def open_regular(path: str):
    """A binary file object for ``path`` when it is a REGULAR file (through
    links), else ``None``. Opened non-blocking and checked on the open
    descriptor, so a FIFO, a device (``/dev/zero``) or a file swapped for one
    between a check and the open is never read: hashing one would hang or run
    forever on every report read."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        return os.fdopen(fd, "rb")
    except OSError:
        os.close(fd)
        return None


def sha256_file(path: str) -> Optional[str]:
    """sha256 of a regular file; ``None`` when missing, unreadable or not a
    regular file (see :func:`open_regular`)."""
    f = open_regular(path)
    if f is None:
        return None
    try:
        h = hashlib.sha256()
        with f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _escapes(rel: str) -> bool:
    return rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel)


def _rel(workspace: str, path: str) -> Optional[str]:
    """Workspace-relative POSIX path, or None when ``path`` is outside it.

    The path is normalised WITHOUT resolving symlinks: a design file that is a
    link (``rtl/alu.v -> ../lib/alu_v2.v``) keeps its own name, the one the
    manifest lists, and its content is hashed through the link. Resolving it
    named the target instead, so the run looked like it never read the
    manifest's file and was stale at birth. A path that climbs out by ``..``,
    or a link whose target lies outside the workspace, is still dropped.
    """
    abs_path = os.path.normpath(path if os.path.isabs(path) else os.path.join(workspace, path))
    rel = None
    # The workspace may itself be reached through a link (a scratch mount):
    # accept the path relative to either spelling of it.
    for base in (os.path.normpath(os.path.abspath(workspace)), os.path.realpath(workspace)):
        try:
            cand = os.path.relpath(abs_path, base)
        except ValueError:
            continue
        if not _escapes(cand):
            rel = cand
            break
    if rel is None:
        return None
    try:
        real = os.path.relpath(os.path.realpath(abs_path), os.path.realpath(workspace))
    except ValueError:
        return None
    if _escapes(real):
        return None
    return rel.replace(os.sep, "/")


def snapshot_files(workspace: str, paths: Iterable[str],
                   roles: Optional[Dict[str, str]] = None) -> List[dict]:
    """``[{path, role, sha256}]`` for files inside the workspace, in order.

    Files outside the workspace (a gate netlist handed in by absolute path
    always lives under a run directory, which IS inside) are skipped: a path
    we cannot name relative to the workspace cannot be re-checked later.
    """
    out: List[dict] = []
    seen = set()
    for p in paths:
        rel = _rel(workspace, p)
        if not rel or rel in seen:
            continue
        seen.add(rel)
        out.append({
            "path": rel,
            "role": (roles or {}).get(rel),
            "sha256": sha256_file(os.path.join(workspace, rel)),
        })
    return out


def manifest_roles(workspace: str) -> Dict[str, str]:
    """``{path: role}`` from the manifest; {} when it cannot be read."""
    try:
        from src.tools import manifest as manifest_mod

        return {f.path: f.role for f in manifest_mod.read_manifest(workspace).files}
    except Exception:
        return {}


class Freshness:
    """Freshness of results against the workspace as it is right now.

    One instance per report read: file hashes and the manifest are read once.
    """

    def __init__(self, workspace: str, roles: Optional[Dict[str, str]] = None):
        self.workspace = workspace
        self._hashes: Dict[str, Optional[str]] = {}
        self.roles = manifest_roles(workspace) if roles is None else roles

    def _now_hash(self, rel: str) -> Optional[str]:
        if rel not in self._hashes:
            # Containment re-checked at read: a recorded input later replaced
            # by a link leading out of the workspace reads as removed.
            self._hashes[rel] = (sha256_file(os.path.join(self.workspace, rel))
                                 if _rel(self.workspace, rel) is not None else None)
        return self._hashes[rel]

    def of_inputs(self, inputs: Inputs, whole_design: bool = False) -> Tuple[str, str]:
        """``(state, reason)`` for one recorded input set.

        ``whole_design``: the run claims to cover the entire design (synthesis,
        a full lint), so an RTL file that exists now and was not an input makes
        it stale. A simulation legitimately compiles a subset.
        """
        files = inputs.files
        if files is None:
            return UNVERIFIED, "this run did not record its input files"
        if not files:
            return UNVERIFIED, "this run recorded no input files"
        changed: List[str] = []
        unknown = 0
        for f in files:
            if f.sha256 is None:
                unknown += 1
                continue
            now = self._now_hash(f.path)
            if now is None:
                changed.append(f"{f.path} removed")
            elif now != f.sha256:
                changed.append(f"{f.path} changed")
        if changed:
            return STALE, _join(changed)
        had = {f.path for f in files}
        if whole_design:
            # A link and its target are one file: the run read it under one name.
            had_real = {os.path.realpath(os.path.join(self.workspace, p)) for p in had}
            added = sorted(p for p, role in self.roles.items() if role == "rtl" and p not in had
                           and os.path.realpath(os.path.join(self.workspace, p)) not in had_real)
            if added:
                return STALE, _join([f"{p} was not part of that run" for p in added])
        if unknown == len(files):
            return UNVERIFIED, "input files could not be hashed when the run started"
        return CURRENT, ""

    def of(self, result: Result, by_id: Dict[str, Result],
           _depth: int = 0) -> Tuple[str, str]:
        """Freshness of a result, inheriting staleness from its parent.

        A gate-level sim or an STA is about the run that produced the netlist:
        when that run no longer describes the design, neither does its child.
        """
        state, reason = self.of_inputs(
            result.inputs,
            whole_design=result.kind in WHOLE_DESIGN_KINDS
            and all(c.scope == "design" for c in result.checks),
        )
        parent = by_id.get(result.parent_id) if result.parent_id else None
        if parent is None or _depth > 8:
            return state, reason
        p_state, p_reason = self.of(parent, by_id, _depth + 1)
        if p_state == STALE:
            return STALE, f"{parent.id} is stale ({p_reason})"
        if state == STALE:
            return state, reason
        if result.inputs.files is not None and not result.inputs.files:
            # Recorded, and empty: everything this run read came from its
            # parent's results (an STA re-times the parent's netlist), so it
            # is exactly as fresh as the parent.
            return p_state, (f"{parent.id}: {p_reason}" if p_reason else "")
        if p_state == UNVERIFIED and result.kind != "synth":
            # The child's own inputs may be fine, but what it ran ON is unknown.
            return UNVERIFIED, f"{parent.id}: {p_reason}"
        return state, reason


    def root_reason(self, result: Result, by_id: Dict[str, Result], _depth: int = 0) -> Optional[str]:
        """The file-level reason behind a STALE result: its own when its inputs
        changed, else (inherited) its stale parent's root, recursively. Lets a
        view say "spi_master.v changed" once for a run and everything re-timed
        or simulated from it. ``None`` when the result is not stale."""
        state, reason = self.of(result, by_id, _depth)
        if state != STALE:
            return None
        parent = by_id.get(result.parent_id) if result.parent_id else None
        if parent is not None and _depth <= 8 and self.of(parent, by_id, _depth + 1)[0] == STALE:
            return self.root_reason(parent, by_id, _depth + 1)
        return reason


def _join(items: List[str], limit: int = 3) -> str:
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f" and {len(items) - limit} more"


def inputs_from_copies(workspace: str, copies_dir: str,
                       roles: Dict[str, str]) -> Optional[List[InputFile]]:
    """Recover an input list for a run that predates recording, from the
    copies it kept (synthesis ``<run>/inputs/``).

    The copies are flattened to basenames, so a copy is matched to a workspace
    file only when exactly ONE manifest design file has that basename. Any
    ambiguity returns None (unverified) rather than a guess.
    """
    if not os.path.isdir(copies_dir):
        return None
    by_base: Dict[str, List[str]] = {}
    for p in roles:
        by_base.setdefault(os.path.basename(p), []).append(p)
    out: List[InputFile] = []
    for name in sorted(os.listdir(copies_dir)):
        src = os.path.join(copies_dir, name)
        if not os.path.isfile(src):
            continue
        if name == "constraints.sdc" or name.endswith("_spec.yaml"):
            continue  # generated by the run, not a workspace input
        matches = by_base.get(name, [])
        if len(matches) != 1:
            return None
        out.append(InputFile(path=matches[0], role=roles.get(matches[0]),
                             sha256=sha256_file(src)))
    return out or None
