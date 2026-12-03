"""Grade one CVDP datapoint in a pinned simulation container, with full per-problem logs.

This is the single grading core used by the regression harness (`bench.py`) and by the legacy
`regrade_docker.py` CLI. It never invents a harness: the test runner, its `.env`, and the pytest command
all come from the dataset row's own `harness` (including its `docker-compose.yml` `command:`), exactly as
NVIDIA's runner would execute them. Only the image is substituted (the pinned one from `bench.lock.json`).

Staging mirrors the official runner:
    /src   <- harness `src/` files, read-only
    /code  <- the row's `context` files, then the solution's patch-target files overlaid

A "solution" is a mapping {relative_path: text} — from an agent workspace (real runs), the dataset's
golden `patch` (calibration: must PASS), or nothing (calibration: context only, should FAIL).
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Callable, Mapping

# Verdicts. Only PASS counts toward a score; everything else is a fail with a reason.
PASS, FAIL, NO_RESULT, TIMEOUT, ERROR = "PASS", "FAIL", "NO_RESULT", "TIMEOUT", "ERROR"
NO_HARNESS, NO_RUN, NO_WORKSPACE = "NO_HARNESS", "NO_RUN", "NO_WORKSPACE"

DEFAULT_COMMAND = "pytest -s --log-cli-level=INFO -o cache_dir=/rundir/harness/.cache /src/test_runner.py -v"
# Harness env keys forwarded into the container (the official compose uses env_file for all of them;
# we forward every key in the .env, this list is only the documented minimum).
LOAD_FAIL_MARKERS = ("No module named 'cocotb.runner'", "ModuleNotFoundError",
                     "errors during collection", "AttributeError")


@dataclass
class GradeResult:
    problem: str
    datapoint_id: str
    verdict: str
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    tests: list[dict] = field(default_factory=list)
    exit_code: int | None = None
    duration_s: float | None = None
    patched: bool = False                 # cocotb-1.x compat shims applied after a load failure
    missing_solution_files: list[str] = field(default_factory=list)
    summary: str = ""
    log_dir: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def short_id(datapoint_id: str) -> str:
    return re.sub(r"^cvdp_(agentic|nonagentic|copilot)_", "", datapoint_id)


def parse_env(env_text: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for raw in env_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
    return env


def harness_command(row: Mapping) -> tuple[str, str | None]:
    """Return (command, service_working_dir) from the row's docker-compose.yml, or the default.

    Parsed with a tiny line scanner instead of a YAML load: compose files in the dataset are simple, and
    this keeps the grader dependency-free. Only the first service's `command:` / `working_dir:` is used,
    which is what the official runner executes for single-service harnesses.
    """
    compose = (row.get("harness") or {}).get("docker-compose.yml") or ""
    cmd, wd = None, None
    for line in compose.splitlines():
        s = line.strip()
        if s.startswith("#"):
            continue
        m = re.match(r"command\s*:\s*(.+)$", s)
        if m and cmd is None:
            cmd = m.group(1).strip().strip('"').strip("'")
        m = re.match(r"working_dir\s*:\s*(.+)$", s)
        if m and wd is None:
            wd = m.group(1).strip().strip('"').strip("'")
    return (cmd or DEFAULT_COMMAND), wd


def sha256_text(s: str | bytes) -> str:
    b = s.encode("utf-8") if isinstance(s, str) else s
    return hashlib.sha256(b).hexdigest()


def solution_from_workspace(ws: Path, patch_targets: list[str]) -> tuple[dict[str, bytes], list[str]]:
    """Collect the agent's patch-target files from its workspace (flattened paths tolerated)."""
    files: dict[str, bytes] = {}
    missing: list[str] = []
    for rel in patch_targets:
        cands = [ws / rel, ws / Path(rel).name, ws / "rtl" / Path(rel).name]
        src = next((c for c in cands if c.is_file()), None)
        if src is None:
            missing.append(rel)
        else:
            files[rel] = src.read_bytes()
    # Harnesses sometimes compile sources outside context/patch; mirror the agent's rtl/ and verif/ as
    # a fallback, never overwriting a context or patch file (same rule as the July grader).
    extras: dict[str, bytes] = {}
    for sub in ("rtl", "verif"):
        d = ws / sub
        if d.is_dir():
            for f in d.rglob("*"):
                if f.is_file():
                    extras[f"{sub}/{f.relative_to(d).as_posix()}"] = f.read_bytes()
    return files | {f"__extra__/{k}": v for k, v in extras.items() if k not in files}, missing


def stage(row: Mapping, solution: Mapping[str, bytes | str] | None, dest: Path) -> dict:
    """Write /src and /code trees for one problem under `dest`. Returns a manifest of staged files."""
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    (dest / "code" / "rundir").mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {"src": {}, "code": {}}

    for rel, content in (row.get("harness") or {}).items():
        if not rel.startswith("src/"):
            continue                                 # docker-compose.yml etc. are runner config, not mounts
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(content), encoding="utf-8", newline="\n")
        manifest["src"][rel] = {"sha256": sha256_text(str(content)), "origin": "harness"}

    def _put(rel: str, data: bytes | str, origin: str, overwrite: bool = True) -> None:
        p = dest / "code" / rel
        if p.exists() and not overwrite:
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8", newline="\n")
        else:
            p.write_bytes(data)
        manifest["code"][rel] = {"sha256": sha256_text(data), "origin": origin}

    for rel, content in (row.get("context") or {}).items():
        _put(rel, str(content), "context")
    extras = {}
    for rel, data in (solution or {}).items():
        if rel.startswith("__extra__/"):
            extras[rel[len("__extra__/"):]] = data
        else:
            _put(rel, data, "solution")
    for rel, data in extras.items():
        _put(rel, data, "solution-extra", overwrite=False)
    return manifest


