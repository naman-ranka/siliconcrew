# MCP Server Setup Guide

## What This Does

The MCP server exposes your RTL design tools to **any MCP-compatible client** (Claude Desktop, VS Code, etc.) while preserving your expert workflow through **MCP Prompts**.

### Architecture

```
Claude Desktop
    ↓ (loads prompt)
    ↓ "RTL Design Workflow" → SYSTEM_PROMPT injected
    ↓ (uses tools)
    ↓ write_spec → linter_tool → run_simulation → start_synthesis
    ↓
MCP Server (mcp_server.py)
    ↓
Your Existing Tools (src/tools/wrappers.py)
    ↓
Shared Workspace
```

**Key Feature**: Claude gets your **entire SYSTEM_PROMPT** (500+ lines of RTL design expertise) when the user loads the "RTL Design Workflow" prompt!

---

## Installation

### 1. Install MCP SDK

```powershell
# Activate your venv first
.\.venv\Scripts\Activate.ps1

# Install MCP
pip install mcp
```

Or update all dependencies:
```powershell
pip install -r requirements.txt
```

### 2. Test the MCP Server

```powershell
python mcp_server.py
```

It should start and wait for stdin (this is correct - MCP uses stdio communication).

Press `Ctrl+C` to stop.

---

## Claude Desktop Configuration

### 1. Find Claude Desktop Config

The config file location depends on your OS:

**Windows**:
```
%APPDATA%\Claude\claude_desktop_config.json
```

Typically:
```
C:\Users\<YourUsername>\AppData\Roaming\Claude\claude_desktop_config.json
```

**macOS**:
```
~/Library/Application Support/Claude/claude_desktop_config.json
```

**Linux**:
```
~/.config/Claude/claude_desktop_config.json
```

### 2. Edit Configuration

Open `claude_desktop_config.json` and add:

```json
{
  "mcpServers": {
    "rtl-design-agent": {
      "command": "C:\\<path-to-RTL_AGENT>\\.venv\\Scripts\\python.exe",
      "args": [
        "C:\\<path-to-RTL_AGENT>\\mcp_server.py"
      ],
      "env": {
        "GOOGLE_API_KEY": "your-gemini-api-key-here"
      }
    }
  }
}
```

**Important**: 
- Use **absolute paths**
- Escape backslashes in Windows paths (use `\\`)
- Replace `your-gemini-api-key-here` with your actual API key (or remove if already in `.env`)

### 3. Alternative: Use .env for API Key

If you prefer to keep the API key in your `.env` file:

```json
{
  "mcpServers": {
    "rtl-design-agent": {
      "command": "C:\\<path-to-RTL_AGENT>\\.venv\\Scripts\\python.exe",
      "args": [
        "C:\\<path-to-RTL_AGENT>\\mcp_server.py"
      ]
    }
  }
}
```

The server will automatically load from `.env` via `load_dotenv()`.

### 4. Restart Claude Desktop

Close and reopen Claude Desktop completely.

---

## How to Use

### Step 1: Load the Expert Workflow Prompt

In Claude Desktop:

1. Click the **📎 attachment icon** in the chat input
2. Select **"Choose an MCP Prompt"**
3. Select **"rtl_design_workflow"**
4. (Optional) Set `session_id` to a custom name (e.g., "counter_project")
   - If omitted, auto-creates a timestamped session like `mcp_session_20260205_143530`

Claude now has your **entire SYSTEM_PROMPT** in context!

### Step 2: Design Something

Just ask Claude to design hardware:

```
Design a 4-bit synchronous counter with enable and reset.
Target clock period: 10ns
```

Claude will:
1. ✅ Call `write_spec` first (as instructed by SYSTEM_PROMPT)
2. ✅ Generate RTL following best practices
3. ✅ Write testbench with VCD dumping
4. ✅ Lint the code
5. ✅ Run simulation
6. ✅ Use `waveform_tool` if it fails
7. ✅ Run synthesis
8. ✅ Read the design report (`get_design_report`) and close or state any STALE or not-run row

### Step 3: Manage Sessions (Optional)

**Create a new session:**
```
Create a session called "uart_transmitter"
```
Claude calls: `create_session_tool("uart_transmitter")`

**List all sessions:**
```
What sessions do I have?
```
Claude calls: `list_sessions_tool()`

**Switch sessions:**
```
Switch to my counter_project session
```
Claude calls: `set_active_session("counter_project")`

**See current session:**
```
What session am I in?
```
Claude calls: `get_current_session()`

See [MCP_SESSION_GUIDE.md](MCP_SESSION_GUIDE.md) for detailed session management docs.

### Step 4: View Artifacts

All files are stored in:
```
workspace/<session_id>/
```

Example session "default":
```
workspace/default/
├── counter_4bit_spec.yaml
├── counter_4bit.v
├── counter_4bit_tb.v
├── waveform.vcd
├── constraints.sdc
└── orfs_results/
    └── sky130hd/
        └── counter_4bit/
            └── base/
                └── 6_final.gds
```

---

## Available Tools

