"""Adapters: synthesis, simulation and STA runs as ``Result`` records.

These read through the SAME reconciling readers every other surface uses
(``list_synthesis_runs``, ``get_synthesis_status``, ``list_sim_runs``), never
raw ``run_meta.json`` for anything that can change: a lost run must read as
failed here exactly as it does in the Runs pane (invariant 5). Static dispatch
facts (what was asked for) are read from the run's meta directly.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

from src.reports import inputs as inputs_mod
from src.reports.model import (
    Artifact, Check, Finding, Findings, InputFile, Inputs, Metric, Result, Step,
)
from src.tools import layout_records

_SYNTH_STATUS = {"completed": "passed", "failed": "failed", "running": "running", "queued": "running"}
_STAGE_STATUS = {"completed": "passed", "failed": "failed", "running": "running",
                 "pending": "pending", "skipped": "skipped"}
_AUTO_VERDICT = {"pass": "pass", "fail": "fail", "warn": "warn", "skip": "none"}
_FLOW_ORDER = ["constraints", "synth", "floorplan", "place", "cts", "grt", "route", "finish"]


def _read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _rel(workspace: str, path: Optional[str]) -> Optional[str]:
    return inputs_mod._rel(workspace, path) if path else None


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


# ---------------------------------------------------------------- synthesis --

def _synth_inputs(workspace: str, run_dir: str, meta: Dict[str, Any],
                  roles: Dict[str, str]) -> Inputs:
    files: Optional[List[InputFile]] = None
    snap = meta.get("input_snapshot")
    if isinstance(snap, list):
        files = [InputFile(**f) for f in snap if isinstance(f, dict) and f.get("path")]
    else:
        files = inputs_mod.inputs_from_copies(workspace, os.path.join(run_dir, "inputs"), roles)
    # Every user-settable flow parameter the run recorded. These are shown,
    # not compared: an explicit override has no file behind it, so there is
    # nothing on disk to say it "changed" against (the spec YAML the clock
    # came from IS compared, as an input file).
    params = {
        "platform": meta.get("platform"),
        "clock_period_ns": meta.get("effective_clock_period_ns", meta.get("clock_period_ns")),
        "utilization": meta.get("utilization"),
        "aspect_ratio": meta.get("aspect_ratio"),
        "core_margin": meta.get("core_margin"),
        "constraints_mode": meta.get("constraints_mode"),
        "max_stage": meta.get("max_stage"),
    }
    if meta.get("mode") == "pd_retry":
        params["retry_from"] = meta.get("retry_start_stage")
        params["max_stage"] = meta.get("retry_max_stage") or params["max_stage"]
        if meta.get("orfs_overrides"):
            params["orfs_overrides"] = meta.get("orfs_overrides")
    return Inputs(top=meta.get("top_module"), files=files,
                  params={k: v for k, v in params.items() if v is not None})


def _timing_detail(m: Dict[str, Any], clock: Any) -> str:
    parts: List[str] = []
    slack = _num(m.get("worst_slack_ns"))
    wns = _num(m.get("wns_ns"))
    if slack is None and wns is not None and wns < 0:
        slack = wns  # a negative wns is not clamped: it IS the worst slack
    if slack is not None:
        parts.append(f"setup slack {slack:+.3f} ns")
    if _num(clock) is not None:
        parts.append(f"at {float(clock):g} ns")
    if m.get("timing_corner"):
        parts.append(f"{m['timing_corner']} corner")
    return " · ".join(parts)


def _no_timing_reason(m: Dict[str, Any]) -> str:
    if "no constrained timing paths" in str(m.get("timing_note") or ""):
        return ("the design has no constrained timing paths (the report reads INF): "
                "slack is undefined, not merely unknown")
    if _num(m.get("worst_slack_ns")) is None and _num(m.get("wns_ns")) is not None:
        return ("the reports carry no worst-slack line, and ORFS clamps a positive "
                "WNS to 0, so the margin cannot be judged")
    return "the reports carry no slack to judge"


def _synth_checks(item: Dict[str, Any], meta: Dict[str, Any], status: str,
                  timing_fail_note: str = "",
                  route_drc: Optional[Dict[str, str]] = None) -> List[Check]:
    auto = item.get("auto_checks") or {}
    m = item.get("summary_metrics") or {}
    max_stage = meta.get("max_stage") or meta.get("retry_max_stage") or "finish"
    reached_finish = max_stage == "finish"
    stage = item.get("current_stage")
    notes = item.get("check_notes") or ""
    out: List[Check] = []
    if status == "running":
        return out  # a running flow has concluded nothing yet

    def add(cid: str, label: str, detail_pass: str, none_reason: str,
            source: Optional[str] = None, detail_fail: str = ""):
        raw = auto.get(cid)
        if raw is None:
            return
        verdict = _AUTO_VERDICT.get(str(raw), "none")
        if verdict == "none":
            detail = none_reason
        elif verdict == "pass":
            detail = detail_pass
        else:
            # A fail never borrows the pass wording: say what failed, or the
            # run's own notes, or nothing.
            detail = detail_fail or notes
        # A check the flow never reached is not a statement about the design.
        scope = "design" if (reached_finish or cid == "constraints") else "partial"
        out.append(Check(id=cid, label=label, verdict=verdict, detail=detail,
                         scope=scope, source=source))

    stopped = (f"flow stopped at {max_stage}" if not reached_finish
               else (f"run failed at {stage}" if status == "failed" and stage else ""))
    clock_source = meta.get("clock_source")
    add("constraints", "Constraints",
        meta.get("constraints_note") or (f"clock from {clock_source}" if clock_source
                                         else "constraints resolved"),
        "constraints were not checked")
    timing_detail = _timing_detail(m, meta.get("effective_clock_period_ns", meta.get("clock_period_ns")))
    add("timing", "Timing", timing_detail,
        stopped or _no_timing_reason(m),
        source="6_finish.rpt",
        # The failing MODE (setup slack, setup or hold violation counts) comes
        # first: a hold failure next to a positive setup slack must not read
        # as met.
        detail_fail=" · ".join(x for x in (timing_fail_note, timing_detail) if x))
    route_drc = route_drc or {}
    add("signoff", "Signoff",
        "final artifacts present, " + (route_drc.get("note") or "route DRC not read"),
        stopped or "signoff checks did not run",
        # Stored as a pass, failed on read: the run's own notes say nothing
        # about it, so the router's report does.
        detail_fail=route_drc.get("note", "")
        if (meta.get("auto_checks") or {}).get("signoff") == "pass" else "")
    add("equiv", "Equivalence", "netlist equivalent to RTL",
        stopped or "this flow does not run an equivalence check")
    return out


def _synth_metrics(m: Dict[str, Any]) -> List[Metric]:
    out: List[Metric] = []
    corner = m.get("timing_corner")

    def add(mid, label, key, unit, better=None, qualifier=None, source="6_finish.rpt"):
        v = _num(m.get(key))
        if v is not None:
            out.append(Metric(id=mid, label=label, value=v, unit=unit, better=better,
                              qualifier=qualifier, source=source))

    # Area and cell count are parsed from yosys's synth_stat.txt, the rest
    # from 6_finish.rpt (synthesis_manager._compute_summary_metrics).
    add("area", "Area", "area_um2", "µm²", "lower", source="synth_stat.txt")
    add("cells", "Cells", "cell_count", "", "lower", source="synth_stat.txt")
    if _num(m.get("worst_slack_ns")) is not None:
        add("worst_slack", "Worst slack", "worst_slack_ns", "ns", "higher", corner)
    elif _num(m.get("wns_ns")) is not None:
        wns = float(m["wns_ns"])
        add("worst_slack" if wns < 0 else "wns", "Worst slack" if wns < 0 else "WNS",
            "wns_ns", "ns", "higher",
            corner if wns < 0 else "clamped by ORFS: positive slack reads 0")
    add("tns", "TNS", "tns_ns", "ns", "higher")
    # The parser's own disclosures (frequency derived from slack rather than
    # reported, multi-clock values describing only the first clock) travel
    # with the numbers they qualify; an estimate never reads as a measurement.
    note = str(m.get("timing_note") or "").strip()
    freq_q = " · ".join(x for x in (corner, note) if x) or None
    add("fmax", "Fmax", "fmax_mhz", "MHz", "higher", freq_q)
    add("min_period", "Min period", "clock_period_min_ns", "ns", "lower", freq_q)
    add("power", "Power", "power_mw", "mW", "lower")
    return out


def _synth_steps(meta: Dict[str, Any], status: str) -> List[Step]:
    stages = meta.get("stages")
    if not isinstance(stages, dict):
        return []
    out: List[Step] = []
    names = [s for s in _FLOW_ORDER if s in stages] + [s for s in stages if s not in _FLOW_ORDER]
    for name in names:
        st = stages.get(name) or {}
        raw = str(st.get("status") or "pending")
        mapped = _STAGE_STATUS.get(raw, raw)
        # A stage frozen at "running" inside a run that is no longer running
        # did not finish: say failed, never leave a spinner on a dead run.
        if mapped == "running" and status != "running":
            mapped = "failed"
        out.append(Step(id=name, label=name, status=mapped,
                        elapsed_sec=_num(st.get("elapsed_sec"))))
    return out


def _synth_artifacts(workspace: str, run_dir: str, meta: Dict[str, Any]) -> List[Artifact]:
    from src.tools.synthesis_manager import _find_artifact_file

    out: List[Artifact] = []

    def add(role: str, path: Optional[str]):
        rel = _rel(workspace, path)
        if rel and os.path.exists(os.path.join(workspace, rel)):
            out.append(Artifact(role=role, label=os.path.basename(rel), path=rel))

    add("layout", _find_artifact_file(run_dir, "orfs_results", "6_final.gds"))
    # netlist_path in old metas is absolute and may point at another machine's
    # tree (CLAUDE.md sharp edge): look the file up under THIS run instead.
    add("netlist", _find_artifact_file(run_dir, "orfs_results", "6_final.v")
        or _find_artifact_file(run_dir, "orfs_results", "1_synth.v")
        or _find_artifact_file(run_dir, "orfs_results", "1_2_yosys.v"))
    add("report", _find_artifact_file(run_dir, "orfs_reports", "6_finish.rpt"))
    add("report", _find_artifact_file(run_dir, "orfs_reports", "synth_stat.txt"))
    for sta_id in list_sta_ids(run_dir):
        out.append(Artifact(role="run", label=sta_id, path=f"{os.path.basename(run_dir)}.{sta_id}"))
    for kind in layout_records.KINDS:
        for rec in layout_records.list_records(run_dir, kind):
            out.append(Artifact(role="run", label=rec["id"].partition(".")[2], path=rec["id"]))
    return out


def _timing_fail_note(run_dir: str, meta: Dict[str, Any], item: Dict[str, Any]) -> str:
    """Why timing failed, from the same guardrail that gave the verdict."""
    if str((item.get("auto_checks") or {}).get("timing")) != "fail":
        return ""
    try:
        from src.tools.synthesis_manager import _timing_guardrail

        return str(_timing_guardrail(run_dir, meta).get("note") or "")
    except Exception:
        return ""


def _route_drc(run_dir: str) -> Dict[str, str]:
    """What the router's own DRC report says, from the guardrail signoff uses."""
    from src.tools.synthesis_manager import _route_drc_guardrail

    return _route_drc_guardrail(run_dir)


