"""A .sby with [tasks] gets one verdict per task; any failing task fails the run.

Before this, `_classify` returned PASS when ANY task printed "DONE (PASS", so a
cover task that passed hid a bmc task with a counterexample, and sby_tool said
"property proven". The run dirs (one per task) were also left in the workspace,
and the counterexample VCD sby names was deleted before the agent could open it.
"""
import os
import re
import shutil

import pytest

import src.platform_engines.tool_engine as te
from src.plugins import plugin_module

run_sby = plugin_module("sby", "engine").run_sby   # the sby plugin's engine (was src/tools/run_sby.py)


class SbyLikeEngine:
    """Writes the run dirs and traces sby would, and prints its summary lines."""
    mode = "native"

    def __init__(self, tasks):
        self.tasks = tasks  # {task: (status, [(label, relpath_inside_task_dir)])}

    def run(self, *, image, command, cwd, env=None, timeout, workdir="/workspace", name_prefix="sc_tool"):
        stem = re.search(r"sby -f (\S+)\.sby", command).group(1)
        out, failed = [], []
        for task, (status, traces) in self.tasks.items():
            d = f"{stem}_{task}" if task else stem
            for label, rel in traces:
                p = os.path.join(cwd, d, rel)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as f:
                    f.write(f"$comment {task} {label} $end\n")
                out.append(f"SBY 1:00:00 [{d}] summary: {label}: {d}/{rel}")
            if status == "FAIL":
                out.append(f"SBY 1:00:00 [{d}] summary:   failed assertion top.$assert$x.sv:4$1 at x.sv:4.1-4.9 step 9")
                failed.append(task)
            out.append(f"SBY 1:00:00 [{d}] DONE ({status}, rc=0)")
        if failed:
            out.append(f"SBY 1:00:00 The following tasks failed: {failed}")
        return {"success": not failed, "stdout": "\n".join(out), "stderr": "", "command": command, "timed_out": False}


@pytest.fixture(autouse=True)
def _clear():
    yield
    te.set_tool_engine(None)


def _sby(tmp_path, name="proof.sby"):
    f = tmp_path / name
    f.write_text("[tasks]\ncov\nbmc\n\n[options]\ncov: mode cover\nbmc: mode bmc\n")
    return str(f)


def _leftover_run_dirs(tmp_path):
    return [p for p in os.listdir(tmp_path) if p.startswith("_sc_sby_")]


def test_failing_task_is_not_hidden_by_a_passing_one(tmp_path):
    te.set_tool_engine(SbyLikeEngine({
        "cov": ("PASS", [("trace", "engine_0/trace0.vcd")]),
        "bmc": ("FAIL", [("counterexample trace", "engine_0/trace.vcd")]),
    }))
    res = run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert res["status"] == "FAIL" and not res["success"]
    assert res["tasks"] == {"cov": "PASS", "bmc": "FAIL"}


def test_counterexample_trace_survives_cleanup(tmp_path):
    te.set_tool_engine(SbyLikeEngine({
        "cov": ("PASS", [("trace", "engine_0/trace0.vcd")]),
        "bmc": ("FAIL", [("counterexample trace [basecase]", "engine_0/trace.vcd")]),
    }))
    res = run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert res["counter_example"] == "formal_traces/proof/bmc/engine_0/trace.vcd"
    assert (tmp_path / res["counter_example"]).read_text().startswith("$comment bmc")
    kinds = {t["path"]: t["kind"] for t in res["traces"]}
    assert kinds["formal_traces/proof/cov/engine_0/trace0.vcd"] == "cover"
    assert _leftover_run_dirs(tmp_path) == []          # every per-task dir removed


def test_induction_trace_is_not_reported_as_a_counterexample(tmp_path):
    te.set_tool_engine(SbyLikeEngine({
        "": ("FAIL", [("counterexample trace [induction]", "engine_0/trace_induct.vcd")]),
    }))
    res = run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert res["status"] == "FAIL"
    assert res["counter_example"] is None and res["traces"] == []
    assert _leftover_run_dirs(tmp_path) == []


def test_all_tasks_pass(tmp_path):
    te.set_tool_engine(SbyLikeEngine({"cov": ("PASS", []), "prove": ("PASS", [])}))
    res = run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert res["status"] == "PASS" and res["success"]
    assert res["counter_example"] is None


def test_errored_task_is_not_a_pass(tmp_path):
    te.set_tool_engine(SbyLikeEngine({"cov": ("PASS", []), "prove": ("ERROR", [])}))
    res = run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert res["status"] == "ERROR" and not res["success"]


