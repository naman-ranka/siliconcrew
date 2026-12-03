"""Self-verification calibration: does the agent know when it is right?

The headline result in ``cvdp-pipeline/research/CVDP_FINAL_RESULTS.md`` §5 is
not the pass rate. It is the gap between what the agent BELIEVED and what the
grader found: self-verification precision ~66%, 2 of 34 real failures caught by
the agent's own checks, a false-positive rate that climbs from 13% (easy) to
58% (hard). That table was built by hand from transcripts, once. Every change
meant to improve verification (a better prompt, formal checks, the blind
spec-oracle) has to move THAT number, so it needs to be a command, not an
afternoon.

What it reads
-------------
* **The agent's self-verdict**, from the workspace's ``attempt_events.jsonl`` —
  the one event log every actor writes, MCP clients and the native agent alike.
  The verdict is the outcome of the LAST verification run (simulation, cocotb,
  formal); a later failing formal check overrides an earlier passing
  simulation, because the agent saw both.
* **Staleness**: a source file written after that last verification was never
  checked. A green verdict followed by an edit is reported as ``stale-green``,
  not as green — it is the agent claiming a pass for code its checks never saw.
* **The grader's verdict**, from the run's own ``run_summary.json`` (a CVDP
  replay) or from a verdicts file such as ``final_runs/FINAL_MANIFEST.json``.

What it reports
---------------
A confusion matrix of self-verdict against grader verdict, the precision of a
self-reported pass, the share of real failures the agent's own checks caught,
the false-positive rate by difficulty, and the false positives by name. Runs
with no grader verdict are counted and listed, never guessed.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .summary import find_workspace, read_json

#: Tools whose result is a verdict about the design.
VERIFY_TOOLS = frozenset({
    "run_simulation", "run_isolated_simulation", "cocotb_tool", "sby_tool",
})

#: Tools that change what a verification would see.
WRITE_TOOLS = frozenset({"write_file", "edit_file", "write_spec"})

#: Written files that matter to a verdict. Docs and notes do not.
SOURCE_SUFFIXES = (".v", ".sv", ".vh", ".svh", ".py", ".sby", ".x", ".mem", ".hex")

_PASS_STATUSES = frozenset({"passed", "test_passed", "pass"})
_FAIL_STATUSES = frozenset({
    "failed", "test_failed", "compile_failed", "sim_failed", "timeout", "fail", "error",
})


def verdict_of(tool: str, result: Optional[str], status: Optional[str]) -> Optional[str]:
    """``"pass"``, ``"fail"`` or None (the run says nothing about the design:
    a tool error, an inconclusive proof)."""
    if status == "error":
        return None
    text = (result or "").strip()
    if not text or text.startswith("Error:"):
        return None
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            word = str(data.get("simStatus") or data.get("status") or "").lower()
            if word in _PASS_STATUSES:
                return "pass"
            if word in _FAIL_STATUSES:
                # A cocotb "error" status is an infrastructure failure, not a
                # verdict; everything else in the fail set is the design.
                return None if (tool == "cocotb_tool" and word == "error") else "fail"
            return None
    head = text[:300].upper()
    if "DID NOT TERMINATE" in head:
        return "fail"  # a hang is a failure (cocotb, simulation)
    if "DID NOT FINISH" in head or "DID NOT COMPLETE" in head:
        return None  # an unfinished or errored proof says nothing either way
    if "FAILED" in head:
        return "fail"
    if "PASSED" in head:
        return "pass"
    return None


@dataclass
class SelfVerdict:
    verdict: str  # "green" | "red" | "stale-green" | "none"
    last_tool: Optional[str] = None
    checks_run: int = 0
    checks_failed: int = 0
    writes_after_last_check: List[str] = field(default_factory=list)


def _written_file(args: Any) -> Optional[str]:
    if not isinstance(args, dict):
        return None
    name = args.get("filename") or args.get("spec_filename") or args.get("path")
    return str(name) if name else None


def self_verdict_from_events(events: Iterable[Dict[str, Any]]) -> SelfVerdict:
    """The agent's own final verdict, from its event log, in order."""
    pending: Dict[str, Dict[str, Any]] = {}
    last_verdict: Optional[str] = None
    last_tool: Optional[str] = None
    checks_run = checks_failed = 0
    writes_after: List[str] = []

    for ev in events:
        kind = ev.get("event_type")
        tool = ev.get("tool") or ""
        if kind == "tool_call":
            pending[str(ev.get("tool_call_id") or "")] = ev.get("arguments") or {}
            continue
        if kind != "tool_result":
            continue
        args = pending.pop(str(ev.get("tool_call_id") or ""), None) or ev.get("arguments") or {}
        if tool in VERIFY_TOOLS:
            v = verdict_of(tool, ev.get("result"), ev.get("status"))
            if v is None:
                continue
            checks_run += 1
            checks_failed += v == "fail"
            last_verdict, last_tool = v, tool
            writes_after = []
        elif tool in WRITE_TOOLS and ev.get("status") != "error":
            name = _written_file(args)
            if name and name.lower().endswith(SOURCE_SUFFIXES) and last_verdict is not None:
                if name not in writes_after:
                    writes_after.append(name)

    if last_verdict is None:
        verdict = "none"
    elif last_verdict == "fail":
        verdict = "red"
    else:
        verdict = "stale-green" if writes_after else "green"
    return SelfVerdict(verdict, last_tool, checks_run, checks_failed, writes_after)


