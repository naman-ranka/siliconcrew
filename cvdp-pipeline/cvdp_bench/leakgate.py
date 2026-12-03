"""Leak gate: a PASS only counts if the agent's transcript shows it never read hidden material.

Wraps `cvdp-pipeline/leak_detector.py` (the detector the July 60/92 was gated with) so the harness and
the standalone audit use identical rules.
"""
from __future__ import annotations

import sys
from pathlib import Path

_PIPELINE = Path(__file__).resolve().parent.parent
if str(_PIPELINE) not in sys.path:
    sys.path.insert(0, str(_PIPELINE))
import leak_detector  # noqa: E402

CLEAN, LEAK, UNKNOWN, NOT_APPLICABLE = "CLEAN", "LEAK", "UNKNOWN", "N/A"


def gate(run_dir: Path | None) -> dict:
    """{'status': CLEAN|LEAK|UNKNOWN|N/A, 'reasons': [...]}. UNKNOWN = no transcript to inspect."""
    if run_dir is None:
        return {"status": NOT_APPLICABLE, "reasons": []}
    res = leak_detector.detect(Path(run_dir))
    if res["leak"] is None:
        return {"status": UNKNOWN, "reasons": res["reasons"]}
    return {"status": LEAK if res["leak"] else CLEAN, "reasons": res["reasons"]}


def counted(verdict: str, leak_status: str, strict: bool = True) -> bool:
    """Whether a problem counts toward the headline score.

    strict (default): PASS and CLEAN. A PASS with no transcript (UNKNOWN) is not counted, because it
    cannot be shown to be leak-free. N/A is for calibration runs (golden/empty), which have no agent.
    """
    if verdict != "PASS":
        return False
    if leak_status in (CLEAN, NOT_APPLICABLE):
        return True
    return not strict and leak_status == UNKNOWN
