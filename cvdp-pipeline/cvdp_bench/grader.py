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
import os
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
# Signatures of a cocotb-1.x harness failing under cocotb 2.x. Only these trigger the compat-shim retry:
# a generic AttributeError (e.g. a missing DUT port) is a real failure and must not rewrite the harness.
COMPAT_RETRY_PATTERNS = (
    r"No module named 'cocotb\.runner'",
    r"cannot import name 'get_runner' from 'cocotb'",
    r"AttributeError: .*'(to_unsigned|to_signed)'",
    r"Clock.*period.*(even|period_high)",
)


def needs_compat_retry(out: str) -> bool:
    return any(re.search(p, out) for p in COMPAT_RETRY_PATTERNS)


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
    unpatched_verdict: str | None = None  # verdict of the first, unpatched run when a retry happened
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


class UnsupportedHarness(Exception):
    """The row's harness uses a compose layout this grader does not reproduce faithfully."""


def harness_services(row: Mapping) -> list[dict]:
    """Every service of the row's docker-compose.yml, in file order, as
    {name, command, working_dir, env_file}; one default service when there is no compose file.

    A multi-service harness (e.g. DES_0007: `sanity`, `des_enc`, `des_dec`, each with its own
    `env_file` naming a different TOPLEVEL) is graded by running EVERY service; the problem passes
    only if all of them pass. `env_file` is the compose path (`./src/.env_des_enc`), relative to the
    harness root; None means the default `src/.env` lookup.
    """
    import shlex
    import yaml
    compose = (row.get("harness") or {}).get("docker-compose.yml")
    if not compose:
        return [{"name": "default", "command": DEFAULT_COMMAND, "working_dir": None, "env_file": None}]
    try:
        doc = yaml.safe_load(compose) or {}
    except yaml.YAMLError as e:
        raise UnsupportedHarness(f"unparseable docker-compose.yml: {e}") from e
    services = doc.get("services") or {}
    if not services:
        raise UnsupportedHarness("docker-compose.yml has no services")
    out = []
    for name, svc in services.items():
        svc = svc or {}
        cmd = svc.get("command")
        if isinstance(cmd, list):
            cmd = shlex.join(str(c) for c in cmd)
        env_file = svc.get("env_file")
        if isinstance(env_file, list):
            if len(env_file) != 1:
                raise UnsupportedHarness(f"service {name!r}: {len(env_file)} env_files")
            env_file = env_file[0]
        if svc.get("depends_on") or svc.get("links"):
            raise UnsupportedHarness(f"service {name!r} depends on another service")
        out.append({"name": str(name), "command": (cmd or "").strip() or DEFAULT_COMMAND,
                    "working_dir": svc.get("working_dir"), "env_file": env_file})
    return out


def harness_command(row: Mapping) -> tuple[str, str | None]:
    """Return (shell command, working_dir) of the row's single compose service, or the default.

    Kept for single-service callers; a multi-service harness raises here; grade() runs each service.
    """
    services = harness_services(row)
    if len(services) != 1:
        raise UnsupportedHarness(f"expected exactly one compose service, found {sorted(s['name'] for s in services)}")
    return services[0]["command"], services[0]["working_dir"]


def sha256_text(s: str | bytes) -> str:
    b = s.encode("utf-8") if isinstance(s, str) else s
    return hashlib.sha256(b).hexdigest()


def _inside(p: Path, root: Path) -> bool:
    """True if `p` is not a symlink and resolves under `root` (agent workspaces are untrusted)."""
    try:
        return not p.is_symlink() and p.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _safe_rel(rel: str) -> str:
    parts = Path(rel).parts
    if Path(rel).is_absolute() or ".." in parts:
        raise ValueError(f"refusing to stage path outside the tree: {rel!r}")
    return rel