def read_events(path: Path) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


# --- one run -----------------------------------------------------------------

@dataclass
class RunRecord:
    problem: str
    run_dir: str
    difficulty: Optional[str]
    grader: Optional[str]  # "pass" | "fail" | None (no grader verdict)
    self: SelfVerdict

    @property
    def outcome(self) -> Optional[str]:
        """TP/FP/TN/FN from the agent's point of view: positive = it believed
        the design passes. Stale greens are positives — the agent claimed it."""
        if self.grader is None or self.self.verdict == "none":
            return None
        believed = self.self.verdict in ("green", "stale-green")
        if believed:
            return "true_pass" if self.grader == "pass" else "false_pass"
        return "caught_fail" if self.grader == "fail" else "false_alarm"


def _grader_from_summary(summary: Any) -> Optional[str]:
    if not isinstance(summary, dict):
        return None
    replay = summary.get("cvdp_replay")
    if isinstance(replay, dict) and "passed" in replay:
        return "pass" if replay.get("passed") else "fail"
    return None


def load_verdicts(path: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    """``{problem: {"verdict": "pass"|"fail", "difficulty": ...}}`` from a
    verdicts file — a list of objects with ``problem`` and ``verdict`` (the
    FINAL_MANIFEST.json shape) or a mapping of problem to verdict."""
    if path is None:
        return {}
    data = read_json(path)
    rows: List[Dict[str, Any]] = []
    if isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict)]
    elif isinstance(data, dict):
        rows = [{"problem": k, **(v if isinstance(v, dict) else {"verdict": v})} for k, v in data.items()]
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        problem = r.get("problem")
        word = str(r.get("verdict", "")).strip().lower()
        if not problem or word not in ("pass", "fail", "passed", "failed"):
            continue
        out[str(problem)] = {"verdict": "pass" if word.startswith("pass") else "fail",
                             "difficulty": r.get("difficulty")}
    return out


def record_for_run(run_dir: Path, verdicts: Dict[str, Dict[str, Any]],
                   workspace: Optional[Path] = None) -> RunRecord:
    config = read_json(run_dir / "run_config.json") or {}
    problem_cfg = config.get("problem") if isinstance(config.get("problem"), dict) else {}
    problem = str(problem_cfg.get("id") or run_dir.name)
    ws = workspace or find_workspace(run_dir)
    events = read_events(ws / "attempt_events.jsonl") if ws else []
    external = verdicts.get(problem, {})
    grader = _grader_from_summary(read_json(run_dir / "run_summary.json")) or external.get("verdict")
    difficulty = problem_cfg.get("difficulty") or external.get("difficulty")
    return RunRecord(problem, str(run_dir), difficulty, grader, self_verdict_from_events(events))


# --- the report --------------------------------------------------------------