# Old runs predate the ``infra_error`` marker: their notes are the only trace.
_INFRA_NOTES = ("Job execution error", "orchestrator lost")


def _infra_error(meta: Dict[str, Any], item: Dict[str, Any]) -> Optional[str]:
    marker = meta.get("infra_error") or item.get("infra_error")
    if marker:
        return str(marker)
    notes = str(meta.get("check_notes") or item.get("check_notes") or "")
    for marker in _INFRA_NOTES:
        if marker in notes:
            return notes[notes.index(marker):][:400]
    return None


# The checks whose FAIL makes a finished flow a failed run: the physical
# verdicts. Equivalence is deliberately not here yet: its failures on sky130
# have been tool problems as often as design ones, so it stays a red row.
_RUN_FAILING_CHECKS = ("timing", "signoff")


def failed_checks(auto_checks: Any) -> List[str]:
    """Names of the run-failing checks (timing, signoff) that FAILED."""
    if not isinstance(auto_checks, dict):
        return []
    return [k for k in _RUN_FAILING_CHECKS if str(auto_checks.get(k)) == "fail"]


def synth_verdict_status(status: str, auto_checks: Any) -> str:
    """A flow that ran to completion but failed its timing or signoff check
    is a FAILED run, not a passed one with a red row:
    the run's status agrees with its own verdict, as STA's already does.
    ``status`` is the already-mapped passed/failed/running/... value."""
    if status == "passed" and failed_checks(auto_checks):
        return "failed"
    return status