A default connection is advertised **28 tools**: the 21 design tools below, the
2 skill tools (`list_skills`, `read_skill`), and the 5 session tools a client
needs before any session exists.

### Session Management (5 tools)
- `create_session_tool` - Create new isolated workspace
- `list_sessions_tool` - List all sessions with metadata
- `set_active_session` - Switch to different session
- `get_current_session` - Get active session info
- `delete_session_tool` - Delete session and files

### Specification Tools (2 tools)
- `write_spec` - Create the YAML spec (ALWAYS first!), or adopt one the user supplied with `yaml_path`
- `read_spec` - Load existing spec

### File Management (5 tools)
- `write_file` - Create files
- `read_file` - Read files
- `edit_file` - Exact-text replacement or a unified diff
- `delete_file` - Delete one file (refuses directories, run records and manifest.json)
- `list_files_tool` - List workspace

### Design Manifest (2 tools)
- `get_manifest` - Read the file roles, tops, platform and pass marker
- `update_manifest` - Change them

### Verification Tools (5 tools)
- `linter_tool` - Check syntax (iverilog or verilator)
- `run_simulation` - Run a testbench in its own `sim_runs/` dir
- `waveform_tool` - Debug with VCD
- `cocotb_tool` - Run a cocotb (Python) testbench in the pinned simulator container
- `sby_tool` - Formal verification (SymbiYosys: bounded model check or proof)

### Synthesis Tools
- `start_synthesis` - start the OpenROAD flow (async; poll with `get_synthesis_status`, which can also block briefly with `wait_sec`)
- `get_synthesis_status` - status for a run, optionally waiting for it
- `get_synthesis_metrics` - extract PPA metrics
- `read_stage_report` - one physical-design stage: the parse, or the artifact
- `cancel_synthesis` - stop a queued or running run (a running one needs local Docker; on hosted, a queued run can be cancelled while the instance that queued it answers)
- `retry_pd` / `compare_pd_runs` - retry with ORFS overrides, then diff parent vs child
- `run_sta` - OpenSTA on a finished run in seconds: signed setup/hold slack, min period, top paths, and what-if clock periods without re-running place and route
- `run_drc` - Magic design rule check of a finished layout (sky130hd, gf180; local Docker). A long one goes on in the background: poll its id with `get_synthesis_status`
- `run_lvs` - Layout versus netlist with Magic and Netgen, down to transistors (same platforms, standard cells only)
- `search_logs_tool` - Search synthesis logs

### Reporting (1 tool)
- `get_design_report` - Where the design stands (computed on read)
- `get_run_report` - One run's checks, metrics, findings and artifacts

### Hidden by default (4 tools)
`schematic_tool` (SVG netlist), `build_interactive_sim` (browser dashboard),
`run_python_analysis` and `run_xls_flow` (DSLX HLS) are present but NOT
advertised to a default connection: they are rare-flow or environment-dependent.
Nothing is deleted — they are always available in the web Command Surface, and
a server started with `--codex-tools` advertises them too.

---

## Testing the Workflow

### Example Session

**User in Claude Desktop:**
```
[Loads "RTL Design Workflow" prompt with session_id="test1"]

Design a simple 2-bit counter with synchronous reset.
```

**Claude (following SYSTEM_PROMPT):**
```
I'll design a 2-bit counter following the expert workflow.

[Calls write_spec with proper port definitions]
[Calls write_file for RTL with correct coding style]
[Calls write_file for testbench with VCD dumping]
[Calls linter_tool on RTL]
[Calls linter_tool on testbench]
[Calls run_simulation]
[If pass: calls synthesis_tool]
[Calls get_design_report]
```

All following the **exact best practices from SYSTEM_PROMPT**!
28 tools | Same 28 tools |
| **Workflow** | Your Gemini agent | Claude + SYSTEM_PROMPT |
| **Sessions** | REST API management | MCP tools + resources |
| **UI** | Custom React tabs | Claude's chat UI |
| **Artifacts** | Browser viewer | File system + Claude artifacts |
| **Workspace** | Shared `workspace/` | Shared `workspace/` |
| **Database** | Shared `state.db` | Shared `state.db` |
| **Best For** | Custom UX, demos | Quick iteration, Claude's strengths |

**Key Point:** Both use the **same backend infrastructure** - sessions created in MCP appear in the Next.js frontend and vice versa!
|---------|------------------|----------------------|
| **Tools** | Same 18 tools | Same 18 tools |
| **Workflow** | Your Gemini agent | Claude + SYSTEM_PROMPT |
| **UI** | Custom React tabs | Claude's chat UI |
| **Artifacts** | Browser viewer | File system + Claude artifacts |
| **Workspace** | Shared | Shared |
| **Best For** | Custom UX, demos | Quick iteration, Claude's strengths |

---

## Troubleshooting

### MCP Server Not Appearing in Claude

1. Check config file syntax (valid JSON?)
2. Check paths are absolute and correct
3. Restart Claude Desktop **completely**
4. Check Claude Desktop logs:
   - Windows: `%APPDATA%\Claude\logs`
   - macOS: `~/Library/Logs/Claude`

