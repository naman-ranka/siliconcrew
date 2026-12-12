"""Clock-independent area proxy: Yosys 0.68 `synth -flatten; abc -g AND,NAND,OR,NOR,XOR,XNOR,MUX` cell count
(sequential cells included). usage: gatecount.py FAMILY(rtlopt) > results/gatecount_rtlopt.json"""
import json, glob, os, re, subprocess, sys
fam = sys.argv[1]; D = f"/home/user/research/designs/{fam}"
reg = json.load(open(f"{D}/registry.json")); out = {}
for r in reg:
    n = r.get("name") or r.get("case")
    for v in ("sub", "ref", "sc_agent"):
        fs = glob.glob(f"{D}/{n}/{v}/design.*")
        if not fs: continue
        f = fs[0]; d = os.path.dirname(f)
        p = subprocess.run(["docker", "run", "--rm", "-v", f"{d}:/w", "-w", "/w", "sc-eqy", "timeout", "900", "yosys", "-p",
            f"read_verilog -sv {os.path.basename(f)}; synth -flatten -top {r['top']}; abc -g AND,NAND,OR,NOR,XOR,XNOR,MUX; opt_clean; stat"],
            capture_output=True, text=True)
        m = re.findall(r"^\s+(\d+) cells$", p.stdout, re.M) or re.findall(r"Number of cells:\s+(\d+)", p.stdout)
        out[f"{n}/{v}"] = int(m[-1]) if m else None
        print(n, v, out[f"{n}/{v}"], file=sys.stderr, flush=True)
print(json.dumps(out, indent=0))
