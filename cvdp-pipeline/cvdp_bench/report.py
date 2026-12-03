"""results.json (machine-readable, schema-versioned) and results.md (human-readable) writers."""
from __future__ import annotations

import datetime
import json
from collections import Counter, defaultdict
from pathlib import Path

RESULTS_SCHEMA = "siliconcrew.cvdp-bench.results/v1"


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def summarize(problems: list[dict]) -> dict:
    total = len(problems)
    counted = sum(1 for p in problems if p.get("counted"))
    raw = sum(1 for p in problems if p.get("verdict") == "PASS")
    by_diff: dict[str, dict] = defaultdict(lambda: {"pass": 0, "total": 0})
    by_cid: dict[str, dict] = defaultdict(lambda: {"pass": 0, "total": 0})
    for p in problems:
        for key, bucket in ((p.get("difficulty") or "unknown", by_diff), (p.get("cid") or "unknown", by_cid)):
            bucket[key]["total"] += 1
            bucket[key]["pass"] += int(bool(p.get("counted")))
    return {
        "total": total,
        "counted_pass": counted,
        "pass_rate": _rate(counted, total),
        "raw_pass": raw,
        "leak_excluded": sum(1 for p in problems if p.get("verdict") == "PASS" and not p.get("counted")),
        "verdicts": dict(Counter(p.get("verdict") for p in problems)),
        "leak_status": dict(Counter(p.get("leak_status") for p in problems)),
        "by_difficulty": dict(sorted(by_diff.items())),
        "by_cid": dict(sorted(by_cid.items())),
    }


def write(out_dir: Path, doc: dict) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jp = out_dir / "results.json"
    jp.write_text(json.dumps(doc, indent=2, sort_keys=False), encoding="utf-8")
    mp = out_dir / "results.md"
    mp.write_text(to_markdown(doc), encoding="utf-8")
    return jp, mp


def _prov_rows(prov: dict) -> list[tuple[str, str]]:
    git = prov.get("git") or {}
    ds = prov.get("dataset") or {}
    tc = prov.get("toolchain") or {}
    rows = [
        ("repo commit", f"`{git.get('commit')}`" + (" (dirty)" if git.get("dirty") else "")),
        ("image profile", str(prov.get("profile"))),
        ("image", f"`{prov.get('image')}`"),
        ("image id", f"`{prov.get('image_id')}`"),
        ("toolchain", ", ".join(f"{k} {tc[k]}" for k in ("iverilog", "yosys", "verilator", "cocotb", "pytest") if tc.get(k)) or "not probed"),
        ("dataset", f"`{ds.get('file')}` sha256 `{(ds.get('sha256') or '')[:16]}…` ({ds.get('lock_status')})"),
        ("grader", f"`{prov.get('grader')}` (timeout {prov.get('timeout_s')}s, network {prov.get('network')})"),
    ]
    rows = [(k, v) for k, v in rows if "None" not in v and v not in ("``", "")] or rows
    if prov.get("agent"):
        rows.append(("agent / model / flow", f"{prov.get('agent')} / {prov.get('model')} / {prov.get('flow')}"))
    return rows


def to_markdown(doc: dict) -> str:
    s = doc["summary"]
    lines = [f"# CVDP {doc['kind']} results: {doc['name']}", ""]
    if doc["kind"] == "calibration":
        c = doc["calibration"]
        lines += [f"**Grader calibration: {c['ok']}/{c['total']} problems behave correctly** "
                  "(reference solution PASSES and context-only FAILS).", ""]
        if c.get("grader_errors"):
            lines += [f"**The harness never ran for {len(c['grader_errors'])} problem(s)** in this image "
                      f"({', '.join(c['grader_errors'])}). That is an environment failure, not a benchmark defect: "
                      "no score graded in this image is meaningful.", ""]
        if c["defects"]:
            lines += ["Suspected benchmark defects:", ""]
            lines += [f"- `{d['problem']}`: **{d['calibration']}** ({d['detail']})" for d in c["defects"]]
            lines.append("")
    else:
        lines += [f"**{s['counted_pass']} / {s['total']} leak-gated PASS ({(s['pass_rate'] or 0) * 100:.1f}%)**  ",
                  f"raw container PASS {s['raw_pass']}, excluded by leak gate {s['leak_excluded']}", ""]
    lines += ["## Provenance", "", "| | |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in _prov_rows(doc.get("provenance", {}))]
    lines += ["", f"Generated {doc.get('created_at')}", ""]

    if doc["kind"] != "calibration":
        lines += ["## Breakdown", "", "| difficulty | pass / total |", "|---|---|"]
        lines += [f"| {k} | {v['pass']} / {v['total']} |" for k, v in s["by_difficulty"].items()]
        lines += ["", "| category | pass / total |", "|---|---|"]
        lines += [f"| {k} | {v['pass']} / {v['total']} |" for k, v in s["by_cid"].items()]
        lines += ["", "Verdicts: " + ", ".join(f"{k} {v}" for k, v in sorted(s["verdicts"].items(), key=lambda kv: str(kv[0]))), ""]

    lines += ["## Per problem", ""]
    if doc["kind"] == "calibration":
        lines += ["| problem | golden | context-only | calibration |", "|---|---|---|---|"]
        for p in doc["problems"]:
            g, e = p.get("golden") or {}, p.get("empty") or {}
            lines.append(f"| {p['problem']} | {g.get('verdict')} {g.get('passed', 0)}/{g.get('passed', 0) + g.get('failed', 0) + g.get('errors', 0)} "
                         f"| {e.get('verdict')} {e.get('passed', 0)}/{e.get('passed', 0) + e.get('failed', 0) + e.get('errors', 0)} | {p['calibration']} |")
    else:
        lines += ["| problem | diff | cid | verdict | tests | leak | counted | log |", "|---|---|---|---|---|---|---|---|"]
        for p in doc["problems"]:
            n = p.get("passed", 0) + p.get("failed", 0) + p.get("errors", 0)
            log = f"[log]({Path(p['log_dir']).as_posix()}/grade.log)" if p.get("log_dir") else ""
            lines.append(f"| {p['problem']} | {p.get('difficulty') or ''} | {p.get('cid') or ''} | {p['verdict']} | "
                         f"{p.get('passed', 0)}/{n} | {p.get('leak_status')} | {'yes' if p.get('counted') else 'no'} | {log} |")
    return "\n".join(lines) + "\n"
