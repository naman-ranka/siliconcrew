# SiliconCrew plugins

A **plugin** packages one open-source EDA tool (or a family of them) for
SiliconCrew: the tools the agent calls, the image or binaries they run in, and
the skills that teach the agent when and how to use them. Adding Verilator,
OpenSTA, Verible or Magic should be as easy as adding an MCP server to Claude
Code — and once added, the tool behaves exactly like a built-in one.

- **Bundled** plugins live in [`plugins/`](../plugins) and ship with
  SiliconCrew: `sby` (SymbiYosys formal), `layout-checks` (Magic DRC and
  Netgen LVS), `xls` (Google XLS HLS), and `yosys-stat` (a 30-line declarative example, off by default).
- **User** plugins live in `$SILICONCREW_PLUGINS_DIR`
  (default `~/.siliconcrew/plugins`) and are **off until enabled**.

The design choice that matters most: **plugin tools join the existing tool
registry, they do not get a side channel.** Every plugin tool has a pydantic
argument schema and an `@policy` like the core tools in
`src/tools/wrappers.py`. So it is advertised over MCP, offered to the agent,
listed in the Command Surface, sign-in gated, workspace-confined and
workspace-synced through exactly the same code paths. A model cannot tell a
plugin tool from a core one, and neither can the security checks.

---

## Layout

```
my-plugin/
├── siliconcrew-plugin.yaml   # the manifest (required)
├── tools.py                  # in-process Python tools (optional)
├── engine.py                 # anything tools.py imports, relatively (optional)
├── Dockerfile                # the image the tools run in (optional)
├── skills/<name>/SKILL.md    # Agent Skills this plugin contributes (optional)
├── .mcp.json                 # MCP servers, Claude Code format (optional)
└── mcp-tools.lock.json       # pinned MCP tool list, written by `sync`
```

The layout is close to a Claude Code or Codex plugin on purpose. `skills/` and
`.mcp.json` use the same formats those clients use, so the same skills reach
SiliconCrew's own agent and, through `export`, an external one.

## The manifest

```yaml
schema_version: 1              # required; only 1 exists
name: sby                      # required; [a-z][a-z0-9-]*, must equal the directory name
version: 1.0.0                 # required; semver
description: >-                # required; one or two sentences
  Formal verification with SymbiYosys.
license: Apache-2.0
homepage: https://...
upstream: {name: SymbiYosys, url: https://github.com/YosysHQ/sby, license: ISC}
enabled_by_default: true       # bundled plugins only; user plugins always need `enable`
runtime:
  image: siliconcrew-sby:latest        # used when SIM_ENGINE=docker (the local default)
  dockerfile: Dockerfile               # `python -m src.plugins build sby` builds `image` from it
  native_binaries: [sby, yosys, z3]    # what must be on PATH when SIM_ENGINE=native (hosted)
tools:                          # zero or more, of two kinds:
  - tools:sby_tool              #   "module:attr" -> a Python tool (kind 1)
  - name: yosys_stat            #   a mapping     -> a command tool (kind 2)
    ...
mcp_servers:                    # kind 3; may also come from .mcp.json
  default: {command: python3, args: [server.py]}
skills: skills                  # default: ./skills if it exists
```

Unknown keys are errors, not warnings. A half-loaded plugin looks like a
broken model, not a broken config, and costs an afternoon to track down.

### Kind 1: Python tools

```python
# plugins/sby/tools.py
from langchain_core.tools import tool
from src.tools.policy import ALL_SURFACES, policy
from .engine import run_sby

@tool(parse_docstring=True)
@policy(category="verification", protected=True, mutates=True, async_job=False,
        surfaces=ALL_SURFACES, requires_session=True)
def sby_tool(sby_file: str) -> str:
    """..."""
```