def solution_from_workspace(ws: Path, patch_targets: list[str]) -> tuple[dict[str, bytes], list[str]]:
    """Collect the agent's patch-target files from its workspace (flattened paths tolerated)."""
    files: dict[str, bytes] = {}
    missing: list[str] = []
    for rel in patch_targets:
        cands = [ws / rel, ws / Path(rel).name, ws / "rtl" / Path(rel).name]
        src = next((c for c in cands if _inside(c, ws) and c.is_file()), None)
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
                if _inside(f, ws) and f.is_file():
                    extras[f"{sub}/{f.relative_to(d).as_posix()}"] = f.read_bytes()
    return files | {f"__extra__/{k}": v for k, v in extras.items() if k not in files}, missing


def stage(row: Mapping, solution: Mapping[str, bytes | str] | None, dest: Path) -> dict:
    """Write /src and /code trees for one problem under `dest`. Returns a manifest of staged files."""
    if dest.exists():
        shutil.rmtree(dest)                          # fail loudly rather than grade on leftovers
    (dest / "code" / "rundir").mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {"src": {}, "code": {}}

    for rel, content in (row.get("harness") or {}).items():
        if not rel.startswith("src/"):
            continue                                 # docker-compose.yml etc. are runner config, not mounts
        p = dest / _safe_rel(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(content), encoding="utf-8", newline="\n")
        manifest["src"][rel] = {"sha256": sha256_text(str(content)), "origin": "harness"}

    def _put(rel: str, data: bytes | str, origin: str, overwrite: bool = True) -> None:
        p = dest / "code" / _safe_rel(rel)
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


def _counts(tests: list[dict], out: str) -> tuple[int, int, int, int]:
    if tests:
        return (sum(t["outcome"] == "passed" for t in tests), sum(t["outcome"] == "failed" for t in tests),
                sum(t["outcome"] == "error" for t in tests), sum(t["outcome"] == "skipped" for t in tests))
    p, f, e = _counts_from_text(out)
    return p, f, e, 0


def _verdict(proc, out: str, tests: list[dict]) -> str:
    if proc is None:
        return TIMEOUT
    passed, failed, errors, _ = _counts(tests, out)
    collection_error = re.search(r"errors? during collection|ERROR collecting", out) is not None
    if passed > 0 and failed == 0 and errors == 0 and proc.returncode == 0:
        return PASS
    if collection_error and passed + failed == 0:
        return ERROR                                 # harness never ran: environment / import problem
    if passed + failed + errors > 0:
        return FAIL
    return ERROR if proc.returncode not in (0, None) else NO_RESULT


def build_docker_cmd(dest: Path, row: Mapping, image: str, docker: str = "docker", network: str = "none",
                     extra_pytest: tuple[str, ...] = ("--junitxml=/code/rundir/junit.xml",),
                     service: dict | None = None) -> list[str]:
    src_root = dest / "src"
    if service is None:
        command, wd = harness_command(row)
        env_file = None
    else:
        command, wd, env_file = service["command"], service["working_dir"], service.get("env_file")
    if env_file:
        env_path = (dest / env_file).resolve()
        if not _inside(env_path, src_root.resolve()):
            raise UnsupportedHarness(f"env_file outside the harness src/: {env_file}")
        if not env_path.exists():
            raise UnsupportedHarness(f"env_file {env_file} is not in the harness")
    else:
        env_path = src_root / ".env"
        if not env_path.exists():                    # nested layouts: src/<test>/.env
            nested = sorted(src_root.rglob(".env"))
            env_path = nested[0] if nested else env_path
    env = parse_env(env_path.read_text(encoding="utf-8")) if env_path.exists() else {}
    cmd = [docker, "run", "--rm", "--network", network,
           "-v", f"{src_root.resolve()}:/src:ro",
           "-v", f"{(dest / 'code').resolve()}:/code",
           "-w", wd or "/code/rundir",
           "-e", "HOME=/code/rundir", "-e", "XDG_CACHE_HOME=/code/rundir/.cache"]
    if hasattr(os, "getuid"):                        # like the official runner: files stay owned by the caller
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [image, "sh", "-c", command + (" " + " ".join(extra_pytest) if command.lstrip().startswith("pytest") else "")]
    return cmd


