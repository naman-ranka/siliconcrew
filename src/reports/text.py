"""Plain-text renderings of the report, for the agent and MCP clients."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

#: What must never reach a text report raw: every character ``str.splitlines``
#: breaks on, the other C0/C1 controls (tab kept), and the bidi embedding /
#: override / isolate controls that reorder what a reader sees. A file name or
#: an anchor holding a CR would otherwise forge a line, e.g. an attributed note
#: header (RB8).
UNSAFE_RE = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
BIDI_RE = re.compile("[\u202a-\u202e\u2066-\u2069]")


def one_line(text: str) -> str:
    """``text`` with every unsafe character shown as an escape (``\\x0d``)."""
    return UNSAFE_RE.sub(lambda m: (f"\\x{ord(m.group()):02x}" if ord(m.group()) < 0x100
                                    else f"\\u{ord(m.group()):04x}"), text)


_MARK = {"pass": "pass", "fail": "FAIL", "warn": "warn", "none": "none"}


def _hhmm(ts: Optional[str]) -> str:
    from src.reports.design_report import parse_ts

    dt = parse_ts(ts)
    return dt.strftime("%m-%d %H:%MZ") if dt else ""


def _num(value: float) -> str:
    if float(value).is_integer() and abs(value) < 1e9:
        return str(int(value))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _metric(m: Dict[str, Any]) -> str:
    out = f"{m['label'].lower()} {_num(m['value'])}{(' ' + m['unit']) if m.get('unit') else ''}"
    if m.get("delta_pct") is not None and m.get("delta"):
        out += f" ({m['delta_pct']:+.1f}%)"
    if m.get("qualifier"):
        out += f" [{m['qualifier']}]"
    return out


def _table(rows: List[List[str]]) -> List[str]:
    if not rows:
        return []
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return ["  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in rows]


def design_report_text(rep: Dict[str, Any], full_notes: bool = False) -> str:
    d = rep.get("design") or {}
    head = " · ".join(x for x in [
        d.get("top") or "(no top set)", d.get("platform") or "",
        f"{d.get('file_count', 0)} design files",
        f"design files last changed {_hhmm(d.get('files_changed_at'))}" if d.get("files_changed_at") else "",
    ] if x)
    lines = [head, "", "CHECKS (measured by tools; each row names its run)"]
    table: List[List[str]] = []
    stale_reasons: List[str] = []
    for row in rep.get("checks") or []:
        name = row["id"] + (f"[{row['subject']}]" if row.get("subject") else "")
        fresh = (row["freshness"] or "").upper() if row["freshness"] != "current" else "current"
        table.append([_MARK[row["verdict"]], name, row.get("detail") or "", row["run_id"], fresh])
        if row["freshness"] not in ("current", None) and row.get("freshness_reason"):
            stale_reasons.append(f"{row['run_id']}: {row['freshness']} — {row['freshness_reason']}")
        for n in row.get("newer") or []:
            stale_reasons.append(f"newer, did not replace the row — {n}")
        for n in row.get("earlier") or []:
            stale_reasons.append(f"earlier, not the newest synthesis run — {n}")
    for nr in rep.get("not_run") or []:
        table.append([" -- ", nr["id"], "not run" + (f" ({nr['reason']})" if nr.get("reason") else ""), "", ""])
    lines += _table(table) or ["(nothing has run yet)"]
    if stale_reasons:
        lines.append("")
        lines += sorted(set(stale_reasons))
    if rep.get("in_flight"):
        lines += ["", "RUNNING: " + ", ".join(r["id"] for r in rep["in_flight"])]
    for s in rep.get("spec") or []:
        lines += ["", f"SPEC  {s['label'].lower()}: target {_num(s['target'])} {s['unit']}, "
                      f"{s.get('measured_label') or 'measured'} {_num(s['measured'])} {s['unit']}"
                      f" — {s['verdict']} ({s['run_id']})"]
    m = rep.get("metrics")
    if m and m.get("items"):
        against = f", vs {m['baseline_run_id']}" if m.get("baseline_run_id") else ""
        fresh = "" if m["freshness"] == "current" else f" ({m['freshness']})"
        lines += ["", f"METRICS  {m['run_id']}{fresh}{against}",
                  "  ".join(_metric(x) for x in m["items"])]
    lines += ["", "There is no overall verdict: read the rows. Detail: get_run_report(run_id)."]
    from src.reports.notes import notes_text

    lines += notes_text(rep.get("notes") or [], full=full_notes)
    return "\n".join(one_line(x) for x in lines)


def run_report_text(payload: Dict[str, Any]) -> str:
    r = payload["result"]
    head = [r["id"], r["status"], r["tool"]]
    if r.get("plugin"):
        head.append(f"plugin {r['plugin']}")
    if r.get("elapsed_sec") is not None:
        head.append(f"{_num(round(r['elapsed_sec'], 1))}s")
    if r.get("parent_id"):
        head.append(f"parent {r['parent_id']}")
    lines = [" · ".join(head)]
    fresh = payload.get("freshness")
    if fresh:
        reason = payload.get("freshness_reason")
        lines.append(f"freshness: {fresh}" + (f" — {reason}" if reason else ""))
    if r.get("note"):
        lines.append(f"note: {r['note']}")
    if r.get("steps"):
        lines.append("steps: " + " > ".join(f"{s['id']}:{s['status']}" for s in r["steps"]))
    if r.get("checks"):
        lines += ["", "CHECKS"]
        lines += _table([[_MARK[c["verdict"]],
                          c["id"] + (f"[{c['subject']}]" if c.get("subject") else ""),
                          c.get("detail") or "",
                          "" if c.get("scope") == "design" else "(partial: not a whole-design verdict)"]
                         for c in r["checks"]])
    if r.get("metrics"):
        base = payload.get("baseline_run_id")
        lines += ["", "METRICS" + (f" (vs {base})" if base else ""),
                  "  ".join(_metric(m) for m in r["metrics"])]
    f = r.get("findings") or {}
    if f.get("items"):
        lines += ["", f"FINDINGS ({len(f['items'])} of {f.get('total', len(f['items']))})"]
        for it in f["items"][:40]:
            loc = f"{it['file']}:{it['line']}" if it.get("file") and it.get("line") else (it.get("file") or "")
            code = f" [{it['code']}]" if it.get("code") else ""
            lines.append(f"{it['severity']}  {loc}  {it['message']}{code}".replace("    ", "  "))
    inp = r.get("inputs") or {}
    if inp.get("files"):
        lines += ["", "INPUTS  " + ", ".join(x["path"] for x in inp["files"][:20])]
    if inp.get("params"):
        lines.append("PARAMS  " + ", ".join(f"{k}={v}" for k, v in inp["params"].items()))
    if r.get("artifacts"):
        lines += ["", "ARTIFACTS  " + ", ".join(f"{a['role']}:{a['path']}" for a in r["artifacts"])]
    if r.get("output_tail") and not r.get("checks") and not f.get("items"):
        lines += ["", "OUTPUT (tail)", *r["output_tail"][-1500:].splitlines()]
    from src.reports.notes import notes_text

    lines += notes_text(payload.get("notes") or [], full=True)
    lines = [one_line(x) for x in lines]
    return "\n".join(lines)
