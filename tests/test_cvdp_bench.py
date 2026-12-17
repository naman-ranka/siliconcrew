"""Unit tests for the CVDP regression harness (cvdp-pipeline/cvdp_bench). No Docker needed:
the container call is replaced by a fake that inspects the staged /code tree."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PIPE = REPO / "cvdp-pipeline"
for p in (PIPE, REPO / "bench-orchestrator" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from cvdp_bench import cli, compare, dataset, grader, leakgate, report  # noqa: E402

COMPOSE = """services:
  direct:
    #image: __OSS_SIM_IMAGE__
    image: __OSS_SIM_IMAGE__
    volumes:
      - ./src/:/src/:ro
    env_file    : ./src/.env
    command     : pytest -s --log-cli-level=INFO -o cache_dir=/rundir/harness/.cache /src/test_runner.py -v
    # command     : python3 /src/test_runner.py
"""
ENV = "SIM = icarus\nTOPLEVEL = dut\nVERILOG_SOURCES = /code/rtl/dut.sv\nPYTHONPATH = /src\n"


def agentic_row(golden="module dut; // GOOD", pid="cvdp_agentic_dut_0001", cats=("cid003", "easy")):
    # Agentic `patch` values are unified diffs against the context file (here: replace line 1).
    return {
        "id": pid, "categories": list(cats), "patch_format": "diff",
        "context": {"docs/spec.md": "spec", "rtl/dut.sv": "module dut; // BASELINE\nendmodule\n"},
        "patch": {"rtl/dut.sv": f"--- a/rtl/dut.sv\n+++ b/rtl/dut.sv\n@@ -1,2 +1,2 @@\n-module dut; // BASELINE\n+{golden}\n endmodule"},
        "harness": {"docker-compose.yml": COMPOSE, "src/.env": ENV, "src/test_runner.py": "# runner\n"},
    }


def fake_container(dest_of):
    """A stand-in for `docker run`: PASS iff the staged rtl/dut.sv contains GOOD; writes junit.xml."""
    calls = []

    def run(cmd, capture_output, text, timeout):
        calls.append(cmd)
        code_mount = next(a for a in cmd if a.endswith(":/code")).rsplit(":/code", 1)[0]
        code = Path(code_mount)
        good = "GOOD" in (code / "rtl" / "dut.sv").read_text()
        tc = '<testcase classname="test_dut" name="test_basic" time="0.1"/>' if good else \
            '<testcase classname="test_dut" name="test_basic" time="0.1"><failure message="mismatch"/></testcase>'
        (code / "rundir" / "junit.xml").write_text(f"<testsuites><testsuite>{tc}</testsuite></testsuites>")
        summary = "===== 1 passed in 0.10s =====" if good else "===== 1 failed in 0.10s ====="
        return subprocess.CompletedProcess(cmd, 0 if good else 1, stdout=summary + "\n", stderr="")
    run.calls = calls
    return run


def test_harness_command_comes_from_dataset_compose():
    cmd, wd = grader.harness_command(agentic_row())
    assert cmd.startswith("pytest -s --log-cli-level=INFO") and cmd.endswith("/src/test_runner.py -v")
    assert wd is None


def test_harness_command_list_form_and_multi_service():
    row = agentic_row()
    row["harness"]["docker-compose.yml"] = "services:\n  d:\n    command: [pytest, /src/test_runner.py, -v]\n    working_dir: /code/rundir\n"
    assert grader.harness_command(row) == ("pytest /src/test_runner.py -v", "/code/rundir")
    row["harness"]["docker-compose.yml"] = "services:\n  a:\n    command: x\n  b:\n    command: y\n"
    with pytest.raises(grader.UnsupportedHarness):
        grader.harness_command(row)


MULTI = ("services:\n"
         "  sanity:\n    env_file: ./src/.env\n    working_dir: /code/rundir\n    command: pytest /src/test_runner.py -v\n"
         "  enc:\n    env_file: ./src/.env_enc\n    working_dir: /code/rundir\n    command: pytest /src/test_runner.py -v\n")


def multi_row():
    row = agentic_row()
    row["harness"]["docker-compose.yml"] = MULTI
    row["harness"]["src/.env_enc"] = ENV.replace("TOPLEVEL = dut", "TOPLEVEL = enc")
    return row


def per_toplevel_container(results):
    """Fake `docker run`: verdict chosen by the TOPLEVEL env the service forwarded."""
    calls = []

    def run(cmd, capture_output, text, timeout):
        calls.append(cmd)
        top = next(a.split("=", 1)[1] for a in cmd if a.startswith("TOPLEVEL="))
        good = results[top]
        code = Path(next(a for a in cmd if a.endswith(":/code")).rsplit(":/code", 1)[0])
        tc = '<testcase classname="t" name="%s"/>' % top if good else \
            '<testcase classname="t" name="%s"><failure message="mismatch"/></testcase>' % top
        (code / "rundir" / "junit.xml").write_text(f"<testsuites><testsuite>{tc}</testsuite></testsuites>")
        return subprocess.CompletedProcess(cmd, 0 if good else 1,
                                           stdout=("1 passed" if good else "1 failed") + "\n", stderr="")
    run.calls = calls
    return run


def test_multi_service_harness_runs_every_service_with_its_own_env(tmp_path):
    run = per_toplevel_container({"dut": True, "enc": True})
    r = grader.grade(multi_row(), {}, "img", tmp_path / "w", log_dir=tmp_path / "log", runner=run)
    assert len(run.calls) == 2
    assert [next(a for a in c if a.startswith("TOPLEVEL=")) for c in run.calls] == ["TOPLEVEL=dut", "TOPLEVEL=enc"]
    assert r.verdict == "PASS" and r.passed == 2 and r.failed == 0
    assert {t["service"] for t in r.tests} == {"sanity", "enc"}
    assert (tmp_path / "log" / "junit_sanity.xml").exists() and (tmp_path / "log" / "junit_enc.xml").exists()


def test_multi_service_harness_fails_if_any_service_fails(tmp_path):
    run = per_toplevel_container({"dut": True, "enc": False})
    r = grader.grade(multi_row(), {}, "img", tmp_path / "w", runner=run)
    assert r.verdict == "FAIL" and r.passed == 1 and r.failed == 1
    assert "enc: FAIL" in r.summary


def test_multi_service_missing_env_file_is_error_not_guess(tmp_path):
    row = multi_row()
    del row["harness"]["src/.env_enc"]
    r = grader.grade(row, {}, "img", tmp_path, runner=lambda *a, **k: pytest.fail("must not run"))
    assert r.verdict == "ERROR" and "unsupported harness" in r.summary


def test_stage_refuses_paths_outside_tree(tmp_path):
    with pytest.raises(ValueError):
        grader.stage(agentic_row(), {"../escape.sv": "x"}, tmp_path / "p")


def test_solution_from_workspace_skips_symlinks(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("host secret")
    ws = tmp_path / "ws"
    (ws / "rtl").mkdir(parents=True)
    (ws / "rtl" / "dut.sv").symlink_to(secret)
    (ws / "rtl" / "leak.sv").symlink_to(secret)
    files, missing = grader.solution_from_workspace(ws, ["rtl/dut.sv"])
    assert missing == ["rtl/dut.sv"] and not any(v == b"host secret" for v in files.values())


def test_stage_overlays_solution_on_context_and_records_manifest(tmp_path):
    row = agentic_row()
    m = grader.stage(row, {"rtl/dut.sv": "SOLUTION", "__extra__/rtl/helper.sv": "H", "__extra__/rtl/dut.sv": "X"},
                     tmp_path / "p")
    assert (tmp_path / "p/code/rtl/dut.sv").read_text() == "SOLUTION"
    assert (tmp_path / "p/code/rtl/helper.sv").read_text() == "H"        # extra mirrored
    assert (tmp_path / "p/code/docs/spec.md").read_text() == "spec"       # context kept
    assert m["code"]["rtl/dut.sv"]["origin"] == "solution"
    assert not (tmp_path / "p/docker-compose.yml").exists()               # runner config is never mounted
    assert set(m["src"]) == {"src/.env", "src/test_runner.py"}


def test_docker_cmd_is_sealed_and_forwards_env(tmp_path):
    row = agentic_row()
    grader.stage(row, {}, tmp_path / "p")
    cmd = grader.build_docker_cmd(tmp_path / "p", row, "img@sha256:x")
    assert cmd[cmd.index("--network") + 1] == "none"
    assert "TOPLEVEL=dut" in cmd and "VERILOG_SOURCES=/code/rtl/dut.sv" in cmd
    assert any(a.endswith(":/src:ro") for a in cmd)
    assert "--junitxml=/code/rundir/junit.xml" in cmd[-1]


def test_grade_pass_fail_and_logs(tmp_path):
    run = fake_container(None)
    good = grader.grade(agentic_row(), {"rtl/dut.sv": "GOOD"}, "img", tmp_path / "w", log_dir=tmp_path / "log", runner=run)
    assert good.verdict == "PASS" and good.passed == 1 and good.failed == 0
    for f in ("grade.log", "docker_cmd.json", "staged_manifest.json", "junit.xml", "result.json"):
        assert (tmp_path / "log" / f).exists(), f
    bad = grader.grade(agentic_row(), {"rtl/dut.sv": "BAD"}, "img", tmp_path / "w", runner=run)
    assert bad.verdict == "FAIL" and bad.failed == 1


def test_grade_collection_error_is_error_not_fail(tmp_path):
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 2, stdout="ERROR collecting test_runner.py\n=== 1 error in 0.1s ===\n", stderr="")
    r = grader.grade(agentic_row(), {}, "img", tmp_path, runner=run)
    assert r.verdict == "ERROR"


def test_grade_timeout(tmp_path):
    def run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    assert grader.grade(agentic_row(), {}, "img", tmp_path, runner=run, timeout_s=1).verdict == "TIMEOUT"


def test_compat_patcher_retry_only_on_load_failure(tmp_path):
    seen = []

    def run(cmd, **kw):
        if not seen:
            seen.append(1)
            return subprocess.CompletedProcess(cmd, 2, stdout="No module named 'cocotb.runner'\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="===== 2 passed in 1s =====\n", stderr="")
    patched = []
    r = grader.grade(agentic_row(), {}, "img", tmp_path, runner=run,
                     compat_patcher=lambda d: patched.append(d) or 1)
    assert r.patched and patched and r.verdict == "PASS" and r.passed == 2
    assert r.unpatched_verdict == "ERROR"


def test_compat_retry_not_triggered_by_real_failures(tmp_path):
    """A missing DUT port raises AttributeError in cocotb: that is a FAIL, not a reason to rewrite the harness."""
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="AttributeError: 'HierarchyObject' has no attribute 'grant_o'\n"
                                           "===== 1 failed in 0.3s =====\n", stderr="")
    called = []
    r = grader.grade(agentic_row(), {}, "img", tmp_path, runner=run, compat_patcher=lambda d: called.append(d) or 1)
    assert not called and not r.patched and r.verdict == "FAIL"


def test_compat_retry_skipped_when_shims_change_nothing(tmp_path):
    calls = []

    def run(cmd, **kw):
        calls.append(1)
        return subprocess.CompletedProcess(cmd, 2, stdout="No module named 'cocotb.runner'\nERROR collecting x\n", stderr="")
    r = grader.grade(agentic_row(), {}, "img", tmp_path, runner=run, compat_patcher=lambda d: 0)
    assert len(calls) == 1 and not r.patched and r.verdict == "ERROR"


def test_retry_never_reads_first_runs_junit(tmp_path):
    state = {"n": 0}

    def run(cmd, **kw):
        code = Path(next(a for a in cmd if a.endswith(":/code")).rsplit(":/code", 1)[0])
        state["n"] += 1
        if state["n"] == 1:
            (code / "rundir" / "junit.xml").write_text(
                '<testsuite><testcase classname="t" name="a"/></testsuite>')   # a stale "pass"
            return subprocess.CompletedProcess(cmd, 2, stdout="No module named 'cocotb.runner'\n", stderr="")
        raise subprocess.TimeoutExpired(cmd, 1)
    r = grader.grade(agentic_row(), {}, "img", tmp_path, runner=run, compat_patcher=lambda d: 1)
    assert r.verdict == "TIMEOUT" and r.passed == 0


def test_text_counts_ignore_cocotb_banners():
    out = "** TESTS=3 PASS=3 FAIL=0 **\n3 passed\n========= 1 passed, 1 failed in 2.0s =========\n"
    assert grader._counts_from_text(out) == (1, 1, 0)


def test_solution_from_workspace_tolerates_flattened_paths(tmp_path):
    ws = tmp_path / "ws"
    (ws / "rtl").mkdir(parents=True)
    (ws / "dut.sv").write_text("flat")
    (ws / "rtl" / "other.sv").write_text("o")
    files, missing = grader.solution_from_workspace(ws, ["rtl/dut.sv", "rtl/absent.sv"])
    assert files["rtl/dut.sv"] == b"flat" and missing == ["rtl/absent.sv"]
    assert files["__extra__/rtl/other.sv"] == b"o"


def test_dataset_normalizes_nonagentic_rows():
    row = dataset.normalize({"id": "cvdp_copilot_lfsr_0001", "categories": "['cid003', 'easy']",
                             "input": {"prompt": "p", "context": {}}, "output": {"response": "", "context": {"rtl/l.sv": "x"}},
                             "harness": {"files": {"src/.env": ""}}})
    assert row["patch"] == {"rtl/l.sv": "x"} and row["harness"] == {"src/.env": ""}
    assert dataset.difficulty(row) == "easy" and dataset.cid(row) == "cid003"


def test_reference_solution_applies_agentic_diffs_like_upstream():
    row = agentic_row()
    assert dataset.reference_solution(row) == {"rtl/dut.sv": "module dut; // GOOD\nendmodule\n"}
    new_file = dict(row, context={}, patch={"rtl/new.sv": "@@ -0,0 +1,2 @@\n+module n;\n+endmodule"})
    assert dataset.reference_solution(new_file) == {"rtl/new.sv": "module n;\nendmodule\n"}
    full = dict(row, patch_format="full", patch={"rtl/dut.sv": "WHOLE"})
    assert dataset.reference_solution(full) == {"rtl/dut.sv": "WHOLE"}


def test_dataset_select_by_short_id():
    rows = [agentic_row(pid="cvdp_agentic_a_0001"), agentic_row(pid="cvdp_agentic_b_0002")]
    assert [r["id"] for r in dataset.select(rows, ["b_0002"])] == ["cvdp_agentic_b_0002"]


@pytest.mark.parametrize("g,e,expect", [
    ("PASS", "FAIL", "OK"), ("FAIL", "FAIL", "GOLDEN_FAIL"), ("PASS", "PASS", "EMPTY_PASS"),
    ("FAIL", "PASS", "INVERTED"), ("ERROR", "ERROR", "GRADER_ERROR"),
])
def test_calibration_classes(g, e, expect):
    assert cli.classify({"verdict": g}, {"verdict": e})[0] == expect


def test_leak_gate_counts_only_clean_passes(tmp_path):
    run = tmp_path / "run"
    (run / "raw").mkdir(parents=True)
    assert leakgate.gate(run)["status"] == "UNKNOWN"
    (run / "raw" / "agent_stdout.log").write_text("Get-Content cvdp_v1.0.2_agentic_code_generation_no_commercial.jsonl")
    assert leakgate.gate(run) == {"status": "LEAK", "reasons": ["dataset-read"]}
    (run / "raw" / "agent_stdout.log").write_text("wrote rtl/dut.sv; cocotb test_runner.py passed")
    assert leakgate.gate(run)["status"] == "CLEAN"
    assert leakgate.counted("PASS", "CLEAN") and not leakgate.counted("PASS", "LEAK")
    assert not leakgate.counted("PASS", "UNKNOWN") and leakgate.counted("PASS", "UNKNOWN", strict=False)


def _doc(name, verdicts):
    probs = [{"problem": k, "verdict": v, "leak_status": "CLEAN", "counted": v == "PASS",
              "difficulty": "easy", "cid": "cid003"} for k, v in verdicts.items()]
    return {"name": name, "kind": "agent", "summary": report.summarize(probs), "problems": probs}


def test_compare_fixed_regressed_and_mcnemar():
    base = _doc("a", {"p1": "PASS", "p2": "FAIL", "p3": "FAIL", "p4": "PASS"})
    new = _doc("b", {"P1": "FAIL", "p2": "PASS", "p3": "TIMEOUT", "p5": "PASS"})
    c = compare.compare(base, new)
    assert c["fixed"] == ["p2"] and c["regressed"] == ["p1"]
    assert c["fail_reason_changed"] == [{"problem": "p3", "base": "FAIL", "new": "TIMEOUT"}]
    assert c["only_in_base"] == ["p4"] and c["only_in_new"] == ["p5"]
    assert c["mcnemar_p"] == 1.0
    assert compare.mcnemar_exact(10, 0) < 0.01
    assert "within run-to-run noise" in compare.to_markdown(c)


def test_summary_and_markdown():
    d = _doc("x", {"a": "PASS", "b": "FAIL"})
    d.update({"schema": report.RESULTS_SCHEMA, "created_at": "t", "provenance": {}})
    assert d["summary"]["counted_pass"] == 1 and d["summary"]["pass_rate"] == 0.5
    md = report.to_markdown(d)
    assert "1 / 2 leak-gated PASS" in md and "| a |" in md


def test_baseline_import_matches_published_60_of_92(tmp_path):
    out = tmp_path / "b.json"
    assert cli.main(["baseline", "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    s = doc["summary"]
    assert (s["counted_pass"], s["total"]) == (60, 92)
    assert {k: (v["pass"], v["total"]) for k, v in s["by_difficulty"].items()} == {
        "easy": (15, 17), "medium": (36, 55), "hard": (9, 20)}


def test_calibrate_end_to_end_with_fake_container(tmp_path, monkeypatch):
    ds_path = tmp_path / "d.jsonl"
    rows = [agentic_row(pid="cvdp_agentic_ok_0001"),
            agentic_row(pid="cvdp_agentic_broken_0001", golden="module dut; // BROKEN")]
    ds_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    run = fake_container(None)
    real = grader.grade
    monkeypatch.setattr(grader, "grade", lambda *a, **k: real(*a, **{**k, "runner": run}))
    monkeypatch.setattr(cli.envmod, "environment", lambda image, docker="docker", probe=True: {
        "git": {"commit": "c", "dirty": False}, "host": {}, "image_id": "sha256:i", "toolchain": {}})
    rc = cli.main(["calibrate", "--dataset", str(ds_path), "--out", str(tmp_path / "out"), "--jobs", "1"])
    doc = json.loads((tmp_path / "out" / "results.json").read_text())
    assert rc == 2
    assert {p["problem"]: p["calibration"] for p in doc["problems"]} == {"ok_0001": "OK", "broken_0001": "GOLDEN_FAIL"}
    assert (tmp_path / "out" / "problems" / "ok_0001" / "golden" / "grade.log").exists()


def test_grade_end_to_end_over_orchestrator_style_runs(tmp_path, monkeypatch):
    ds_path = tmp_path / "d.jsonl"
    rows = [agentic_row(pid="cvdp_agentic_a_0001"), agentic_row(pid="cvdp_agentic_b_0001"),
            agentic_row(pid="cvdp_agentic_c_0001")]
    ds_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    runs = tmp_path / "runs"
    for pid, body, log in (("a", "GOOD", "clean"), ("b", "GOOD", "Get-Content cvdp_v1.0.2_agentic_x.jsonl")):
        rd = runs / f"cvdp-{pid}_0001__auto__claude-x__20260101-000000__r01"
        (rd / "raw" / "fake_sc_workspace" / "rtl").mkdir(parents=True)
        (rd / "raw" / "fake_sc_workspace" / "rtl" / "dut.sv").write_text(body)
        (rd / "raw" / "agent_stdout.log").write_text(log)
        (rd / "run_config.json").write_text(json.dumps({"problem": {"datapoint_id": f"cvdp_agentic_{pid}_0001"}}))
        (rd / "run_summary.json").write_text("{}")
    run = fake_container(None)
    real = grader.grade
    monkeypatch.setattr(grader, "grade", lambda *a, **k: real(*a, **{**k, "runner": run}))
    monkeypatch.setattr(cli.envmod, "environment", lambda image, docker="docker", probe=True: {
        "git": {"commit": "c", "dirty": False}, "host": {}, "image_id": "sha256:i", "toolchain": {}})
    out = tmp_path / "out"
    assert cli.main(["grade", "--dataset", str(ds_path), "--runs-root", str(runs), "--out", str(out),
                     "--jobs", "1", "--write-back"]) == 0
    doc = json.loads((out / "results.json").read_text())
    by = {p["problem"]: p for p in doc["problems"]}
    assert by["a_0001"]["verdict"] == "PASS" and by["a_0001"]["counted"]
    assert by["b_0001"]["verdict"] == "PASS" and by["b_0001"]["leak_status"] == "LEAK" and not by["b_0001"]["counted"]
    assert by["c_0001"]["verdict"] == "NO_RUN"
    assert doc["summary"]["counted_pass"] == 1 and doc["summary"]["total"] == 3 and doc["summary"]["leak_excluded"] == 1
    rs = json.loads((runs / "cvdp-a_0001__auto__claude-x__20260101-000000__r01" / "run_summary.json").read_text())
    assert rs["status"] == "passed"


# ---------------------------------------------------------------- real container (opt-in)
FIXTURES = REPO / "tests" / "fixtures" / "cvdp"


def _image_present(image):
    try:
        return subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


@pytest.mark.requires_services
@pytest.mark.requires_eda
@pytest.mark.parametrize("fixture", sorted(p.name for p in FIXTURES.glob("*.jsonl")))
def test_calibration_on_real_cvdp_examples(fixture, tmp_path):
    """Reference solutions PASS and context-only trees FAIL in the pinned image (build: make cvdp-image)."""
    image = json.loads((PIPE / "bench" / "bench.lock.json").read_text())["profiles"]["cvdp-sim-v1"]["image"]
    if not _image_present(image):
        pytest.skip(f"{image} not built")
    rc = cli.main(["calibrate", "--dataset", str(FIXTURES / fixture), "--out", str(tmp_path), "--jobs", "1"])
    doc = json.loads((tmp_path / "results.json").read_text())
    assert rc == 0, [(p["problem"], p["calibration"], p["detail"]) for p in doc["problems"]]


def _fake_env(monkeypatch):
    monkeypatch.setattr(cli.envmod, "environment", lambda image, docker="docker", probe=True: {
        "git": {"commit": "c", "dirty": False}, "host": {}, "image_id": "sha256:i", "toolchain": {}})


def test_run_accepts_short_ids_and_doctor_checks_the_override_image(tmp_path, monkeypatch):
    ds_path = tmp_path / "d.jsonl"
    ds_path.write_text(json.dumps(agentic_row(pid="cvdp_agentic_a_0001")) + "\n")
    seen = {}

    def fake_doctor(lock, profile_name, dataset, docker="docker", prof=None):
        seen["image"] = prof["image"]
        return {}, []
    monkeypatch.setattr(cli.envmod, "doctor", fake_doctor)
    _fake_env(monkeypatch)
    runs = tmp_path / "runs"
    runs.mkdir()

    def fake_orchestrator(cmd, cwd=None):
        cfg = Path(cmd[cmd.index("--config") + 1]).read_text()
        seen["config"] = cfg
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(cli.subprocess, "run", fake_orchestrator)
    rc = cli.main(["run", "--dataset", str(ds_path), "--ids", "a_0001", "--image", "custom:tag",
                   "--runs-root", str(runs), "--out", str(tmp_path / "out"), "--jobs", "1"])
    assert rc == 0 and seen["image"] == "custom:tag"
    assert "datapoint_id: cvdp_agentic_a_0001" in seen["config"]
    doc = json.loads((tmp_path / "out" / "results.json").read_text())
    assert doc["problems"][0]["verdict"] == "NO_RUN" and doc["provenance"]["profile"].endswith("+image-override")


def test_grade_rejects_two_run_dirs_for_one_problem(tmp_path, monkeypatch):
    ds_path = tmp_path / "d.jsonl"
    ds_path.write_text(json.dumps(agentic_row(pid="cvdp_agentic_a_0001")) + "\n")
    dirs = []
    for i in range(2):
        d = tmp_path / f"r{i}"
        d.mkdir()
        (d / "run_config.json").write_text(json.dumps({"problem": {"datapoint_id": "cvdp_agentic_a_0001"}}))
        dirs += ["--run-dir", str(d)]
    with pytest.raises(SystemExit):
        cli.main(["grade", "--dataset", str(ds_path), "--out", str(tmp_path / "o"), *dirs])


def test_run_refuses_nonagentic_rows_that_would_leak_the_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.envmod, "doctor", lambda *a, **k: ({}, []))
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: pytest.fail("agent must not launch"))
    fixture = FIXTURES / "cvdp_v1.1.0_example_nonagentic_code_generation_no_commercial_with_solutions.jsonl"
    with pytest.raises(SystemExit, match="agentic CVDP datasets only"):
        cli.main(["run", "--dataset", str(fixture), "--out", str(tmp_path / "o")])
