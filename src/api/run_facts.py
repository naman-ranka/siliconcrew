"""Per-workspace run facts for the home page (``GET /api/run-facts``).

STRICTLY READ-ONLY raw file reads: no reconcile, no manifest write-back, no
metrics backfill, no row materialization (invariant 8: listing endpoints are
read-only). That is why this does not call ``list_synthesis_runs`` /
``list_sim_runs`` / the manifest loader — each of those may write.

Per workspace it reports the design top + clock, the newest simulation run
(from ``sim_runs/index.json`` alone) and the newest synthesis run (``LATEST``,
else the highest run number, then that run's ``run_meta.json``). Facts are
per RUN with their ids and timestamps; there is deliberately no
workspace-level verdict (invariant 4).

A synthesis run whose stored status is non-terminal but past its dispatch
ceiling is reported as ``"unknown"`` — the read-only view cannot finalize it
(only a reconciling read may), and it must never show a dead run as
"running" (invariant 5). Missing or corrupt files give null fields.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, Optional

from src.tools.synthesis_manager import (
    TIMING_SCHEMA_VERSION,
    _TERMINAL_SYNTH_STATES,
    past_ceiling,
)

_RUN_NUM = re.compile(r"_(\d+)$")


def _read_json(path: str) -> Optional[Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _run_number(run_id: str) -> int:
    m = _RUN_NUM.search(run_id or "")
    return int(m.group(1)) if m else -1


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def _newest_synth_id(runs_root: str) -> Optional[str]:
    """``LATEST`` when it names an existing run dir, else the highest run
    number among ``synth_*`` dirs. (The index's ``updated_at`` moves on every
    status change, so it is NOT a recency key.)"""
    try:
        with open(os.path.join(runs_root, "LATEST"), "r", encoding="utf-8") as fh:
            latest = fh.read().strip()
    except OSError:
        latest = ""
    if latest and os.path.isdir(os.path.join(runs_root, latest)):
        return latest
    try:
        names = [
            n for n in os.listdir(runs_root)
            if n.startswith("synth_") and os.path.isdir(os.path.join(runs_root, n))
        ]
    except OSError:
        return None
    if not names:
        return None
    return max(names, key=_run_number)


def _last_synth(workspace: str, now: float) -> Optional[Dict[str, Any]]:
    runs_root = os.path.join(workspace, "synth_runs")
    run_id = _newest_synth_id(runs_root)
    if not run_id:
        return None
    meta = _read_json(os.path.join(runs_root, run_id, "run_meta.json"))
    if not isinstance(meta, dict):
        # The run exists but its record is unreadable: say so, don't pretend
        # there is no run.
        return {
            "runId": run_id, "status": "unknown", "cancelled": False, "createdAt": None,
            "worstSlackNs": None, "cells": None, "areaUm2": None, "powerMw": None,
            "top": None, "clockNs": None,
        }
    status = meta.get("status") or "unknown"
    if status not in _TERMINAL_SYNTH_STATES and past_ceiling(meta, now):
        status = "unknown"
    sm = meta.get("summary_metrics") if isinstance(meta.get("summary_metrics"), dict) else {}
    try:
        stamp = int(sm.get("metrics_schema_version") or 0)
    except (TypeError, ValueError):
        stamp = 0
    # An old-schema snapshot may carry wrong timing (the pre-v3 fmax/slack
    # bugs); only the read path that recomputes may show it. Physical counts
    # were never affected.
    timing_ok = stamp >= TIMING_SCHEMA_VERSION
    return {
        "runId": run_id,
        "status": status,
        "cancelled": bool(meta.get("cancelled")),
        "createdAt": meta.get("created_at") or meta.get("dispatched_at"),
        "worstSlackNs": _num(sm.get("worst_slack_ns")) if timing_ok else None,
        "cells": _num(sm.get("cell_count")),
        "areaUm2": _num(sm.get("area_um2")),
        "powerMw": _num(sm.get("power_mw")),
        "top": meta.get("top_module") or None,
        "clockNs": _num(meta.get("effective_clock_period_ns")) or _num(meta.get("clock_period_ns")),
    }


def _last_sim(workspace: str) -> Optional[Dict[str, Any]]:
    index = _read_json(os.path.join(workspace, "sim_runs", "index.json"))
    if not isinstance(index, dict):
        return None
    runs = [r for r in index.get("runs") or [] if isinstance(r, dict) and r.get("run_id")]
    if not runs:
        return None
    # Same order as sim_manager.list_sim_runs: created_at, then run number.
    newest = max(runs, key=lambda r: (str(r.get("created_at") or ""), _run_number(str(r["run_id"]))))
    return {
        "runId": newest["run_id"],
        "status": newest.get("status") or "unknown",
        "mode": newest.get("mode"),
        "createdAt": newest.get("created_at"),
    }


def run_facts_for_workspace(workspace: str, now: Optional[float] = None) -> Dict[str, Any]:
    """Facts for one workspace directory. Never raises, never writes."""
    now = time.time() if now is None else now
    try:
        synth = _last_synth(workspace, now)
    except Exception:
        synth = None
    try:
        sim = _last_sim(workspace)
    except Exception:
        sim = None
    manifest = _read_json(os.path.join(workspace, "manifest.json"))
    manifest = manifest if isinstance(manifest, dict) else {}
    top = (synth or {}).get("top") or manifest.get("synthTop") or None
    clock = (synth or {}).get("clockNs") or _num(manifest.get("clockPeriodNs"))
    if synth is not None:
        synth = {k: v for k, v in synth.items() if k not in ("top", "clockNs")}
    return {"top": top, "clockNs": clock, "lastSim": sim, "lastSynth": synth}