def synth_result(workspace: str, item: Dict[str, Any], roles: Dict[str, str],
                 detail: bool = False) -> Optional[Result]:
    """One synthesis run. ``item`` is a ``list_synthesis_runs`` entry (already
    reconciled). ``detail`` adds steps and artifacts (run report only)."""
    run_id = item.get("run_id")
    if not run_id:
        return None
    run_dir = os.path.join(workspace, "synth_runs", run_id)
    meta = _read_json(os.path.join(run_dir, "run_meta.json"))
    status = _SYNTH_STATUS.get(item.get("status") or "", "failed")
    flow_status = status  # what the flow itself did (checks read this)
    note = None
    check_failed = status == "passed" and synth_verdict_status(status, item.get("auto_checks")) == "failed"
    if check_failed:
        # The flow finished; its own checks did not pass. Say which, so the
        # red status is never mistaken for a crashed flow.
        status = "failed"
        note = "flow completed; failed check: " + ", ".join(failed_checks(item.get("auto_checks")))
    elif status == "failed":
        stage = item.get("current_stage")
        note = item.get("check_notes") or (f"failed at {stage}" if stage else None)
    infra = _infra_error(meta, item) if status == "failed" and not check_failed else None
    if infra:
        # The worker (or the orchestrator) died before the flow wrote its own
        # verdicts: the auto_checks on disk are placeholders. That is a tool
        # that could not run, never a FAIL row about the design.
        status, note = "error", infra
    try:
        return Result(
            id=run_id, kind="synth",
            tool="retry_pd" if meta.get("mode") == "pd_retry" else "start_synthesis",
            status=status,
            started_at=meta.get("dispatched_at") or item.get("created_at"),
            finished_at=item.get("finished_at") if status != "running" else None,
            elapsed_sec=_num(item.get("elapsed_sec")),
            parent_id=meta.get("parent_run_id") or None,
            note=note,
            inputs=_synth_inputs(workspace, run_dir, meta, roles),
            steps=_synth_steps(meta, flow_status) if detail else [],
            checks=[] if infra else _synth_checks(item, meta, flow_status, _timing_fail_note(run_dir, meta, item),
                                                  _route_drc(run_dir)),
            metrics=_synth_metrics(item.get("summary_metrics") or {}) if status != "running" else [],
            artifacts=_synth_artifacts(workspace, run_dir, meta) if detail else [],
        )
    except Exception:
        return None


