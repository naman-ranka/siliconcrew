"""Build PnR jobs for judged agent designs not yet run. usage: agent_pnr.py family(rtlr|rtlopt|drrtl) clock suffix platform > jobs.json"""
import json, sys, os, glob, subprocess
fam, clk, suf, plat = sys.argv[1:5]
D = f"/home/user/research/designs/{fam}"
done = set()
for l in open("/home/user/research/results/sc_runs.jsonl"):
    try: done.add(json.loads(l)["tag"])
    except Exception: pass
regf = json.load(open(f"{D}/registry.json"))
spec = []
for r in regf:
    key = r.get("case") or r.get("name")
    comb = (r.get("type") == "combinational") if "type" in r else (not r.get("seq", True))
    for vdir in glob.glob(f"{D}/{key}/sc_agent*"):
        v = os.path.basename(vdir); tag = f"{fam}/{key}/{v}@{suf}"
        if tag in done: continue
        spec.append({"name": f"{fam}/{key}/{v}", "dir": vdir, "top": r["top"], "comb": comb, "margin": 4 if fam == "rtlr" else 2})
json.dump(spec, open("/tmp/agent_spec.json", "w"))
p = subprocess.run(["python3", "/home/user/research/scripts/mkjobs.py", "/tmp/agent_spec.json", clk, suf], capture_output=True, text=True)
jobs = json.loads(p.stdout)
for j in jobs: j["platform"] = plat
print(json.dumps(jobs, indent=1))
