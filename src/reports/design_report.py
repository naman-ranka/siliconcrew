"""The design report: where a design stands, computed on read.

One row per check, taken from the newest run that gave a real verdict about
the whole design, each naming its run and whether that run still describes
today's files. There is deliberately NO overall verdict: a session has many
runs, and a roll-up of them is ambiguous (invariant 4).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from src.reports import adapters, inputs as inputs_mod, record as record_mod
from src.reports.model import Check, Result
from src.tools import layout_records

# Rows shown as "not run" before anything has produced them. Everything else
# appears once it has run. (label, id)
CORE_CHECKS: List[Tuple[str, str]] = [
    ("lint", "Lint"),
    ("sim.rtl", "RTL sim"),
    ("timing", "Timing"),
    ("signoff", "Signoff"),
    ("drc", layout_records.LABELS["drc"]),
    ("lvs", layout_records.LABELS["lvs"]),
    ("sim.gate", "Gate sim"),
]
_REAL = ("pass", "fail", "warn")
MAX_RECORDS = 60


def parse_ts(value: Any) -> Optional[datetime]:
    """ISO timestamp -> aware UTC. A naive value is UTC, never local time."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _when(r: Result) -> datetime:
    return parse_ts(r.finished_at) or parse_ts(r.started_at) or datetime.min.replace(tzinfo=timezone.utc)


def collect_results(workspace: str, detail_id: Optional[str] = None) -> List[Result]:
    """Every result in the workspace: synthesis, simulation, STA and layout
    check runs (adapted) plus event-backed records. Unreadable runs are skipped."""
    from src.tools.sim_manager import list_sim_runs
    from src.tools.synthesis_manager import list_synthesis_runs

    roles = inputs_mod.manifest_roles(workspace)
    out: List[Result] = []
    try:
        synth_items = list_synthesis_runs(workspace)
    except Exception:
        synth_items = []
    for item in synth_items:
        run_id = item.get("run_id")
        r = adapters.synth_result(workspace, item, roles, detail=(run_id == detail_id))
        if r is None:
            continue
        out.append(r)
        run_dir = os.path.join(workspace, "synth_runs", run_id)
        for kind in layout_records.KINDS:
            for rec in layout_records.list_records(run_dir, kind):
                check = adapters.layout_check_result(workspace, rec)
                if check is not None:
                    out.append(check)
        for sta_id in adapters.list_sta_ids(run_dir):
            sta = adapters.sta_result(workspace, run_id, sta_id)
            if sta is not None:
                out.append(sta)
    try:
        sims = list_sim_runs(workspace)
    except Exception:
        sims = []
    for run in sims:
        r = adapters.sim_result(workspace, run)
        if r is not None:
            out.append(r)
    seen = {r.id for r in out}
    for r in record_mod.read_records(workspace):
        if r.id not in seen:
            seen.add(r.id)
            out.append(r)
    return out


def read_result(workspace: str, result_id: str) -> Optional[Result]:
    """One result by id, with steps and artifacts. None when it does not exist."""
    for r in collect_results(workspace, detail_id=result_id):
        if r.id == result_id:
            return r
    return None


def _brief(r: Result) -> Dict[str, Any]:
    return {"id": r.id, "kind": r.kind, "tool": r.tool, "plugin": r.plugin,
            "status": r.status, "finished_at": r.finished_at or r.started_at,
            "note": r.note}


