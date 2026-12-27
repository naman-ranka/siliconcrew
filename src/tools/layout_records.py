"""Records of the layout checks (DRC, LVS) that hang off a synthesis run.

The tools that make these records live in a plugin (plugins/layout-checks),
which can be switched off. A record already on disk must still be readable
then, by the report and by get_synthesis_status, so what a record IS lives
here: where it is, how it ends, and what to say about one whose worker died.

    <run_dir>/drc/drc_NNNN/drc.json      id synth_0001.drc_0001
    <run_dir>/lvs/lvs_NNNN/lvs.json      id synth_0001.lvs_0001

``status`` is queued | running | completed | error, and says only whether the
check ran. ``verdict`` (pass | fail) is about the layout and exists only on a
completed record: a check that could not run has no opinion.
"""
from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

KINDS = ("drc", "lvs")
LABELS = {"drc": "DRC (Magic)", "lvs": "LVS (Netgen)"}
# Platforms the checks have been set up and tried on. Each needs its own process
# files and its own review of what the tools say about the untouched library.
PLATFORMS = ("sky130hd", "gf180")

TIMEOUT_SEC = 3600           # one check, all of its tools together
GRACE_SEC = 120
MAX_WAIT_SEC = 120
TERMINAL = ("completed", "error")

_ID_RE = re.compile(r"^(synth_\d+)\.((drc|lvs)_\d+)$")
_DIR_RE = {k: re.compile(rf"^{k}_\d+$") for k in KINDS}

# Checks running in this process, by record file. Threads, not a pool: a pool's
# workers hold up server shutdown until a check that may take an hour is done.
_LIVE: Dict[str, threading.Thread] = {}
_LOCK = threading.Lock()
_SLOTS = threading.BoundedSemaphore(2)


def split_id(record_id: str) -> Optional[Tuple[str, str, str]]:
    """``synth_0001.drc_0002`` -> (``synth_0001``, ``drc``, ``drc_0002``)."""
    m = _ID_RE.match(record_id or "")
    return (m.group(1), m.group(3), m.group(2)) if m else None


def is_run_id(run_id: str) -> bool:
    return bool(re.fullmatch(r"synth_\d+", run_id or ""))


def _file(run_dir: str, kind: str, name: str) -> str:
    # Resolved, because it is also the key a live check is known by: a workspace
    # reached by another spelling of its path must find the same check.
    return os.path.join(os.path.realpath(run_dir), kind, name, f"{kind}.json")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _age_sec(value: Any) -> Optional[float]:
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds()


def _load(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _store(path: str, record: Dict[str, Any]) -> None:
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)
    os.replace(tmp, path)


def _lost(path: str, rec: Dict[str, Any]) -> bool:
    """Is the worker of this unfinished record gone?"""
    with _LOCK:
        if path in _LIVE:
            return False
    pid = rec.get("pid")
    if rec.get("host") == socket.gethostname() and isinstance(pid, int):
        if pid == os.getpid():
            return True       # ours by number, but no thread of ours has it: a restart
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            pass
    limit = float(rec.get("timeout_sec") or TIMEOUT_SEC) + GRACE_SEC
    if not rec.get("started_at"):
        limit *= 2            # queued: waiting its turn is not silence
    age = _age_sec(rec.get("started_at") or rec.get("created_at"))
    return age is not None and age > limit


def read(run_dir: str, kind: str, name: str) -> Optional[Dict[str, Any]]:
    """One record. An unfinished one whose worker is gone is ended here, so no
    check reads as running forever."""
    path = _file(run_dir, kind, name)
    rec = _load(path)
    if rec is None or rec.get("status") in TERMINAL:
        return rec
    if not _lost(path, rec):
        return rec
    rec = _load(path) or rec  # its worker may have finished between the two looks
    if rec.get("status") in TERMINAL:
        return rec
    rec.update(status="error", finished_at=_now(),
               message="The server running this check stopped before it finished. Run it again.")
    try:
        _store(path, rec)
    except OSError:
        pass
    return rec


def list_records(run_dir: str, kind: str) -> List[Dict[str, Any]]:
    """Every record of one kind under a run, oldest first."""
    root = os.path.join(run_dir, kind)
    try:
        names = sorted(d for d in os.listdir(root) if _DIR_RE[kind].match(d))
    except OSError:
        return []
    return [r for r in (read(run_dir, kind, n) for n in names) if r]


def _allocate(run_dir: str, kind: str) -> str:
    base = os.path.join(run_dir, kind)
    os.makedirs(base, exist_ok=True)
    n = 1
    while True:
        try:
            os.makedirs(os.path.join(base, f"{kind}_{n:04d}"))
            return f"{kind}_{n:04d}"
        except FileExistsError:
            n += 1