def _rate(num: int, den: int) -> Optional[float]:
    return round(num / den, 3) if den else None


def calibrate(records: List[RunRecord]) -> Dict[str, Any]:
    counts = {"true_pass": 0, "false_pass": 0, "caught_fail": 0, "false_alarm": 0}
    by_diff: Dict[str, Dict[str, int]] = {}
    ungraded, unverified, stale = [], [], []
    for r in records:
        if r.grader is None:
            ungraded.append(r.problem)
        if r.self.verdict == "none":
            unverified.append(r.problem)
        if r.self.verdict == "stale-green":
            stale.append(r.problem)
        o = r.outcome
        if o is None:
            continue
        counts[o] += 1
        if o in ("true_pass", "false_pass"):
            d = by_diff.setdefault(str(r.difficulty or "unknown"), {"believed_pass": 0, "false_pass": 0})
            d["believed_pass"] += 1
            d["false_pass"] += o == "false_pass"

    believed = counts["true_pass"] + counts["false_pass"]
    real_fails = counts["false_pass"] + counts["caught_fail"]
    return {
        "runs": len(records),
        "scored": sum(counts.values()),
        "matrix": counts,
        "self_pass_precision": _rate(counts["true_pass"], believed),
        "failures_caught_by_own_checks": _rate(counts["caught_fail"], real_fails),
        "false_pass_rate_by_difficulty": {
            k: {**v, "rate": _rate(v["false_pass"], v["believed_pass"])}
            for k, v in sorted(by_diff.items())
        },
        "false_passes": sorted(r.problem for r in records if r.outcome == "false_pass"),
        "stale_greens": sorted(stale),
        "ungraded": sorted(ungraded),
        "unverified": sorted(unverified),
        "records": [
            {"problem": r.problem, "difficulty": r.difficulty, "grader": r.grader,
             "outcome": r.outcome, **{f"self_{k}": v for k, v in asdict(r.self).items()}}
            for r in records
        ],
    }


def _pct(x: Optional[float]) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def render_markdown(report: Dict[str, Any]) -> str:
    m = report["matrix"]
    lines = [
        "# Self-verification calibration",
        "",
        f"{report['runs']} runs, {report['scored']} scored (a grader verdict and at least "
        "one verification run of the agent's own).",
        "",
        "| | Grader PASS | Grader FAIL |",
        "|---|---|---|",
        f"| **Agent believed PASS** | {m['true_pass']} | **{m['false_pass']}** (false pass) |",
        f"| **Agent believed FAIL** | {m['false_alarm']} | {m['caught_fail']} |",
        "",
        f"- **Self-pass precision:** {_pct(report['self_pass_precision'])} "
        "(when the agent says it passes, how often it does)",
        f"- **Real failures caught by its own checks:** {_pct(report['failures_caught_by_own_checks'])}",
    ]
    if report["false_pass_rate_by_difficulty"]:
        lines += ["", "| Difficulty | Believed PASS | False PASS | Rate |", "|---|---|---|---|"]
        for k, v in report["false_pass_rate_by_difficulty"].items():
            lines.append(f"| {k} | {v['believed_pass']} | {v['false_pass']} | {_pct(v['rate'])} |")
    for title, key, why in (
        ("False passes", "false_passes", "believed green, grader failed"),
        ("Stale greens", "stale_greens", "a source file was written after the last verification"),
        ("Unverified", "unverified", "no verification run with a verdict"),
        ("Ungraded", "ungraded", "no grader verdict found; not scored"),
    ):
        if report[key]:
            lines += ["", f"**{title}** ({why}): " + ", ".join(report[key])]
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run_dirs", nargs="+", type=Path, help="bench-orchestrator run directories")
    ap.add_argument("--verdicts", type=Path, default=None,
                    help="grader verdicts file (e.g. final_runs/FINAL_MANIFEST.json)")
    ap.add_argument("--json", type=Path, default=None, help="also write the full report as JSON here")
    args = ap.parse_args(argv)

    verdicts = load_verdicts(args.verdicts)
    records = [record_for_run(d, verdicts) for d in args.run_dirs if d.is_dir()]
    report = calibrate(records)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(render_markdown(report), end="")
    return 0
