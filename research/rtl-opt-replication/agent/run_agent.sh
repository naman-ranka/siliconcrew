#!/bin/bash
# usage: run_agent.sh RUN PORT   (claude -p, Silicon Crew MCP only, no Bash/web, inside bwrap; WORK holds PROMPT.md + inputs)
RUN=$1; PORT=$2; BASE=/home/user/agentruns/$RUN; WORK=$BASE/work
mkdir -p $BASE/home
cat > $BASE/mcp.json <<J
{"mcpServers":{"siliconcrew":{"type":"http","url":"http://127.0.0.1:$PORT/mcp"}}}
J
PROMPT="$(cat ${PROMPT_FILE:-$WORK/PROMPT.md})"
START=$(date +%s); date -u +%FT%TZ > $BASE/${TAG:-}start_time
bwrap --ro-bind / / --dev /dev --proc /proc \
  --tmpfs /mnt --tmpfs /home/user --tmpfs /tmp --tmpfs /root \
  --bind $WORK $WORK --bind $BASE/home $BASE/home --ro-bind $BASE/mcp.json $BASE/mcp.json \
  --bind $BASE/home /root --ro-bind /root/.ccr/ca-bundle.crt /root/.ccr/ca-bundle.crt \
  --chdir $WORK \
  env -i PATH=/opt/node22/bin:/usr/local/bin:/usr/bin:/bin HOME=/root \
    ANTHROPIC_API_KEY="$SC_ANTHROPIC_API_KEY" \
    HTTPS_PROXY="$HTTPS_PROXY" HTTP_PROXY="$HTTP_PROXY" NO_PROXY="127.0.0.1,localhost" no_proxy="127.0.0.1,localhost" \
    NODE_EXTRA_CA_CERTS="$NODE_EXTRA_CA_CERTS" SSL_CERT_FILE="$SSL_CERT_FILE" \
    IS_SANDBOX=1 DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
  claude -p "$PROMPT" --model ${MODEL:-claude-opus-5-5} \
    --output-format stream-json --verbose \
    --strict-mcp-config --mcp-config $BASE/mcp.json \
    --permission-mode bypassPermissions \
    --disallowedTools "Bash,WebSearch,WebFetch,Agent,Task" \
    --max-turns ${MAXTURNS:-400} --max-budget-usd ${BUDGET:-25} \
  ${RESUME:+--resume $RESUME} > $BASE/${TAG:-}transcript.jsonl 2> $BASE/${TAG:-}claude_stderr.log
echo "exit=$? wall_s=$(( $(date +%s) - START ))" > $BASE/${TAG:-}done
