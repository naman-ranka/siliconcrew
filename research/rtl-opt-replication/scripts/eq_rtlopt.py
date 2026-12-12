"""Equivalence of RTL-OPT variants vs the suboptimal original. usage: eq_rtlopt.py VARIANT [names...]"""
import json, subprocess, sys, glob
reg = json.load(open("/home/user/research/designs/rtlopt/registry.json"))
var = sys.argv[1]; only = set(sys.argv[2:])
for r in reg:
    if only and r["name"] not in only: continue
    d = f"/home/user/research/designs/rtlopt/{r['name']}"
    g = glob.glob(f"{d}/sub/design.*"); t = glob.glob(f"{d}/{var}/design.*") or glob.glob(f"{d}/{var}/*.v")
    if not t: continue
    cmd = ["python3", "/home/user/research/scripts/equiv.py", "--gold", g[0], "--gate", t[0], "--top", r["top"], "--out", f"/home/user/research/runs/eq2/rtlopt_{r['name']}_{var}", "--timeout", "600", "--warmup", "3"]
    if r.get("reset"): cmd += ["--reset", r["reset"][0], "--reset-active", str(r["reset"][1])]
    p = subprocess.run(cmd, capture_output=True, text=True)
    try: res = json.loads(p.stdout.strip().splitlines()[-1])
    except Exception: res = {"verdict": "error", "err": (p.stdout + p.stderr)[-400:]}
    line = {"design": r["name"], "variant": var, "result": res}
    open("/home/user/research/results/eq_rtlopt.jsonl", "a").write(json.dumps(line) + "\n")
    print(r["name"], var, res.get("verdict"), res.get("proof", "")[:50], res.get("seconds"), res.get("err", "")[-200:], flush=True)
