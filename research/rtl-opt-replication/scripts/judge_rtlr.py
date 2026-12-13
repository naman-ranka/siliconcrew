"""Judge RTLRewriter agent outputs: copy final.v into designs, prove vs base. usage: judge_rtlr.py caseN..."""
import json, os, shutil, subprocess, sys, glob
D = "/home/user/research/designs/rtlr"; reg = {r["case"]: r for r in json.load(open(f"{D}/registry.json"))}
for c in sys.argv[1:]:
    f = f"/home/user/agentruns/rtlr_{c}/sc_ws/rtlr_{c}/final.v"
    if not os.path.exists(f): print(c, "no final.v"); continue
    os.makedirs(f"{D}/{c}/sc_agent", exist_ok=True); shutil.copy(f, f"{D}/{c}/sc_agent/design.v")
    g = glob.glob(f"{D}/{c}/base/design.*")[0]; top = reg[c]["top"]
    cmd = ["python3", "/home/user/research/scripts/equiv.py", "--gold", g, "--gate", f"{D}/{c}/sc_agent/design.v", "--top", top, "--out", f"/home/user/research/runs/eq/rtlr_{c}_sc_agent", "--timeout", "600"]
    if "reset" in open(g).read().split(");")[0]: cmd += ["--reset", "reset"]
    elif reg[c]["type"] != "combinational": cmd += ["--warmup", "4"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    r = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {"verdict": "error", "err": p.stderr[-300:]}
    open("/home/user/research/results/eq_rtlr.jsonl", "a").write(json.dumps({"case": c, "variant": "sc_agent", "result": r}) + "\n")
    print(c, r.get("verdict"), r.get("proof"))