# --------------------------------------------------------------- simulation --

# The simulator ran the testbench: whatever it concluded is about the design.
_SIM_RAN_STATES = {"test_passed", "test_failed", "sim_failed"}


def sim_result(workspace: str, run: Dict[str, Any]) -> Optional[Result]:
    """One simulation run. ``run`` is a ``list_sim_runs`` / ``get_sim_run`` record."""
    run_id = run.get("id")
    if not run_id:
        return None
    mode = run.get("mode") or "rtl"
    gate = mode == "post_synth"
    sim_status = run.get("simStatus")
    failure = run.get("failure") or {}
    passed = run.get("status") == "passed"
    # A verdict on the design needs the toolchain to have actually compiled it.
    # Resolution failures (no netlist, no stdcell models, bad mode) are stored
    # with simStatus "compile_failed" too, but carry no compile command.
    outcome = run.get("outcome") or sim_status
    reached_toolchain = (
        passed
        or sim_status in _SIM_RAN_STATES
        or outcome in _SIM_RAN_STATES
        # A real compile failure ran the compiler (it has a command); a
        # resolution failure stored as compile_failed never did.
        or ("compile_failed" in (sim_status, outcome) and bool(run.get("compileCommand")))
    )
    checks: List[Check] = []
    findings: List[Finding] = []
    note = None
    if reached_toolchain:
        marker = run.get("passMarker") or ""
        if passed:
            detail = f'printed "{marker}"' if marker else "pass marker found"
            if "x-blind-pass" in (run.get("warnings") or []):
                detail += " · x/z values seen in the waveform after t=0"
        elif sim_status == "compile_failed":
            detail = "did not compile"
        elif run.get("passMarkerFound") is False and not failure.get("firstFailureLine"):
            # Say how to fix the common case: a designer's own TB prints its
            # own pass line (persona r1 + r2 both hit "TEST PASSED").
            detail = ((f'never printed "{marker}"' if marker else "pass marker not found")
                      + " · if your testbench prints a different pass line, set passMarker in the manifest")
        else:
            detail = failure.get("firstFailureLine") or failure.get("type") or "simulation failed"
        checks.append(Check(
            id="sim.gate" if gate else "sim.rtl",
            label="Gate sim" if gate else "RTL sim",
            subject=run.get("top") or None,
            verdict="pass" if passed else "fail", detail=str(detail),
        ))
        if not passed and failure.get("firstFailureLine"):
            findings.append(Finding(severity="error", message=str(failure["firstFailureLine"])))
        status = "passed" if passed else "failed"
    else:
        # The toolchain never ran (bad mode, missing netlist, missing stdcell
        # models): that is not a statement about the design.
        status = "error"
        note = failure.get("firstFailureLine") or failure.get("type") or run.get("outcome")

    snap = run.get("inputs")
    files = None
    if isinstance(snap, dict) and isinstance(snap.get("files"), list):
        files = [InputFile(**f) for f in snap["files"] if isinstance(f, dict) and f.get("path")]
    artifacts: List[Artifact] = []
    # Listed only when the VCD is on disk, like the synth artifacts: a forked
    # example's record names a VCD the bundle never ships, and an "Open" that
    # lands on "File not found" is a dead end.
    vcd = run.get("vcdPath")
    if vcd and os.path.isfile(os.path.join(workspace, vcd)):
        artifacts.append(Artifact(role="waveform", label=os.path.basename(vcd), path=vcd))
    if run.get("logFile"):
        artifacts.append(Artifact(role="log", label=os.path.basename(run["logFile"]), path=run["logFile"]))
    tail = (run.get("stdoutTail") or "") + (("\n" + run["stderrTail"]) if run.get("stderrTail") else "")
    try:
        return Result(
            id=run_id, kind="sim", tool="run_simulation", status=status,
            started_at=run.get("createdAt"), finished_at=run.get("finishedAt") or run.get("createdAt"),
            elapsed_sec=_num(run.get("elapsedSec")),
            parent_id=(run.get("resolvedRunId") or run.get("parentRunId") or None) if gate else None,
            note=str(note) if note else None,
            inputs=Inputs(top=run.get("top"), files=files,
                          params={k: v for k, v in {"mode": mode, "engine": run.get("engine"), "platform": (run.get("provenance") or {}).get("pdk") if gate else None}.items() if v}),
            checks=checks, findings=Findings.of(findings), artifacts=artifacts,
            output_tail=tail[-4000:] or None,
        )
    except Exception:
        return None


