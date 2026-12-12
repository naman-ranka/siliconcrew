"""Rerun failed rtlopt PnR jobs (Nangate45 PDN-0185 on tiny dies) at 2% utilization (bigger die; cell area unaffected)."""
import json
jobs = {}
for f in ("runs/jobs_rtlopt.json", "runs/jobs_agent_final.json"):
    for j in json.load(open(f)): jobs[j["tag"]] = j
last = {}
for l in open("results/sc_runs.jsonl"):
    d = json.loads(l); last[d["tag"]] = d.get("status")
out = []
for t, s in last.items():
    if t.startswith("rtlopt/") and s != "completed" and t in jobs:
        j = dict(jobs[t]); j["util"] = 2; j["session"] += "_u2"; out.append(j)
json.dump(out, open("runs/jobs_u2.json", "w"), indent=1); print(len(out))