This is the same decorator pair every core tool uses, imported from
`src/tools/policy.py`, which has no dependencies, so a plugin never imports
the registry that loads it. Each plugin is imported as its own package
(`siliconcrew_plugins.<name>`), so relative imports work and two plugins can
both have a `tools.py`. Use this kind when the tool needs real logic, such as
the sby plugin's `.sby` normaliser or the xls plugin's staged flow.

### Kind 2: command tools (no Python)

```yaml
tools:
  - name: yosys_stat
    description: |
      Synthesize RTL to generic gates with Yosys and report `stat` ...
    command: "yosys -Q -T -p 'hierarchy -check -top {top_module}; synth {flatten} -top {top_module}; stat' {verilog_files}"
    args:
      verilog_files: {type: files, exts: [.v, .sv], required: true, description: RTL sources.}
      top_module:    {type: identifier, required: true, description: Top-level module.}
      flatten:       {type: boolean, flag: -flatten}
    timeout: 110                 # seconds, 1..3600
    policy: {category: analysis, protected: true, mutates: false}
    success: {exit_codes: [0], fail_regex: "^ERROR:"}
```

| arg `type` | schema | substituted as |
|---|---|---|
| `string` | string, must not start with `-` | `shlex.quote`d |
| `file` | string | resolved in the workspace (path, basename or stem, with `exts`), `./`-prefixed if it starts with `-`, then quoted |
| `files` | list of strings | each resolved, `./`-prefixed if needed, quoted, space-joined |
| `identifier` | string matching `^[A-Za-z_][A-Za-z0-9_]*$` (no `$`, so nothing for the shell to expand) | bare |
| `integer` / `number` | int / float, optional `min` / `max` | bare |
| `enum` | one of `choices` | bare |
| `boolean` | bool | `flag` if true, else empty (`1`/`0` without a flag) |

**Injection safety is checked when the manifest loads, not left to the
author.** The loader tracks shell quoting through the template and refuses a
quoted type (`string`/`file`/`files`) placed inside quotes. `shlex.quote`
output nested in `'...'` would end the outer quote, so that would be an
injection. `shlex.quote` stops shell injection but not *option* injection,
so a `string` may not start with `-` and a file path that does gets a `./`
prefix. Bare types can sit inside a quoted script (like `{top_module}`
above) because their validation admits no shell metacharacter. File arguments
go through the same resolver as every core tool, so `../../etc/passwd` is
refused before anything runs.

The command runs through the **ToolEngine** seam, the same one sby, xls and
cocotb use. With `SIM_ENGINE=docker` (local) it runs in `runtime.image` with
the workspace mounted. With `SIM_ENGINE=native` (hosted) it runs as a
subprocess in the workspace with a **scrubbed environment**, so no API keys or
database URLs reach the binary. The result is JSON with a machine verdict
(`status`: `ok`/`failed`/`timeout`/`error`), the command, the return code and
output tails. It is JSON rather than prose because a passing tool log
routinely contains the word "Error".

**What a run means for the report (optional `report:` key).** Every command
tool run leaves a report record (status, command, output tail), and its reply
carries the record id as `"record"` so `get_run_report(<id>)` can open it. On
its own an exit code is not a statement about the design, so without a
`report:` key the run adds no check, metric or finding to the design report.
To say more, declare it:

```yaml
    report:
      # Only if this tool judges the design. The row id is namespaced as
      # "plugin.<plugin name>.<id>" ("plugin.yosys-stat.stat"), a namespace no
      # core check uses, so a plugin cannot write "lint", "timing" or "sim.rtl".
      check: {id: stat, label: Yosys stat}
      metrics:
        - {id: cells, label: Cells, regex: 'Number of cells:\s+(\d+)', pick: last, better: lower}
        - {id: wires, label: Wires, regex: 'Number of wires:\s+(\d+)', pick: last}
      findings:
        regex: '^(?P<severity>Warning|ERROR): (?P<message>.*)$'
```

