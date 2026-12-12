#!/bin/bash
# usage: run_single.sh RUN PORT BUDGET
cd /home/user/research/agent
./start_mcp.sh $1 $2 & SRV=$!
sleep 8
BUDGET=$3 ./run_agent.sh $1 $2
kill $SRV; sleep 1; pkill -f "mcp_server.py --transport http --host 127.0.0.1 --port $2"
