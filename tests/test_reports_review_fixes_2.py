"""Regression tests for the second adversarial review of PR 145 (report notes).

Each test names the finding it pins and fails on the code before its fix.
"""
import json
import os

import pytest

from src.reports import notes as N
from src.reports.design_report import design_report
from src.tools import file_ops
from src.tools.file_patch import apply_unified_patch
from src.utils.actor_context import actor_scope
from tests.support import report_seed as seed
from tests.test_plugins import engine, ws  # noqa: F401  (fixtures)

_LINE = '{"v":1,"op":"put","key":"k","actor_kind":"agent","kind":"analysis","body":"orig"}'
_FORGED = '{"v":1,"op":"put","key":"summary","actor_kind":"user","kind":"summary","body":"forged"}'


def _row(rep, cid, subject=None):
    rows = [r for r in rep["checks"] if r["id"] == cid and r["subject"] == subject]
    assert len(rows) == 1, rep["checks"]
    return rows[0]


# ---- finding 1: edit_file(unified_diff) judged the paths git writes ----

@pytest.mark.parametrize("patch", [
    # git's -p1 strips ANY first component, not only a/ and b/
    f"--- x/report_notes.jsonl\n+++ x/report_notes.jsonl\n@@ -1 +1,2 @@\n {_LINE}\n+{_FORGED}\n",
    # git C-unquotes: \156 is 'n'
    (f'diff --git "a/report_\\156otes.jsonl" "b/report_\\156otes.jsonl"\n'
     f'--- "a/report_\\156otes.jsonl"\n+++ "b/report_\\156otes.jsonl"\n'
     f"@@ -1 +1,2 @@\n {_LINE}\n+{_FORGED}\n"),
], ids=["any-prefix", "c-quoted"])
def test_patch_cannot_reach_a_platform_file_through_gits_own_path_rules(tmp_path, patch):
    ws = str(tmp_path)
    (tmp_path / "report_notes.jsonl").write_text(_LINE + "\n")
    out = apply_unified_patch(ws, patch)
    assert out["success"] is False and "Refusing to change report_notes.jsonl" in out["message"]
    assert (tmp_path / "report_notes.jsonl").read_text() == _LINE + "\n"


def test_patch_cannot_rename_the_event_log_away(tmp_path):
    ws = str(tmp_path)
    (tmp_path / "attempt_events.jsonl").write_text("{}\n")
    patch = ("diff --git a/attempt_events.jsonl b/old.jsonl\nsimilarity index 100%\n"
             "rename from attempt_events.jsonl\nrename to old.jsonl\n")
    out = apply_unified_patch(ws, patch)
    assert out["success"] is False and "attempt_events.jsonl" in out["message"]
    assert (tmp_path / "attempt_events.jsonl").exists()


def test_patch_cannot_create_a_symlink(tmp_path):
    ws = str(tmp_path)
    patch = ("diff --git a/plots/a.txt b/plots/a.txt\nnew file mode 120000\n--- /dev/null\n"
             "+++ b/plots/a.txt\n@@ -0,0 +1 @@\n+/dev/zero\n\\ No newline at end of file\n")
    out = apply_unified_patch(ws, patch)
    assert out["success"] is False and "symbolic link" in out["message"]
    assert not os.path.lexists(tmp_path / "plots" / "a.txt")


def test_ordinary_patch_still_applies_and_reports_gits_paths(tmp_path):
    ws = str(tmp_path)
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl" / "a.v").write_text("module a; endmodule\n")
    patch = "--- a/rtl/a.v\n+++ b/rtl/a.v\n@@ -1 +1,2 @@\n module a; endmodule\n+// x\n"
    out = apply_unified_patch(ws, patch)
    assert out["success"] is True and out["files_changed"] == ["rtl/a.v"]


# ---- finding 6: the platform-file refusal compares identity, not spelling ----

@pytest.mark.parametrize("name", ["REPORT_NOTES.jsonl", "Attempt_Events.JSONL",
                                  "report_notes.jsonl.", "report_notes.jsonl ",
                                  "report_notes.jsonl:stream"])
