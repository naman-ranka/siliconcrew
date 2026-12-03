"""Load CVDP dataset JSONL files and normalize agentic / non-agentic rows to one shape.

Normalized row: {"id", "categories", "context", "patch", "harness"} where `harness` is the
{relative_path: text} map the grader stages (agentic rows already have it; non-agentic rows keep it
under harness.files), `context` is what the solver is given, and `patch` is the reference solution
(empty strings in the public no-solutions files).
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _categories(raw) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str):
        try:
            v = ast.literal_eval(raw)
            if isinstance(v, (list, tuple)):
                return [str(x) for x in v]
        except (ValueError, SyntaxError):
            pass
        return [raw]
    return []


def normalize(row: dict) -> dict:
    if "input" in row and "output" in row:               # non-agentic (copilot) layout
        harness = (row.get("harness") or {}).get("files") or {}
        return {
            "id": row["id"],
            "categories": _categories(row.get("categories")),
            "context": (row.get("input") or {}).get("context") or {},
            "patch": (row.get("output") or {}).get("context") or {},
            "patch_format": "full",                      # output.context holds whole files
            "harness": harness,
        }
    return {
        "id": row["id"],
        "categories": _categories(row.get("categories")),
        "context": row.get("context") or {},
        "patch": row.get("patch") or {},
        "patch_format": "diff",                          # agentic `patch` values are unified diffs
        "harness": row.get("harness") or {},
    }


def load(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(normalize(json.loads(line)))
    return rows


def reference_solution(row: dict) -> dict[str, str]:
    """The dataset's reference solution as whole files, built the way the official runner builds it
    in golden mode (agentic: apply each diff to the context file, or to '' for a new file)."""
    if row.get("patch_format") == "full":
        return {k: v for k, v in row["patch"].items() if v is not None}
    from ._upstream_diff import diff_apply
    return {k: diff_apply(row["context"].get(k, "") or "", v) for k, v in row["patch"].items() if v}


def has_solutions(rows: list[dict]) -> bool:
    return any(any((v or "").strip() for v in r["patch"].values()) for r in rows)


def difficulty(row: dict) -> str | None:
    for c in row.get("categories", []):
        if c in ("easy", "medium", "hard"):
            return c
    return None


def cid(row: dict) -> str | None:
    return next((c for c in row.get("categories", []) if c.startswith("cid")), None)


def select(rows: list[dict], ids: list[str] | None = None, category: str | None = None,
           limit: int = 0) -> list[dict]:
    out = rows
    if ids:
        want = {i.lower() for i in ids}
        out = [r for r in out if r["id"].lower() in want
               or r["id"].lower().split("_", 2)[-1] in want]
    if category:
        out = [r for r in out if category in r.get("categories", [])]
    return out[:limit] if limit else out
