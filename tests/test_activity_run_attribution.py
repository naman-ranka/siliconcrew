"""Activity rows belong to the right run and the right actor.

Found by the Dec 2026 persona test of the Bench UI: a post-synthesis sim was
labelled with the synth run it read (so a failed sim showed a green check and
"Open waveform" opened the synth run), a file listing that mentioned
sim_runs/sim_0001 was tagged as sim_0001, and the orchestrator's completion
events were credited to "agent".
"""
import json

from src.api.activity import build_activity_events


def _pair(tool, args, result, source="api_ws", status="success"):
    return [
        {"event_type": "tool_call", "source": source, "tool": tool, "tool_call_id": "c1",
         "ts": "2026-12-11T00:00:00+00:00", "arguments": args},
        {"event_type": "tool_result", "source": source, "tool": tool, "tool_call_id": "c1",
         "ts": "2026-12-11T00:00:01+00:00", "status": status, "result": result},
    ]


def test_post_synth_sim_is_labelled_with_its_own_run_not_the_netlist_run():
    result = json.dumps({"run_id": "sim_0004", "status": "failed",
                         "resolved_run_id": "synth_0001"})
    ev = build_activity_events(_pair("run_simulation", {"run_id": "synth_0001"}, result))[0]
    assert ev["runId"] == "sim_0004"


def test_running_post_synth_sim_is_not_labelled_with_the_netlist_run():
    rec = _pair("run_simulation", {"run_id": "synth_0001"}, "")[:1]
    assert build_activity_events(rec)[0]["runId"] is None


def test_listing_that_mentions_a_run_is_not_that_run():
    result = "rtl/fifo.v\nsim_runs/sim_0001/dump.vcd\n"
    ev = build_activity_events(_pair("list_files_tool", {}, result))[0]
    assert ev["runId"] is None


def test_reader_with_a_run_argument_keeps_it():
    ev = build_activity_events(_pair("get_synthesis_metrics", {"run_id": "synth_0002"},
                                     "synth_0003 is newer"))[0]
    assert ev["runId"] == "synth_0002"


def test_system_completion_is_not_credited_to_the_agent():
    rec = {"event_type": "tool_result", "source": "system", "tool": "synthesis_run",
           "tool_call_id": "completion:synth_0004", "ts": "2026-12-11T00:00:00+00:00",
           "status": "error", "result": "synth_0004 failed", "arguments": {"run_id": "synth_0004"}}
    ev = build_activity_events([rec])[0]
    assert ev["source"] == "system"
    assert ev["runId"] == "synth_0004"