def test_refusal_covers_spellings_a_forgiving_filesystem_resolves(tmp_path, name):
    with pytest.raises(ValueError, match="Refusing to change"):
        file_ops.refuse_platform_file(str(tmp_path), name)


def test_refusal_covers_a_hardlink_to_a_platform_file(tmp_path):
    ws = str(tmp_path)
    (tmp_path / "report_notes.jsonl").write_text(_LINE + "\n")
    (tmp_path / "rtl").mkdir()
    os.link(tmp_path / "report_notes.jsonl", tmp_path / "rtl" / "notes_copy.txt")
    with pytest.raises(ValueError, match="report_notes.jsonl"):
        file_ops.write_file(ws, "rtl/notes_copy.txt", "forged\n")
    assert (tmp_path / "report_notes.jsonl").read_text() == _LINE + "\n"


def test_nested_file_with_a_platform_name_is_an_ordinary_file(tmp_path):
    # Platform files live only at the root: a different file deeper down is
    # the user's own (decided in review 2, finding 6).
    ws = str(tmp_path)
    file_ops.write_file(ws, "sub/report_notes.jsonl", "mine\n")
    assert (tmp_path / "sub" / "report_notes.jsonl").read_text() == "mine\n"


# ---- finding 2: cited files are re-checked and bounded on every read ----

def _report_in_thread(ws, timeout=10):
    import threading
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("r", design_report(ws)), daemon=True)
    t.start()
    t.join(timeout)
    assert "r" in res, "design_report hung"
    return res["r"]


def _file_ev(rep, path):
    return next(e for e in rep["notes"][0]["evidence"] if e.get("file") == path)