def _parse_junit(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return []
    out = []
    for tc in root.iter("testcase"):
        outcome = "passed"
        msg = ""
        for tag in ("failure", "error", "skipped"):
            el = tc.find(tag)
            if el is not None:
                outcome = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag]
                msg = (el.get("message") or "")[:300]
                break
        out.append({"name": f"{tc.get('classname', '')}::{tc.get('name', '')}".strip(":"),
                    "outcome": outcome, "time_s": float(tc.get("time") or 0), "message": msg})
    return out


def _counts_from_text(out: str) -> tuple[int, int, int]:
    # Only the final pytest summary line(s) — cocotb's own "N passed" banners would double count.
    tail = [l for l in out.splitlines() if re.match(r"^=+ .*(passed|failed|error).* =+$", l.strip())]
    text = tail[-1] if tail else ""
    g = lambda pat: sum(int(x) for x in re.findall(pat, text))  # noqa: E731
    return g(r"(\d+) passed"), g(r"(\d+) failed"), g(r"(\d+) errors?")


def build_docker_cmd(dest: Path, row: Mapping, image: str, docker: str = "docker", network: str = "none",
                     extra_pytest: tuple[str, ...] = ("--junitxml=/code/rundir/junit.xml",)) -> list[str]:
    src_root = dest / "src"
    env_path = src_root / ".env"
    if not env_path.exists():                        # nested layouts: src/<test>/.env
        nested = sorted(src_root.rglob(".env"))
        env_path = nested[0] if nested else env_path
    env = parse_env(env_path.read_text(encoding="utf-8")) if env_path.exists() else {}
    command, wd = harness_command(row)
    cmd = [docker, "run", "--rm", "--network", network,
           "-v", f"{src_root.resolve()}:/src:ro",
           "-v", f"{(dest / 'code').resolve()}:/code",
           "-w", wd or "/code/rundir",
           "-e", "HOME=/code/rundir", "-e", "XDG_CACHE_HOME=/code/rundir/.cache"]
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [image, "sh", "-c", command + (" " + " ".join(extra_pytest) if command.lstrip().startswith("pytest") else "")]
    return cmd


def grade(row: Mapping, solution: Mapping[str, bytes | str] | None, image: str, work_dir: Path,
          log_dir: Path | None = None, timeout_s: int = 600, docker: str = "docker",
          compat_patcher: Callable[[Path], None] | None = None,
          runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
          missing: list[str] | None = None, network: str = "none") -> GradeResult:
    """Stage + run the harness for one row. Writes logs into `log_dir` when given."""
    pid = row.get("id", "")
    res = GradeResult(problem=short_id(pid), datapoint_id=pid, verdict=NO_RESULT,
                      missing_solution_files=list(missing or []))
    if not any(k.startswith("src/") for k in (row.get("harness") or {})):
        res.verdict = NO_HARNESS
        return res
    dest = work_dir / res.problem
    manifest = stage(row, solution, dest)
    cmd = build_docker_cmd(dest, row, image, docker, network)

    def _run() -> tuple[subprocess.CompletedProcess | None, str, float]:
        t0 = time.monotonic()
        try:
            p = runner(cmd, capture_output=True, text=True, timeout=timeout_s)
            return p, (p.stdout or "") + (p.stderr or ""), time.monotonic() - t0
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            return None, out + f"\n[grader] TIMEOUT after {timeout_s}s\n", time.monotonic() - t0

    proc, out, dur = _run()
    if proc is not None and compat_patcher and any(m in out for m in LOAD_FAIL_MARKERS):
        # Legacy cocotb-1.x harness under cocotb 2.x: apply compat shims and retry (unpatched first).
        compat_patcher(dest / "src")
        res.patched = True
        first_out = out
        proc, out, dur2 = _run()
        out = first_out + "\n\n===== [grader] retry with cocotb compat shims =====\n\n" + out
        dur += dur2

    res.duration_s = round(dur, 2)
    junit = dest / "code" / "rundir" / "junit.xml"
    res.tests = _parse_junit(junit)
    if res.tests:
        res.passed = sum(t["outcome"] == "passed" for t in res.tests)
        res.failed = sum(t["outcome"] == "failed" for t in res.tests)
        res.errors = sum(t["outcome"] == "error" for t in res.tests)
        res.skipped = sum(t["outcome"] == "skipped" for t in res.tests)
    else:
        res.passed, res.failed, res.errors = _counts_from_text(out)
    if proc is None:
        res.verdict = TIMEOUT
    else:
        res.exit_code = proc.returncode
        collection_error = re.search(r"errors? during collection|ERROR collecting", out) is not None
        if res.passed > 0 and res.failed == 0 and res.errors == 0 and proc.returncode == 0:
            res.verdict = PASS
        elif collection_error and res.passed + res.failed == 0:
            res.verdict = ERROR                     # harness never ran: environment / import problem
        elif res.passed + res.failed + res.errors > 0 or proc.returncode not in (0, None):
            res.verdict = FAIL if (res.passed + res.failed + res.errors) > 0 else ERROR
        else:
            res.verdict = NO_RESULT
    for line in reversed(out.splitlines()):
        if re.search(r"\b(passed|failed|error)\b", line):
            res.summary = line.strip().strip("= ").strip()[:160]
            break

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "grade.log").write_text(out, encoding="utf-8")
        (log_dir / "docker_cmd.json").write_text(json.dumps(cmd, indent=2), encoding="utf-8")
        (log_dir / "staged_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
        if junit.exists():
            shutil.copy2(junit, log_dir / "junit.xml")
        res.log_dir = str(log_dir)
        (log_dir / "result.json").write_text(json.dumps(res.to_dict(), indent=2), encoding="utf-8")
    return res