# ---------------------------------------------------------------------- STA --

_STA_DIR_RE = re.compile(r"^sta_\d+$")


def list_sta_ids(run_dir: str) -> List[str]:
    root = os.path.join(run_dir, "sta")
    if not os.path.isdir(root):
        return []
    return sorted(d for d in os.listdir(root)
                  if _STA_DIR_RE.match(d) and os.path.isfile(os.path.join(root, d, "sta.json")))


def _sta_period(workspace: str, synth_run_id: str, data: Dict[str, Any]) -> Optional[float]:
    """The clock period the STA actually timed at: the analyzed period it
    parsed, else the requested what-if, else the parent run's clock target."""
    for c in data.get("clocks") or []:
        if isinstance(c, dict):
            v = _num(c.get("analyzed_period_ns")) or _num(c.get("period_ns"))
            if v:
                return v
    v = _num(data.get("requested_period_ns"))
    if v:
        return v
    meta = _read_json(os.path.join(workspace, "synth_runs", synth_run_id, "run_meta.json"))
    return _num(meta.get("effective_clock_period_ns", meta.get("clock_period_ns")))


def sta_result(workspace: str, synth_run_id: str, sta_id: str) -> Optional[Result]:
    """One STA record. Its id is qualified by the run it timed
    (``synth_0003.sta_0001``): ``sta_0001`` repeats under every synth run."""
    sta_dir = os.path.join(workspace, "synth_runs", synth_run_id, "sta", sta_id)
    data = _read_json(os.path.join(sta_dir, "sta.json"))
    if not data:
        return None
    what_if = data.get("requested_period_ns") is not None
    stage = data.get("stage")
    setup, hold = _num(data.get("wns_setup_ns")), _num(data.get("wns_hold_ns"))
    period = _sta_period(workspace, synth_run_id, data)
    checks: List[Check] = []
    if data.get("status") == "ok" and setup is not None:
        bits = [f"setup {setup:+.3f} ns"]
        if hold is not None:
            bits.append(f"hold {hold:+.3f} ns")
        if what_if:
            bits.append(f"what-if at {float(data['requested_period_ns']):g} ns")
        elif period is not None:
            bits.append(f"at {period:g} ns")
        if stage:
            bits.append(f"{stage} stage")
        ok = setup >= 0 and (hold is None or hold >= 0)
        checks.append(Check(
            id="timing", label="Timing (STA)",
            subject=f"what-if {float(data['requested_period_ns']):g} ns" if what_if else None,
            # A re-time at another clock, or of a pre-route stage, answers a
            # different question than "does this design close".
            scope="partial" if (what_if or stage not in (None, "final", "finish")) else "design",
            verdict="pass" if ok else "fail", detail=" · ".join(bits), source="sta.log",
        ))
    metrics: List[Metric] = []
    for mid, label, key in (("worst_slack", "Setup slack", "wns_setup_ns"),
                            ("hold_slack", "Hold slack", "wns_hold_ns"),
                            ("tns", "TNS", "tns_setup_ns")):
        v = _num(data.get(key))
        if v is not None:
            metrics.append(Metric(id=mid, label=label, value=v, unit="ns", better="higher", source="sta.log"))
    findings = [Finding(severity="warning", message=str(w)) for w in (data.get("warnings") or [])]
    log_rel = _rel(workspace, os.path.join(sta_dir, "sta.log"))
    mtime = None
    try:
        from datetime import datetime, timezone
        mtime = datetime.fromtimestamp(os.path.getmtime(os.path.join(sta_dir, "sta.json")), timezone.utc).isoformat()
    except OSError:
        pass
    try:
        return Result(
            id=f"{synth_run_id}.{sta_id}", kind="sta", tool="run_sta",
            # The run's status agrees with its own verdict: an STA that found
            # violations is a failed run, not a passed one with a red row.
            status=("error" if data.get("status") != "ok"
                    else "failed" if any(c.verdict == "fail" for c in checks) else "passed"),
            note=None if data.get("status") == "ok" else str(data.get("message") or "STA did not complete"),
            started_at=mtime, finished_at=mtime, parent_id=synth_run_id,
            inputs=Inputs(files=[], params={k: v for k, v in {
                "stage": stage, "clock_period_ns": data.get("requested_period_ns")}.items() if v is not None}),
            checks=checks, metrics=metrics, findings=Findings.of(findings),
            artifacts=[Artifact(role="log", label="sta.log", path=log_rel)] if log_rel else [],
        )
    except Exception:
        return None


