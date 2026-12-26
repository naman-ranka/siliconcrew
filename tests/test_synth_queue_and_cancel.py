"""The run queue: lanes, queue position, and cancelling.

A run that stops at synthesis must not wait behind full layouts, a waiting run
must say how many are ahead of it, and a run nobody wants must be stoppable.
"""
import json
import os
import threading
import time

import pytest

from src.platform_engines import orfs_runner
from src.platform_engines.job_queue import ContextUserExecutor, PerUserJobQueue
from src.reports.adapters import synth_result
from src.tools import synthesis_manager as sm


class BlockingRunner:
    """Stands in for local Docker: each run blocks until released or killed."""

    backend = "local_docker"

    def __init__(self):
        self.started, self.killed, self.release = [], set(), threading.Event()

    def run(self, request):
        self.started.append(request.run_dir)
        while not self.release.is_set() and request.run_dir not in self.killed:
            time.sleep(0.01)
        return orfs_runner.OrfsResult(
            success=request.run_dir not in self.killed, stdout="", stderr="",
            command=request.command, exit_code=0, backend=self.backend,
        )

    def stop(self, run_dir):
        self.killed.add(run_dir)
        return True


@pytest.fixture
def runner(tmp_path, monkeypatch):
    r = BlockingRunner()
    orfs_runner.set_orfs_runner(r)
    monkeypatch.setattr(sm, "_JOBS", {})
    monkeypatch.setattr(sm, "POLL_MIN_INTERVAL_SEC", 0)
    (tmp_path / "a.v").write_text("module a(input clk); endmodule\n")
    yield r
    r.release.set()
    for job in list(sm._JOBS.values()):
        try:
            job["future"].result(timeout=10)
        except Exception:
            pass
    orfs_runner.set_orfs_runner(None)


def _start(ws, max_stage="finish"):
    return sm.start_synthesis_job(
        str(ws), [str(ws / "a.v")], "a", max_stage=max_stage, constraints_mode="bypass"
    )