def start(workspace: str, run_dir: str, kind: str, facts: Dict[str, Any],
          work: Callable[[str], Dict[str, Any]]) -> str:
    """Record a new check and run ``work(record_dir)`` for it in the background.

    ``work`` returns the fields to add to the record; its ``status`` must be
    ``completed`` (with a ``verdict``) or ``error`` (with a ``message``). If the
    same check of the same run is already going, that one is returned instead.
    Returns the record id."""
    run_id = os.path.basename(run_dir)
    with _LOCK:
        root = os.path.join(os.path.realpath(run_dir), kind) + os.sep
        going = next((p for p in _LIVE if p.startswith(root)), None)
        if going:
            return f"{run_id}.{os.path.basename(os.path.dirname(going))}"
        name = _allocate(run_dir, kind)
        path = _file(run_dir, kind, name)
        rec = {
            "schema_version": 1, "id": f"{run_id}.{name}", "kind": kind, "run_id": run_id, **facts,
            "status": "queued", "created_at": _now(), "started_at": None, "timeout_sec": TIMEOUT_SEC,
            "pid": os.getpid(), "host": socket.gethostname(),
        }
        _store(path, rec)
        thread = threading.Thread(target=_work, args=(workspace, path, rec, work),
                                  name=rec["id"], daemon=True)
        _LIVE[path] = thread
    thread.start()
    return rec["id"]


def _work(workspace: str, path: str, rec: Dict[str, Any],
          work: Callable[[str], Dict[str, Any]]) -> None:
    try:
        with _SLOTS:
            began = time.time()
            rec.update(status="running", started_at=_now())
            _store(path, rec)
            try:
                out = work(os.path.dirname(path))
            except Exception as exc:  # noqa: BLE001 - a crash is an unfinished check, never a verdict
                out = {"status": "error", "message": f"The check stopped on an internal error: {exc}"}
            rec.update(out)
            if rec.get("status") != "completed" or rec.get("verdict") not in ("pass", "fail"):
                rec["status"] = "error"
                rec.pop("verdict", None)
                rec.setdefault("message", "The check gave no verdict.")
            rec.update(finished_at=_now(), elapsed_sec=round(time.time() - began, 1))
            _store(path, rec)
        _announce(workspace, rec)
    finally:
        with _LOCK:
            _LIVE.pop(path, None)


def _announce(workspace: str, rec: Dict[str, Any]) -> None:
    """One activity event when a check ends, like a synthesis run's."""
    try:
        from src.utils.attempt_logger import log_tool_result

        log_tool_result(
            workspace, None, source="system", tool="layout_check",
            result=f"{LABELS[rec['kind']]}: {summary(rec)} (record: {rec['id']})",
            status="success" if rec.get("verdict") == "pass" else "error",
            tool_call_id=f"completion:{rec['id']}", arguments={"run_id": rec["run_id"]},
        )
    except Exception:
        pass


def summary(rec: Dict[str, Any]) -> str:
    """What the check found, in one line. Used by every view of it."""
    if rec.get("status") != "completed":
        return str(rec.get("message") or rec.get("status"))
    if rec["kind"] == "drc":
        n, known = int(rec.get("violations") or 0), int(rec.get("library_violations") or 0)
        text = f"{n} violation{'' if n == 1 else 's'}" if n else "no violations"
        rules = rec.get("rules") or []
        if n and rules:
            text += ": " + ", ".join(f"{r['rule']} x{r['count']}" for r in rules[:3])
            if len(rules) > 3:
                text += f" and {len(rules) - 3} more rules"
        if known:
            text += f" · {known} inside library cells, set aside"
        return text
    if rec["verdict"] == "pass":
        text = "layout matches the netlist"
        if rec.get("devices"):
            text += f" ({rec['devices'][0]} cells, {(rec.get('nets') or [0])[0]} nets)"
        return text
    return "layout does not match the netlist: " + str(rec.get("reason") or "see compare.rpt")


def status(workspace: str, record_id: str, wait_sec: int = 0) -> Dict[str, Any]:
    """The record, for get_synthesis_status and the check tools. Waits up to
    ``wait_sec`` (at most 120) for an unfinished one to end."""
    parts = split_id(record_id)
    if not parts:
        return {"status": "error", "message": f"'{record_id}' is not a layout check id."}
    run_id, kind, name = parts
    run_dir = os.path.join(workspace, "synth_runs", run_id)
    began = time.time()
    deadline = began + max(0, min(int(wait_sec or 0), MAX_WAIT_SEC))
    pause = 0.05
    while True:
        rec = read(run_dir, kind, name)
        if rec is None:
            return {"status": "error", "message": f"Check '{record_id}' not found."}
        left = deadline - time.time()
        if rec["status"] in TERMINAL or left <= 0:
            break
        time.sleep(min(pause, left))
        pause = min(1.0, pause * 2)
    out = {k: v for k, v in rec.items() if k not in ("pid", "host", "schema_version")}
    out["record"] = f"synth_runs/{run_id}/{kind}/{name}"
    if rec["status"] in TERMINAL:
        out["summary"] = summary(rec)
    else:
        out["poll_after_sec"] = 30
        out["next_action"] = f"Call get_synthesis_status('{record_id}', wait_sec=120) until it ends."
    if wait_sec:
        out["waited_sec"] = round(time.time() - began, 1)
        out["timed_out"] = rec["status"] not in TERMINAL
    return out
