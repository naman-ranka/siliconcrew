"""Collect post-PnR metrics for every scdrive job into results/ppa.json (latest run per tag)."""
import json, os, sys
sys.path.insert(0, "/home/user/research/scripts")
from metrics import metrics
out = {}
for l in open("/home/user/research/results/sc_runs.jsonl"):
    d = json.loads(l)
    if "run_id" not in d: out[d["tag"]] = {"error": d.get("error", "")[:300]}; continue
    sess = d["metrics"].get("session_id") if isinstance(d.get("metrics"), dict) else None
    name, suf = d["tag"].split("@")
    rd = f"{d['workspace']}/{name.replace('/', '_')}_{suf}/synth_runs/{d['run_id']}"
    if name == "fpmul/base" and suf == "1.5": rd = f"{d['workspace']}/fpmul_base/synth_runs/{d['run_id']}"
    if True:
        import glob as _g
        c = sorted([x for x in (f"{d['workspace']}/{name.replace('/', '_')}_{suf}{e}/synth_runs/{d['run_id']}" for e in ("", "_m5", "_u2")) if os.path.isdir(x)], key=os.path.getmtime)
        if c: rd = c[-1]
    m = metrics(rd) if os.path.isdir(rd) else {"error": "missing " + rd}
    m["status"] = d.get("status"); out[d["tag"]] = m
json.dump(out, open("/home/user/research/results/ppa.json", "w"), indent=1)
for k, v in out.items(): print(k, v.get("status"), v.get("area_logic_um2"), v.get("min_period_ns"), v.get("wns_ns"), v.get("tns_ns"), v.get("error", ""))
