"""Hand-written run directories for the report tests (src/reports).

Every helper writes exactly what the real writers leave on disk — a synthesis
``run_meta.json`` + ``synth_runs/index.json`` (read by ``list_synthesis_runs``),
a simulation ``run_meta.json`` + ``sim_runs/index.json`` (read by
``list_sim_runs``), an STA ``sta.json`` — so the adapters are exercised through
the same reconciling readers every other surface uses. Nothing here runs a tool.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from src.reports.inputs import sha256_file

MET_FINISH = (
    "tns max 0.00\nwns max 0.00\nworst slack max 2.5\n"
    "clk period_min = 7.5 fmax = 133.33\n"
    "setup violation count 0\nhold violation count 0\n"
    "Total                  1.00e-03   1.00e-03   1.00e-09   2.00e-03 100.0%\n"
)
VIOLATING_FINISH = (
    "tns max -99.00\nwns max 0.00\nworst slack max -2.5\n"
    "clk period_min = 12.5 fmax = 80.0\n"
    "setup violation count 7\nhold violation count 0\n"
    "Total                  1.00e-03   1.00e-03   1.00e-09   2.00e-03 100.0%\n"
)
# ORFS's clamped wns and nothing else: 0.00 means "positive slack, magnitude
# not reported" — not "zero margin".
CLAMPED_ONLY_FINISH = (
    "tns max 0.00\nwns max 0.00\nsetup violation count 0\nhold violation count 0\n"
    "Total                  1.00e-03   1.00e-03   1.00e-09   2.00e-03 100.0%\n"
)
UNCONSTRAINED_FINISH = (
    "tns max 0.00\nwns max 0.00\nworst slack max INF\nclk period_min = 0.00 fmax = INF\n"
    "setup violation count 0\nhold violation count 0\n"
    "Total                  1.00e-03   1.00e-03   1.00e-09   2.00e-03 100.0%\n"
)
# Setup closes with margin; hold does not.
HOLD_ONLY_FINISH = (
    "tns max 0.00\nwns max 0.00\nworst slack max 0.5\nclk period_min = 9.5 fmax = 105.2\n"
    "setup violation count 0\nhold violation count 3\n"
)
SYNTH_STAT = "      100 1.23E+03 cells\nChip area for module '\\demo': 1234.000000\n"

DUT = "module demo(input clk, output reg q); always @(posedge clk) q <= ~q; endmodule\n"
TB = "module demo_tb; reg clk = 0; demo d(.clk(clk), .q()); endmodule\n"


def iso(minutes: float = 0.0, *, naive: bool = False) -> str:
    """A timestamp ``minutes`` from a fixed base (2026-03-01T12:00Z)."""
    dt = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes)
    if naive:
        return dt.replace(tzinfo=None).isoformat()
    return dt.isoformat()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def write(path: str, text: str) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _read(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def seed_design(ws: str, files: Optional[Dict[str, str]] = None) -> None:
    """RTL + testbench, then the manifest (read_manifest derives roles)."""
    for rel, text in (files or {"rtl/demo.v": DUT, "tb/demo_tb.v": TB}).items():
        write(os.path.join(ws, rel), text)
    from src.tools import manifest as manifest_mod

    manifest_mod.read_manifest(ws)


def snapshot(ws: str, paths: Iterable[str]) -> List[Dict[str, Any]]:
    """``[{path, role, sha256}]`` as a run records it at dispatch."""
    return [{"path": p, "role": None, "sha256": sha256_file(os.path.join(ws, p))} for p in paths]


def seed_synth(ws: str, run_id: str = "synth_0001", *, finish: Optional[str] = MET_FINISH,
               stat: Optional[str] = SYNTH_STAT, platform: str = "sky130hd",
               status: str = "completed", finished_at: Optional[str] = None,
               auto_checks: Optional[Dict[str, str]] = None,
               inputs: Optional[List[str]] = None, meta: Optional[Dict[str, Any]] = None,
               top: str = "demo") -> str:
    run_dir = os.path.join(ws, "synth_runs", run_id)
    base = os.path.join(run_dir, "orfs_reports", platform, top, "base")
    if finish is not None:
        write(os.path.join(base, "6_finish.rpt"), finish)
    if stat is not None:
        write(os.path.join(base, "synth_stat.txt"), stat)
    m: Dict[str, Any] = {
        "run_id": run_id, "status": status, "top_module": top, "platform": platform,
        "clock_period_ns": 10.0, "effective_clock_period_ns": 10.0, "sdc_time_unit": "ns",
        "created_at": finished_at or iso(), "finished_at": finished_at or iso(),
    }
    if auto_checks is not None:
        m["auto_checks"] = auto_checks
    if inputs is not None:
        m["input_snapshot"] = snapshot(ws, inputs)
    m.update(meta or {})
    write(os.path.join(run_dir, "run_meta.json"), json.dumps(m))
    idx_path = os.path.join(ws, "synth_runs", "index.json")
    idx = _read(idx_path, {"runs": [], "jobs": []})
    idx["runs"] = [r for r in idx["runs"] if r.get("run_id") != run_id]
    idx["runs"].append({"run_id": run_id, "status": status, "updated_at": m["finished_at"]})
    write(idx_path, json.dumps(idx))
    return run_dir


def seed_sim(ws: str, run_id: str = "sim_0001", *, passed: bool = True,
             created_at: Optional[str] = None, top: str = "demo_tb", mode: str = "rtl",
             sim_status: Optional[str] = None, compile_command: str = "iverilog -o x",
             inputs: Optional[List[str]] = None, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    created_at = created_at or iso()
    meta: Dict[str, Any] = {
        "id": run_id, "kind": "sim", "status": "passed" if passed else "failed",
        "createdAt": created_at, "finishedAt": created_at, "top": top, "pinned": False,
        "mode": mode, "passMarker": "TEST PASSED", "passMarkerFound": passed,
        "simStatus": sim_status or ("test_passed" if passed else "test_failed"),
        "compileCommand": compile_command, "warnings": [],
        "failure": {} if passed else {"type": "assertion", "firstFailureLine": "MISMATCH at 40ns"},
    }
    meta["outcome"] = meta["simStatus"]
    if inputs is not None:
        meta["inputs"] = {"files": snapshot(ws, inputs)}
    meta.update(extra or {})
    write(os.path.join(ws, "sim_runs", run_id, "run_meta.json"), json.dumps(meta))
    idx_path = os.path.join(ws, "sim_runs", "index.json")
    idx = _read(idx_path, {"runs": []})
    idx["runs"] = [r for r in idx["runs"] if r.get("run_id") != run_id]
    idx["runs"].append({"run_id": run_id, "status": meta["status"], "created_at": created_at,
                        "pinned": False})
    write(idx_path, json.dumps(idx))
    return meta


def seed_sta(ws: str, synth_run_id: str = "synth_0001", sta_id: str = "sta_0001", *,
             setup: float = 0.4, hold: Optional[float] = 0.1, stage: str = "finish",
             requested_period_ns: Optional[float] = None) -> str:
    data = {"status": "ok", "stage": stage, "time_unit": "ns",
            "requested_period_ns": requested_period_ns,
            "wns_setup_ns": setup, "tns_setup_ns": min(0.0, setup), "warnings": []}
    if hold is not None:
        data["wns_hold_ns"] = hold
    sta_dir = os.path.join(ws, "synth_runs", synth_run_id, "sta", sta_id)
    write(os.path.join(sta_dir, "sta.json"), json.dumps(data))
    write(os.path.join(sta_dir, "sta.log"), "report_wns\n")
    return sta_dir


def lint_result(passed: bool = True, engine: str = "verilator", files_read=None) -> Dict[str, Any]:
    """A ``run_linter`` dict, as the engine parsers return it."""
    diags = [] if passed else [
        {"file": "rtl/demo.v", "line": 3, "severity": "error", "message": "syntax error", "code": None}]
    out = {"success": passed, "engine": engine, "stderr": "", "command": f"{engine} --lint-only",
           "diagnostics": diags, "notes": [], "scope": "lint" if engine == "verilator" else "syntax"}
    if files_read is not None:
        out["filesRead"] = list(files_read)
    return out


def tree(ws: str) -> Dict[str, bytes]:
    """Every file under the workspace with its bytes (read-only proofs)."""
    out: Dict[str, bytes] = {}
    for root, _dirs, files in os.walk(ws):
        for name in files:
            p = os.path.join(root, name)
            with open(p, "rb") as f:
                out[os.path.relpath(p, ws)] = f.read()
    return out


def seed_layout_check(ws: str, synth_run_id: str, kind: str = "drc", verdict: str = "pass", *,
                      minutes: float = 0.0, **extra) -> str:
    """A finished DRC or LVS record under a synthesis run. Returns its id."""
    name = f"{kind}_0001"
    rec = {"id": f"{synth_run_id}.{name}", "kind": kind, "run_id": synth_run_id, "platform": "sky130hd",
           "top": "demo", "status": "completed", "verdict": verdict,
           "started_at": iso(minutes), "finished_at": iso(minutes), **extra}
    write(os.path.join(ws, "synth_runs", synth_run_id, kind, name, f"{kind}.json"), json.dumps(rec))
    return rec["id"]