def grade(row: Mapping, solution: Mapping[str, bytes | str] | None, image: str, work_dir: Path,
          log_dir: Path | None = None, timeout_s: int = 600, docker: str = "docker",
          compat_patcher: Callable[[Path], int] | None = None,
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
    try:
        services = harness_services(row)
        cmds = [build_docker_cmd(dest, row, image, docker, network, service=svc) for svc in services]
    except UnsupportedHarness as e:
        res.verdict, res.summary = ERROR, f"unsupported harness: {e}"
        return res
    multi = len(services) > 1

    def _run(cmd) -> tuple[subprocess.CompletedProcess | None, str, float]:
        t0 = time.monotonic()
        try:
            p = runner(cmd, capture_output=True, text=True, timeout=timeout_s)
            return p, (p.stdout or "") + (p.stderr or ""), time.monotonic() - t0
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            return None, out + f"\n[grader] TIMEOUT after {timeout_s}s\n", time.monotonic() - t0

    junit = dest / "code" / "rundir" / "junit.xml"
    outs, verdicts, junits, svc_tests, exit_codes, dur = [], [], {}, [], [], 0.0
    for svc, cmd in zip(services, cmds):
        junit.unlink(missing_ok=True)                # each service writes its own junit
        proc, out, d = _run(cmd)
        if proc is not None and compat_patcher and needs_compat_retry(out):
            # Legacy cocotb-1.x harness under cocotb 2.x: rewrite the staged copy and retry, but only if the
            # rewrite changed something. The unpatched verdict is kept in the result for audit.
            if compat_patcher(dest / "src"):
                res.patched = True
                if res.unpatched_verdict is None:
                    res.unpatched_verdict = _verdict(proc, out, _parse_junit(junit))
                junit.unlink(missing_ok=True)        # never let the first run's junit feed the retry
                first_out = out
                proc, out, d2 = _run(cmd)
                out = first_out + "\n\n===== [grader] retry with cocotb compat shims =====\n\n" + out
                d += d2
        dur += d
        tests = _parse_junit(junit)
        if multi:
            for t in tests:
                t["service"] = svc["name"]
            if junit.exists():
                junits[svc["name"]] = junit.read_bytes()
            out = f"===== [grader] service {svc['name']} =====\n{out}"
        elif junit.exists():
            junits[None] = junit.read_bytes()
        svc_tests.append(tests)
        outs.append(out)
        verdicts.append(_verdict(proc, out, tests))
        exit_codes.append(proc.returncode if proc is not None else None)
    out = "\n\n".join(outs)
    cmd = cmds if multi else cmds[0]

    res.duration_s = round(dur, 2)
    res.tests = [t for ts in svc_tests for t in ts]
    if multi:
        counts = [_counts(ts, o) for ts, o in zip(svc_tests, outs)]
        res.passed, res.failed, res.errors, res.skipped = (sum(c[i] for c in counts) for i in range(4))
        # Every service must pass. A FAIL anywhere is a FAIL; otherwise the first non-PASS reason stands.
        bad = [v for v in verdicts if v != PASS]
        res.verdict = PASS if not bad else (FAIL if FAIL in bad else bad[0])
        res.exit_code = next((c for c in exit_codes if c not in (0,)), 0)
        res.summary = "; ".join(f"{sv['name']}: {v}" for sv, v in zip(services, verdicts))[:160]
    else:
        res.passed, res.failed, res.errors, res.skipped = _counts(res.tests, out)
        res.exit_code = exit_codes[0]
        res.verdict = verdicts[0]
        for line in reversed(out.splitlines()):
            if re.search(r"\b(passed|failed|error)\b", line):
                res.summary = line.strip().strip("= ").strip()[:160]
                break

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "grade.log").write_text(out, encoding="utf-8")
        (log_dir / "docker_cmd.json").write_text(json.dumps(cmd, indent=2), encoding="utf-8")
        (log_dir / "staged_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
        for name, data in junits.items():
            (log_dir / ("junit.xml" if name is None else f"junit_{name}.xml")).write_bytes(data)
        res.log_dir = str(log_dir)
        (log_dir / "result.json").write_text(json.dumps(res.to_dict(), indent=2), encoding="utf-8")
    return res