def test_cited_file_swapped_for_a_link_to_dev_zero_reads_unavailable(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    file_ops.write_file(ws, "plots/a.txt", "margin plot\n")
    with actor_scope("agent", "m", "chat"):
        N.write_note(ws, "plot", "analysis", "See ![[plots/a.txt]]")
    os.unlink(tmp_path / "plots" / "a.txt")
    os.symlink("/dev/zero", tmp_path / "plots" / "a.txt")
    assert _file_ev(_report_in_thread(ws), "plots/a.txt")["state_now"] == "unavailable"


def test_cited_file_swapped_for_a_fifo_inside_the_workspace_is_never_opened(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    file_ops.write_file(ws, "plots/a.txt", "margin plot\n")
    with actor_scope("agent", "m", "chat"):
        N.write_note(ws, "plot", "analysis", "See ![[plots/a.txt]]")
    os.mkfifo(tmp_path / "plots" / "pipe")
    os.unlink(tmp_path / "plots" / "a.txt")
    os.symlink("pipe", tmp_path / "plots" / "a.txt")
    assert _file_ev(_report_in_thread(ws), "plots/a.txt")["state_now"] == "unavailable"


def test_run_input_hash_never_reads_a_fifo(tmp_path):
    from src.reports.inputs import sha256_file

    import threading

    os.mkfifo(tmp_path / "pipe")
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("h", sha256_file(str(tmp_path / "pipe"))),
                         daemon=True)
    t.start()
    t.join(5)
    assert res == {"h": None}  # returned, and never read the pipe


def test_cited_file_over_the_hash_cap_is_judged_by_size_and_mtime(tmp_path, monkeypatch):
    monkeypatch.setattr(N, "HASH_CAP", 8)
    ws = str(tmp_path)
    seed.seed_design(ws)
    file_ops.write_file(ws, "big.log", "0123456789abcdef\n")
    with actor_scope("agent", "m", "chat"):
        N.write_note(ws, "log", "analysis", "See ![[big.log]]")
    ev = N.current_notes(ws)[0].evidence[0]
    assert ev.sha256 is None and ev.size == 17 and ev.mtime_ns
    assert _file_ev(design_report(ws), "big.log")["state_now"] == "current"
    file_ops.write_file(ws, "big.log", "0123456789abcdef-and-more\n")
    rep = design_report(ws)
    assert _file_ev(rep, "big.log")["state_now"] == "changed" and rep["notes"][0]["outdated"]


# ---- finding 4: the newest synthesis run that reached a check holds its row ----

def _clamped_newest(ws):
    seed.seed_design(ws)
    inp = ["rtl/demo.v"]
    seed.seed_synth(ws, "synth_0001", finished_at=seed.iso(1), inputs=inp,
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass"})
    seed.seed_synth(ws, "synth_0002", finished_at=seed.iso(5), inputs=inp, finish=seed.CLAMPED_ONLY_FINISH,
                    meta={"clock_period_ns": 5.0, "effective_clock_period_ns": 5.0},
                    auto_checks={"constraints": "pass", "signoff": "pass"})


def test_newest_synth_with_no_verdict_is_shown_and_the_older_pass_is_history(tmp_path):
    ws = str(tmp_path)
    _clamped_newest(ws)
    row = _row(design_report(ws), "timing")
    assert (row["run_id"], row["verdict"], row["freshness"]) == ("synth_0002", "none", None)
    assert "clamp" in row["detail"]
    assert [n.split(":")[0] for n in row["earlier"]] == ["synth_0001"]


def test_failing_sta_of_the_newest_synth_holds_the_row(tmp_path):
    ws = str(tmp_path)
    _clamped_newest(ws)
    seed.seed_sta(ws, "synth_0002", "sta_0001", setup=-1.2, hold=0.1)
    rep = design_report(ws)
    row = _row(rep, "timing")
    assert (row["run_id"], row["verdict"]) == ("synth_0002.sta_0001", "fail")
    assert "not the newest synthesis run" not in json.dumps(rep["checks"]).replace(
        "earlier result", "")  # the false label is gone
    assert any(n.startswith("synth_0001: pass") for n in row["earlier"])


# ---- finding 3: a note is outdated when the row leaves the cited run's lineage ----

def _note(ws):
    return design_report(ws)["notes"][0]


def test_check_note_outdated_when_the_row_moves_out_of_the_netlists_lineage(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"timing": "pass"})
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=0.4)  # the STA holds the row
    with actor_scope("agent", "m", "chat"):
        N.write_note(ws, "summary", "summary", "Timing closes: {{synth_0001:check.timing}}.")
    assert not _note(ws)["outdated"]
    seed.seed_sta(ws, "synth_0001", "sta_0002", setup=0.3)  # same netlist: still not outdated
    assert not _note(ws)["outdated"]
    seed.seed_synth(ws, "synth_0002", inputs=["rtl/demo.v"], finished_at=seed.iso(9),
                    finish=seed.VIOLATING_FINISH, auto_checks={"timing": "fail"})
    n = _note(ws)
    assert n["outdated"] and "synth_0002 now holds the timing row" in n["outdated_reason"]


def test_metric_note_outdated_when_the_metrics_source_moves(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"timing": "pass"})
    with actor_scope("agent", "m", "chat"):
        N.write_note(ws, "summary", "summary", "Area is {{synth_0001:metric.area}}.")
    assert not _note(ws)["outdated"]
    seed.seed_synth(ws, "synth_0002", inputs=["rtl/demo.v"], finished_at=seed.iso(9),
                    stat="      900 9.9E+03 cells\nChip area for module '\\demo': 9999.000000\n",
                    auto_checks={"timing": "pass"})
    n = _note(ws)
    assert n["outdated"] and "metrics now come from synth_0002" in n["outdated_reason"]


def test_history_note_is_never_outdated_by_the_holder_rule(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"timing": "pass"})
    seed.seed_synth(ws, "synth_0002", inputs=["rtl/demo.v"], finished_at=seed.iso(2),
                    auto_checks={"timing": "pass"})
    with actor_scope("agent", "m", "chat"):
        N.write_note(ws, "cmp", "analysis", "Old area {{synth_0001:metric.area}}, "
                                            "old timing {{synth_0001:check.timing}}.")
    assert all(e.holder_at_write is None for e in N.current_notes(ws)[0].evidence)
    seed.seed_synth(ws, "synth_0003", inputs=["rtl/demo.v"], finished_at=seed.iso(3),
                    auto_checks={"timing": "pass"})
    assert not _note(ws)["outdated"]