- With `check`, the verdict is `pass` when the run's status is `ok` and
  `fail` otherwise (including a timeout).
- Regexes run one line at a time over the **full** output (not the tail in the
  reply). A metric regex needs one capture group around the number; `pick`
  is required and says which match counts when there are several (`first`,
  `last`, `sum`, `max`, `min`; `yosys stat` prints a count per module).
- The findings regex needs a `(?P<message>...)` group and may also name
  `severity`, `file`, `line` and `code`.
- Ids match `^[a-z][a-z0-9_.-]{0,39}$`; each regex is at most 300 characters
  and is compiled when the manifest loads, so a bad one fails the load.
- The regexes run in a short-lived child process with a hard deadline (5 s,
  never more than the tool's own `timeout`), because a regex that backtracks
  catastrophically cannot be stopped inside the server. If the deadline hits,
  the tool's own result is unchanged and its record carries the note "report
  parsing timed out" and no metrics.
- A user plugin may not be named after a core check namespace (`lint`,
  `syntax`, `sim`, `timing`, `signoff`, `equiv`, `constraints`, `drc`, `sby`,
  `formal`, `cocotb`, `xls`, `plugin`); such a plugin is refused at load.

`plugins/yosys-stat/siliconcrew-plugin.yaml` declares metrics and findings
and no `check`: stat counts rank designs, they do not pass or fail one.

### Kind 3: MCP servers

```json
// .mcp.json — the Claude Code format, so an existing server config pastes in
{"mcpServers": {"default": {"command": "python3", "args": ["server.py"]}}}
```

Or inline in the manifest, with SiliconCrew-specific options:

```yaml
mcp_servers:
  default:
    command: python3
    args: [server.py]           # a path that exists in the plugin resolves against it
    env: {FOO: bar}
    tool_prefix: fake_eda       # default: the plugin name; tools become <prefix>_<tool>
    include: [count_modules]    # default: every locked tool
    policy: {category: analysis, mutates: false}   # applies to every proxied tool
    timeout: 110
```

Then pin the server's tools:

```bash
python -m src.plugins sync fake-eda     # prints + / - / ~ per tool; commit the lock
```

- **Nothing is spawned at import.** The registry is built from
  `mcp-tools.lock.json`, so every Codex subprocess, API worker and test does
  not start N servers to learn what exists.
- **Rug-pull protection.** The lock pins each tool's name, description and
  schema with a sha256 digest. (It pins what the agent is *told*, not what
  the server *does*: `sync` plus a lock diff is not a review of the server's
  code, and `env` in the manifest is passed through, so do not put secrets
  there for a server you have not read.) At call time the live tool must still hash to
  the pinned digest, or the call is refused. A server cannot silently rewrite
  a tool description (that text is prompt) after review. A hand-edited lock
  fails the same check.
- **One process per call, in the workspace.** The server starts with the
  session workspace as its cwd, `SILICONCREW_WORKSPACE` set and a scrubbed
  environment. It answers one `tools/call`, then exits. No process ever holds
  two tenants' workspaces. A pool keyed by (plugin, workspace) is a later
  optimisation behind the same interface.
- Only `stdio` servers are supported. A remote MCP server is a connector on
  the client, not something SiliconCrew should proxy.

### Skills

`skills/<name>/SKILL.md` in the [Agent Skills](../skills/README.md) format.
A plugin's skills join the **built-in layer** while the plugin is enabled and
leave it when the plugin is disabled. That is why `xls-dslx-frontend` moved
into the xls plugin: it was being offered on servers that could not run XLS.
A plugin skill may not reuse a core skill's name (that is a load error).
Users can still replace or disable it in their own layer like any built-in.

## Trust model

| | bundled | user |
|---|---|---|
| on by default | if `enabled_by_default: true` | **never**; `python -m src.plugins enable <name>` |
| can be turned off | yes (`disable`) | yes |
| load failure | **fails loud** (it's a build bug) | fails soft: reported by `list`, tools absent, server keeps running |
| hosted, runs host code (Python / MCP) | allowed (reviewed in-repo) | needs `SILICONCREW_PLUGINS_ALLOW_CODE=1` |
| hosted, command tools only | allowed | allowed |

- **Enablement is explicit** (`enabled.yaml` beside the user plugins). A
  cloned repo or an unpacked archive containing a plugin directory runs
  nothing.
- **A plugin can never shadow a core tool.** A name collision with
  `write_file` (or with an earlier plugin's tool) refuses that plugin.
- **Policy is a floor, not a grant.** `protected`, `mutates` and the session
  requirement are enforced by the same gates as core tools. Proxied and
  command tools always require a session. Hiding a tool with `surfaces` is
  focus, not security (see `config/tool_sets.yaml`).
- Python tools and MCP servers are code. Enabling one is like `pip install`:
  it trusts the author. Command tools only run a binary the operator
  installed, against validated arguments, which is why they are the
  recommended kind for third-party contributions.

## CLI

```bash
python -m src.plugins list [--json]     # every plugin: source, on/off, tools, errors
python -m src.plugins validate DIR      # parse + build tools; exit 1 on error (use in CI)
python -m src.plugins enable NAME       # edits $SILICONCREW_PLUGINS_DIR/enabled.yaml
python -m src.plugins disable NAME      # works for bundled plugins too
python -m src.plugins sync NAME         # pin MCP tools (review the diff)
python -m src.plugins build NAME        # docker build runtime.image from runtime.dockerfile
python -m src.plugins doctor [NAME]     # image built? binaries on PATH? lock present?
python -m src.plugins new NAME [--dir]  # scaffold a command-tool plugin
python -m src.plugins export claude-code|codex --out DIR [--remote URL]
```

`GET /api/plugins` serves the same view to the web UI (read-only, without
server paths or error details).

## Writing your first plugin (five minutes)

```bash
python -m src.plugins new verilator-lint            # ~/.siliconcrew/plugins/verilator-lint
$EDITOR ~/.siliconcrew/plugins/verilator-lint/siliconcrew-plugin.yaml
python -m src.plugins validate ~/.siliconcrew/plugins/verilator-lint
python -m src.plugins enable verilator-lint
python -m src.plugins doctor verilator-lint
# restart the API / MCP server: the tool is now in tools/list, the agent and the Command Surface
```

## Porting a core tool to a plugin

What was done for `sby_tool` and `run_xls_flow`:

1. `git mv` the engine module and Dockerfile into `plugins/<name>/`.
2. Move the `@tool`/`@policy` function into `plugins/<name>/tools.py`,
   changing only its imports (policy from `src.tools.policy`, the engine
   relatively).
3. Delete it from `CORE_TOOLS`. `ALL_TOOLS = CORE_TOOLS + plugin tools`, so
   the name, schema, policy and surfaces are unchanged for every client.
4. Point tests at `src.plugins.plugin_module("<name>", "engine")`.
5. Move any skill that only makes sense with the tool into `plugins/<name>/skills/`.

## Exporting SiliconCrew as a Claude Code / Codex plugin

```bash
python -m src.plugins export claude-code --out ./dist/siliconcrew
python -m src.plugins export codex --out ./dist/siliconcrew-codex --remote https://.../mcp
```

The export writes the client's plugin manifest (`.claude-plugin/plugin.json`
or `.codex-plugin/plugin.json` + `.mcp.json`), registers the SiliconCrew MCP
server (a local stdio server, or the hosted endpoint with `--remote`), and
copies **every skill of the shipped layer**, including enabled plugins'
skills. Enabling a SiliconCrew plugin and re-exporting is all an external
agent needs to get both that plugin's tools and its know-how. See
[PLUGINS_DELIVERY.md](PLUGINS_DELIVERY.md) for why this is the recommended
primary delivery mode.
