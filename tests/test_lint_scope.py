"""Lint says what it checked.

Without verilator, engine 'auto' runs iverilog, which checks syntax and
elaboration only, and a clean result used to come back as "Syntax OK" from the
agent tool and "Lint passed (iverilog)" in the UI — both read as a lint pass.
The result now carries ``scope`` ("lint" | "syntax"), the auto fallback adds a
note naming what was not checked, and the agent tool's verdict says
"syntax/elaboration check only" when that is all that ran.
"""
import json

import pytest

import src.tools.run_linter as rl


GOOD = "module m(input a, output y); assign y = a; endmodule\n"


def _fake_run(monkeypatch, *, have_verilator: bool):
    monkeypatch.setattr(rl, "_verilator_command",
                        lambda: {"exe": "verilator", "env": {}} if have_verilator else None)
    monkeypatch.setattr(rl.shutil, "which", lambda n: "/usr/bin/iverilog" if n == "iverilog" else None)
    monkeypatch.setattr(rl, "_run", lambda cmd, cwd, timeout, env_extra=None: {
        "returncode": 0, "stdout": "", "stderr": "", "command": " ".join(cmd)})


def test_auto_without_verilator_is_a_syntax_check_and_says_so(tmp_path, monkeypatch):
    (tmp_path / "m.v").write_text(GOOD)
    _fake_run(monkeypatch, have_verilator=False)
    res = rl.run_linter([str(tmp_path / "m.v")], cwd=str(tmp_path), engine="auto")
    assert res["success"] is True
    assert res["engine"] == "iverilog"
    assert res["scope"] == "syntax"
    assert rl.IVERILOG_FALLBACK_NOTE in res["notes"]


def test_explicit_iverilog_is_a_syntax_check_without_the_fallback_note(tmp_path, monkeypatch):
    (tmp_path / "m.v").write_text(GOOD)
    _fake_run(monkeypatch, have_verilator=False)
    res = rl.run_linter([str(tmp_path / "m.v")], cwd=str(tmp_path), engine="iverilog")
    assert res["scope"] == "syntax"
    assert rl.IVERILOG_FALLBACK_NOTE not in res["notes"]


def test_verilator_is_a_lint(tmp_path, monkeypatch):
    (tmp_path / "m.v").write_text(GOOD)
    _fake_run(monkeypatch, have_verilator=True)
    res = rl.run_linter([str(tmp_path / "m.v")], cwd=str(tmp_path), engine="auto")
    assert res["engine"] == "verilator"
    assert res["scope"] == "lint"
    assert rl.IVERILOG_FALLBACK_NOTE not in res["notes"]


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "m.v").write_text(GOOD)
    monkeypatch.setenv("RTL_WORKSPACE", str(ws))
    return ws


@pytest.mark.parametrize("engine, scope, notes, expect, not_expect", [
    ("iverilog", "syntax", [rl.IVERILOG_FALLBACK_NOTE],
     "Syntax OK — syntax/elaboration check only, no lint rules ran.", "Lint clean"),
    ("verilator", "lint", [], "Lint clean. (engine: verilator)", "Syntax OK"),
])
def test_agent_verdict_names_the_scope(workspace, monkeypatch, engine, scope, notes, expect, not_expect):
    from src.tools import wrappers

    ran = engine
    monkeypatch.setattr(wrappers, "run_linter", lambda files, cwd, **kw: {
        "success": True, "engine": ran, "scope": scope, "stderr": "", "command": "",
        "diagnostics": [], "notes": notes})
    out = wrappers.linter_tool.func(verilog_files=["m.v"])
    assert expect in out
    assert not_expect not in out
    if notes:
        assert "No lint rules ran" in out


def test_both_clean_verdicts_still_count_as_a_lint_checkpoint():
    from src.utils.attempt_logger import attempt_lint

    for text in ("Syntax OK — syntax/elaboration check only, no lint rules ran. (engine: iverilog)",
                 "Lint clean. (engine: verilator)"):
        attempt = {"_had_failure": False}
        attempt_lint(attempt, {}, text, "success")
        assert attempt["rtl_lint"] == "pass", text
