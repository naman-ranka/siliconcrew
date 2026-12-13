"""Drive Silicon Crew's MCP server over stdio: one session, write files, run ORFS, collect metrics.
usage: scdrive.py JOBS.json   where JOBS = [{"session":..., "files":{name:path}, "top":..., "platform":..., "clock_ns":..., "util":..., "tag":..., "overrides":{}}]
Appends one JSON line per job to /home/user/research/results/sc_runs.jsonl"""
import asyncio, json, os, re, sys, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
REPO = "/home/user/siliconcrew"
BASE = os.environ.get("SC_BASE", "/home/user/research/sc")
ENV = dict(os.environ, RTL_WORKSPACE=f"{BASE}/ws", RTL_DATA_DIR=f"{BASE}/data", SIM_ENGINE="native", PYTHONPATH=REPO)
OUT = "/home/user/research/results/sc_runs.jsonl"

async def call(s, name, args=None):
    r = await s.call_tool(name, args or {})
    return "\n".join(c.text for c in r.content if hasattr(c, "text"))

async def job(s, j):
    await call(s, "create_session_tool", {"session_name": j["session"]})
    for name, path in j["files"].items():
        await call(s, "write_file", {"filename": name, "content": open(path).read()})
    args = {"verilog_files": list(j["files"]), "top_module": j["top"], "platform": j.get("platform", "asap7"),
            "clock_period_ns": j["clock_ns"], "utilization": j.get("util", 40),
            "core_margin": j.get("margin", 2.0), "constraints_mode": "bypass"}
    if j.get("overrides"): args["orfs_overrides_json"] = json.dumps(j["overrides"])
    out = await call(s, "start_synthesis", args)
    m = re.search(r"synth_\d+", out)
    if not m:
        return {"tag": j["tag"], "error": out[:2000]}
    rid = m.group(0); t0 = time.time()
    while time.time() - t0 < j.get("budget", 5400):
        st = await call(s, "get_synthesis_status", {"run_id": rid, "wait_sec": 110})
        try: stj = json.loads(st)
        except Exception: stj = {}
        if stj.get("status") in ("completed", "failed"): break
    met = await call(s, "get_synthesis_metrics", {"run_id": rid})
    try: metj = json.loads(met)
    except Exception: metj = {"raw": met[:3000]}
    return {"tag": j["tag"], "run_id": rid, "status": stj.get("status"), "wall_s": round(time.time() - t0),
            "workspace": f"{BASE}/ws", "metrics": metj, "clock_ns": j["clock_ns"], "platform": args["platform"]}

async def main():
    jobs = json.load(open(sys.argv[1]))
    params = StdioServerParameters(command="/home/user/venv/bin/python", args=[f"{REPO}/mcp_server.py", "--transport", "stdio"], env=ENV, cwd=REPO)
    async with stdio_client(params, errlog=open(f"{BASE}/server.err", "a")) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            for j in jobs:
                res = await job(s, j)
                print(json.dumps(res)[:600], flush=True)
                with open(OUT, "a") as f: f.write(json.dumps(res) + "\n")

os.makedirs(f"{BASE}/ws", exist_ok=True); os.makedirs(f"{BASE}/data", exist_ok=True)
asyncio.run(main())
