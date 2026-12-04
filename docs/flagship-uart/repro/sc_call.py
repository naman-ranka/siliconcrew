"""Tiny MCP client: one SiliconCrew tool call per invocation, logged to a transcript.

usage: python sc_call.py TOOL '{"arg": ...}'   |  sc_call.py --list
"""
import asyncio, json, os, sys, time
from mcp import Client  # mcp>=2: speaks 2026-07-28, falls back to 2025 servers

URL = os.environ.get("SC_MCP_URL", "http://127.0.0.1:8765/mcp")
LOG = os.environ.get("SC_TRANSCRIPT", "mcp_tool_calls.jsonl")


async def main():
    async with Client(URL) as s:
            if sys.argv[1] == "--list":
                tools = await s.list_tools()
                for t in tools.tools:
                    print(t.name, "-", (t.description or "").split("\n")[0][:110])
                return
            name = sys.argv[1]
            args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
            t0 = time.time()
            res = await s.call_tool(name, args)
            dt = time.time() - t0
            text = "\n".join(c.text for c in res.content if getattr(c, "type", "") == "text")
            print(text)
            with open(LOG, "a") as f:
                f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                    "tool": name, "args": args, "seconds": round(dt, 2),
                                    "is_error": bool(res.is_error), "result": text}) + "\n")

asyncio.run(main())
