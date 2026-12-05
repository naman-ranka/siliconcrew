"""The plugin manifest ``report:`` key (src/plugins/manifest.py, command_tool.py):
what a command tool's output means for the report."""
import json
import textwrap
from pathlib import Path

import pytest

import src.platform_engines.tool_engine as te
from src.plugins import load_registry, write_enabled
from src.plugins.command_tool import parse_report
from src.plugins.manifest import PluginError, load_manifest
from src.reports.design_report import design_report, run_report
from src.reports.record import read_records

BASE = """
schema_version: 1
name: stat-tool
version: 1.0.0
description: Count things.
runtime:
  image: example/stat:1
  native_binaries: [stattool]
tools:
  - name: stat_tool
    description: Count cells.
    command: "stattool {files}"
    args:
      files: {type: files, exts: [.v], required: true}
    policy: {category: analysis, protected: false, mutates: false}
"""


def _plugin(root: Path, report_yaml: str = "") -> Path:
    d = root / "stat-tool"
    d.mkdir(parents=True, exist_ok=True)
    text = textwrap.dedent(BASE)
    if report_yaml:
        text += textwrap.indent(textwrap.dedent(report_yaml), "    ")
    (d / "siliconcrew-plugin.yaml").write_text(text, encoding="utf-8")
    return d


def _spec(tmp_path, report_yaml):
    return load_manifest(_plugin(tmp_path, report_yaml)).command_tools[0]


# ------------------------------------------------------ manifest validation --

@pytest.mark.parametrize("report_yaml,needle", [
    ("report:\n  metrics:\n    - {id: cells, regex: '(\\d+', pick: last}\n", "not a valid regex"),
    ("report:\n  metrics:\n    - {id: cells, regex: 'cells \\d+', pick: last}\n", "capture group"),
    ("report:\n  metrics:\n    - {id: cells, regex: 'cells (\\d+)'}\n", "pick is required"),
    ("report:\n  metrics:\n    - {id: cells, regex: 'cells (\\d+)', pick: median}\n", "pick is required"),
    ("report:\n  metrics:\n    - {id: cells, regex: '" + "a" * 300 + "(\\d+)" + "', pick: last}\n",
     "longer than 300"),
    ("report:\n  findings: {regex: '^(?P<severity>Warning): (.*)$'}\n", "(?P<message>...)"),
    ("report:\n  findings: {regex: '^(?P<message>.*) (?P<extra>x)$'}\n", "unknown group"),
    ("report:\n  check: {id: 'Bad Id'}\n", "must match"),
    ("report:\n  metrics:\n    - {id: cells, regex: 'a (\\d+)', pick: last}\n"
     "    - {id: cells, regex: 'b (\\d+)', pick: last}\n", "declared twice"),
    ("report:\n  metrics:\n    - {id: cells, regex: 'a (\\d+)', pick: last, better: smaller}\n",
     "better must be"),
    ("report:\n  verdict: pass\n", "verdict"),
])
def test_bad_report_specs_fail_the_load(tmp_path, report_yaml, needle):
    with pytest.raises(PluginError) as exc:
        load_manifest(_plugin(tmp_path, report_yaml))
    assert needle in str(exc.value)


def test_the_shipped_yosys_stat_manifest_validates():
    root = Path(__file__).resolve().parents[1] / "plugins" / "yosys-stat"
    spec = load_manifest(root).command_tools[0]
    assert [m.id for m in spec.report.metrics] == ["cells", "wires"]
    assert spec.report.check_id is None      # stat counts rank designs; they judge none
    assert spec.report.findings_regex


# ------------------------------------------------------------------ parsing --

OUTPUT = "\n".join([
    "=== alu ===", "Number of cells:  10", "Number of wires: 4",
    "=== top ===", "Number of cells:  25", "Number of wires: 9",
    "=== fifo ===", "Number of cells:  7",
    "Warning: latch inferred for q", "ERROR: boom",
])


@pytest.mark.parametrize("pick,expected", [
    ("first", 10), ("last", 7), ("sum", 42), ("max", 25), ("min", 7),
])
def test_pick_rules(tmp_path, pick, expected):
    spec = _spec(tmp_path, f"report:\n  metrics:\n    - {{id: cells, regex: 'Number of cells:\\s+(\\d+)', pick: {pick}}}\n")
    (m,), _ = parse_report(spec, OUTPUT)
    assert m.value == expected
    assert m.qualifier == f"{pick} of 3"     # several matches: says which one it is
    assert m.source == "stat_tool"


