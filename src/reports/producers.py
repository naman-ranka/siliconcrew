"""Builders that turn a tool's own structured result into a ``Result``.

Each takes the dict the tool already computed (never its prose reply) and
emits the record through ``record.emit_record``.
"""
from __future__ import annotations

import logging

from typing import Any, Dict, Iterable, List, Optional

from src.reports import inputs as inputs_mod
from src.reports import record as record_mod
from src.reports.model import (
    Artifact, Check, Finding, Findings, InputFile, Inputs, Metric, Result,
)


logger = logging.getLogger(__name__)

def _files(workspace: str, paths: Iterable[str]) -> List[InputFile]:
    return [InputFile(**f) for f in inputs_mod.snapshot_files(
        workspace, paths, roles=inputs_mod.manifest_roles(workspace))]


def emit_lint(workspace: str, result: Dict[str, Any], rel_files: List[str],
              manifest_files: Optional[List[str]] = None,
              started_at: Optional[str] = None) -> Optional[str]:
    """Record one lint run. ``result`` is ``run_linter``'s dict. Returns the
    record id, or None when nothing was linted (no engine): that says nothing
    about the design and must not produce a row."""
    if result.get("unavailable") or result.get("invalid_engine"):
        return None
    # Recording must never break the lint it records.
    try:
        diags = result.get("diagnostics") or []
        errors = [d for d in diags if d.get("severity") == "error"]
        warnings = [d for d in diags if d.get("severity") == "warning"]
        engine = result.get("engine") or "unknown"
        syntax_only = (result.get("scope") or ("syntax" if engine == "iverilog" else "lint")) == "syntax"
        passed = bool(result.get("success"))
        compiled = set(result.get("filesRead") or ()) | set(rel_files)
        dropped = [f for f in (manifest_files or []) if f not in compiled]
        # The engine is the check's ``source``; it is not repeated in the detail.
        bits = [f"{len(errors)} error{'s' if len(errors) != 1 else ''}",
                f"{len(warnings)} warning{'s' if len(warnings) != 1 else ''}"]
        if syntax_only:
            bits.append("syntax and elaboration only, no lint rules ran")
        if dropped:
            bits.append(f"{len(dropped)} design file{'s' if len(dropped) != 1 else ''} not included")
        findings = [Finding(
            severity="error" if d.get("severity") == "error" else "warning",
            message=str(d.get("message") or ""), file=d.get("file") or None,
            line=d.get("line") if isinstance(d.get("line"), int) else None,
            code=d.get("code") or None,
        ) for d in (errors + warnings)]
        if not passed and not findings and result.get("stderr"):
            findings.append(Finding(severity="error", message=str(result["stderr"])[:2000]))
        now = record_mod.now_iso()
        rec = Result(
            id=record_mod.new_record_id("lint"), kind="lint", tool="linter_tool",
            status="passed" if passed else "failed",
            started_at=started_at or now, finished_at=now,
            inputs=Inputs(files=_files(workspace, sorted(compiled)), params={"engine": engine}),
            # A syntax-only engine (iverilog) answers "does it parse and
            # elaborate", not "is it lint-clean": its own check, never ``lint``,
            # so it can neither pass nor hide the real lint row.
            checks=[Check(
                id="syntax" if syntax_only else "lint",
                label="Syntax" if syntax_only else "Lint",
                verdict="pass" if passed else "fail",
                # A lint that left design files out is about the files it read.
                scope="partial" if dropped else "design",
                detail=" · ".join(bits), source=engine,
            )],
            findings=Findings.of(findings),
            output_tail=(str(result.get("command") or "") or None),
        )
        return record_mod.emit_record(workspace, rec)
    except Exception:
        logger.debug("lint record not written", exc_info=True)
        return None


def emit_generic(workspace: str, *, kind: str, tool: str, status: str,
                 plugin: Optional[str] = None, started_at: Optional[str] = None,
                 elapsed_sec: Optional[float] = None, note: Optional[str] = None,
                 files: Optional[Iterable[str]] = None, params: Optional[Dict[str, Any]] = None,
                 checks: Optional[List[Check]] = None, metrics: Optional[List[Metric]] = None,
                 findings: Optional[List[Finding]] = None,
                 artifacts: Optional[List[Artifact]] = None,
                 output_tail: Optional[str] = None, top: Optional[str] = None) -> Optional[str]:
    """Record a run of any tool that has no run directory."""
    try:
        now = record_mod.now_iso()
        rec = Result(
            id=record_mod.new_record_id(kind), kind=kind, tool=tool, plugin=plugin,
            status=status, started_at=started_at or now, finished_at=now,
            elapsed_sec=elapsed_sec, note=note,
            inputs=Inputs(top=top, files=_files(workspace, files) if files is not None else None,
                          params=params or {}),
            checks=checks or [], metrics=metrics or [],
            findings=Findings.of(findings or []), artifacts=artifacts or [],
            output_tail=(output_tail or None) and output_tail[-4000:],
        )
    except Exception:
        return None
    return record_mod.emit_record(workspace, rec)
