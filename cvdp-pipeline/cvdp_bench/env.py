"""Pins and environment checks: what a CVDP number depends on, and whether this machine matches."""
from __future__ import annotations

import json
import platform
import re
import subprocess
import sys
from pathlib import Path

from .dataset import sha256_file

PIPELINE_DIR = Path(__file__).resolve().parent.parent          # cvdp-pipeline/
REPO_ROOT = PIPELINE_DIR.parent
LOCK_PATH = PIPELINE_DIR / "bench" / "bench.lock.json"

PROBE = (
    "set +e; "
    "echo \"iverilog=$(iverilog -V 2>&1 | head -1)\"; "
    "echo \"yosys=$(yosys -V 2>&1 | head -1)\"; "
    "echo \"verilator=$(verilator --version 2>&1 | head -1)\"; "
    "echo \"python=$(python3 --version 2>&1)\"; "
    "python3 - <<'EOF'\n"
    "import importlib.metadata as m\n"
    "for p in ('cocotb','pytest','cocotb-bus','cocotbext-axi'):\n"
    "    try: print(p + '=' + m.version(p))\n"
    "    except Exception as e: print(p + '=MISSING')\n"
    "EOF"
)
VERSION_RE = {
    "iverilog": r"version\s+(\d+\.\d+)",
    "yosys": r"Yosys\s+(\d+\.\d+)",
    "verilator": r"Verilator\s+(\d+\.\d+)",
}


def load_lock(path: Path = LOCK_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def profile(lock: dict, name: str | None) -> tuple[str, dict]:
    name = name or lock["default_profile"]
    if name not in lock["profiles"]:
        raise SystemExit(f"unknown image profile {name!r}; have {sorted(lock['profiles'])}")
    return name, lock["profiles"][name]


def git_state() -> dict:
    def _git(*a):
        try:
            return subprocess.run(["git", *a], cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()
        except Exception:
            return ""
    return {"commit": _git("rev-parse", "HEAD") or None,
            "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
            "branch": _git("rev-parse", "--abbrev-ref", "HEAD") or None}


def image_id(image: str, docker: str = "docker") -> str | None:
    try:
        p = subprocess.run([docker, "image", "inspect", image, "--format", "{{.Id}}"],
                           capture_output=True, text=True, timeout=60)
        return p.stdout.strip() or None if p.returncode == 0 else None
    except Exception:
        return None


def probe_toolchain(image: str, docker: str = "docker") -> dict:
    try:
        p = subprocess.run([docker, "run", "--rm", "--network", "none", image, "sh", "-c", PROBE],
                           capture_output=True, text=True, timeout=180)
    except Exception as e:
        return {"error": str(e)}
    raw = dict(l.split("=", 1) for l in p.stdout.splitlines() if "=" in l)
    out = {"raw": raw}
    for tool, pat in VERSION_RE.items():
        m = re.search(pat, raw.get(tool, ""))
        out[tool] = m.group(1) if m else None
    for pkg in ("cocotb", "pytest"):
        out[pkg] = raw.get(pkg)
    return out


def check_toolchain(expected: dict, got: dict) -> list[str]:
    probs = []
    for k, want in expected.items():
        have = got.get(k)
        if have is None or not str(have).startswith(str(want)):
            probs.append(f"{k}: expected {want}, image has {have}")
    return probs


def dataset_check(lock: dict, dataset: Path) -> dict:
    sha = sha256_file(dataset)
    entry = lock.get("datasets", {}).get(dataset.name)
    status = "unpinned"
    if entry and entry.get("sha256"):
        status = "match" if entry["sha256"] == sha else "MISMATCH"
    return {"file": dataset.name, "sha256": sha, "lock_status": status}


def environment(image: str, docker: str = "docker", probe: bool = True) -> dict:
    env = {
        "host": {"platform": platform.platform(), "python": sys.version.split()[0]},
        "git": git_state(),
        "image": image,
        "image_id": image_id(image, docker),
    }
    if probe and env["image_id"]:
        env["toolchain"] = probe_toolchain(image, docker)
    return env


def doctor(lock: dict, profile_name: str | None, dataset: Path | None, docker: str = "docker",
           prof: dict | None = None) -> tuple[dict, list[str]]:
    """Return (environment report, list of problems). Empty list = reproducible setup.

    `prof` overrides the lock's profile (e.g. after --image), so doctor checks the image that will grade.
    """
    problems: list[str] = []
    pname, locked = profile(lock, profile_name)
    prof = prof or locked
    try:
        dv = subprocess.run([docker, "version", "--format", "{{.Server.Version}}"],
                            capture_output=True, text=True, timeout=30)
        docker_ok = dv.returncode == 0
    except Exception:
        docker_ok = False
    if not docker_ok:
        problems.append("docker daemon not reachable (grading needs Docker)")
        return {"profile": pname, "docker": False}, problems
    env = environment(prof["image"], docker)
    env["profile"] = pname
    if not env["image_id"]:
        hint = f"run {prof['build']}/build.sh" if prof.get("build") else f"docker pull {prof['image']}"
        problems.append(f"image {prof['image']} not present ({hint})")
    elif prof.get("image_id") and prof["image_id"] != env["image_id"]:
        problems.append(f"image id {env['image_id']} != pinned {prof['image_id']}")
    if env.get("toolchain") and prof.get("toolchain"):
        problems += check_toolchain(prof["toolchain"], env["toolchain"])
    if dataset is not None:
        if not dataset.exists():
            problems.append(f"dataset not found: {dataset}")
        else:
            env["dataset"] = dataset_check(lock, dataset)
            if env["dataset"]["lock_status"] == "MISMATCH":
                problems.append(f"dataset sha256 mismatch for {dataset.name}")
    if env["git"]["dirty"]:
        problems.append("WARN: repo has uncommitted changes to tracked files (results will be stamped dirty)")
    return env, problems
