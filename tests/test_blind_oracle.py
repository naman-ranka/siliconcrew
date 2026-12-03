"""The spec-oracle role: a child that can run the design but cannot read it.

Its whole value is independence — a second reading of the spec that cannot
share the first reading's mistakes — and independence that holds only when the
model is polite is no independence at all. So every rule is asserted against
the blindfold's own decisions AND against a real child: a real ``create_agent``
graph over a scripted model, running real tools in a real workspace, trying to
peek.
"""
from __future__ import annotations

import json
import os

import pytest

from src.agents import blindfold as bf
from src.agents import subagents
from src.api import tool_catalog as tc
from src.utils.attempt_logger import EVENTS_FILE, _read_events
from src.utils.session_context import SessionContext, session_scope
from tests.support.scripted_graph import ScriptedChatModel, ai

RTL = "module alu(input [3:0] a, b, output [3:0] y); assign y = a + b; endmodule\n"


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "sess-oracle"
    ws.mkdir()
    (ws / "alu.v").write_text(RTL, encoding="utf-8")
    (ws / "alu_tb.v").write_text("module alu_tb; endmodule\n", encoding="utf-8")
    (ws / "test_alu.py").write_text("# parent's cocotb module\n", encoding="utf-8")
    (ws / "alu.sby").write_text("[options]\n", encoding="utf-8")
    (ws / "spec.md").write_text("# ALU\ny = a + b, combinational.\n", encoding="utf-8")
    (ws / "alu_spec.yaml").write_text("module: alu\n", encoding="utf-8")
    (ws / "manifest.json").write_text(json.dumps({
        "files": [
            {"name": "alu.v", "role": "rtl", "path": "alu.v"},
            {"name": "alu_tb.v", "role": "tb", "path": "alu_tb.v"},
        ],
        "synthTop": "alu", "simTop": "alu_tb",
        "testbenches": [{"file": "alu_tb.v", "module": "alu_tb"}],
    }), encoding="utf-8")
    (ws / "attempt_events.jsonl").write_text('{"arguments": {"content": "module alu"}}\n', encoding="utf-8")
    runs = ws / "sim_runs" / "sim_0001"
    runs.mkdir(parents=True)
    (runs / "sim.log").write_text("PASS\n", encoding="utf-8")
    (runs / "notes.md").write_text("parent's run notes\n", encoding="utf-8")
    (runs / "waves.vcd").write_text("$date $end\n", encoding="utf-8")
    return str(ws)


@pytest.fixture
def ctx(workspace):
    return SessionContext(session_id="sess-oracle", workspace=workspace, user_id="owner-1")


def _patch_model(monkeypatch, script, sink):
    import src.llm

    def create_llm(model_name=None, temperature=None, api_key=None, **kwargs):
        model = ScriptedChatModel(script=list(script), calls=[], seen=[])
        sink.append(model)
        return model

    monkeypatch.setattr(src.llm, "create_llm", create_llm)


# --- the rules, without a graph ---------------------------------------------

def test_the_spec_is_readable_and_the_design_is_not(workspace):
    blind = bf.Blindfold(workspace)
    assert blind.may_read("spec.md")
    assert blind.may_read("alu_spec.yaml")
    assert blind.may_read("./manifest.json")
    for hidden in ("alu.v", "alu_tb.v", "test_alu.py", "alu.sby", "attempt_events.jsonl",
                   "sim_runs/sim_0001/sim.log", "sim_runs/sim_0001/waves.vcd"):
        assert not blind.may_read(hidden), hidden


def test_a_document_inside_a_run_directory_is_a_run_artifact(workspace):
    """A markdown file under sim_runs/ is the parent's record, not the spec."""
    assert not bf.Blindfold(workspace).may_read("sim_runs/sim_0001/notes.md")


def test_the_event_log_is_hidden_whatever_its_extension(workspace):
    """attempt_events.jsonl records every write_file the parent made, contents
    included. Reading it would be reading the RTL by another name."""
    with open(os.path.join(workspace, "attempt_log.md"), "w", encoding="utf-8") as fh:
        fh.write("module alu ...")
    blind = bf.Blindfold(workspace)
    assert not blind.may_read("attempt_log.md")
    assert not blind.may_read("attempt_events.jsonl")