def test_rerun_replaces_old_traces(tmp_path):
    te.set_tool_engine(SbyLikeEngine({"bmc": ("FAIL", [("counterexample trace", "engine_0/trace.vcd")])}))
    run_sby(_sby(tmp_path), cwd=str(tmp_path))
    te.set_tool_engine(SbyLikeEngine({"other": ("FAIL", [("counterexample trace", "engine_0/trace.vcd")])}))
    run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert os.listdir(tmp_path / "formal_traces" / "proof") == ["other"]


def test_passing_rerun_removes_the_old_counterexample(tmp_path):
    te.set_tool_engine(SbyLikeEngine({"bmc": ("FAIL", [("counterexample trace", "engine_0/trace.vcd")])}))
    first = run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert (tmp_path / first["counter_example"]).is_file()
    te.set_tool_engine(SbyLikeEngine({"bmc": ("PASS", [])}))
    second = run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert second["status"] == "PASS" and second["traces"] == []
    assert not (tmp_path / first["counter_example"]).exists()


def test_same_name_sby_in_different_dirs_keep_separate_traces(tmp_path):
    for sub in ("fifo", "arbiter"):
        (tmp_path / sub).mkdir()
        te.set_tool_engine(SbyLikeEngine({"bmc": ("FAIL", [("counterexample trace", "engine_0/trace.vcd")])}))
        res = run_sby(_sby(tmp_path / sub), cwd=str(tmp_path))
        assert res["counter_example"] == f"formal_traces/{sub}/proof/bmc/engine_0/trace.vcd"
    assert (tmp_path / "formal_traces/fifo/proof/bmc/engine_0/trace.vcd").is_file()
    assert (tmp_path / "formal_traces/arbiter/proof/bmc/engine_0/trace.vcd").is_file()


class EscapingEngine(SbyLikeEngine):
    """Prints a trace path that climbs out of the run dir."""

    def run(self, **kw):
        stem = re.search(r"sby -f (\S+)\.sby", kw["command"]).group(1)
        with open(os.path.join(kw["cwd"], "secret.vcd"), "w") as f:
            f.write("outside")
        out = (f"SBY 1:00:00 [{stem}] summary: counterexample trace: {stem}/../secret.vcd\n"
               f"SBY 1:00:00 [{stem}] DONE (FAIL, rc=2)")
        return {"success": False, "stdout": out, "stderr": "", "command": kw["command"], "timed_out": False}


def test_trace_path_outside_the_run_dir_is_not_copied(tmp_path):
    te.set_tool_engine(EscapingEngine({}))
    res = run_sby(_sby(tmp_path), cwd=str(tmp_path))
    assert res["status"] == "FAIL"
    assert res["traces"] == [] and res["counter_example"] is None


def test_sby_tool_message_names_tasks_failure_and_waveform():
    _sby_detail = plugin_module("sby", "tools")._sby_detail

    result = {"tasks": {"cov": "PASS", "bmc": "FAIL"},
              "traces": [{"task": "bmc", "kind": "counterexample",
                          "path": "formal_traces/proof/bmc/engine_0/trace.vcd"}]}
    out = "SBY 1 [_sc_sby_x_bmc] summary:   failed assertion top.a at x.sv:4.1-4.9 step 9\n"
    detail = _sby_detail(result, out)
    assert "cov=PASS, bmc=FAIL" in detail
    assert "failed assertion top.a at x.sv:4.1-4.9 step 9" in detail
    assert "formal_traces/proof/bmc/engine_0/trace.vcd" in detail


CNT = """module cnt(input clk, input rst);
  reg [3:0] c = 0;
  always @(posedge clk) if (rst) c <= 0; else c <= c + 1;
  always @(*) begin assert(c < 9); cover(c == 3); end
endmodule
"""

TWO_TASKS = """[tasks]
cov
bmc

[options]
cov: mode cover
bmc: mode bmc
depth 12

[engines]
smtbmc z3

[script]
read -formal cnt.sv
prep -top cnt

[files]
cnt.sv
"""


@pytest.mark.requires_eda
@pytest.mark.skipif(shutil.which("sby") is None or shutil.which("z3") is None,
                    reason="sby + z3 not installed")
def test_real_sby_cover_pass_does_not_mask_bmc_fail(tmp_path):
    te.set_tool_engine(None)
    os.environ.setdefault("SIM_ENGINE", "native")
    (tmp_path / "cnt.sv").write_text(CNT)
    (tmp_path / "two.sby").write_text(TWO_TASKS)
    res = run_sby(str(tmp_path / "two.sby"), cwd=str(tmp_path), timeout=100)
    assert res["status"] == "FAIL", res["stdout"][-800:]
    assert res["tasks"] == {"cov": "PASS", "bmc": "FAIL"}
    assert res["counter_example"] and (tmp_path / res["counter_example"]).is_file()
    assert _leftover_run_dirs(tmp_path) == []