def test_a_single_match_has_no_qualifier_and_no_match_no_metric(tmp_path):
    spec = _spec(tmp_path, "report:\n  metrics:\n"
                 "    - {id: area, regex: 'Area:\\s+(\\d+)', pick: last}\n"
                 "    - {id: missing, regex: 'Nope:\\s+(\\d+)', pick: last}\n")
    metrics, _ = parse_report(spec, "Area: 99\n")
    assert [(m.id, m.value, m.qualifier) for m in metrics] == [("area", 99.0, None)]


def test_findings_regex(tmp_path):
    spec = _spec(tmp_path, "report:\n  findings: {regex: '^(?P<severity>Warning|ERROR): (?P<message>.*)$'}\n")
    _, findings = parse_report(spec, OUTPUT)
    assert [(f.severity, f.message) for f in findings] == [
        ("warning", "latch inferred for q"), ("error", "boom")]


def test_regexes_see_output_past_the_reply_tail(tmp_path):
    spec = _spec(tmp_path, "report:\n  metrics:\n    - {id: cells, regex: 'Number of cells:\\s+(\\d+)', pick: first}\n")
    out = "Number of cells: 3\n" + ("filler line\n" * 2000)
    (m,), _ = parse_report(spec, out)
    assert m.value == 3


# ---------------------------------------------------------- emitted records --

class FakeEngine:
    mode = "native"

    def __init__(self, stdout="", rc=0):
        self.result = {"success": rc == 0, "returncode": rc, "stdout": stdout, "stderr": "",
                       "timed_out": False}

    def run(self, **kw):
        return dict(self.result, command=kw["command"])


@pytest.fixture
def ws(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    (w / "rtl").mkdir(parents=True)
    (w / "rtl" / "alu.v").write_text("module alu; endmodule\n")
    monkeypatch.setattr("src.utils.workspace.get_workspace_path", lambda: str(w))
    monkeypatch.setattr("shutil.which", lambda b: f"/usr/bin/{b}")
    yield w
    te.set_tool_engine(None)


def _tool(tmp_path, report_yaml=""):
    user = tmp_path / "user"
    _plugin(user, report_yaml)
    write_enabled({"enabled": ["stat-tool"]}, root=user)
    reg = load_registry(user_root=user)
    return next(t for t in reg.tools() if t.name == "stat_tool")


def test_a_declared_check_is_namespaced_by_the_plugin(tmp_path, ws):
    tool = _tool(tmp_path, "report:\n  check: {id: lint, label: Stat lint}\n"
                           "  metrics:\n    - {id: cells, regex: 'Number of cells:\\s+(\\d+)', pick: sum}\n")
    te.set_tool_engine(FakeEngine(OUTPUT))
    out = json.loads(tool.func(files=["alu"]))
    rec = run_report(str(ws), out["record"])["result"]
    assert rec["plugin"] == "stat-tool@1.0.0" and rec["kind"] == "command"
    (check,) = rec["checks"]
    # A third party cannot write a row that reads as the platform's own lint.
    assert check["id"] == "plugin.stat-tool.lint" and check["verdict"] == "pass"
    assert rec["metrics"][0]["value"] == 42
    assert rec["inputs"]["files"][0]["path"] == "rtl/alu.v"
    ids = {r["id"] for r in design_report(str(ws))["checks"]}
    assert "plugin.stat-tool.lint" in ids and "lint" not in ids


def test_a_failing_run_with_a_check_is_a_fail(tmp_path, ws):
    tool = _tool(tmp_path, "report:\n  check: {id: stat}\n")
    te.set_tool_engine(FakeEngine("", rc=2))
    out = json.loads(tool.func(files=["alu"]))
    rec = run_report(str(ws), out["record"])["result"]
    assert rec["status"] == "failed" and rec["checks"][0]["verdict"] == "fail"


def test_a_plugin_without_report_contributes_nothing_to_the_design(tmp_path, ws):
    """Zero-config: the run still gets a record (status, command, output) so
    it can be opened, but an exit code is not a statement about the design —
    no check, no metric, no finding, no row."""
    tool = _tool(tmp_path)
    te.set_tool_engine(FakeEngine(OUTPUT))
    out = json.loads(tool.func(files=["alu"]))
    (rec,) = read_records(str(ws))
    assert out["record"] == rec.id
    assert rec.checks == [] and rec.metrics == [] and rec.findings.total == 0
    assert "stattool rtl/alu.v" in (rec.output_tail or "")
    rep = design_report(str(ws))
    assert rep["checks"] == []
    assert rep["metrics"] is None
