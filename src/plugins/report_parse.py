"""Apply a command plugin's ``report:`` regexes to a tool's output.

A manifest regex is third-party input, and Python's ``re`` can backtrack
exponentially on a short line (``(\\w+\\s?)*$`` against 30 characters). It
also holds the GIL while it does, so a thread with a timeout cannot stop it:
the server would hang. So the platform runs this module in a short-lived
child process (``python -m src.plugins.report_parse``, JSON on stdin and
stdout) and kills it at a hard deadline; see ``command_tool.parse_report_bounded``.

Pure standard library on purpose: the child must start fast and import
nothing of the server. ``parse`` is also called in-process by unit tests.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any, Dict, List

#: Output scanned: the FULL output, not the tail the reply carries (a summary
#: line is usually above the tail in a long log), bounded so a huge log costs
#: bounded work per regex. Line length is capped too. Neither bound makes a
#: pathological regex safe: that is what the child process and its deadline
#: are for.
SCAN_BYTES = 2_000_000
LINE_CHARS = 2000
SEVERITY = {"error": "error", "fatal": "error", "warning": "warning", "warn": "warning",
            "info": "info", "note": "info"}


def parse(spec: Dict[str, Any], output: str) -> Dict[str, List[Dict[str, Any]]]:
    """``{"metrics": [...], "findings": [...]}`` as plain dicts.

    ``spec``: ``{"metrics": [{id, label, regex, pick, unit, better}],
    "findings_regex": str | None}``.
    """
    lines = [ln[:LINE_CHARS] for ln in output[:SCAN_BYTES].splitlines()]
    metrics: List[Dict[str, Any]] = []
    for m in spec.get("metrics") or []:
        rx = re.compile(m["regex"])
        values: List[float] = []
        for ln in lines:
            hit = rx.search(ln)
            if not hit:
                continue
            try:
                values.append(float(str(hit.group(1)).replace(",", "")))
            except (TypeError, ValueError, IndexError):
                continue
        if not values:
            continue
        value = {"first": values[0], "last": values[-1], "sum": sum(values),
                 "max": max(values), "min": min(values)}[m["pick"]]
        metrics.append({"id": m["id"], "label": m.get("label") or m["id"], "value": value,
                        "unit": m.get("unit") or "", "better": m.get("better"),
                        "qualifier": (f"{m['pick']} of {len(values)}" if len(values) > 1 else None)})
    findings: List[Dict[str, Any]] = []
    if spec.get("findings_regex"):
        rx = re.compile(spec["findings_regex"])
        for ln in lines:
            hit = rx.search(ln)
            if not hit:
                continue
            g = hit.groupdict()
            line_no = None
            try:
                line_no = int(g["line"]) if g.get("line") else None
            except ValueError:
                pass
            findings.append({
                "severity": SEVERITY.get(str(g.get("severity") or "").strip().lower(), "warning"),
                "message": str(g.get("message") or "").strip()[:500],
                "file": g.get("file") or None, "line": line_no, "code": g.get("code") or None,
            })
    return {"metrics": metrics, "findings": findings}


def main() -> None:
    payload = json.load(sys.stdin)
    json.dump(parse(payload["spec"], payload["output"]), sys.stdout)


if __name__ == "__main__":
    main()
