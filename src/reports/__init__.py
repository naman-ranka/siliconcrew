"""Reports: one result record per tool run, rendered everywhere.

A report is not a stored document. ``read_result`` adapts what a run already
left on disk into one shape (``model.Result``); ``design_report`` picks the
newest real verdict per check across a session and says whether each still
describes today's files. See ``plans/report-redesign.md`` in the dev repo.
"""
from src.reports.model import (  # noqa: F401
    Artifact, Check, Finding, Findings, InputFile, Inputs, Metric, Result, Step,
)
