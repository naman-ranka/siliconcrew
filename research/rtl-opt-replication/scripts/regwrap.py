"""Generate a register wrapper for a combinational module: every input and output gets a flop.
usage: regwrap.py design.v TOP > wrap.v   (wrapper module name: TOP_reg, clock port clk)"""
import json, subprocess, sys, tempfile
src, top = sys.argv[1], sys.argv[2]
with tempfile.NamedTemporaryFile(suffix=".json") as t:
    rd = "read_verilog -sv" 
    subprocess.run(["yosys", "-q", "-p", f"{rd} {src}; hierarchy -top {top}; proc; write_json {t.name}"], check=True)
    mods = json.load(open(t.name))["modules"]
ports = mods[top]["ports"]
L = [f"module {top}_reg (input wire clk,"]
decl = []
for n, p in ports.items():
    w = len(p["bits"]); rng = f"[{w-1}:0] " if w > 1 else ""
    decl.append(f"  {'input' if p['direction']=='input' else 'output reg'} wire {rng}{n}".replace("output reg wire", "output reg"))
L.append(",\n".join(decl) + ");")
for n, p in ports.items():
    w = len(p["bits"]); rng = f"[{w-1}:0] " if w > 1 else ""
    L.append(f"  reg {rng}{n}_q; wire {rng}{n}_d;" if p["direction"] == "input" else f"  wire {rng}{n}_c;")
conn = ", ".join(f".{n}({n}_q)" if p["direction"] == "input" else f".{n}({n}_c)" for n, p in ports.items())
L.append(f"  {top} u_core ({conn});")
L.append("  always @(posedge clk) begin")
for n, p in ports.items():
    L.append(f"    {n}_q <= {n};" if p["direction"] == "input" else f"    {n} <= {n}_c;")
L.append("  end\nendmodule")
print("\n".join(l.replace(f" wire {{}}", "") for l in L if "_d;" not in l or True).replace("; wire ", "; //"))