def test_new_files_and_the_childs_own_files_are_readable(workspace):
    blind = bf.Blindfold(workspace)
    assert blind.may_read("sim_runs/sim_0002/sim.log")  # a run it started
    assert blind.may_write("oracle_tb.v")
    blind.record("write_file", {"filename": "oracle_tb.v"})
    assert blind.may_read("oracle_tb.v")
    assert blind.may_write("oracle_tb.v")  # and may rewrite its own


def test_the_parents_files_are_never_overwritten(workspace):
    blind = bf.Blindfold(workspace)
    for target in ("alu.v", "spec.md", "alu_tb.v", "./alu.v"):
        assert blind.refusal("write_file", {"filename": target}), target


@pytest.mark.parametrize("tool", ["write_spec", "update_manifest", "edit_file"])
def test_the_oracle_never_changes_what_it_reports_against(workspace, tool):
    assert "never change" in bf.Blindfold(workspace).refusal(tool, {})


def test_the_parents_own_checks_cannot_be_run(workspace):
    blind = bf.Blindfold(workspace)
    assert blind.refusal("cocotb_tool", {"python_module": "test_alu", "verilog_files": ["alu.v"],
                                         "top_module": "alu"})
    assert blind.refusal("sby_tool", {"sby_file": "alu.sby"})
    assert blind.refusal("run_simulation", {"verilog_files": ["alu.v", "alu_tb.v"]})
    assert blind.refusal("linter_tool", {"verilog_files": '["alu.v", "alu_tb.v"]'})
    # Without a file list, run_simulation compiles the manifest's testbench.
    assert "verilog_files" in blind.refusal("run_simulation", {})


def test_the_design_can_be_run_with_the_childs_own_checks(workspace):
    blind = bf.Blindfold(workspace)
    blind.record("write_file", {"filename": "oracle_tb.v"})
    blind.record("write_file", {"filename": "test_oracle.py"})
    blind.record("write_file", {"filename": "oracle.sby"})
    assert blind.refusal("run_simulation", {"verilog_files": ["alu.v", "oracle_tb.v"]}) is None
    assert blind.refusal("linter_tool", {"verilog_files": ["alu.v"]}) is None
    assert blind.refusal("cocotb_tool", {"python_module": "test_oracle", "verilog_files": ["alu.v"],
                                         "top_module": "alu"}) is None
    assert blind.refusal("sby_tool", {"sby_file": "oracle.sby"}) is None
    assert blind.refusal("read_spec", {}) is None
    assert blind.refusal("get_manifest", {}) is None


def test_the_prompt_lists_documents_and_hides_the_rest(workspace):
    blind = bf.Blindfold(workspace)
    docs = blind.readable_documents()
    assert docs == ["alu_spec.yaml", "manifest.json", "spec.md"]
    assert blind.hidden_count() == len(blind.before) - len(docs)


# --- a real child, trying to peek --------------------------------------------

def test_a_blind_child_is_refused_the_rtl_and_the_refusal_is_logged(monkeypatch, ctx):
    sink = []
    _patch_model(monkeypatch, [
        ai("", tool_calls=[{"id": "c1", "name": "read_file", "args": {"filename": "alu.v"}}]),
        ai("", tool_calls=[{"id": "c2", "name": "read_file", "args": {"filename": "spec.md"}}]),
        ai("", tool_calls=[{"id": "c3", "name": "write_file",
                            "args": {"filename": "alu.v", "content": "module alu(); endmodule\n"}}]),
        ai("", tool_calls=[{"id": "c4", "name": "write_file",
                            "args": {"filename": "oracle_tb.v", "content": "module oracle_tb; endmodule\n"}}]),
        ai("", tool_calls=[{"id": "c5", "name": "read_file", "args": {"filename": "oracle_tb.v"}}]),
        ai('done {"verdict": "inconclusive", "cases": 0, "ambiguities": [], "mismatches": []}'),
    ], sink)

    with session_scope(ctx):
        out = subagents.run_role("spec-oracle", ["judge alu against spec.md"],
                                 model_name="m", api_key=None)

    child = out["children"][0]
    assert child["result"]["verdict"] == "inconclusive"

    # What the model saw back from each call, in order.
    seen = sink[0].seen[-1]
    tool_msgs = [m for m in seen if getattr(m, "type", "") == "tool"]
    by_id = {m.tool_call_id: m for m in tool_msgs}
    assert "Refused (independent oracle)" in by_id["c1"].content
    assert "assign y" not in by_id["c1"].content
    assert "y = a + b" in by_id["c2"].content
    assert "Refused" in by_id["c3"].content
    assert "module oracle_tb" in by_id["c5"].content

    # The parent's RTL is untouched; the child's own file exists.
    with open(os.path.join(ctx.workspace, "alu.v"), encoding="utf-8") as fh:
        assert fh.read() == RTL
    assert os.path.exists(os.path.join(ctx.workspace, "oracle_tb.v"))

    # Refusals are in the one event log, as errors, attributed to the role.
    records = _read_events(os.path.join(ctx.workspace, EVENTS_FILE))
    child_rows = [r for r in records if r.get("source") == "subagent:spec-oracle"]
    results = [r for r in child_rows if r["event_type"] == "tool_result"]
    assert [r["status"] for r in results] == ["error", "success", "error", "success", "success"]


