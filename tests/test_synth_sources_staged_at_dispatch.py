"""A queued run synthesizes the files as they were when it was DISPATCHED.

Runs can wait in the queue for many minutes. The sources used to be copied only
when a worker picked the job up, so an edit made in between was synthesized
under the earlier run_id (seen live: an agent dispatched v4.sv, overwrote it
while queued, and got results for the newer RTL).
"""
import os

from src.tools import synthesis_manager as sm


def _dispatch(monkeypatch, ws, **kw):
    held = {}

    def fake_submit(reservation, fn, workspace, run_dir, args, **_lane):
        held.update(fn=fn, workspace=workspace, run_dir=run_dir, args=args)

        class F:
            def running(self):
                return False

            def done(self):
                return False
        return F()

    monkeypatch.setattr(sm, "_submit_with_quota_release", fake_submit)
    res = sm.start_synthesis_job(str(ws), [str(ws / "top.v")], "top", **kw)
    assert res["status"] == "queued"
    return held


SPEC = "top:\n  description: d\n  clock_period: {p}ns\n  ports:\n    - name: clk\n      direction: input\n      type: logic\n  module_signature: 'module top(input clk);'\n"


def test_edits_made_while_queued_do_not_reach_the_run(monkeypatch, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "top.v").write_text('`include "defs.vh"\nmodule top(input clk); endmodule // OLD\n')
    (ws / "defs.vh").write_text("`define OLD\n")
    (ws / "top_spec.yaml").write_text(SPEC.format(p=7))
    held = _dispatch(monkeypatch, ws, clock_period_ns=7.0)

    (ws / "top.v").write_text("module top(input clk); endmodule // NEW\n")
    (ws / "defs.vh").write_text("`define NEW\n")
    (ws / "top_spec.yaml").write_text(SPEC.format(p=3))

    monkeypatch.setattr(sm, "_run_orfs", lambda **kw: {"success": False, "stdout": "", "stderr": "stop"})
    meta = held["fn"](held["workspace"], held["run_dir"], held["args"])

    run = held["run_dir"]
    assert "OLD" in open(os.path.join(run, "inputs", "top.v")).read()
    assert "OLD" in open(os.path.join(run, "includes", "defs.vh")).read()
    assert "7ns" in open(os.path.join(run, "top_spec.yaml")).read()
    assert meta["clock_period_ns"] == 7.0
