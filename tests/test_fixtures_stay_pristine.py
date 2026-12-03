"""Tests never write into tracked fixtures.

Three tests ran synthesis/retry jobs directly inside tests/fixtures/, so every
run of the fast lane left the checkout dirty (index.json, run_meta.json
rewritten; one fixture's design swapped for another's), and the two tests that
shared manager_runtime_workspace depended on each other's leftovers. They now
work on private copies under tmp_path.

This guard runs the three formerly-offending modules in a subprocess and fails
if any file under tests/fixtures/ changed, appeared, or disappeared.
"""
import hashlib
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
MODULES = [
    "tests/test_retry_pd_tool.py",
    "tests/test_stage_metadata_runtime.py",
    "tests/test_stage_status_tool.py",
]


def _snapshot() -> dict:
    out = {}
    for dirpath, _dirs, files in os.walk(FIXTURES):
        for name in files:
            path = os.path.join(dirpath, name)
            with open(path, "rb") as f:
                out[os.path.relpath(path, FIXTURES)] = hashlib.sha256(f.read()).hexdigest()
    return out


def test_job_tests_leave_fixtures_untouched():
    before = _snapshot()
    env = dict(os.environ, PYTHONPATH=ROOT)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *MODULES],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    after = _snapshot()
    changed = sorted(k for k in before.keys() & after.keys() if before[k] != after[k])
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    assert not (changed or added or removed), {"changed": changed, "added": added, "removed": removed}