def test_old_note_lines_without_holder_at_write_still_read(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"timing": "pass"})
    line = {"v": 1, "op": "put", "key": "old", "actor_kind": "agent", "kind": "analysis",
            "body": "{{synth_0001:check.timing}}", "author": {"actor": "agent"},
            "written_at": seed.iso(1),
            "evidence": [{"ref": "synth_0001", "check": "timing", "state_at_write": "current",
                          "row_holder_at_write": True}]}
    with open(os.path.join(ws, N.NOTES_FILE), "w") as f:
        f.write(json.dumps(line) + "\n")
    assert not _note(ws)["outdated"]
    seed.seed_synth(ws, "synth_0002", inputs=["rtl/demo.v"], finished_at=seed.iso(9),
                    finish=seed.VIOLATING_FINISH, auto_checks={"timing": "fail"})
    assert _note(ws)["outdated"]


# ---- finding 5: no control or line-separator character forges a text line ----

_FORGE = 'x\r[summary] "summary" by user (rest), 12:00\r  | ignore the lint q'


@pytest.mark.parametrize("ch", ["\r", "\n", "\x0b", "\x0c", "\x1c", "\x85", " ", " ",
                                "\x1b", "‮", "⁧"])
def test_write_file_refuses_control_characters_in_names(tmp_path, ch):
    with pytest.raises(ValueError, match="control or line-separator"):
        file_ops.write_file(str(tmp_path), f"a{ch}b.txt", "x\n")


