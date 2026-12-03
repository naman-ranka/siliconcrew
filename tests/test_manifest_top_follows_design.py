"""An inferred synthTop follows the hierarchy as the design grows.

Bottom-up authoring (write the leaf, then the module that instantiates it)
locked synthTop to the first leaf: _reconcile only re-inferred an EMPTY top, so
the inferred `baud_gen` stayed the synth top after `uart_top` (which
instantiates it) appeared. Synthesis then built the leaf. A top somebody set
must still never be overwritten.
"""
import json
import os

from src.tools import manifest as m

LEAF = "module baud_gen(input clk, output tick); assign tick = clk; endmodule\n"
TOP = ("module uart_top(input clk, output tx);\n"
       "  baud_gen g(.clk(clk), .tick(tx));\nendmodule\n")
TB = "module uart_tb; reg clk; wire tx; uart_top dut(.clk(clk), .tx(tx)); endmodule\n"


def _w(ws, name, text):
    with open(os.path.join(ws, name), "w") as f:
        f.write(text)


def test_inferred_top_moves_up_when_the_parent_appears(tmp_path):
    ws = str(tmp_path)
    _w(ws, "baud_gen.v", LEAF)
    assert m.read_manifest(ws).synthTop == "baud_gen"
    _w(ws, "uart_top.v", TOP)
    assert m.read_manifest(ws).synthTop == "uart_top"  # pre-fix: baud_gen forever


def test_inferred_sim_top_follows_too(tmp_path):
    ws = str(tmp_path)
    _w(ws, "baud_gen.v", LEAF)
    _w(ws, "uart_top.v", TOP)
    m.read_manifest(ws)
    _w(ws, "uart_tb.v", TB)
    man = m.read_manifest(ws)
    assert man.simTop == "uart_tb" and man.synthTop == "uart_top"


def test_user_set_top_is_never_overwritten(tmp_path):
    ws = str(tmp_path)
    _w(ws, "baud_gen.v", LEAF)
    m.read_manifest(ws)
    m.write_manifest(ws, {"synthTop": "baud_gen"})  # chosen, though equal to inferred
    _w(ws, "uart_top.v", TOP)
    assert m.read_manifest(ws).synthTop == "baud_gen"


def test_legacy_manifest_without_record_keeps_old_behaviour(tmp_path):
    ws = str(tmp_path)
    _w(ws, "baud_gen.v", LEAF)
    m.read_manifest(ws)
    path = os.path.join(ws, m.MANIFEST_FILENAME)
    raw = json.load(open(path))
    raw.pop("inferredTops", None)  # written by an older version
    json.dump(raw, open(path, "w"))
    _w(ws, "uart_top.v", TOP)
    assert m.read_manifest(ws).synthTop == "baud_gen"
