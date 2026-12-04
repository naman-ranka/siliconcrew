"""A3: write_spec / adopting a spec never clobbers a hand-written constraints.sdc.

Both used to overwrite ``<ws>/constraints.sdc`` unconditionally, so a user's
own multi-clock SDC (an attached repo, or one they edited) was replaced by a
generated one-clock file. Now the file is written only if absent or if it is
one Silicon Crew generated (it carries the header).
"""
import pytest
import yaml

from src.tools import wrappers
from src.tools.spec_manager import GENERATED_SDC_HEADER, is_generated_sdc

HAND = (
    "create_clock -name core -period 4.0 [get_ports clk]\n"
    "create_clock -name io -period 10.0 [get_ports io_clk]\n"
    "set_false_path -from [get_clocks core] -to [get_clocks io]\n"
)
PORTS = [{"name": "clk", "direction": "input"}, {"name": "q", "direction": "output"}]


@pytest.fixture
def ws(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(workspace))
    return workspace


def test_write_spec_keeps_a_hand_written_sdc(ws):
    (ws / "constraints.sdc").write_text(HAND)
    out = wrappers.write_spec.invoke({"module_name": "dff", "description": "d", "ports": PORTS,
                                      "clock_period_ns": 7.0})
    assert (ws / "constraints.sdc").read_text() == HAND
    assert "NOT changed" in out
    assert (ws / "dff_spec.yaml").exists()


def test_adopting_a_spec_keeps_a_hand_written_sdc(ws):
    (ws / "constraints.sdc").write_text(HAND)
    (ws / "in.yaml").write_text(yaml.safe_dump({"dff": {"description": "d", "clock_period": "5ns",
                                                        "ports": PORTS}}))
    out = wrappers.write_spec.invoke({"yaml_path": "in.yaml"})
    assert (ws / "constraints.sdc").read_text() == HAND
    assert "NOT changed" in out


def test_absent_sdc_is_generated_with_the_header(ws):
    out = wrappers.write_spec.invoke({"module_name": "dff", "description": "d", "ports": PORTS,
                                      "clock_period_ns": 7.0})
    text = (ws / "constraints.sdc").read_text()
    assert text.startswith(GENERATED_SDC_HEADER)
    assert "create_clock -period 7.0 [get_ports clk]" in text
    assert "SDC Generated" in out


def test_a_generated_sdc_is_regenerated(ws):
    wrappers.write_spec.invoke({"module_name": "dff", "description": "d", "ports": PORTS,
                                "clock_period_ns": 7.0})
    wrappers.write_spec.invoke({"module_name": "dff", "description": "d", "ports": PORTS,
                                "clock_period_ns": 3.0})
    assert "-period 3.0" in (ws / "constraints.sdc").read_text()


def test_a_hand_written_one_line_sdc_is_kept(ws):
    """Adversarial review #3: a bare one-line create_clock is exactly what a
    designer writes by hand. Only the header marks a file as generated."""
    hand = "create_clock -period 2.5 [get_ports clk]\n"
    (ws / "constraints.sdc").write_text(hand)
    out = wrappers.write_spec.invoke({"module_name": "dff", "description": "d", "ports": PORTS,
                                      "clock_period_ns": 10.0})
    assert (ws / "constraints.sdc").read_text() == hand
    assert "NOT changed" in out


def test_is_generated_sdc():
    assert not is_generated_sdc("create_clock -period 10 [get_ports clk]\n")
    assert is_generated_sdc(GENERATED_SDC_HEADER + "anything")
    assert not is_generated_sdc(HAND)
    assert not is_generated_sdc("# my constraints\ncreate_clock -period 10 [get_ports clk]\n")