### Tool Execution Fails

1. Ensure Python venv is activated in the command path
2. Check workspace directory exists and is writable
3. For synthesis: Ensure Docker is running

### Workspace Isolation

Each session gets its own folder:
- Default session: `workspace/default/`
- Custom session: `workspace/<session_id>/`

Both MCP and FastAPI can share sessions safely!

---

## Advanced: Remote Access (SSE / Streamable HTTP)

The MCP server supports three transport modes — no authentication required:

| Transport | Command | Use Case |
|-----------|---------|----------|
| `stdio` (default) | `python mcp_server.py` | Local (Claude Desktop, VS Code) |
| `sse` | `python mcp_server.py --transport sse` | Remote via Server-Sent Events |
| `http` | `python mcp_server.py --transport http` | Remote via Streamable HTTP |

### Start Remote Server

```bash
# SSE transport (widely supported by MCP clients)
python mcp_server.py --transport sse --host 0.0.0.0 --port 8080

# Streamable HTTP transport (newer MCP spec)
python mcp_server.py --transport http --host 0.0.0.0 --port 8080

# Custom host/port
python mcp_server.py --transport sse --host 0.0.0.0 --port 9090
```

### Connect from Claude Desktop (Remote SSE)

```json
{
  "mcpServers": {
    "rtl-design-agent-remote": {
      "url": "http://<server-ip>:8080/sse"
    }
  }
}
```

### Connect from VS Code (Remote SSE)

In `.vscode/settings.json` or VS Code MCP config:
```json
{
  "mcp": {
    "servers": {
      "rtl-design-agent-remote": {
        "type": "sse",
        "url": "http://<server-ip>:8080/sse"
      }
    }
  }
}
```

### Connect using Streamable HTTP

```json
{
  "mcpServers": {
    "rtl-design-agent-remote": {
      "url": "http://<server-ip>:8080/mcp"
    }
  }
}
```

### Deploy on Cloud / Docker

```bash
# On cloud machine
cd /path/to/RTL_AGENT
source .venv/bin/activate
python mcp_server.py --transport sse --host 0.0.0.0 --port 8080
```

Or add to `docker-compose.yml`:
```yaml
services:
  mcp-remote:
    build:
      context: .
      dockerfile: Dockerfile.backend
    command: python mcp_server.py --transport sse --host 0.0.0.0 --port 8080
    ports:
      - "8080:8080"
    volumes:
      - ./workspace:/app/workspace
```

> **Note**: No authentication is required. If you need to restrict access, use network-level controls (firewall rules, VPN, reverse proxy).

---

## Advanced: Cloud Desktop Setup (SSH/stdio)

To use from a remote machine via SSH (alternative to SSE):

### 1. Run MCP Server on Cloud

```bash
# On cloud machine
cd /path/to/RTL_AGENT
source .venv/bin/activate
python mcp_server.py
```

### 2. SSH Tunnel (Optional)

For secure remote access, you can use SSH tunneling or run the MCP server with SSE transport instead of stdio.

### 3. Configure Local Claude Desktop

```json
{
  "mcpServers": {
    "rtl-design-agent-cloud": {
      "command": "ssh",
      "args": [
        "user@cloud-server",
        "cd /path/to/RTL_AGENT && .venv/bin/python mcp_server.py"
      ]
    }
  }
}
```

Now you run OpenROAD synthesis on the cloud from your local Claude Desktop!

---

## SYSTEM_PROMPT in Action

When Claude loads the "RTL Design Workflow" prompt, it receives:

```
You are "The Architect", an expert autonomous agent specialized in 
digital hardware design.

You have deep expertise in:
- Verilog-2001 and SystemVerilog (IEEE 1800-2017)
- Digital logic design patterns (FSMs, pipelines, memories, arithmetic)
- Verification methodologies (self-checking testbenches, assertions, coverage)
- Physical design concepts (timing, area, power tradeoffs)
- OpenROAD/ORFS synthesis flow
- ASIC design for SkyWater 130nm PDK

[... 500+ lines of best practices, workflows, anti-patterns ...]

## STANDARD WORKFLOW

### Phase 1: SPECIFICATION (Always First!)
1. Parse the request
2. Call `write_spec`
3. Inform the user to review

### Phase 2: IMPLEMENTATION
5. Call `read_spec` to load confirmed specification
6. Write the RTL file
7. Write the testbench

[... detailed instructions ...]
```

This ensures Claude follows **your exact methodology** even though it's using its own intelligence to orchestrate the tools!

---

## Next Steps

Want to extend this further?

1. **Add MCP Resources** - Expose workspace files as browsable resources
2. **Add More Prompts** - Specialized prompts for verification-only, synthesis-only, etc.
3. **Streaming Results** - Use MCP progress notifications for long-running synthesis
4. **VS Code Integration** - Use the same MCP server with GitHub Copilot in VS Code

The MCP server is production-ready and preserves your entire expert workflow! 🚀