def _design_info(workspace: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {"top": None, "platform": None, "file_count": 0, "files_changed_at": None}
    try:
        from src.tools import manifest as manifest_mod

        m = manifest_mod.read_manifest(workspace)
    except Exception:
        return info
    design = [f.path for f in m.files if f.role in ("rtl", "include", "sdc")]
    newest = 0.0
    for rel in design:
        try:
            newest = max(newest, os.path.getmtime(os.path.join(workspace, rel)))
        except OSError:
            pass
    info.update(
        top=m.synthTop or None, platform=m.platform or None, file_count=len(design),
        files_changed_at=datetime.fromtimestamp(newest, timezone.utc).isoformat() if newest else None,
    )
    return info


def _rows(results: List[Result], fresh: inputs_mod.Freshness,
          by_id: Dict[str, Result]) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[str, Optional[str]], List[Tuple[Result, Check]]] = {}
    partial: Dict[Tuple[str, Optional[str]], List[Tuple[Result, Check]]] = {}
    holders = _synth_holders(results)
    layouts = _newest_layouts(results)
    for r in results:
        if r.status not in ("passed", "failed"):
            continue
        for c in r.checks:
            if r.kind == "sta" and c.scope == "design" and holders.get(c.id) != r.parent_id:
                # An STA re-times ONE synthesis run's netlist. It speaks for the
                # design only when that run is the one holding the row; a
                # re-time of an older netlist must never shadow a newer run.
                c = c.model_copy(update={
                    "scope": "partial",
                    "detail": f"re-timed {r.parent_id}, not the newest synthesis run"
                              + (f" · {c.detail}" if c.detail else ""),
                })
            target = groups if c.scope == "design" else partial
            target.setdefault((c.id, c.subject), []).append((r, c))
    rows: List[Dict[str, Any]] = []
    for (cid, subject), cands in groups.items():
        cands.sort(key=lambda rc: _when(rc[0]), reverse=True)
        earlier: List[Tuple[Result, Check]] = []
        head = holders.get(cid)
        held = next(((hr, hc) for hr, hc in cands if hr.id == head), None)
        if held is not None:
            # The newest synthesis run that reached this check and its STA
            # re-times speak for the design; an older run's verdict is history,
            # never promoted over it (it is listed under the row instead).
            lineage = [(xr, xc) for xr, xc in cands
                       if xr.id == head or (xr.kind == "sta" and xr.parent_id == head)
                       or (xr.kind not in ("synth", "sta") and _when(xr) >= _when(held[0]))]
            earlier = [(xr, xc) for xr, xc in cands if (xr, xc) not in lineage and xc.verdict in _REAL]
            cands = lineage
        elif any(not _superseded(xr, layouts, by_id) and xc.verdict in _REAL for xr, xc in cands):
            # A check of the newest layout outranks a later check of an older one.
            earlier = [(xr, xc) for xr, xc in cands
                       if _superseded(xr, layouts, by_id) and xc.verdict in _REAL]
            cands = [rc for rc in cands if not _superseded(rc[0], layouts, by_id)]
        chosen = next((rc for rc in cands if rc[1].verdict in _REAL), held or cands[0])
        r, c = chosen
        # A newer run that reached this check and gave no verdict does not
        # replace a real one; it is said out loud under the row.
        newer = [(nr, nc) for nr, nc in cands if _when(nr) > _when(r) and nc.verdict == "none"]
        # A newer partial-scope result (a one-file lint, a flow stopped early)
        # answers a narrower question: it never replaces the row, but it is
        # said out loud under it.
        newer += [(nr, nc) for nr, nc in partial.get((cid, subject), []) if _when(nr) > _when(r)]
        newer.sort(key=lambda rc: _when(rc[0]), reverse=True)
        notes = [_newer_note(nr, nc) for nr, nc in newer][:3]
        state, reason = fresh.of(r, by_id)
        root = fresh.root_reason(r, by_id)
        newer_layout = _superseded(r, layouts, by_id)
        if state != inputs_mod.STALE and newer_layout:
            # The files may be unchanged, but this verdict is about a netlist
            # or layout that a newer synthesis run has replaced.
            state = inputs_mod.STALE
            reason = root = f"it checked {r.parent_id}; {newer_layout.id} is a newer layout"
        if c.verdict == "none":
            # No verdict (equivalence not run, slack undecidable): there is no
            # claim about the design for "current" or "stale" to qualify.
            state, reason, root = None, None, None
        rows.append({
            "id": cid, "label": c.label, "subject": subject, "verdict": c.verdict,
            "detail": c.detail, "source": c.source,
            "run_id": r.id, "kind": r.kind, "finished_at": r.finished_at or r.started_at,
            "freshness": state, "freshness_reason": reason,
            # The file-level cause, shared by a run and the children that
            # inherit its staleness: a view groups stale rows by it.
            "freshness_root_reason": root, "newer": notes,
            # Real verdicts from older synthesis runs (or their re-times) that
            # no longer describe the newest netlist: history, said out loud.
            "earlier": [f"{er.id}: {ec.verdict}" + (f" ({ec.detail})" if ec.detail else "")
                        for er, ec in earlier][:3],
        })
    core_order = {cid: i for i, (cid, _) in enumerate(CORE_CHECKS)}
    rows.sort(key=lambda row: (core_order.get(row["id"], len(core_order)), row["id"], row["subject"] or ""))
    return rows


def _synth_holders(results: List[Result]) -> Dict[str, str]:
    """``{check id: synth run id}``: the newest synthesis run that REACHED that
    check about the whole design, whatever its verdict (``none`` included: a
    clamped slack on the newest netlist is still the newest netlist). Only that
    run and its STA re-times can hold the row; an older run's verdict is about
    a netlist the design no longer is."""
    synths = sorted((r for r in results if r.kind == "synth" and r.status in ("passed", "failed")),
                    key=_when, reverse=True)
    out: Dict[str, str] = {}
    for r in synths:
        for c in r.checks:
            if c.scope == "design" and c.id not in out:
                out[c.id] = r.id
    return out


