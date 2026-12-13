#!/bin/bash
# usage: start_mcp.sh RUN PORT  -> Silicon Crew MCP server (http) for one agent run
RUN=$1; PORT=$2; BASE=/home/user/agentruns/$RUN
mkdir -p $BASE/sc_data $BASE/sc_ws
cd /home/user/siliconcrew
export PATH=/home/user/venv/bin:$PATH RTL_DATA_DIR=$BASE/sc_data RTL_WORKSPACE=$BASE/sc_ws SIM_ENGINE=native PYTHONPATH=/home/user/siliconcrew
exec python mcp_server.py --transport http --host 127.0.0.1 --port $PORT > $BASE/mcp_server.log 2>&1
