"""write_spec keeps manifest.clockPeriodNs equal to the SDC it generates.

Found taking an RV32IM core to GDS (Dec 2026): the RTL was written before the
spec, so the manifest was built with the 10 ns default; write_spec then
regenerated constraints.sdc at 15 ns but the manifest kept 10 ns. Anything that
reads the manifest clock (the UI's synthesis default, run reports) used a clock
the spec and SDC no longer said.
"""
import pytest
import yaml

from src.tools import manifest as manifest_mod
from src.tools import wrappers

PORTS = [{"name": "clk", "direction": "input"}, {"name": "q", "direction": "output"}]
RTL = "module dff(input clk, output reg q); always @(posedge clk) q <= ~q; endmodule\n"
HAND = "create_clock -name core -period 4.0 [get_ports clk]\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(workspace))
    return workspace


def _clock(ws):
    return manifest_mod.read_manifest(str(ws)).clockPeriodNs


def test_spec_written_after_rtl_moves_the_manifest_clock(ws):
    (ws / "dff.v").write_text(RTL)
    assert _clock(ws) == 10.0  # manifest built before any spec existed
    out = wrappers.write_spec.invoke({"module_name": "dff", "description": "d", "ports": PORTS,
                                      "clock_period_ns": 15.0})
    assert _clock(ws) == 15.0
    assert "10 ns -> 15 ns" in out


def test_adopted_spec_moves_the_manifest_clock(ws):
    (ws / "dff.v").write_text(RTL)
    assert _clock(ws) == 10.0
    (ws / "in.yaml").write_text(yaml.safe_dump({"dff": {"description": "d", "clock_period": "6ns",
                                                        "ports": PORTS}}))
    wrappers.write_spec.invoke({"yaml_path": "in.yaml"})
    assert _clock(ws) == 6.0


def test_hand_written_sdc_leaves_the_manifest_alone(ws):
    (ws / "dff.v").write_text(RTL)
    (ws / "constraints.sdc").write_text(HAND)
    assert _clock(ws) == 10.0
    out = wrappers.write_spec.invoke({"module_name": "dff", "description": "d", "ports": PORTS,
                                      "clock_period_ns": 15.0})
    assert _clock(ws) == 10.0  # the user owns constraints; nothing is synced
    assert "Manifest clock" not in out


def test_same_clock_says_nothing(ws):
    (ws / "dff.v").write_text(RTL)
    out = wrappers.write_spec.invoke({"module_name": "dff", "description": "d", "ports": PORTS,
                                      "clock_period_ns": 10.0})
    assert _clock(ws) == 10.0
    assert "Manifest clock" not in out
