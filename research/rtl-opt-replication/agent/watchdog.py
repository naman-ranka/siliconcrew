"""Kill an agent run when its estimated spend passes a limit. usage: watchdog.py RUN LIMIT_USD
Estimate: cache-read-equivalent tokens * $0.56/M (calibrated on finished runs: fpmul_A, rtlr_case9)."""
import json, sys, time, subprocess, os
run, lim = sys.argv[1], float(sys.argv[2]); f = f"/home/user/agentruns/{run}/transcript.jsonl"
while not os.path.exists(f"/home/user/agentruns/{run}/done"):
    seen = set(); cr = 0
    for l in open(f):
        try: d = json.loads(l)
        except Exception: continue
        if d.get("type") == "assistant" and d["message"]["id"] not in seen:
            seen.add(d["message"]["id"]); u = d["message"].get("usage", {})
            cr += u.get("cache_read_input_tokens", 0) + 10 * u.get("cache_creation_input_tokens", 0) / 8
    est = cr * 0.56e-6
    open(f"/home/user/agentruns/{run}/spend_estimate", "w").write(f"{est:.2f}\n")
    if est > lim:
        subprocess.run(["pkill", "-INT", "-f", f"agentruns/{run}/mcp.json"]); time.sleep(20)
        subprocess.run(["pkill", "-f", f"agentruns/{run}/mcp.json"])
        open(f"/home/user/agentruns/{run}/killed_by_watchdog", "w").write(f"{est:.2f}\n"); break
    time.sleep(30)