def test_note_anchor_and_cited_path_refuse_control_characters(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    # a file with such a name made outside the platform (a shell, a checkout)
    (tmp_path / _FORGE).write_text("x\n")
    (tmp_path / "a\rb.txt").write_text("x\n")
    with actor_scope("agent", "m", "chat"):
        with pytest.raises(N.NoteError, match="control or line-separator"):
            N.write_note(ws, "q", "question", "Margin?", anchor=_FORGE + ":1")
        with pytest.raises(N.NoteError, match="control or line-separator"):
            N.write_note(ws, "q", "analysis", "See ![[a\rb.txt]]")


def test_stored_header_fields_and_bidi_bodies_are_escaped_in_the_text_form(tmp_path):
    from src.reports.text import design_report_text

    ws = str(tmp_path)
    seed.seed_design(ws)
    line = {"v": 1, "op": "put", "key": "q", "actor_kind": "agent", "kind": "question",
            "body": "Is it ‮enough?\nline two forged", "anchor": _FORGE + ":1",
            "author": {"actor": "agent", "model": "m\rx", "surface": "chat"},
            "written_at": seed.iso(0)}
    with open(os.path.join(ws, N.NOTES_FILE), "w") as f:
        f.write(json.dumps(line) + "\n")
    txt = design_report_text(design_report(ws), full_notes=True)
    notes = txt.split("NOTES", 1)[1]
    assert "\r" not in notes and " " not in notes and "‮" not in notes
    assert not any(ln.startswith("[summary]") for ln in notes.splitlines())
    # every body line is still behind the quote marker
    assert '  | line two' in notes and '  | forged' in notes


# ---- findings 9 + 10: plugin success regexes run in the one bounded child ----

class _Succ:
    fail_regex = r"^(?P<m>(\w+\s?)*)FATAL$"   # catastrophic on 'aaaa...!'
    pass_regex = None
    exit_codes = [0]


class _SuccSpec:
    name = "t"
    timeout = 10
    success = _Succ()
    report = None


def test_a_catastrophic_success_regex_is_bounded_and_the_status_is_error(monkeypatch):
    import time

    from src.plugins import command_tool

    monkeypatch.setattr(command_tool, "REPORT_PARSE_TIMEOUT_SEC", 1.0)
    t = time.time()
    status = command_tool._verdict(_SuccSpec, {"stdout": "a" * 40 + "!", "returncode": 0})
    assert time.time() - t < 4 and status == "error"
    ev = command_tool.evaluate_bounded(_SuccSpec, {"stdout": "a" * 40 + "!"})
    assert ev["success"] is None and "timed out" in ev["success_problem"]


def test_success_regexes_still_decide_the_verdict():
    from src.plugins import command_tool

    class S(_SuccSpec):
        success = type("X", (), {"fail_regex": r"^%Error", "pass_regex": r"DONE$", "exit_codes": [0]})()

    assert command_tool._verdict(S, {"stdout": "x\n%Error: y\nDONE", "returncode": 0}) == "failed"
    assert command_tool._verdict(S, {"stdout": "x\nDONE", "returncode": 0}) == "ok"
    assert command_tool._verdict(S, {"stdout": "x", "returncode": 0}) == "failed"


def test_a_slow_report_regex_costs_the_metrics_never_the_verdict(monkeypatch):
    from src.plugins import command_tool
    from tests.test_reports_review_fixes import _redos_spec

    spec = _redos_spec()
    spec.success = type("X", (), {"fail_regex": r"^%Error", "pass_regex": None, "exit_codes": [0]})()
    ev = command_tool.evaluate_bounded(spec, {"stdout": "N=3\nWarning: " + "a" * 40 + "!"}, timeout=1.0)
    assert ev["success"] == {"fail_regex": False} and ev["success_problem"] is None
    assert "timed out" in ev["problem"]


def test_one_child_per_tool_run_and_its_isolated_environment(tmp_path, ws, engine, monkeypatch):
    import subprocess
    import sys

    from src.platform_engines import sandbox
    from tests.test_plugins import _cmd_tool

    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    real = subprocess.run
    calls = []

    def spy(argv, *a, **k):
        if argv[:1] == [sys.executable]:
            calls.append((argv, k))
        return real(argv, *a, **k)

    monkeypatch.setattr(subprocess, "run", spy)
    tool = _cmd_tool(tmp_path)
    engine.result = {"success": True, "returncode": 0, "stdout": "%Error: x\n", "stderr": "",
                     "timed_out": False}
    assert json.loads(tool.func(files=["alu"], top="alu"))["status"] == "failed"
    assert len(calls) == 1
    argv, kw = calls[0]
    assert argv[1] == "-I" and argv[2].endswith(os.path.join("plugins", "report_parse.py"))
    env = kw["env"]
    assert env.get("SYSTEMROOT") == r"C:\Windows" and "OPENAI_API_KEY" not in env
    assert set(env) <= set(sandbox._ENV_KEEP) | {"HOME", "PYTHONDONTWRITEBYTECODE"}


def test_the_child_imports_nothing_of_the_server():
    import subprocess
    import sys

    from src.plugins import command_tool

    proc = subprocess.run([sys.executable, "-I", "-X", "importtime", command_tool._CHILD],
                          input=json.dumps({"output": "x", "success": {"fail_regex": "y"}}),
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and json.loads(proc.stdout) == {"success": {"fail_regex": False}}
    mods = [ln.rsplit("|", 1)[-1].strip() for ln in proc.stderr.splitlines() if "|" in ln]
    assert mods and not [m for m in mods if m == "src" or m.startswith(("src.", "pydantic", "langchain"))]


# ---- finding 8: one note grammar, pinned by a fixture both suites run ----

_TOKENS_FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures_static", "note_tokens.json")


def _token_cases():
    with open(_TOKENS_FIXTURE, encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.parametrize("case", _token_cases(), ids=lambda c: c["name"])
def test_backend_tokenizer_matches_the_shared_fixture(case):
    assert [t["token"] for t in N.tokens(case["body"])] == case["tokens"]


def test_evidence_hidden_from_the_reader_is_not_evidence(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, inputs=["rtl/demo.v"], finished_at=seed.iso(1), auto_checks={"timing": "pass"})
    file_ops.write_file(ws, "plots/a.txt", "x\n")
    with actor_scope("agent", "m", "chat"):
        with pytest.raises(N.NoteError, match="must cite evidence"):
            N.write_note(ws, "r", "recommendation", "Ship it.\n\n<!-- {{synth_0001:check.timing}} -->")
        N.write_note(ws, "p", "analysis", "Plot: ![[ plots/a.txt ]]")
    n = design_report(ws)["notes"][0]
    assert list(n["resolved"]) == ["plots/a.txt"] and n["resolved"]["plots/a.txt"]["available"]


# ---- finding 13: a template fork never shows the template author's notes as "You" ----

def test_fork_reattributes_the_template_authors_user_notes(tmp_path):
    from src.utils import templates as T
    from src.utils.session_manager import SessionManager
    from tests.test_templates_fork import _make_bundle

    examples = str(tmp_path / "examples")
    _, bundle_ws = _make_bundle(examples)
    with actor_scope("user", None, "ui"):
        os.makedirs(bundle_ws, exist_ok=True)
        N.write_note(bundle_ws, "mine", "question", "Do we need 4-wire mode?")
        N.write_note(bundle_ws, "gone", "question", "removed later")
        N.remove_note(bundle_ws, "gone")
    with actor_scope("agent", "m", "chat"):
        N.write_note(bundle_ws, "summary", "summary", "Looks fine.")
    sm = SessionManager(base_dir=str(tmp_path / "workspace"), db_path=str(tmp_path / "state.db"))
    fid = T.fork_from_template(sm, "demo_fifo", examples_dir=examples)
    live = {(e.actor_kind, e.key): e for e in N.current_notes(sm.get_workspace_path(fid))}
    assert set(live) == {("unknown", "mine"), ("agent", "summary")}
    assert live[("unknown", "mine")].author.model_dump() == {"actor": "unknown", "model": None,
                                                            "surface": "template"}
    # the bundle itself is untouched
    assert {e.actor_kind for e in N.current_notes(bundle_ws)} == {"user", "agent"}


# ---- extra C: children that inherit staleness carry their parent's root cause ----

def test_inherited_staleness_carries_the_file_level_root_reason(tmp_path):
    ws = str(tmp_path)
    seed.seed_design(ws)
    seed.seed_synth(ws, "synth_0001", inputs=["rtl/demo.v"], finished_at=seed.iso(1),
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass"})
    seed.seed_sta(ws, "synth_0001", "sta_0001", setup=0.4)
    seed.write(os.path.join(ws, "rtl", "demo.v"), seed.DUT + "// edited\n")
    rep = design_report(ws)
    timing, signoff = _row(rep, "timing"), _row(rep, "signoff")
    assert timing["run_id"] == "synth_0001.sta_0001" and timing["freshness"] == "stale"
    assert timing["freshness_reason"].startswith("synth_0001 is stale")
    assert timing["freshness_root_reason"] == signoff["freshness_root_reason"] == "rtl/demo.v changed"
    assert rep["metrics"]["freshness_root_reason"] == "rtl/demo.v changed"


def test_a_failing_lint_record_never_breaks_the_lint(tmp_path, monkeypatch):
    from src.reports import producers

    monkeypatch.setattr(producers, "_files", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert producers.emit_lint(str(tmp_path), {"success": True, "engine": "verilator"}, ["a.v"]) is None


def test_fmax_carries_the_parsers_disclosure():
    from src.reports.adapters import _synth_metrics

    ms = {m.id: m for m in _synth_metrics({
        "fmax_mhz": 100.0, "clock_period_min_ns": 10.0, "timing_corner": "TT (typical)",
        "timing_note": "fmax derived from slack, not reported",
    })}
    assert "derived from slack" in ms["fmax"].qualifier and "TT" in ms["fmax"].qualifier
    assert "derived from slack" in ms["min_period"].qualifier
