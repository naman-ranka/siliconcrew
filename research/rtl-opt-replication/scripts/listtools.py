import asyncio, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    p = StdioServerParameters(command="/home/user/venv/bin/python", args=["/home/user/siliconcrew/mcp_server.py","--transport","stdio"], env=dict(os.environ, RTL_WORKSPACE="/tmp/lt/ws", RTL_DATA_DIR="/tmp/lt/d", PYTHONPATH="/home/user/siliconcrew"), cwd="/home/user/siliconcrew")
    async with stdio_client(p, errlog=open("/tmp/lt.err","w")) as (r,w):
        async with ClientSession(r,w) as s:
            await s.initialize(); t = await s.list_tools()
            for x in t.tools: print(x.name, "-", (x.description or "").split("\n")[0][:110])
asyncio.run(main())
