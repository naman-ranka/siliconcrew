"""Random co-simulation of two combinational designs (Icarus). NOT a proof: evidence for cases the
SAT checker cannot close (e.g. 32-bit multiplier rewrites). Vectors mix uniform random words with
corner values (0, 1, -1, MSB). usage: cosim_comb.py GOLD GATE TOP N OUTDIR"""
import json, os, re, subprocess, sys
gold, gate, top, n, out = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
os.makedirs(out, exist_ok=True)
subprocess.run(["yosys", "-q", "-p", f"read_verilog -sv {gold}; hierarchy -top {top}; proc; write_json {out}/p.json"], check=True)
ports = json.load(open(f"{out}/p.json"))["modules"][top]["ports"]
def ren(src, suf, dst):
    t = open(src).read()
    for m in set(re.findall(r"^\s*module\s+(\w+)", t, re.M)): t = re.sub(r"\b" + m + r"\b", m + suf, t)
    open(dst, "w").write(t)
ren(gold, "_A", f"{out}/a.v"); ren(gate, "_B", f"{out}/b.v")
ins = [(k, len(v["bits"])) for k, v in ports.items() if v["direction"] == "input"]
outs = [(k, len(v["bits"])) for k, v in ports.items() if v["direction"] == "output"]
tb = "module tb;\n" + "".join(f" reg [{w-1}:0] {k};\n" for k, w in ins) + "".join(f" wire [{w-1}:0] {k}_a, {k}_b;\n" for k, w in outs)
for s in ("A", "B"):
    tb += f" {top}_{s} u{s}(" + ", ".join([f".{k}({k})" for k, _ in ins] + [f".{k}({k}_{s.lower()})" for k, _ in outs]) + ");\n"
tb += " integer i, bad=0, seed=7;\n function [63:0] pick; input integer s; reg [3:0] r; begin r=$random(seed); case (r) 0: pick=0; 1: pick=1; 2: pick=-1; 3: pick=64'h8000000080000000; 4: pick=64'h7fffffff7fffffff; default: pick={$random(seed),$random(seed)}; endcase end endfunction\n"
tb += f" initial begin for (i=0;i<{n};i=i+1) begin\n" + "".join(f"  {k}=pick(0);\n" for k, _ in ins) + "  #1;\n"
tb += "  if (" + " || ".join(f"{k}_a!=={k}_b" for k, _ in outs) + ") begin bad=bad+1; if (bad<4) $display(\"MISMATCH at %0d\", i); end\n end\n $display(\"vectors %0d mismatches %0d\", i, bad); $finish; end\nendmodule\n"
open(f"{out}/tb.v", "w").write(tb)
subprocess.run(["iverilog", "-g2012", "-o", f"{out}/sim", f"{out}/tb.v", f"{out}/a.v", f"{out}/b.v"], check=True)
r = subprocess.run(["vvp", "-n", f"{out}/sim"], capture_output=True, text=True).stdout
m = re.search(r"vectors (\d+) mismatches (\d+)", r)
print(json.dumps({"vectors": int(m.group(1)), "mismatches": int(m.group(2)), "proof": "random co-simulation (Icarus), not a proof"}))
