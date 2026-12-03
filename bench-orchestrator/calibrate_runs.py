#!/usr/bin/env python3
"""CLI shim: self-verdict vs grader-verdict calibration over benchmark runs.

    python bench-orchestrator/calibrate_runs.py bench-orchestrator/runs/cvdp-* \
        --verdicts bench-orchestrator/final_runs/FINAL_MANIFEST.json --json calib.json
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from bench_orchestrator.calibration import main


if __name__ == "__main__":
    raise SystemExit(main())
