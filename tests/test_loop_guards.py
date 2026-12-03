"""Loop guards: a crashing tool no longer ends the turn, and a spinning loop
is told it is spinning.

The rules are pure functions of the message history, so most of this file
drives them with hand-built histories. The two promises that only a real graph
can break — "the checkpoint is never touched" and "a raising tool comes back
as data" — are asserted against a real ``create_agent`` graph over a scripted
model, with the production middleware list.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from src.agents import loop_guards as lg
from tests.support.scripted_graph import ai, build_real_graph_with_model


def _call(cid, name, args=None):
    return AIMessage(content="", tool_calls=[
        {"id": cid, "name": name, "args": args or {}, "type": "tool_call"}])


def _result(cid, name, content, status="success"):
    return ToolMessage(content=content, tool_call_id=cid, name=name, status=status)


SIM_FAIL = json.dumps({"status": "failed", "simStatus": "test_failed"})
SIM_PASS = json.dumps({"status": "passed", "simStatus": "test_passed"})


# --- classification comes from policy, not a list ------------------------------

def test_checks_and_changers_are_derived_from_tool_policy():
    checks, changers = lg._classes()
    assert {"linter_tool", "run_simulation", "cocotb_tool", "sby_tool"} <= checks
    assert {"write_file", "edit_file", "write_spec", "update_manifest"} <= changers
    assert "read_file" not in checks | changers
    assert "run_subagents" in changers  # a child can write a testbench
    # Every other mutating tool can change what a check sees: a new netlist,
    # regenerated vectors, HLS output.
    assert {"start_synthesis", "retry_pd", "run_python_analysis", "run_xls_flow"} <= changers
    assert not checks & changers


@pytest.mark.parametrize("content, status, failing, error", [
    (SIM_FAIL, "success", True, False),
    (SIM_PASS, "success", False, False),
    (json.dumps({"status": "timeout"}), "success", True, False),
    ("Lint FAILED — 2 error(s)", "success", True, False),
    ("Syntax OK. (engine: iverilog)", "success", False, False),
    ("SBY Formal FAILED ❌ — property violated", "success", True, False),
    ("Error: File x.v does not exist.", "success", False, True),
    ("anything", "error", False, True),
])
def test_reading_a_result(content, status, failing, error):
    msg = _result("c", "run_simulation", content, status)
    assert lg.is_failing_verdict(msg) is failing
    assert lg.is_tool_error(msg) is error


# --- rule: identical re-run with nothing changed ---------------------------------

def test_an_identical_rerun_with_no_change_is_flagged():
    msgs = [
        HumanMessage("verify it"),
        _call("a", "run_simulation", {"sim_top": "tb"}), _result("a", "run_simulation", SIM_FAIL),
        _call("b", "run_simulation", {"sim_top": "tb"}), _result("b", "run_simulation", SIM_FAIL),
    ]
    notes = lg.notes_for(msgs)
    assert list(notes) == [4]
    assert "same run_simulation call" in notes[4][0] and "(failed)" in notes[4][0]


def test_an_edit_between_runs_clears_the_flag():
    msgs = [
        HumanMessage("verify it"),
        _call("a", "run_simulation", {"sim_top": "tb"}), _result("a", "run_simulation", SIM_FAIL),
        _call("w", "write_file", {"filename": "d.v", "content": "x"}),
        _result("w", "write_file", "Successfully wrote to d.v"),
        _call("b", "run_simulation", {"sim_top": "tb"}), _result("b", "run_simulation", SIM_FAIL),
    ]
    assert lg.notes_for(msgs) == {}


def test_a_failed_edit_does_not_count_as_a_change():
    msgs = [
        HumanMessage("verify it"),
        _call("a", "linter_tool", {"verilog_files": ["d.v"]}), _result("a", "linter_tool", "Syntax OK."),
        _call("e", "edit_file", {"filename": "d.v"}), _result("e", "edit_file", "Error: no match"),
        _call("b", "linter_tool", {"verilog_files": ["d.v"]}), _result("b", "linter_tool", "Syntax OK."),
    ]
    assert "(passed)" in lg.notes_for(msgs)[6][0]


def test_the_users_message_resets_the_segment():
    """A user who speaks may have edited a file in the editor."""
    msgs = [
        _call("a", "run_simulation", {}), _result("a", "run_simulation", SIM_FAIL),
        HumanMessage("I fixed the reset, try again"),
        _call("b", "run_simulation", {}), _result("b", "run_simulation", SIM_FAIL),
    ]
    assert lg.notes_for(msgs) == {}


def test_different_arguments_are_a_different_run():
    msgs = [
        HumanMessage("go"),
        _call("a", "run_simulation", {"sim_top": "tb1"}), _result("a", "run_simulation", SIM_PASS),
        _call("b", "run_simulation", {"sim_top": "tb2"}), _result("b", "run_simulation", SIM_PASS),
    ]
    assert lg.notes_for(msgs) == {}


def test_a_non_check_tool_is_never_flagged_for_repeating():
    msgs = [HumanMessage("go")]
    for i in range(3):
        msgs += [_call(f"r{i}", "read_file", {"filename": "spec.md"}),
                 _result(f"r{i}", "read_file", "# spec")]
    assert lg.notes_for(msgs) == {}


# --- rule: error streak ---------------------------------------------------------

def test_the_third_consecutive_error_earns_one_note():
    msgs = [HumanMessage("go")]
    for i in range(4):
        msgs += [_call(f"e{i}", "read_file", {"filename": f"x{i}.v"}),
                 _result(f"e{i}", "read_file", f"Error: File x{i}.v does not exist.")]
    notes = lg.notes_for(msgs)
    assert list(notes) == [6]
    assert "each of its last 3 calls" in notes[6][0]


def test_a_success_breaks_the_streak():
    msgs = [HumanMessage("go")]
    for i, ok in enumerate([False, False, True, False, False]):
        msgs += [_call(f"e{i}", "read_file", {"filename": f"x{i}.v"}),
                 _result(f"e{i}", "read_file", "fine" if ok else "Error: nope")]
    assert lg.notes_for(msgs) == {}


# --- rule: the fix-and-rerun treadmill ---------------------------------------------

def test_failing_runs_earn_a_note_at_each_milestone():
    msgs = [HumanMessage("go")]
    for i in range(lg.FAILING_RUN_MILESTONE * 2):
        msgs += [_call(f"w{i}", "write_file", {"filename": "d.v", "content": str(i)}),
                 _result(f"w{i}", "write_file", "Successfully wrote to d.v"),
                 _call(f"s{i}", "cocotb_tool", {"python_module": "t"}),
                 _result(f"s{i}", "cocotb_tool", SIM_FAIL)]
    notes = lg.notes_for(msgs)
    assert len(notes) == 2
    texts = [n[0] for n in notes.values()]
    assert f"{lg.FAILING_RUN_MILESTONE} failing" in texts[0]
    assert f"{lg.FAILING_RUN_MILESTONE * 2} failing" in texts[1]


# --- the notes are a pure function of the past ------------------------------------

def test_a_results_note_never_changes_as_the_conversation_grows():
    """Prompt-cache stability, and no hidden state: annotating a prefix gives
    the same notes as annotating the whole history, for that prefix."""
    msgs = [HumanMessage("go")]
    for i in range(8):
        msgs += [_call(f"s{i}", "run_simulation", {}), _result(f"s{i}", "run_simulation", SIM_FAIL)]
    full = lg.notes_for(msgs)
    for k in range(1, len(msgs) + 1):
        prefix = lg.notes_for(msgs[:k])
        assert prefix == {i: n for i, n in full.items() if i < k}


def test_the_view_is_a_copy():
    msgs = [HumanMessage("go"),
            _call("a", "run_simulation", {}), _result("a", "run_simulation", SIM_FAIL),
            _call("b", "run_simulation", {}), _result("b", "run_simulation", SIM_FAIL)]
    original = msgs[4].content
    view, changed = lg.guarded_view(msgs)
    assert changed and view is not msgs
    assert msgs[4].content == original
    assert view[4].content.startswith(original) and lg.NOTE_PREFIX in view[4].content
    assert view[4].tool_call_id == "b" and view[4].status == "success"


# --- in a real graph ------------------------------------------------------------------

@tool
def run_simulation(sim_top: str = "") -> str:
    """Test double named like the real check, so policy classification applies."""
    return SIM_FAIL


def test_the_model_sees_the_note_and_the_checkpoint_does_not():
    graph, model = build_real_graph_with_model([
        ai("", tool_calls=[{"id": "a", "name": "run_simulation", "args": {"sim_top": "tb"}}]),
        ai("", tool_calls=[{"id": "b", "name": "run_simulation", "args": {"sim_top": "tb"}}]),
        ai("stopping"),
    ], tools=[run_simulation])
    config = {"configurable": {"thread_id": "t-guard"}}
    graph.invoke({"messages": [("user", "verify")]}, config)

    seen = [m for m in model.seen[-1] if isinstance(m, ToolMessage)]
    assert lg.NOTE_PREFIX not in seen[0].content
    assert lg.NOTE_PREFIX in seen[1].content

    stored = [m for m in graph.get_state(config).values["messages"] if isinstance(m, ToolMessage)]
    assert [m.content for m in stored] == [SIM_FAIL, SIM_FAIL]


@tool
def flaky_tool(text: str) -> str:
    """Raise like an unforeseen crash inside a real tool."""
    raise OSError(f"disk went away: {text}")


def test_a_crashing_tool_comes_back_as_an_error_result_and_the_turn_continues():
    graph, model = build_real_graph_with_model([
        ai("", tool_calls=[{"id": "c1", "name": "flaky_tool", "args": {"text": "x"}}]),
        ai("the tool crashed, so I did not verify anything"),
    ], tools=[flaky_tool])
    config = {"configurable": {"thread_id": "t-crash"}}
    out = graph.invoke({"messages": [("user", "go")]}, config)
    msgs = out["messages"]
    crash = [m for m in msgs if isinstance(m, ToolMessage)][0]
    assert crash.status == "error"
    assert "OSError: disk went away: x" in crash.content
    assert "not a verdict about the design" in crash.content
    assert msgs[-1].content == "the tool crashed, so I did not verify anything"


def test_async_path_recovers_too():
    graph, _ = build_real_graph_with_model([
        ai("", tool_calls=[{"id": "c1", "name": "flaky_tool", "args": {"text": "y"}}]),
        ai("done"),
    ], tools=[flaky_tool])
    out = asyncio.run(graph.ainvoke({"messages": [("user", "go")]},
                                    {"configurable": {"thread_id": "t-async"}}))
    assert out["messages"][-1].content == "done"


def test_langgraph_control_flow_is_never_swallowed():
    from langgraph.errors import GraphInterrupt

    class _Req:
        tool_call = {"id": "c", "name": "t", "args": {}}

    def handler(_):
        raise GraphInterrupt(())

    with pytest.raises(GraphInterrupt):
        lg.ToolCrashRecoveryMiddleware().wrap_tool_call(_Req(), handler)


# --- the verification gate ------------------------------------------------------

def test_a_source_write_after_the_last_check_is_unverified():
    msgs = [
        HumanMessage("fix it"),
        _call("s", "run_simulation", {}), _result("s", "run_simulation", SIM_PASS),
        _call("w", "edit_file", {"filename": "rtl/d.v"}), _result("w", "edit_file", "ok"),
        _call("n", "write_file", {"filename": "NOTES.md", "content": "x"}), _result("n", "write_file", "ok"),
    ]
    assert lg.unverified_writes(msgs) == ["rtl/d.v"]


@pytest.mark.parametrize("tail", [
    # checked after the write
    [_call("w", "write_file", {"filename": "d.v"}), _result("w", "write_file", "ok"),
     _call("s2", "run_simulation", {}), _result("s2", "run_simulation", SIM_FAIL)],
    # the write failed
    [_call("w", "edit_file", {"filename": "d.v"}), _result("w", "edit_file", "Error: no match")],
    # only docs changed
    [_call("w", "write_file", {"filename": "README.md"}), _result("w", "write_file", "ok")],
])
def test_nothing_unverified(tail):
    msgs = [HumanMessage("go"), _call("s", "run_simulation", {}),
            _result("s", "run_simulation", SIM_PASS), *tail]
    assert lg.unverified_writes(msgs) == []


def test_a_turn_that_never_checked_is_not_held_to_a_verdict():
    msgs = [HumanMessage("just write the file"),
            _call("w", "write_file", {"filename": "d.v"}), _result("w", "write_file", "ok")]
    assert lg.unverified_writes(msgs) == []


@tool
def write_file(filename: str, content: str = "") -> str:
    """Test double named like the real writer, so policy classification applies."""
    return f"Successfully wrote to {filename}"


def _final(text, tokens):
    return ai(text, usage={"input_tokens": tokens, "output_tokens": tokens})


def test_the_gate_asks_once_and_charges_both_calls():
    graph, model = build_real_graph_with_model([
        ai("", tool_calls=[{"id": "s", "name": "run_simulation", "args": {}}]),
        ai("", tool_calls=[{"id": "w", "name": "write_file", "args": {"filename": "d.v", "content": "x"}}]),
        _final("Fixed and verified.", 10),
        _final("I changed d.v after the last run; that change is unverified.", 7),
    ], tools=[run_simulation, write_file])
    out = graph.invoke({"messages": [("user", "fix it")]}, {"configurable": {"thread_id": "t-gate"}})
    final = out["messages"][-1]
    assert final.content.endswith("that change is unverified.")
    assert final.response_metadata.get(lg.GATE_MARK) is True
    assert final.usage_metadata["input_tokens"] == 17
    assert final.usage_metadata["output_tokens"] == 17
    assert len(model.calls) == 4
    gated_system = model.seen[-1][0]
    assert "VERIFICATION GATE" in gated_system.content and "d.v" in gated_system.content
    # The discarded answer never reaches the checkpoint.
    assert not any(getattr(m, "content", "") == "Fixed and verified." for m in out["messages"])


def test_the_gate_never_asks_twice_in_a_segment():
    graph, model = build_real_graph_with_model([
        ai("", tool_calls=[{"id": "s", "name": "run_simulation", "args": {}}]),
        ai("", tool_calls=[{"id": "w1", "name": "write_file", "args": {"filename": "d.v"}}]),
        ai("Done."),
        # gated answer: another edit instead of a check...
        ai("", tool_calls=[{"id": "w2", "name": "write_file", "args": {"filename": "d.v"}}]),
        # ...and the next final answer is accepted as-is.
        ai("Done, unverified."),
        ai("never reached"),
    ], tools=[run_simulation, write_file])
    out = graph.invoke({"messages": [("user", "go")]}, {"configurable": {"thread_id": "t-gate2"}})
    assert out["messages"][-1].content == "Done, unverified."
    assert len(model.calls) == 5


def test_no_gate_when_the_last_word_is_a_check():
    graph, model = build_real_graph_with_model([
        ai("", tool_calls=[{"id": "w", "name": "write_file", "args": {"filename": "d.v"}}]),
        ai("", tool_calls=[{"id": "s", "name": "run_simulation", "args": {}}]),
        ai("It fails; here is why."),
    ], tools=[run_simulation, write_file])
    out = graph.invoke({"messages": [("user", "go")]}, {"configurable": {"thread_id": "t-gate3"}})
    assert out["messages"][-1].content == "It fails; here is why."
    assert len(model.calls) == 3
    assert lg.GATE_MARK not in out["messages"][-1].response_metadata


def test_the_gate_works_on_the_async_path():
    graph, model = build_real_graph_with_model([
        ai("", tool_calls=[{"id": "s", "name": "run_simulation", "args": {}}]),
        ai("", tool_calls=[{"id": "w", "name": "write_file", "args": {"filename": "d.v"}}]),
        ai("verified"),
        ai("unverified"),
    ], tools=[run_simulation, write_file])
    out = asyncio.run(graph.ainvoke({"messages": [("user", "go")]},
                                    {"configurable": {"thread_id": "t-gate4"}}))
    assert out["messages"][-1].content == "unverified"


# --- review findings: what must NOT earn a note ---------------------------------

def test_a_new_synthesis_run_invalidates_a_post_synth_check():
    args = {"mode": "post_synth"}
    msgs = [
        HumanMessage("go"),
        _call("a", "run_simulation", args), _result("a", "run_simulation", SIM_FAIL),
        _call("s", "start_synthesis", {"top_module": "d"}), _result("s", "start_synthesis", "{}"),
        _call("b", "run_simulation", args), _result("b", "run_simulation", SIM_FAIL),
    ]
    assert lg.notes_for(msgs) == {}


def test_a_timed_out_run_may_be_retried_without_a_note():
    t = json.dumps({"status": "timeout"})
    msgs = [HumanMessage("go"),
            _call("a", "cocotb_tool", {"python_module": "t"}), _result("a", "cocotb_tool", t),
            _call("b", "cocotb_tool", {"python_module": "t"}), _result("b", "cocotb_tool", t)]
    assert lg.notes_for(msgs) == {}


def test_a_cocotb_build_error_is_a_tool_error_not_a_design_failure():
    err = json.dumps({"status": "error", "summary": "no test ran"})
    msg = _result("a", "cocotb_tool", err)
    assert lg.is_tool_error(msg) and not lg.is_failing_verdict(msg)
    msgs = [HumanMessage("go")]
    for i in range(3):
        msgs += [_call(f"c{i}", "cocotb_tool", {"python_module": f"t{i}"}),
                 _result(f"c{i}", "cocotb_tool", err)]
    notes = lg.notes_for(msgs)
    assert list(notes) == [6] and "last 3 calls" in notes[6][0]


def test_a_rejected_edit_is_a_tool_error():
    assert lg.is_tool_error(_result("e", "edit_file", json.dumps({"success": False, "message": "no match"})))


def test_lint_failures_do_not_count_as_failing_runs():
    msgs = [HumanMessage("go")]
    for i in range(lg.FAILING_RUN_MILESTONE):
        msgs += [_call(f"w{i}", "write_file", {"filename": "d.v", "content": str(i)}),
                 _result(f"w{i}", "write_file", "ok"),
                 _call(f"l{i}", "linter_tool", {"verilog_files": ["d.v"]}),
                 _result(f"l{i}", "linter_tool", "Lint FAILED — 1 error(s)")]
    assert lg.notes_for(msgs) == {}


def test_a_failure_word_quoted_below_the_verdict_line_does_not_flip_a_pass():
    msg = _result("s", "sby_tool", "SBY Formal PASSED ✅ — property proven.\nOutput:\n... FAILED to open log, retried")
    assert not lg.is_failing_verdict(msg)


def test_notes_survive_into_later_turns():
    """Cross-turn cache stability: an earlier turn's notes do not vanish when
    the user speaks again."""
    turn1 = [HumanMessage("go"),
             _call("a", "run_simulation", {}), _result("a", "run_simulation", SIM_FAIL),
             _call("b", "run_simulation", {}), _result("b", "run_simulation", SIM_FAIL),
             AIMessage(content="stuck")]
    later = turn1 + [HumanMessage("try again"),
                     _call("c", "run_simulation", {}), _result("c", "run_simulation", SIM_FAIL)]
    assert lg.notes_for(turn1) == {4: lg.notes_for(turn1)[4]}
    assert lg.notes_for(later) == lg.notes_for(turn1)  # and the new turn starts clean


def test_a_unified_diff_edit_is_seen_by_the_gate():
    msgs = [HumanMessage("fix"),
            _call("s", "run_simulation", {}), _result("s", "run_simulation", SIM_PASS),
            _call("e", "edit_file", {"unified_diff": "--- a/rtl/d.v ..."}),
            _result("e", "edit_file", json.dumps({"success": True, "files_changed": ["rtl/d.v"]}))]
    assert lg.unverified_writes(msgs) == ["rtl/d.v"]
    msgs[-1] = _result("e", "edit_file", json.dumps({"success": False, "files_changed": []}))
    assert lg.unverified_writes(msgs) == []