def _newest_layouts(results: List[Result]) -> Dict[Optional[str], Result]:
    """``{top: run}``: per top module, the newest synthesis run that reached a
    final layout, whatever its verdicts. ``tns`` is read only from
    6_finish.rpt, so a flow that stopped or died earlier has none and replaces
    nothing."""
    out: Dict[Optional[str], Result] = {}
    for r in sorted(results, key=_when):
        if r.kind == "synth" and r.status in ("passed", "failed") and r.metric("tns") is not None:
            out[r.inputs.top] = r
    return out


def _superseded(r: Result, layouts: Dict[Optional[str], Result],
                by_id: Dict[str, Result]) -> Optional[Result]:
    """The newer layout of the same top, when ``r`` checked the output of an
    older synthesis run (a gate-level sim, a layout check); else ``None``."""
    parent = by_id.get(r.parent_id) if r.parent_id else None
    if r.kind == "synth" or parent is None or parent.kind != "synth":
        return None
    layout = layouts.get(parent.inputs.top)
    if layout is None or layout.id == parent.id or _when(layout) <= _when(parent):
        return None
    return layout


def _newer_note(r: Result, c: Check) -> str:
    what = "no verdict" if c.verdict == "none" else f"{c.verdict} (partial: not a whole-design verdict)"
    if c.verdict == "none" and c.scope != "design":
        what = "no verdict (partial)"
    return f"{r.id}: {what}" + (f" ({c.detail})" if c.detail else "")


def _metric_synths(results: List[Result]) -> List[Result]:
    """Synthesis runs with metrics, newest first: the first is the design's
    metrics source."""
    return sorted((r for r in results if r.kind == "synth" and r.status in ("passed", "failed") and r.metrics),
                  key=_when, reverse=True)


def _metrics(results: List[Result], fresh: inputs_mod.Freshness,
             by_id: Dict[str, Result]) -> Optional[Dict[str, Any]]:
    synths = _metric_synths(results)
    if not synths:
        return None
    cur = synths[0]
    base = by_id.get(cur.parent_id) if cur.parent_id else None
    if base is None or not base.metrics:
        base = synths[1] if len(synths) > 1 else None
    items: List[Dict[str, Any]] = []
    for m in cur.metrics:
        row = m.model_dump()
        prev = base.metric(m.id) if base else None
        if prev is not None:
            delta = m.value - prev.value
            row["delta"] = delta
            row["delta_pct"] = (delta / abs(prev.value) * 100.0) if prev.value else None
            if m.better and delta != 0:
                row["improved"] = (delta < 0) == (m.better == "lower")
        items.append(row)
    state, reason = fresh.of(cur, by_id)
    return {"run_id": cur.id, "baseline_run_id": base.id if base else None,
            "freshness": state, "freshness_reason": reason,
            "freshness_root_reason": fresh.root_reason(cur, by_id), "items": items}


def _spec_rows(metrics: Optional[Dict[str, Any]], by_id: Dict[str, Result]) -> List[Dict[str, Any]]:
    """Targets the run was actually given, against what it measured. Today
    that is the clock period; a spec states nothing else measurable."""
    if not metrics:
        return []
    run = by_id.get(metrics["run_id"])
    if run is None:
        return []
    target = run.inputs.params.get("clock_period_ns")
    if not isinstance(target, (int, float)) or isinstance(target, bool):
        return []
    measured = run.metric("min_period")
    slack = run.metric("worst_slack")
    value = measured.value if measured else (float(target) - slack.value if slack else None)
    if value is None:
        return []
    timing = run.check("timing")
    return [{
        "id": "clock_period", "label": "Clock period", "target": float(target),
        "measured": value, "unit": "ns",
        # What "measured" is: the minimum period the timing report states,
        # or the target minus the worst slack when the report has no such line.
        "measured_label": "min period" if measured is not None else "target minus slack",
        "derived": measured is None,   # target - slack, not read from a report
        "qualifier": (measured or slack).qualifier,
        "verdict": timing.verdict if timing else "none",
        "run_id": run.id, "freshness": metrics["freshness"],
    }]


