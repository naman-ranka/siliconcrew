"""The report record model (src/reports/model.py): ids, caps, enums."""
import pytest
from pydantic import ValidationError

from src.reports.model import (
    ID_RE, MAX_DETAIL, MAX_FINDINGS, Check, Finding, Findings, Result,
)
from src.reports.record import new_record_id


@pytest.mark.parametrize("rid", [
    "synth_0003", "sim_0007", "synth_0003.sta_0001", "lint-3fa9c2e1", "a", "x" * 80,
])
def test_valid_ids(rid):
    assert ID_RE.match(rid)
    assert Result(id=rid, kind="k", tool="t", status="passed").id == rid


@pytest.mark.parametrize("rid", [
    "", "-lead", ".lead", "has space", "a/b", "../etc", "x" * 81, "{{id}}", "a\nb",
])
def test_invalid_ids_are_refused(rid):
    with pytest.raises(ValidationError):
        Result(id=rid, kind="k", tool="t", status="passed")


def test_minted_record_ids_are_valid_and_unique():
    ids = {new_record_id("lint") for _ in range(50)}
    assert len(ids) == 50
    assert all(ID_RE.match(i) and i.startswith("lint-") for i in ids)
    # A kind with characters outside the charset still mints a valid id.
    assert ID_RE.match(new_record_id("weird kind/../"))


def test_findings_are_capped_but_the_total_is_kept():
    items = [Finding(severity="warning", message=f"w{i}") for i in range(MAX_FINDINGS + 50)]
    f = Findings.of(items)
    assert f.total == MAX_FINDINGS + 50
    assert len(f.items) == MAX_FINDINGS


def test_check_detail_is_capped():
    c = Check(id="lint", label="Lint", verdict="fail", detail="x" * (MAX_DETAIL + 100))
    assert len(c.detail) == MAX_DETAIL and c.detail.endswith("…")


@pytest.mark.parametrize("verdict", ["pass", "fail", "warn", "none"])
def test_verdicts(verdict):
    assert Check(id="c", label="C", verdict=verdict).verdict == verdict


@pytest.mark.parametrize("bad", ["ok", "skip", "PASS", "not_run", ""])
def test_unknown_verdicts_are_refused(bad):
    # "Never run" is the ABSENCE of a row, never a verdict value.
    with pytest.raises(ValidationError):
        Check(id="c", label="C", verdict=bad)


@pytest.mark.parametrize("status", ["running", "passed", "failed", "error"])
def test_statuses(status):
    assert Result(id="r", kind="k", tool="t", status=status).status == status


@pytest.mark.parametrize("bad", ["completed", "queued", "cancelled", "ok"])
def test_unknown_statuses_are_refused(bad):
    with pytest.raises(ValidationError):
        Result(id="r", kind="k", tool="t", status=bad)


def test_scope_is_design_or_partial():
    assert Check(id="c", label="C", verdict="pass").scope == "design"
    with pytest.raises(ValidationError):
        Check(id="c", label="C", verdict="pass", scope="whole")


def test_unrecorded_inputs_differ_from_recorded_none():
    r = Result(id="r", kind="k", tool="t", status="passed")
    assert r.inputs.files is None   # "did not record", not "had none"
