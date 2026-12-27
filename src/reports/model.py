"""The result record: what one tool run concluded, in one shape.

Five primitives cover every tool: ``checks`` (verdicts), ``metrics`` (numbers
with units), ``findings`` (located diagnostics), ``artifacts`` (files to
open), ``steps`` (what ran, in order). This is a READ MODEL: synthesis and
simulation keep writing their own ``run_meta.json`` and are adapted on read
(``adapters``); a tool with no run directory emits the record itself
(``record.emit_record``).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

SCHEMA_VERSION = 1

Status = Literal["running", "passed", "failed", "error"]
# ``none`` = the check ran (or was reached) and produced no verdict; it always
# carries the reason in ``detail``. "Never run" is not a verdict: it is the
# absence of a row.
Verdict = Literal["pass", "fail", "warn", "none"]
# ``design`` = a statement about the whole design as configured. ``partial`` =
# about a subset or a what-if (one-file lint, STA at another clock, a flow
# stopped early). Only ``design`` checks feed the design report.
Scope = Literal["design", "partial"]
Severity = Literal["error", "warning", "info"]

# Safe inside a note reference (``{{id:metric.area}}``) and a URL segment.
ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,79}$")

# First segment of every check id the platform (and its first-party plugins)
# emits. A command plugin's checks live under ``plugin.<plugin name>.<id>``,
# a namespace no core id uses, and no user plugin may take one of these names.
CORE_CHECK_ROOTS = frozenset({
    "lint", "syntax", "sim", "timing", "signoff", "equiv", "constraints", "drc", "lvs",
    "sby", "formal", "cocotb", "xls", "plugin",
})
PLUGIN_CHECK_PREFIX = "plugin."


def plugin_check_id(plugin_name: str, check_id: str) -> str:
    return f"{PLUGIN_CHECK_PREFIX}{plugin_name}.{check_id}"


MAX_FINDINGS = 200
MAX_DETAIL = 400


class InputFile(BaseModel):
    path: str                       # workspace-relative, POSIX
    role: Optional[str] = None
    sha256: Optional[str] = None    # None = existed but could not be hashed


class Inputs(BaseModel):
    top: Optional[str] = None
    # None = this run recorded no input list (it predates recording). An empty
    # list means "recorded, and there were none" — the two are not the same.
    files: Optional[List[InputFile]] = None
    params: Dict[str, Any] = Field(default_factory=dict)


class Step(BaseModel):
    id: str
    label: str
    status: str                     # pending | running | passed | failed | skipped
    elapsed_sec: Optional[float] = None


class Check(BaseModel):
    id: str
    label: str
    subject: Optional[str] = None
    scope: Scope = "design"
    verdict: Verdict
    detail: str = ""
    source: Optional[str] = None

    @field_validator("detail")
    @classmethod
    def _cap(cls, v: str) -> str:
        return v if len(v) <= MAX_DETAIL else v[: MAX_DETAIL - 1] + "…"


class Metric(BaseModel):
    id: str
    label: str
    value: float
    unit: str = ""
    better: Optional[Literal["lower", "higher"]] = None
    qualifier: Optional[str] = None
    source: Optional[str] = None


class Finding(BaseModel):
    severity: Severity
    message: str
    file: Optional[str] = None
    line: Optional[int] = None
    code: Optional[str] = None


class Findings(BaseModel):
    total: int = 0
    items: List[Finding] = Field(default_factory=list)

    @classmethod
    def of(cls, items: List[Finding]) -> "Findings":
        return cls(total=len(items), items=items[:MAX_FINDINGS])


class Artifact(BaseModel):
    role: str                       # waveform | layout | netlist | report | log | data | image | run
    label: str
    path: str                       # workspace-relative, or a record id when role == "run"


class Result(BaseModel):
    schema_version: int = SCHEMA_VERSION
    id: str
    kind: str                       # synth | sim | sta | lint | formal | cocotb | command | ...
    tool: str
    plugin: Optional[str] = None
    status: Status
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    elapsed_sec: Optional[float] = None
    parent_id: Optional[str] = None
    # A one-line reason for a failed/error status that no check explains
    # ("failed at cts", "orchestrator lost").
    note: Optional[str] = None
    inputs: Inputs = Field(default_factory=Inputs)
    steps: List[Step] = Field(default_factory=list)
    checks: List[Check] = Field(default_factory=list)
    metrics: List[Metric] = Field(default_factory=list)
    findings: Findings = Field(default_factory=Findings)
    artifacts: List[Artifact] = Field(default_factory=list)
    # Raw output tail, for tools whose only evidence is their output.
    output_tail: Optional[str] = None

    @field_validator("id")
    @classmethod
    def _id_ok(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError(f"invalid record id {v!r}")
        return v

    def metric(self, metric_id: str) -> Optional[Metric]:
        return next((m for m in self.metrics if m.id == metric_id), None)

    def check(self, check_id: str, subject: Optional[str] = None) -> Optional[Check]:
        for c in self.checks:
            if c.id == check_id and (subject is None or c.subject == subject):
                return c
        return None