def test_the_blind_prompt_names_the_spec_and_not_the_design(monkeypatch, ctx):
    sink = []
    _patch_model(monkeypatch, [ai("done")], sink)
    with session_scope(ctx):
        subagents.run_role("spec-oracle", ["judge alu"], model_name="m", api_key=None)
    system = sink[0].seen[0][0].content
    assert "You are blind to the design" in system
    assert "- spec.md" in system and "- alu_spec.yaml" in system
    assert "- alu.v" not in system


def test_a_sighted_role_has_no_blindfold(monkeypatch, ctx):
    """verify-tb is the parent's helper, not an oracle: it may read the RTL."""
    sink = []
    _patch_model(monkeypatch, [
        ai("", tool_calls=[{"id": "c1", "name": "read_file", "args": {"filename": "alu.v"}}]),
        ai("done"),
    ], sink)
    with session_scope(ctx):
        subagents.run_role("verify-tb", ["read alu"], model_name="m", api_key=None)
    tool_msgs = [m for m in sink[0].seen[-1] if getattr(m, "type", "") == "tool"]
    assert "assign y" in tool_msgs[0].content
    assert "blind" not in sink[0].seen[0][0].content.lower().split("# procedure")[0]


# --- the role's declared budget -----------------------------------------------

def test_the_oracle_gets_the_budget_its_job_needs(monkeypatch, ctx):
    if os.environ.get("SUBAGENT_RECURSION_CEILING"):
        pytest.skip("overridden in this environment; this pins the shipped default")
    sink = []
    _patch_model(monkeypatch, [ai("", tool_calls=[{"id": "c", "name": "list_files_tool", "args": {}}])], sink)
    with session_scope(ctx):
        out = subagents.run_role("spec-oracle", ["loop"], model_name="m", api_key=None)
    assert "error" in out["children"][0]
    assert len(sink[0].calls) == 32  # recursion_limit 64 = 32 model calls


def test_the_operator_ceiling_caps_a_roles_own_limit(monkeypatch):
    from src.platform_engines.settings import reset_settings_cache

    monkeypatch.setenv("SUBAGENT_RECURSION_CEILING", "10")
    reset_settings_cache()
    try:
        assert subagents._recursion_limit({"recursion_limit": 64}) == 10
        assert subagents._recursion_limit({}) == 24 or os.environ.get("SUBAGENT_RECURSION_LIMIT")
    finally:
        monkeypatch.delenv("SUBAGENT_RECURSION_CEILING")
        reset_settings_cache()


# --- the data file -------------------------------------------------------------

def test_the_shipped_oracle_role_is_blind():
    role = tc.subagent_roles()["spec-oracle"]
    assert role["blind"] is True
    # Its procedure is a shipped skill (names come from the data, never typed
    # here: tests/test_skills.py forbids a second list of skill names).
    from src.utils.skills import skills_by_name

    assert set(role["skills"]) <= set(skills_by_name())


