"""write_spec rejects a parameter value that isn't a Verilog constant.

Found by the UART spec-to-GDS demo run: an agent passed
parameters={"BAUD": "baud rate in Hz"}, write_spec accepted it, and the
generated module_signature read `parameter BAUD = baud rate in Hz`, which the
RTL then had to match "exactly" and could not compile.
"""
import os

import pytest

from src.tools import wrappers
from src.tools.spec_manager import DesignSpec, PortSpec, _is_constant_expression, validate_spec

PORTS = [{"name": "clk", "direction": "input"}, {"name": "tx", "direction": "output"}]


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(wrappers, "get_workspace_path", lambda: str(tmp_path))
    return tmp_path


def _write(**params):
    return wrappers.write_spec.invoke({
        "module_name": "uart_tx", "description": "UART transmitter",
        "ports": PORTS, "parameters": params,
    })


def test_free_text_value_is_refused_and_nothing_written(ws):
    out = _write(BAUD="baud rate in Hz")
    assert "validation failed" in out.lower()
    assert "BAUD" in out and "behavioral_description" in out
    assert not os.path.exists(ws / "uart_tx_spec.yaml")  # pre-fix: written, broken signature


def test_constant_values_pass_into_the_signature(ws):
    out = _write(CLK_HZ=50_000_000, BAUD=115200, DIV="CLK_HZ/BAUD", W="$clog2(DIV)", MODE='"8N1"')
    assert "successfully" in out
    text = (ws / "uart_tx_spec.yaml").read_text()
    assert "parameter DIV = CLK_HZ/BAUD" in text


@pytest.mark.parametrize("value", ["8", "WIDTH*2", "$clog2(DEPTH)", "8'hFF", '"FAST"', "(A+B)/2",
                                   "1.5", "DEPTH-1", "{4{1'b0}}", "A ? B : C", "1e3",
                                   "'0", "'1", "'x", '"line\\n"', "-1"])
def test_constant_expressions(value):
    assert _is_constant_expression(value)


@pytest.mark.parametrize("value", ["baud rate in Hz", "115200 baud", "The number of bits", "", "8 bits wide",
                                   "8 +", "WIDTH *"])
def test_prose_is_not_an_expression(value):
    assert not _is_constant_expression(value)


def test_non_scalar_and_bad_names():
    spec = DesignSpec(module_name="m", description="d", clock_period_ns=10.0,
                      ports=[PortSpec(name="clk", direction="input")],
                      parameters={"EN": True, "L": [1, 2], "2X": 3, "OK": 4})
    errors = validate_spec(spec)["errors"]
    assert any("EN" in e and "1 or 0" in e for e in errors)
    assert any("L = [1, 2]" in e for e in errors)
    assert any("'2X'" in e for e in errors)
    assert not any("OK" in e for e in errors)


def test_non_finite_numbers_are_refused():
    spec = DesignSpec(module_name="m", description="d", clock_period_ns=10.0,
                      ports=[PortSpec(name="clk", direction="input")],
                      parameters={"N": float("nan"), "I": float("inf"), "F": 2.5})
    errors = validate_spec(spec)["errors"]
    assert any("N = nan" in e for e in errors)
    assert any("I = inf" in e for e in errors)
    assert not any("F" in e for e in errors)