class ReportState:
    """One read of the workspace: every result, its freshness and the design
    rows, computed once and shared by the report and the notes on it."""

    def __init__(self, workspace: str, detail_id: Optional[str] = None):
        self.workspace = workspace
        self.results = collect_results(workspace, detail_id=detail_id)
        self.by_id = {r.id: r for r in self.results}
        self.fresh = inputs_mod.Freshness(workspace)
        self._rows: Optional[List[Dict[str, Any]]] = None
        self._states: Dict[str, Tuple[str, str]] = {}

    def freshness(self, r: Result) -> Tuple[str, str]:
        if r.id not in self._states:
            self._states[r.id] = self.fresh.of(r, self.by_id)
        return self._states[r.id]

    @property
    def rows(self) -> List[Dict[str, Any]]:
        if self._rows is None:
            self._rows = _rows(self.results, self.fresh, self.by_id)
        return self._rows

    def metrics_source(self) -> Optional[str]:
        """The run the design report's METRICS block is read from."""
        synths = _metric_synths(self.results)
        return synths[0].id if synths else None

    def lineage(self, rid: str) -> set:
        """Runs that describe the same netlist as ``rid``: a synthesis run, its
        STA re-times and layout checks, and its parent (for one of those
        children: its synthesis run, that run's other children and parent)."""
        r = self.by_id.get(rid)
        if r is None:
            return {rid}
        children = ("sta",) + layout_records.KINDS
        base = r.parent_id if r.kind in children and r.parent_id else r.id
        out = {rid, base}
        b = self.by_id.get(base)
        if b is not None and b.parent_id:
            out.add(b.parent_id)
        if r.parent_id:
            out.add(r.parent_id)
        out.update(x.id for x in self.results if x.kind in children and x.parent_id == base)
        return out

    def row_holder(self, check_id: str, subject: Optional[str]) -> Optional[str]:
        """The run whose verdict the design report shows for this check."""
        for row in self.rows:
            if row["id"] == check_id and row["subject"] == subject:
                return row["run_id"]
        return None


def _not_run(check_id: str, label: str, platform: Optional[str]) -> Dict[str, Any]:
    """A check nothing has done yet, with the reason when it cannot be done."""
    out: Dict[str, Any] = {"id": check_id, "label": label}
    if check_id in layout_records.KINDS and platform and platform not in layout_records.PLATFORMS:
        out["reason"] = f"not available for {platform}"
    return out


def design_report(workspace: str) -> Dict[str, Any]:
    st = ReportState(workspace)
    results, by_id, fresh = st.results, st.by_id, st.fresh
    rows = st.rows
    have = {row["id"] for row in rows}
    metrics = _metrics(results, fresh, by_id)
    design = _design_info(workspace)
    records = sorted(results, key=_when, reverse=True)
    from src.reports import notes as notes_mod

    return {
        "schema_version": 1,
        "design": design,
        "checks": rows,
        "not_run": [_not_run(cid, label, design["platform"]) for cid, label in CORE_CHECKS if cid not in have],
        "in_flight": [_brief(r) for r in results if r.status == "running"],
        "spec": _spec_rows(metrics, by_id),
        "metrics": metrics,
        "records": [_brief(r) for r in records[:MAX_RECORDS]],
        "record_count": len(records),
        # The second voice (L5c): what agents and people wrote about the
        # measurements above. Computed apart from them; nothing above reads it.
        "notes": notes_mod.notes_payload(workspace, st),
    }


def run_report(workspace: str, result_id: str) -> Optional[Dict[str, Any]]:
    """One result plus its freshness and, for a synthesis run, deltas against
    its parent (else the previous synthesis run)."""
    st = ReportState(workspace, detail_id=result_id)
    results, by_id = st.results, st.by_id
    r = by_id.get(result_id)
    if r is None:
        return None
    state, reason = st.freshness(r)
    from src.reports import notes as notes_mod

    payload: Dict[str, Any] = {"result": r.model_dump(), "freshness": state,
                               "freshness_reason": reason, "baseline_run_id": None,
                               # Notes anchored to this record (or a check of it).
                               "notes": notes_mod.notes_payload(workspace, st, anchored_to=r.id)}
    if r.kind == "synth" and r.metrics:
        base = by_id.get(r.parent_id) if r.parent_id else None
        if base is None or not base.metrics:
            older = sorted((x for x in results if x.kind == "synth" and x.metrics and _when(x) < _when(r)),
                           key=_when, reverse=True)
            base = older[0] if older else None
        if base is not None:
            payload["baseline_run_id"] = base.id
            for row in payload["result"]["metrics"]:
                prev = base.metric(row["id"])
                if prev is None:
                    continue
                delta = row["value"] - prev.value
                row["delta"] = delta
                row["delta_pct"] = (delta / abs(prev.value) * 100.0) if prev.value else None
                if row.get("better") and delta != 0:
                    row["improved"] = (delta < 0) == (row["better"] == "lower")
    return payload
