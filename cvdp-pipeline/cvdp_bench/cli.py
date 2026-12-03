"""`bench.py` — the one-command, reproducible CVDP regression harness.

    doctor     check Docker, the pinned image + toolchain, dataset hash, repo state against bench.lock.json
    calibrate  grade the dataset's own reference solutions (must PASS) and context-only trees (must FAIL);
               any problem that does not behave is a grader bug or a benchmark defect, and is reported
    grade      grade existing agent runs: container verdict + leak gate -> results.json / results.md
    run        generate a config, drive the agent through bench-orchestrator, then `grade` exactly those runs
    compare    diff two results.json (fixed / regressed / McNemar p); non-zero exit on regressions
    baseline   convert bench-orchestrator/final_runs/FINAL_MANIFEST.json into a results.json baseline
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import compare as cmp
from . import dataset as ds
from . import env as envmod
from . import grader, leakgate, report

PIPELINE = envmod.PIPELINE_DIR
REPO = envmod.REPO_ROOT
DEFAULT_RUNS = REPO / "bench-orchestrator" / "runs"
DEFAULT_OUT = REPO / "bench-orchestrator" / "runs" / "bench"
sys.path.insert(0, str(REPO / "bench-orchestrator" / "src"))
sys.path.insert(0, str(PIPELINE))


def _compat_patcher():  # returns the number of harness files it rewrote
    from _cocotb_compat import apply_cocotb_compat_patches
    return apply_cocotb_compat_patches


def _docker() -> str:
    return os.environ.get("CVDP_DOCKER", "docker")


def _out_dir(args, kind: str) -> Path:
    if args.out:
        return Path(args.out)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return DEFAULT_OUT / f"{kind}_{args.name}_{stamp}"


def _provenance(args, lock, pname, prof, dataset_path: Path | None, probe: bool = True) -> dict:
    e = envmod.environment(prof["image"], _docker(), probe=probe)
    prov = {
        "git": e["git"], "host": e["host"], "profile": pname, "image": prof["image"],
        "image_id": e["image_id"], "image_id_pinned": prof.get("image_id"),
        "toolchain": {k: v for k, v in (e.get("toolchain") or {}).items() if k != "raw"},
        "grader": "cvdp-pipeline/cvdp_bench/grader.py",
        "leak_detector": "cvdp-pipeline/leak_detector.py",
        "timeout_s": args.timeout, "network": lock["grading"]["network"],
        "lock_upstream_commit": lock["upstream"]["commit"],
        "command_line": " ".join(shlex.quote(a) for a in sys.argv),
    }
    if dataset_path is not None and dataset_path.exists():
        prov["dataset"] = envmod.dataset_check(lock, dataset_path)
    return prov


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--profile", default=None, help="Image profile from bench.lock.json (default: lock default).")
    p.add_argument("--image", default=None, help="Override the image (recorded in provenance; breaks the pin).")
    p.add_argument("--timeout", type=int, default=None, help="Per-problem grading timeout in seconds.")
    p.add_argument("--jobs", type=int, default=2, help="Problems graded in parallel.")
    p.add_argument("--out", default="", help="Output directory (default bench-orchestrator/runs/bench/<kind>_<name>_<time>).")
    p.add_argument("--name", default="cvdp", help="Name for this run (used in output paths and reports).")


def _resolve(args):
    lock = envmod.load_lock()
    pname, prof = envmod.profile(lock, args.profile)
    prof = dict(prof)
    if args.image:
        prof["image"], prof["image_id"], prof["toolchain"] = args.image, None, {}
        pname = f"{pname}+image-override"
    if args.timeout is None:
        args.timeout = lock["grading"]["timeout_s"]
    return lock, pname, prof


# ---------------------------------------------------------------- doctor
def cmd_doctor(args) -> int:
    lock = envmod.load_lock()
    report_, problems = envmod.doctor(lock, args.profile, Path(args.dataset) if args.dataset else None, _docker())
    print(json.dumps(report_, indent=2))
    hard = [p for p in problems if not p.startswith("WARN")]
    for p in problems:
        print(("  ! " if p in hard else "  ~ ") + p)
    print("doctor: OK" if not hard else f"doctor: {len(hard)} problem(s)")
    return 1 if hard else 0


# ---------------------------------------------------------------- calibrate
def classify(golden: dict, empty: dict) -> tuple[str, str]:
    g, e = golden["verdict"], empty["verdict"]
    if g == grader.PASS and e != grader.PASS:
        return "OK", ""
    if g != grader.PASS and e == grader.PASS:
        return "INVERTED", "reference solution fails but the untouched context passes"
    if g in (grader.ERROR, grader.TIMEOUT, grader.NO_HARNESS) and e in (grader.ERROR, grader.TIMEOUT, grader.NO_HARNESS):
        return "GRADER_ERROR", f"harness never ran for either tree ({g}/{e}): check the image, not the benchmark"
    if g != grader.PASS:
        return "GOLDEN_FAIL", f"reference solution graded {g} ({golden.get('summary') or 'no summary'})"
    return "EMPTY_PASS", "context-only tree passes: the harness does not exercise the patch targets"


def cmd_calibrate(args) -> int:
    lock, pname, prof = _resolve(args)
    dpath = Path(args.dataset)
    rows = ds.select(ds.load(dpath), _ids(args.ids), args.category or None, args.max_problems)
    if not rows:
        raise SystemExit("no problems selected")
    if not ds.has_solutions(rows):
        raise SystemExit(f"{dpath.name} carries no reference solutions (empty `patch`); calibrate needs a "
                         "*_with_solutions file or a dataset whose patch fields are populated")
    out = _out_dir(args, "calibration")
    work = Path(tempfile.mkdtemp(prefix="cvdp_cal_"))
    patcher = _compat_patcher()

    def one(row):
        golden = ds.reference_solution(row)
        res = {}
        for mode, sol in (("golden", golden), ("empty", {})):
            r = grader.grade(row, sol, prof["image"], work / mode, log_dir=out / "problems" / grader.short_id(row["id"]) / mode,
                             timeout_s=args.timeout, docker=_docker(), compat_patcher=patcher,
                             network=lock["grading"]["network"])
            d = r.to_dict()
            d["log_dir"] = os.path.relpath(d["log_dir"], out) if d.get("log_dir") else None
            res[mode] = d
        cal, detail = classify(res["golden"], res["empty"])
        print(f"  {grader.short_id(row['id']):<40} golden={res['golden']['verdict']:<9} empty={res['empty']['verdict']:<9} {cal}", flush=True)
        return {"problem": grader.short_id(row["id"]), "datapoint_id": row["id"],
                "difficulty": ds.difficulty(row), "cid": ds.cid(row),
                "golden": res["golden"], "empty": res["empty"], "calibration": cal, "detail": detail}

    try:
        with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as ex:
            problems = list(ex.map(one, rows))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    defects = [p for p in problems if p["calibration"] not in ("OK", "GRADER_ERROR")]
    env_errors = [p for p in problems if p["calibration"] == "GRADER_ERROR"]
    doc = {
        "schema": report.RESULTS_SCHEMA, "kind": "calibration", "name": args.name, "created_at": report.now_iso(),
        "provenance": _provenance(args, lock, pname, prof, dpath),
        "summary": {"total": len(problems), "counted_pass": sum(p["golden"]["verdict"] == "PASS" for p in problems),
                    "pass_rate": None, "raw_pass": None, "leak_excluded": 0, "verdicts": {}, "leak_status": {},
                    "by_difficulty": {}, "by_cid": {}},
        "calibration": {"ok": len(problems) - len(defects) - len(env_errors), "total": len(problems),
                        "grader_errors": [p["problem"] for p in env_errors],
                        "defects": [{"problem": d["problem"], "calibration": d["calibration"], "detail": d["detail"]} for d in defects]},
        "problems": problems,
    }
    jp, mp = report.write(out, doc)
    print(f"calibration: {doc['calibration']['ok']}/{len(problems)} OK -> {jp}\n                         {mp}")
    if env_errors:
        print(f"calibration: {len(env_errors)} problem(s) never ran in {prof['image']} - the image is broken or wrong, "
              "so no score from it is meaningful")
        return 3
    return 0 if not defects else 2


# ---------------------------------------------------------------- grade
def _ids(s: str | None) -> list[str] | None:
    return [x.strip() for x in (s or "").split(",") if x.strip()] or None


def _run_config(run_dir: Path) -> dict:
    try:
        return json.loads((run_dir / "run_config.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def index_runs(runs_root: Path) -> dict[str, list[Path]]:
    """datapoint_id -> run dirs (newest first)."""
    idx: dict[str, list[Path]] = {}
    for d in runs_root.glob("cvdp-*"):
        if not d.is_dir():
            continue
        did = ((_run_config(d).get("problem") or {}).get("datapoint_id") or "")
        if did:
            idx.setdefault(did, []).append(d)
    for v in idx.values():
        v.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return idx


def grade_runs(args, lock, pname, prof, rows: list[dict], run_for: dict[str, Path | None], out: Path,
               agent_meta: dict) -> dict:
    from bench_orchestrator.summary import find_workspace
    work = Path(tempfile.mkdtemp(prefix="cvdp_grade_"))
    patcher = _compat_patcher()

    def one(row):
        sid = grader.short_id(row["id"])
        base = {"problem": sid, "datapoint_id": row["id"], "difficulty": ds.difficulty(row), "cid": ds.cid(row)}
        run = run_for.get(row["id"])
        if run is None:
            return base | {"verdict": grader.NO_RUN, "leak_status": leakgate.UNKNOWN, "leak_reasons": [],
                           "counted": False, "run_dir": None}
        ws = find_workspace(run)
        if ws is None:
            r = {"verdict": grader.NO_WORKSPACE}
        else:
            sol, missing = grader.solution_from_workspace(Path(ws), sorted(row["patch"].keys()))
            r = grader.grade(row, sol, prof["image"], work, log_dir=out / "problems" / sid, timeout_s=args.timeout,
                             docker=_docker(), compat_patcher=patcher, missing=missing,
                             network=lock["grading"]["network"]).to_dict()
            r["log_dir"] = os.path.relpath(r["log_dir"], out) if r.get("log_dir") else None
        lg = leakgate.gate(run)
        entry = base | r | {"leak_status": lg["status"], "leak_reasons": lg["reasons"], "run_dir": str(run)}
        entry["counted"] = leakgate.counted(entry["verdict"], entry["leak_status"], strict=not args.allow_unknown_leak)
        if args.write_back and ws is not None:
            _write_back(run, entry, prof["image"])
        print(f"  {sid:<40} {entry['verdict']:<12} leak={entry['leak_status']:<8} {'COUNTED' if entry['counted'] else ''}", flush=True)
        return entry

    try:
        with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as ex:
            problems = list(ex.map(one, rows))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    dpath = Path(args.dataset)
    doc = {
        "schema": report.RESULTS_SCHEMA, "kind": "agent", "name": args.name, "created_at": report.now_iso(),
        "provenance": _provenance(args, lock, pname, prof, dpath) | agent_meta,
        "summary": report.summarize(problems),
        "problems": problems,
    }
    return doc


def _write_back(run: Path, entry: dict, image: str) -> None:
    """Fold the verdict into the run (same files regrade_docker --write produces) for the dashboard."""
    passed = entry["verdict"] == "PASS"
    rec = {"grader": "docker:" + image, "passed": passed, "verdict": entry["verdict"],
           "passed_count": entry.get("passed", 0), "failed_count": entry.get("failed", 0) + entry.get("errors", 0),
           "patched": entry.get("patched", False), "leak_status": entry["leak_status"]}
    (run / "raw").mkdir(exist_ok=True)
    (run / "raw" / "cvdp_docker_result.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    sp = run / "run_summary.json"
    try:
        rs = json.loads(sp.read_text(encoding="utf-8"))
    except Exception:
        return
    rs["cvdp_replay"] = {"passed": passed, "result_path": str(run / "raw" / "cvdp_docker_result.json"),
                         "grader": rec["grader"], "passed_count": rec["passed_count"], "failed_count": rec["failed_count"]}
    rs["status"] = "passed" if passed else ("failed" if entry["verdict"] == "FAIL" else "no_result")
    sp.write_text(json.dumps(rs, indent=2, sort_keys=True), encoding="utf-8")


def cmd_grade(args) -> int:
    lock, pname, prof = _resolve(args)
    rows = ds.select(ds.load(Path(args.dataset)), _ids(args.ids), args.category or None, args.max_problems)
    if not rows:
        raise SystemExit("no problems selected")
    if args.run_dir:
        runs = [Path(r) for r in args.run_dir]
        by_id: dict[str, Path] = {}
        for r in runs:
            did = (_run_config(r).get("problem") or {}).get("datapoint_id")
            if did in by_id:
                raise SystemExit(f"two --run-dir values for {did}: {by_id[did]} and {r}")
            by_id[did] = r
        if not args.denominator_all:
            kept = [r for r in rows if r["id"] in by_id]
            if len(kept) < len(rows):
                print(f"[bench] WARNING: scoring {len(kept)} of {len(rows)} selected problems (only those with a "
                      "--run-dir); the pass rate is over that subset. Use --denominator-all to count the rest "
                      "as NO_RUN.", file=sys.stderr)
            rows = kept
        run_for = {r["id"]: by_id.get(r["id"]) for r in rows}
    else:
        idx = index_runs(Path(args.runs_root))
        run_for = {r["id"]: (idx.get(r["id"]) or [None])[0] for r in rows}
    out = _out_dir(args, "grade")
    doc = grade_runs(args, lock, pname, prof, rows, run_for, out, {"agent": args.agent, "model": args.model, "flow": args.flow})
    return _finish(args, doc, out)


def _finish(args, doc, out) -> int:
    jp, mp = report.write(out, doc)
    s = doc["summary"]
    print(f"\n{s['counted_pass']}/{s['total']} leak-gated PASS (raw {s['raw_pass']}, leak-excluded {s['leak_excluded']})")
    print(f"results: {jp}\n         {mp}")
    if args.baseline:
        c = cmp.compare(cmp.load(Path(args.baseline)), doc)
        (out / "compare.md").write_text(cmp.to_markdown(c), encoding="utf-8")
        (out / "compare.json").write_text(json.dumps(c, indent=2), encoding="utf-8")
        print(cmp.to_markdown(c))
    return 0


# ---------------------------------------------------------------- run
def cmd_run(args) -> int:
    import generate_cvdp_config as gen
    lock, pname, prof = _resolve(args)
    dpath = Path(args.dataset)
    report_, problems = envmod.doctor(lock, args.profile, dpath, _docker(), prof=prof)
    hard = [p for p in problems if not p.startswith("WARN")]
    if hard and not args.force:
        print("\n".join("  ! " + p for p in hard))
        raise SystemExit("doctor failed; fix the environment or pass --force (results will record the drift)")
    rows = ds.select(ds.load(dpath), _ids(args.ids), args.category or None, args.max_problems)
    if not rows:
        raise SystemExit("no problems selected")
    if any(r.get("patch_format") != "diff" for r in rows):
        # The orchestrator's cvdp_agentic_jsonl handler only redacts the top-level `patch` field; a
        # non-agentic row keeps its reference RTL in output.context, which the agent would see.
        raise SystemExit("run supports agentic CVDP datasets only: non-agentic rows carry the reference "
                         "solution in output.context, which the orchestrator does not redact")
    sel = gen.select_rows(gen.load_rows(dpath), [r["id"] for r in rows], None, 0)   # full ids, same order
    cfg = gen.build_config(rows=sel, name=args.name, dataset_yaml=gen.dataset_path_for_yaml(dpath), agent=args.agent,
                           model=args.model, flow=args.flow, mcp_server="rtl-codex", timeout=args.agent_timeout,
                           project_name=f"bench_{args.name}", project_enabled=False)
    out = _out_dir(args, "run")
    out.mkdir(parents=True, exist_ok=True)
    cfg_path = out / "config.yaml"
    cfg_path.write_text(gen.dump_yaml(cfg), encoding="utf-8", newline="\n")
    runs_root = Path(args.runs_root)
    before = {p.name for p in runs_root.glob("cvdp-*")}
    cmd = [sys.executable, str(REPO / "bench-orchestrator" / "run_benchmark.py"), "--config", str(cfg_path),
           "--runs-root", str(runs_root), "--agent", args.agent, "--model", args.model]
    print("[bench] " + " ".join(shlex.quote(c) for c in cmd), flush=True)
    rc = subprocess.run(cmd, cwd=REPO).returncode
    if rc != 0:
        print(f"[bench] orchestrator exited {rc}; grading whatever runs were produced", flush=True)
    new_runs = [runs_root / n for n in {p.name for p in runs_root.glob("cvdp-*")} - before]
    by_id = {((_run_config(r).get("problem") or {}).get("datapoint_id")): r for r in new_runs}
    run_for = {r["id"]: by_id.get(r["id"]) for r in rows}
    doc = grade_runs(args, lock, pname, prof, rows, run_for, out,
                     {"agent": args.agent, "model": args.model, "flow": args.flow, "orchestrator_exit": rc})
    return _finish(args, doc, out)


# ---------------------------------------------------------------- compare / baseline
def cmd_compare(args) -> int:
    c = cmp.compare(cmp.load(Path(args.base)), cmp.load(Path(args.new)))
    md = cmp.to_markdown(c)
    print(md)
    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
    return 1 if len(c["regressed"]) > args.max_regressions else 0


def cmd_baseline(args) -> int:
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    problems = []
    for m in manifest:
        problems.append({
            "problem": m["problem"], "datapoint_id": f"cvdp_agentic_{m['problem']}",
            "difficulty": m.get("difficulty"), "cid": m.get("cid"), "verdict": m["verdict"],
            "leak_status": m.get("leak_status", leakgate.UNKNOWN), "leak_reasons": [],
            "counted": m["verdict"] == "PASS" and m.get("leak_status") == "CLEAN",
            "run_dir": m.get("source_run_dir"), "cost_usd": m.get("cost_usd"), "turns": m.get("turns"),
        })
    doc = {
        "schema": report.RESULTS_SCHEMA, "kind": "agent", "name": args.name, "created_at": report.now_iso(),
        "provenance": {
            "source": str(Path(args.manifest).as_posix()), "profile": "osvb-2026-07",
            "image": envmod.load_lock()["profiles"]["osvb-2026-07"]["image"],
            "dataset": {"file": "cvdp_v1.0.2_agentic_code_generation_no_commercial.jsonl", "sha256": None, "lock_status": "unpinned"},
            "agent": "claude", "model": "claude-sonnet-5", "flow": "auto",
            "grader": "cvdp-pipeline/regrade_docker.py", "graded_on": "2026-07-03",
            "note": "Imported from FINAL_MANIFEST.json; verdicts were not re-graded by this harness.",
        },
        "summary": report.summarize(problems),
        "problems": problems,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    out.with_suffix(".md").write_text(report.to_markdown(doc), encoding="utf-8")
    print(f"baseline {doc['summary']['counted_pass']}/{doc['summary']['total']} -> {out}")
    return 0


# ---------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("doctor", help="Check the environment against bench.lock.json.")
    p.add_argument("--profile", default=None)
    p.add_argument("--dataset", default="")
    p.set_defaults(fn=cmd_doctor)

    def selection(p):
        p.add_argument("--dataset", required=True, help="CVDP dataset JSONL.")
        p.add_argument("--ids", default="", help="Comma-separated datapoint ids or short ids.")
        p.add_argument("--category", default="", help="e.g. cid003 or hard.")
        p.add_argument("--max-problems", type=int, default=0)

    p = sub.add_parser("calibrate", help="Golden must PASS, context-only must FAIL, for every problem.")
    selection(p); _common(p)
    p.set_defaults(fn=cmd_calibrate)

    def agent_args(p):
        p.add_argument("--agent", default="claude")
        p.add_argument("--model", default="claude-sonnet-5")
        p.add_argument("--flow", default="auto")
        p.add_argument("--runs-root", default=str(DEFAULT_RUNS))
        p.add_argument("--baseline", default="", help="results.json to compare against (writes compare.md).")
        p.add_argument("--write-back", action="store_true", help="Fold verdicts into each run's run_summary.json.")
        p.add_argument("--allow-unknown-leak", action="store_true",
                       help="Count PASSes with no transcript (default: not counted, they cannot be shown leak-free).")

    p = sub.add_parser("grade", help="Grade existing agent runs + leak gate.")
    selection(p); _common(p); agent_args(p)
    p.add_argument("--run-dir", action="append", default=[], help="Specific run dir(s); repeatable.")
    p.add_argument("--denominator-all", action="store_true",
                   help="With --run-dir, count selected problems that have no run as NO_RUN.")
    p.set_defaults(fn=cmd_grade)

    p = sub.add_parser("run", help="Generate config, run the agent, grade those runs.")
    selection(p); _common(p); agent_args(p)
    p.add_argument("--agent-timeout", type=int, default=5400, help="Per-problem agent timeout (s).")
    p.add_argument("--force", action="store_true", help="Run even if doctor reports problems.")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("compare", help="Diff two results.json.")
    p.add_argument("base"); p.add_argument("new")
    p.add_argument("--out", default="")
    p.add_argument("--max-regressions", type=int, default=0, help="Exit 1 if more problems regress than this.")
    p.set_defaults(fn=cmd_compare)

    p = sub.add_parser("baseline", help="Import FINAL_MANIFEST.json as a results.json baseline.")
    p.add_argument("--manifest", default=str(REPO / "bench-orchestrator" / "final_runs" / "FINAL_MANIFEST.json"))
    p.add_argument("--name", default="sonnet5_lean_2026-07-03")
    p.add_argument("--out", default=str(PIPELINE / "bench" / "baselines" / "sonnet5_lean_2026-07-03.json"))
    p.set_defaults(fn=cmd_baseline)

    args = ap.parse_args(argv)
    return args.fn(args)