def _until(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def _meta(ws, run_id):
    return json.loads((ws / "synth_runs" / run_id / "run_meta.json").read_text())


def test_quick_run_does_not_wait_behind_layouts(tmp_path, runner):
    layouts = [_start(tmp_path) for _ in range(3)]
    _until(lambda: len(runner.started) == 2)
    quick = _start(tmp_path, "synth")
    assert quick["queue_position"] is None
    _until(lambda: any(d.endswith(quick["run_id"]) for d in runner.started))
    # ... and it did not take the waiting layout's place in its own line.
    assert sm.get_synthesis_status(layouts[2]["run_id"], str(tmp_path))["queue_position"] == 1


def test_queue_position_counts_down(tmp_path, runner):
    runs = [_start(tmp_path) for _ in range(5)]
    assert [r["queue_position"] for r in runs] == [None, None, 1, 2, 3]
    _until(lambda: len(runner.started) == 2)
    last = sm.get_synthesis_status(runs[4]["run_id"], str(tmp_path))
    assert (last["status"], last["queue_position"]) == ("queued", 3)
    assert last["check_notes"] == "Queued: 2 other runs will start first."
    sm.cancel_synthesis_job(str(tmp_path), runs[3]["run_id"])
    assert sm.get_synthesis_status(runs[4]["run_id"], str(tmp_path))["queue_position"] == 2


def test_hosted_position_counts_only_your_own_runs(tmp_path, runner, monkeypatch):
    user = {"id": "alice"}
    monkeypatch.setattr(sm, "_quota_identity", lambda: (user["id"], "user"))
    monkeypatch.setattr(ContextUserExecutor, "_current_user", staticmethod(lambda: user["id"]))
    sm.set_job_executor(ContextUserExecutor(PerUserJobQueue(global_workers=8, per_user_limit=1)))
    try:
        assert [_start(tmp_path)["queue_position"] for _ in range(3)] == [None, 1, 2]
        user["id"] = "bob"
        assert _start(tmp_path)["queue_position"] is None
        runner.release.set()
        _until(lambda: all(j["future"].done() for j in sm._JOBS.values()))
    finally:
        sm.set_job_executor(None)


def test_cancel_queued_run_never_starts(tmp_path, runner):
    runs = [_start(tmp_path) for _ in range(3)]
    _until(lambda: len(runner.started) == 2)
    rid = runs[2]["run_id"]
    reply = sm.cancel_synthesis_job(str(tmp_path), rid)
    assert (reply["status"], reply["cancelled"]) == ("failed", True)
    meta = _meta(tmp_path, rid)
    assert meta["check_notes"] == "Cancelled by request before it started."
    status = sm.get_synthesis_status(rid, str(tmp_path))
    assert (status["status"], status["cancelled"]) == ("failed", True)
    runner.release.set()
    _until(lambda: all(j["future"].done() for j in sm._JOBS.values()))
    assert not any(d.endswith(rid) for d in runner.started)


def test_cancel_running_run_stops_it_and_frees_the_slot(tmp_path, runner):
    runs = [_start(tmp_path) for _ in range(3)]
    _until(lambda: len(runner.started) == 2)
    rid = runs[0]["run_id"]
    reply = sm.cancel_synthesis_job(str(tmp_path), rid)
    assert (reply["status"], reply["cancelled"]) == ("failed", True)
    meta = _meta(tmp_path, rid)
    assert meta["check_notes"].startswith("Cancelled by request during")
    _until(lambda: len(runner.started) == 3)
    # Exactly one completion event, and the report blames nobody's design.
    log = (tmp_path / "attempt_events.jsonl").read_text()
    assert log.count(f"completion:{rid}") == 1
    item = next(i for i in sm.list_synthesis_runs(str(tmp_path)) if i["run_id"] == rid)
    assert item["cancelled"] is True
    result = synth_result(str(tmp_path), item, {})
    assert result.status == "error" and result.checks == []


def test_cancel_leaves_a_finished_run_alone(tmp_path, runner):
    rid = _start(tmp_path)["run_id"]
    runner.release.set()
    _until(lambda: sm._JOBS[sm._job_key(str(tmp_path), rid)]["future"].done())
    before = _meta(tmp_path, rid)
    reply = sm.cancel_synthesis_job(str(tmp_path), rid)
    assert reply["cancelled"] is False and "nothing to cancel" in reply["message"]
    assert _meta(tmp_path, rid) == before


def test_cancel_from_another_process_is_honoured_by_the_owner(tmp_path, runner, monkeypatch):
    """The web backend and the MCP server share a workspace, not memory."""
    runs = [_start(tmp_path) for _ in range(3)]
    _until(lambda: len(runner.started) == 2)
    owner_jobs = dict(sm._JOBS)
    sm._JOBS.clear()  # now we are the other process
    queued, running = runs[2]["run_id"], runs[0]["run_id"]
    assert sm.cancel_synthesis_job(str(tmp_path), queued)["cancelled"] is True
    assert sm.cancel_synthesis_job(str(tmp_path), running)["cancelled"] is True
    runner.release.set()
    _until(lambda: all(j["future"].done() for j in owner_jobs.values()))
    assert not any(d.endswith(queued) for d in runner.started)
    for rid in (queued, running):
        assert _meta(tmp_path, rid)["cancelled"] is True


def test_cancel_running_is_refused_where_it_cannot_be_done(tmp_path, runner, monkeypatch):
    rid = _start(tmp_path)["run_id"]
    _until(lambda: runner.started)

    class Remote:
        backend = "remote"

    orfs_runner.set_orfs_runner(Remote())
    reply = sm.cancel_synthesis_job(str(tmp_path), rid)
    assert reply["cancelled"] is False and "'remote' backend" in reply["message"]
    # The refused request leaves nothing behind that could end the run later.
    assert not os.path.exists(tmp_path / "synth_runs" / rid / sm.CANCEL_FILENAME)


def test_cancelling_a_queued_run_releases_its_quota(tmp_path, runner):
    released = []

    class Quota:
        def reserve_synth_run(self, user_id, tier):
            return object()

        def release_synth_run(self, reservation):
            released.append(reservation)

    sm.set_quota_manager(Quota())
    try:
        runs = [_start(tmp_path) for _ in range(3)]
        _until(lambda: len(runner.started) == 2)
        sm.cancel_synthesis_job(str(tmp_path), runs[2]["run_id"])
        assert len(released) == 1
        runner.release.set()
        _until(lambda: len(released) == 3)
    finally:
        sm.set_quota_manager(None)


@pytest.mark.parametrize("bad", ["../x", "", "a/b", "synth_9999"])
def test_cancel_unknown_or_malformed_run(tmp_path, bad):
    assert sm.cancel_synthesis_job(str(tmp_path), bad)["status"] == "error"


# --- cancelling from another process (found in the PR review) ----------------

def _as_other_process(ws, run_id):
    """Cancel with none of the owner's memory, then hand it back."""
    owner = dict(sm._JOBS)
    sm._JOBS.clear()
    try:
        return sm.cancel_synthesis_job(str(ws), run_id)
    finally:
        sm._JOBS.update(owner)


def test_owner_reports_a_foreign_cancel_at_once(tmp_path, runner):
    """It used to answer "queued" until a layout slot freed, tens of minutes."""
    runs = [_start(tmp_path) for _ in range(4)]
    _until(lambda: len(runner.started) == 2)
    rid, behind = runs[2]["run_id"], runs[3]["run_id"]
    assert _as_other_process(tmp_path, rid)["cancelled"] is True
    assert sm.get_synthesis_status(behind, str(tmp_path))["queue_position"] == 1
    status = sm.get_synthesis_status(rid, str(tmp_path))
    assert (status["status"], status["cancelled"]) == ("failed", True)
    assert "queue_position" not in status


@pytest.mark.parametrize("foreign", [True, False])
def test_container_that_appears_after_the_wait_is_still_stopped(tmp_path, runner, monkeypatch, foreign):
    """e.g. docker was still pulling the image. Nothing was killed yet, so the
    canceller may not declare an ending; the owner's watch ends the run."""
    monkeypatch.setattr(sm, "CANCEL_WAIT_SEC", 0.2)
    monkeypatch.setattr(sm, "CANCEL_CHECK_SEC", 0.02)
    kill, container_up = runner.stop, threading.Event()
    runner.stop = lambda d: container_up.is_set() and kill(d)
    rid = _start(tmp_path)["run_id"]
    _until(lambda: runner.started)
    cancel = _as_other_process if foreign else (lambda ws, r: sm.cancel_synthesis_job(str(ws), r))
    reply = cancel(tmp_path, rid)
    assert reply["cancelled"] is False and "has not stopped yet" in reply["message"]
    assert _meta(tmp_path, rid)["status"] == "running"
    container_up.set()
    _until(lambda: _meta(tmp_path, rid)["status"] == "failed")
    assert _meta(tmp_path, rid)["cancelled"] is True


def test_request_that_lands_just_before_launch_stops_the_launch(tmp_path, runner, monkeypatch):
    inside, gate, real = threading.Event(), threading.Event(), sm.collect_provenance

    def slow(**kw):
        inside.set()
        gate.wait(10)
        return real(**kw)

    monkeypatch.setattr(sm, "collect_provenance", slow)
    rid = _start(tmp_path)["run_id"]
    assert inside.wait(10)
    assert _as_other_process(tmp_path, rid)["cancelled"] is True
    gate.set()
    _until(lambda: all(j["future"].done() for j in sm._JOBS.values()))
    assert runner.started == []
    assert _meta(tmp_path, rid)["cancelled"] is True


def test_a_failed_copy_at_dispatch_is_not_retried_later(tmp_path, runner):
    """The retry could build files edited while the run waited."""
    hold = [_start(tmp_path) for _ in range(2)]
    _until(lambda: len(runner.started) == 2)
    late = tmp_path / "late.v"
    rid = sm.start_synthesis_job(
        str(tmp_path), [str(tmp_path / "a.v"), str(late)], "a", constraints_mode="bypass"
    )["run_id"]
    late.write_text("module late; endmodule\n")
    (tmp_path / "a.v").write_text("module a(input clk, input edited); endmodule\n")
    runner.release.set()
    _until(lambda: all(j["future"].done() for j in sm._JOBS.values()))
    assert sm.get_synthesis_status(rid, str(tmp_path))["status"] == "failed"
    assert len(runner.started) == len(hold)


def test_latest_pointer_is_not_a_run(tmp_path, runner):
    _start(tmp_path)
    assert sm.cancel_synthesis_job(str(tmp_path), "LATEST")["status"] == "error"


def test_poll_during_a_cancel_does_not_report_a_crash(tmp_path, runner, monkeypatch):
    runs = [_start(tmp_path) for _ in range(3)]
    _until(lambda: len(runner.started) == 2)
    rid, real, polled = runs[2]["run_id"], sm._mark_cancelled, []

    def poll_first(*args):
        polled.append(sm.get_synthesis_status(rid, str(tmp_path))["status"])
        return real(*args)

    monkeypatch.setattr(sm, "_mark_cancelled", poll_first)
    assert sm.cancel_synthesis_job(str(tmp_path), rid)["cancelled"] is True
    assert polled == ["queued"]
    log = (tmp_path / "attempt_events.jsonl").read_text()
    assert log.count(f"completion:{rid}") == 1 and "Job execution error" not in log