# ----------------------------------------------------------- DRC and LVS --

_LAYOUT_STATUS = {"queued": "running", "running": "running", "error": "error"}
# What a person opens to see why, per kind: (file, label).
_LAYOUT_FILES = {"drc": ("drc.log",), "lvs": ("compare.rpt", "lvs.log", "extract.log")}


def _layout_findings(rec: Dict[str, Any]) -> List[Finding]:
    out: List[Finding] = []
    for r in rec.get("rules") or []:
        at = ", ".join("(%g, %g)" % tuple(p[:2]) for p in (r.get("places_um") or [])[:3])
        out.append(Finding(severity="error", message=f"{r['rule']}: {r['count']}" + (f", first at {at} um" if at else "")))
    for label, key in (("nets that differ, in the layout", "layout_nets"), ("nets that differ, in the netlist", "netlist_nets"),
                       ("cells that differ, in the layout", "layout_devices"),
                       ("cells that differ, in the netlist", "netlist_devices")):
        if rec.get(key):
            out.append(Finding(severity="error", message=f"{label}: " + ", ".join(rec[key][:10])))
    for x in rec.get("library") or []:
        out.append(Finding(severity="info", message=(
            f"{x['rule']}: {x['count']} inside {x['cell']}, set aside (the untouched library cell has it too)")))
    out += [Finding(severity="info", message=n) for n in rec.get("normalised") or []]
    out += [Finding(severity="warning", message=w) for w in rec.get("warnings") or []]
    return out