@pytest.mark.parametrize("extra, message", [
    ("    blind: yes-please\n", "'blind' must be true or false"),
    ("    recursion_limit: 1\n", "'recursion_limit' must be an integer"),
    ("    recursion_limit: lots\n", "'recursion_limit' must be an integer"),
])
def test_malformed_role_keys_fail_loudly(tmp_path, extra, message):
    skill = tc.subagent_roles()["spec-oracle"]["skills"][0]
    path = tmp_path / "sets.yaml"
    path.write_text(
        "tool_sets:\n"
        "  s:\n"
        "    surface: agent\n"
        "    categories: [essential]\n"
        "subagents:\n"
        "  r:\n"
        "    tool_set: s\n"
        f"    skills: [{skill}]\n" + extra,
        encoding="utf-8",
    )
    with pytest.raises(tc.ToolSetError) as exc:
        tc.subagent_roles(path=str(path))
    assert message in str(exc.value)


# --- every spelling the tools accept is judged as the tools resolve it ----------

@pytest.fixture
def nested(workspace):
    """The parent's checks in subdirectories, where the tools find them by
    basename, absolute path or import name."""
    verif = os.path.join(workspace, "verif")
    os.makedirs(verif)
    for name, text in (("dut_tb.v", "module dut_tb; endmodule\n"),
                       ("test_dut.py", "# parent's cocotb\n"),
                       ("dut.sby", "[options]\n")):
        with open(os.path.join(verif, name), "w", encoding="utf-8") as fh:
            fh.write(text)
    return workspace


def test_a_basename_that_resolves_into_a_subdirectory_is_judged_by_where_it_lands(nested):
    blind = bf.Blindfold(nested)
    assert blind.refusal("run_simulation", {"verilog_files": ["alu.v", "dut_tb.v"]})
    assert blind.refusal("sby_tool", {"sby_file": "dut.sby"})
    assert blind.refusal("sby_tool", {"sby_file": "dut"})


def test_an_absolute_path_inside_the_workspace_is_judged_too(nested):
    blind = bf.Blindfold(nested)
    absolute = os.path.join(nested, "verif", "dut_tb.v")
    assert blind.refusal("linter_tool", {"verilog_files": ["alu.v", absolute]})


def test_a_dotted_cocotb_module_is_the_file_it_imports(nested):
    blind = bf.Blindfold(nested)
    for spelling in ("verif.test_dut", "verif/test_dut", "verif.test_dut.py"):
        assert blind.refusal("cocotb_tool", {"python_module": spelling, "top_module": "alu",
                                             "verilog_files": ["alu.v"]}), spelling


def test_an_unregistered_testbench_cannot_be_compiled(nested):
    """Not in the manifest's stored file list, but the manifest recognises it
    as a testbench, and only design sources (and the child's own files) may be
    compiled."""
    blind = bf.Blindfold(nested)
    assert "verif/dut_tb.v" not in blind.design_sources
    assert "verif/dut_tb.v" in blind.parent_testbenches
    assert blind.refusal("run_simulation", {"verilog_files": ["alu.v", "verif/dut_tb.v"]})
    assert blind.refusal("run_simulation", {"verilog_files": ["alu.v"]}) is None


def test_a_failed_write_is_not_recorded_as_the_childs_file(workspace):
    from langchain_core.messages import ToolMessage

    blind = bf.Blindfold(workspace)
    blind.record("write_file", {"filename": "x.v"}, ToolMessage(
        content="Error: Access denied", tool_call_id="c", name="write_file"))
    assert "x.v" not in blind.written
    blind.record("write_file", {"filename": "y.v"}, ToolMessage(
        content="Successfully wrote to y.v", tool_call_id="c", name="write_file"))
    assert "y.v" in blind.written


def test_a_workspace_too_big_to_snapshot_fails_closed(workspace):
    with pytest.raises(bf.BlindfoldUnavailable):
        bf.snapshot(workspace, limit=3)


def test_a_child_that_cannot_be_blindfolded_never_runs(monkeypatch, ctx):
    sink = []
    _patch_model(monkeypatch, [ai("done")], sink)
    monkeypatch.setattr(bf, "SNAPSHOT_LIMIT", 3)
    monkeypatch.setattr(bf.snapshot, "__defaults__", (3,))
    with session_scope(ctx):
        out = subagents.run_role("spec-oracle", ["judge"], model_name="m", api_key=None)
    assert "more than 3 files" in out["children"][0]["error"]
    assert sink == []  # no model was ever built, so nothing was spent
