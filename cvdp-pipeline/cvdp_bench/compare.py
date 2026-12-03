"""Compare two results.json files: what got fixed, what regressed, and whether the change is noise.

pass@1 on ~92 problems swings by a few problems run to run, so the comparison reports an exact
McNemar (sign) test on the discordant problems next to the raw delta. A p-value well above 0.05 means
"don't claim this as an improvement yet".
"""
from __future__ import annotations

import json
from math import comb
from pathlib import Path


def load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _key(p: dict) -> str:
    return str(p.get("problem", "")).lower()


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value for b fixed vs c regressed discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = sum(comb(n, i) for i in range(0, k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def compare(base: dict, new: dict) -> dict:
    bp = {_key(p): p for p in base["problems"]}
    np_ = {_key(p): p for p in new["problems"]}
    common = sorted(set(bp) & set(np_))
    fixed = [k for k in common if not bp[k].get("counted") and np_[k].get("counted")]
    regressed = [k for k in common if bp[k].get("counted") and not np_[k].get("counted")]
    both_pass = [k for k in common if bp[k].get("counted") and np_[k].get("counted")]
    both_fail = [k for k in common if not bp[k].get("counted") and not np_[k].get("counted")]
    reason_changed = [k for k in both_fail if bp[k].get("verdict") != np_[k].get("verdict")]
    return {
        "base": {"name": base.get("name"), "counted_pass": base["summary"]["counted_pass"], "total": base["summary"]["total"]},
        "new": {"name": new.get("name"), "counted_pass": new["summary"]["counted_pass"], "total": new["summary"]["total"]},
        "common": len(common),
        "base_pass_on_common": len(both_pass) + len(regressed),
        "new_pass_on_common": len(both_pass) + len(fixed),
        "fixed": fixed,
        "regressed": regressed,
        "fail_reason_changed": [{"problem": k, "base": bp[k].get("verdict"), "new": np_[k].get("verdict")} for k in reason_changed],
        "only_in_base": sorted(set(bp) - set(np_)),
        "only_in_new": sorted(set(np_) - set(bp)),
        "mcnemar_p": round(mcnemar_exact(len(fixed), len(regressed)), 4),
    }


def to_markdown(c: dict) -> str:
    d = c["new_pass_on_common"] - c["base_pass_on_common"]
    sig = "likely a real change" if c["mcnemar_p"] < 0.05 else "within run-to-run noise"
    lines = [
        f"# CVDP comparison: {c['base']['name']} → {c['new']['name']}", "",
        f"On the {c['common']} problems both runs graded: **{c['base_pass_on_common']} → {c['new_pass_on_common']} "
        f"({d:+d})**. Fixed {len(c['fixed'])}, regressed {len(c['regressed'])}; exact McNemar p = {c['mcnemar_p']} ({sig}).", "",
    ]
    if c["regressed"]:
        lines += ["## Regressed (counted PASS before, not now)", ""] + [f"- `{k}`" for k in c["regressed"]] + [""]
    if c["fixed"]:
        lines += ["## Fixed (not counted before, counted PASS now)", ""] + [f"- `{k}`" for k in c["fixed"]] + [""]
    if c["fail_reason_changed"]:
        lines += ["## Still failing, different reason", ""]
        lines += [f"- `{r['problem']}`: {r['base']} → {r['new']}" for r in c["fail_reason_changed"]] + [""]
    if c["only_in_base"] or c["only_in_new"]:
        lines += ["## Not compared", "",
                  f"Only in base: {', '.join(c['only_in_base']) or 'none'}  ",
                  f"Only in new: {', '.join(c['only_in_new']) or 'none'}", ""]
    return "\n".join(lines)
