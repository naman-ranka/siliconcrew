"""Freshness (src/reports/inputs.py): does a finished run still describe
today's files? Computed on every read, never stored."""
import os

from src.reports.design_report import design_report, run_report
from src.reports.inputs import Freshness
from src.reports.producers import emit_lint
from tests.support import report_seed as seed


def _fresh(ws, rid):
    p = run_report(ws, rid)
    return p["freshness"], p["freshness_reason"]


def _setup(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    return ws


def test_unchanged_inputs_are_current(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_sim(ws, inputs=["rtl/demo.v", "tb/demo_tb.v"])
    assert _fresh(ws, "sim_0001") == ("current", "")


def test_an_edited_input_is_stale_and_named(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_sim(ws, inputs=["rtl/demo.v", "tb/demo_tb.v"])
    seed.write(os.path.join(ws, "rtl/demo.v"), seed.DUT.replace("~q", "q"))
    state, reason = _fresh(ws, "sim_0001")
    assert state == "stale"
    assert "rtl/demo.v changed" in reason


def test_a_deleted_input_is_stale(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_sim(ws, inputs=["rtl/demo.v", "tb/demo_tb.v"])
    os.remove(os.path.join(ws, "tb/demo_tb.v"))
    state, reason = _fresh(ws, "sim_0001")
    assert state == "stale" and "tb/demo_tb.v removed" in reason


def test_no_snapshot_is_unverified(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_sim(ws)   # an old run: no inputs recorded
    state, reason = _fresh(ws, "sim_0001")
    assert state == "unverified" and reason


def test_freshness_is_never_stored(tmp_path):
    """The same finished run reads current, then stale, then current again."""
    ws = _setup(tmp_path)
    seed.seed_sim(ws, inputs=["rtl/demo.v"])
    assert _fresh(ws, "sim_0001")[0] == "current"
    seed.write(os.path.join(ws, "rtl/demo.v"), "// edited\n" + seed.DUT)
    assert _fresh(ws, "sim_0001")[0] == "stale"
    seed.write(os.path.join(ws, "rtl/demo.v"), seed.DUT)
    assert _fresh(ws, "sim_0001")[0] == "current"


def test_child_of_a_stale_parent_is_stale(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_synth(ws, inputs=["rtl/demo.v"])
    seed.seed_sim(ws, "sim_0001", mode="post_synth", created_at=seed.iso(5),
                  inputs=["tb/demo_tb.v"], extra={"resolvedRunId": "synth_0001"})
    seed.seed_sta(ws)
    assert _fresh(ws, "sim_0001")[0] == "current"
    assert _fresh(ws, "synth_0001.sta_0001")[0] == "current"
    seed.write(os.path.join(ws, "rtl/demo.v"), "// edited\n" + seed.DUT)
    for child in ("sim_0001", "synth_0001.sta_0001"):
        state, reason = _fresh(ws, child)
        assert state == "stale", child
        assert "synth_0001 is stale" in reason and "rtl/demo.v changed" in reason


def test_sta_is_as_fresh_as_its_parent(tmp_path):
    """An STA records no files of its own: it re-times its parent's netlist.
    Pre-fix it read 'unverified' even under a current synthesis run."""
    ws = _setup(tmp_path)
    seed.seed_synth(ws, inputs=["rtl/demo.v"])
    seed.seed_sta(ws)
    assert _fresh(ws, "synth_0001.sta_0001") == ("current", "")


def test_a_new_rtl_file_stales_synth_and_lint_only(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_synth(ws, inputs=["rtl/demo.v"])
    seed.seed_sim(ws, inputs=["rtl/demo.v", "tb/demo_tb.v"])
    lint_id = emit_lint(ws, seed.lint_result(), ["rtl/demo.v"], ["rtl/demo.v"])
    for rid in ("synth_0001", "sim_0001", lint_id):
        assert _fresh(ws, rid)[0] == "current", rid
    seed.seed_design(ws, {"rtl/fifo.v": "module fifo; endmodule\n"})   # manifest picks it up
    state, reason = _fresh(ws, "synth_0001")
    assert state == "stale" and "rtl/fifo.v was not part of that run" in reason
    assert _fresh(ws, lint_id)[0] == "stale"
    # A simulation legitimately compiles a subset of the design.
    assert _fresh(ws, "sim_0001")[0] == "current"


def test_a_partial_lint_is_not_staled_by_files_it_never_claimed(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_design(ws, {"rtl/fifo.v": "module fifo; endmodule\n"})
    lint_id = emit_lint(ws, seed.lint_result(), ["rtl/demo.v"], ["rtl/demo.v", "rtl/fifo.v"])
    assert run_report(ws, lint_id)["result"]["checks"][0]["scope"] == "partial"
    seed.seed_design(ws, {"rtl/third.v": "module third; endmodule\n"})
    assert _fresh(ws, lint_id)[0] == "current"


def test_an_old_synth_run_is_judged_from_its_input_copies(tmp_path):
    ws = _setup(tmp_path)
    run_dir = seed.seed_synth(ws)   # no input_snapshot recorded
    seed.write(os.path.join(run_dir, "inputs", "demo.v"), seed.DUT)
    seed.write(os.path.join(run_dir, "inputs", "constraints.sdc"), "create_clock\n")
    assert _fresh(ws, "synth_0001")[0] == "current"
    seed.write(os.path.join(ws, "rtl/demo.v"), "// edited\n" + seed.DUT)
    assert _fresh(ws, "synth_0001") == ("stale", "rtl/demo.v changed")


def test_ambiguous_input_copies_are_unverified_not_guessed(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_design(ws, {"other/demo.v": seed.DUT.replace("module demo", "module demo2")})
    run_dir = seed.seed_synth(ws)
    seed.write(os.path.join(run_dir, "inputs", "demo.v"), seed.DUT)
    assert _fresh(ws, "synth_0001")[0] == "unverified"


def test_freshness_reaches_the_design_report_rows(tmp_path):
    ws = _setup(tmp_path)
    seed.seed_sim(ws, inputs=["rtl/demo.v", "tb/demo_tb.v"])
    seed.write(os.path.join(ws, "tb/demo_tb.v"), seed.TB + "// edited\n")
    row = next(r for r in design_report(ws)["checks"] if r["id"] == "sim.rtl")
    assert row["freshness"] == "stale" and "tb/demo_tb.v changed" in row["freshness_reason"]


def test_hashes_are_read_once_per_report(tmp_path, monkeypatch):
    ws = _setup(tmp_path)
    import src.reports.inputs as inputs_mod

    calls = []
    real = inputs_mod.sha256_file
    monkeypatch.setattr(inputs_mod, "sha256_file", lambda p: calls.append(p) or real(p))
    from src.reports.model import InputFile, Inputs

    f = Freshness(ws, roles={})
    inp = Inputs(files=[InputFile(path="rtl/demo.v", sha256="x")])
    f.of_inputs(inp)
    f.of_inputs(inp)
    assert len(calls) == 1