def layout_check_result(workspace: str, rec: Dict[str, Any]) -> Optional[Result]:
    """One DRC or LVS record (src/tools/layout_records.py)."""
    try:
        run_id, kind, name = layout_records.split_id(rec["id"])
        status = _LAYOUT_STATUS.get(rec["status"]) or ("passed" if rec["verdict"] == "pass" else "failed")
        summary = layout_records.summary(rec)
        source = _LAYOUT_FILES[kind][0]
        directory = os.path.join(workspace, "synth_runs", run_id, kind, name)
        files = [(f, _rel(workspace, os.path.join(directory, f))) for f in _LAYOUT_FILES[kind]
                 if os.path.isfile(os.path.join(directory, f))]
        return Result(
            id=rec["id"], kind=kind, tool=f"run_{kind}", plugin="layout-checks", status=status,
            started_at=rec.get("started_at") or rec.get("created_at"), finished_at=rec.get("finished_at"),
            elapsed_sec=_num(rec.get("elapsed_sec")), parent_id=run_id,
            note=summary if status == "error" else None,
            # Empty, not absent: it read only its synthesis run's results, so
            # it is as fresh as that run.
            inputs=Inputs(top=rec.get("top"), files=[], params={"platform": rec.get("platform")}),
            checks=[Check(id=kind, label=layout_records.LABELS[kind], verdict=rec["verdict"],
                          detail=summary, source=source)] if status in ("passed", "failed") else [],
            findings=Findings.of(_layout_findings(rec)),
            artifacts=[Artifact(role="log", label=f, path=rel) for f, rel in files if rel],
        )
    except Exception:
        return None
