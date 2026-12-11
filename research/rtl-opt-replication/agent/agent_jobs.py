"""Run agent optimization jobs (claude -p + Silicon Crew MCP), N at a time.
usage: agent_jobs.py JOBS.json [concurrency]
JOB: {"run": name, "inputs": {dst: src}, "params": {...template fields...}, "budget": usd, "port": int}"""
import json, os, shutil, subprocess, sys, time, glob
from concurrent.futures import ThreadPoolExecutor
A = "/home/user/research/agent"; R = "/home/user/agentruns"
TPL = open(f"{A}/prompt_template.md").read()
def cost(tr):
    c = None; turns = None
    for l in open(tr):
        try: d = json.loads(l)
        except Exception: continue
        if d.get("type") == "result": c = d.get("total_cost_usd"); turns = d.get("num_turns"); dur = d.get("duration_ms")
    return c, turns
def run(job):
    name = job["run"]; base = f"{R}/{name}"; work = f"{base}/work"
    if os.path.exists(f"{base}/done"): return name, "skip"
    os.makedirs(f"{work}/inputs", exist_ok=True)
    for dst, src in job["inputs"].items(): shutil.copy(src, f"{work}/inputs/{dst}")
    open(f"{work}/PROMPT.md", "w").write(TPL.format(**job["params"]))
    srv = subprocess.Popen([f"{A}/start_mcp.sh", name, str(job["port"])]); time.sleep(8)
    env = dict(os.environ, BUDGET=str(job.get("budget", 5)), MAXTURNS=str(job.get("maxturns", 250)))
    subprocess.run([f"{A}/run_agent.sh", name, str(job["port"])], env=env)
    srv.terminate(); time.sleep(2); subprocess.run(["pkill", "-f", "--", f"--port {job['port']}"])
    c, t = cost(f"{base}/transcript.jsonl")
    ws = glob.glob(f"{base}/sc_ws/{job['params']['session']}*")
    out = {"run": name, "cost_usd": c, "turns": t, "done": open(f"{base}/done").read().strip(), "session_dir": ws[0] if ws else None,
           "final": os.path.exists(f"{ws[0]}/final.v") if ws else False}
    open("/home/user/research/results/agent_runs.jsonl", "a").write(json.dumps(out) + "\n")
    return name, out
jobs = json.load(open(sys.argv[1])); n = int(sys.argv[2]) if len(sys.argv) > 2 else 2
with ThreadPoolExecutor(n) as ex:
    for name, out in ex.map(run, jobs): print(name, out, flush=True)
