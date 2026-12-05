# How should people use SiliconCrew + plugins?

Three ways to put "SiliconCrew as a harness for hardware design, with
pluggable EDA tools" in front of people. This doc compares them against what
the repo already has, then makes a recommendation. The plugin format itself is
in [PLUGINS.md](PLUGINS.md).

| | **A. Packaged MCP plugin** for Claude Code / Codex | **B. SiliconCrew UI**, agent in a sidebar | **C. Hosted sandbox**: pick plugins, design a chip |
|---|---|---|---|
| Who runs the agent loop | the user's coding agent | SiliconCrew's architect agent (or Codex runtime) | SiliconCrew, on our infra |
| Who pays for tokens | the user's existing subscription | the user (BYOK) or us | us (free tier) or the user (BYOK) |
| Who runs EDA tools | the user's machine (local stdio) or our hosted MCP | the user's machine (self-host) or Cloud Run | us: Cloud Run + ORFS Cloud Run Job |
| Install friction | one `plugin install` / one config entry, plus EDA images | clone, `pip`, `npm`, docker images | none: a URL |
| What's shown | text, plus whatever the client renders | waveforms, layout, schematic, PPA hero, runs pane, activity feed | same as B |
| Plugin story | `export` copies tools (via MCP) and skills | plugins appear in Command Surface + agent automatically | per-session plugin picker, operator-vetted catalogue |
| What exists today | `mcp_server.py` (stdio / SSE / HTTP), remote auth, Codex bound sessions, `.mcp.json`; **new:** `python -m src.plugins export` | the Next.js workbench (`frontend/`), chat, threads, model picker | `deploy/terraform`, Cloud Run backend, GCS workspaces, Cloud SQL, WorkOS, BYOK, quotas |
| Biggest risk | Silicon Crew becomes "a bag of tools" and loses its workflow (honest metrics, attempt log, skills) | competing with Claude Code / Cursor on agent UX; maintaining a big frontend | cost, abuse, multi-tenant security of arbitrary EDA tools on shared infra |

## A. Packaged MCP for Claude Code / Codex

**What it is.** SiliconCrew's MCP server plus its skills, packaged in the
client's plugin format. One command produces it from the live plugin registry:

```bash
python -m src.plugins export claude-code --out dist/siliconcrew          # local stdio server
python -m src.plugins export codex --out dist/siliconcrew --remote https://<host>/mcp
```

Claude Code reads `.claude-plugin/plugin.json` with inline `mcpServers`, and
Codex reads `.codex-plugin/plugin.json` + `.mcp.json`. Both read
`skills/<name>/SKILL.md`, the same Agent Skills format SiliconCrew already
stores its skills in. That is the leverage: **the knowledge half of every
plugin (its skills) travels to the external agent unchanged, and the tool half
travels through the MCP server**, which already advertises plugin tools like
core ones.

**For it**
- Lowest cost to us. The user's subscription pays for every token, and with a
  local stdio server their machine pays for every EDA run.
- Goes where engineers already are. Hardware engineers adopting AI coding
  agents will meet SiliconCrew inside the tool they already use, not as a
  second app.
- The repo was built for this: `SERVER_INSTRUCTIONS`, the session tools
  and the session gate, the Codex `--bound-session` mode,
  `docs/MCP_SESSION_GUIDE.md`, hosted MCP auth (`deploy/MCP_REMOTE_AUTH.md`).
  The tool-description work (hidden-by-default tools, honest JSON verdicts)
  pays off most here, because a stranger's agent sees nothing but the
  descriptions.
- Easy to compare against. There is a published prior effort (MCP4EDA, arXiv
  2507.19570, which wraps Yosys, Icarus, OpenLane, GTKWave and KLayout behind
  MCP; a community `mcp4eda` collection adds Verilator, Verible and others).
  What SiliconCrew adds beyond "tools over MCP" is the *session model*: one
  design workspace with its manifest, run history, attempt log, honest PPA
  reports and skills. A user can see that difference in five minutes.

**Against**
- Nothing visual. Waveforms, layouts and schematics are SiliconCrew's best
  demo, and a terminal agent shows file paths. The hosted UI can deep-link a
  session (`/w/<sid>`) as a partial fix.
- Each client renders, trusts and times out differently (Codex's ~120 s tool
  ceiling is why sby/xls cap at 110 s).
- Local EDA install is still a hurdle (ORFS image ~GBs). `--remote` moves it
  to the hosted backend, which brings in C's cost question for EDA compute
  (not tokens).

## B. SiliconCrew UI with the agent in a sidebar

**What it is.** It already exists: the Next.js workbench (`frontend/`) with the
artifact centre (code, waveform, layout, schematic, report, interactive sim),
runs pane, activity feed and chat. Plugins reach it with no frontend work:
plugin tools come from the same registry, so they show up in the Command
Surface (`build_catalog()`), are offered to the architect agent, and have
their results logged in the activity feed. `GET /api/plugins` (new) gives a
settings page its data.

**For it**
- The best experience for showing results. Seeing a PPA hero, a routed layout
  and a waveform next to the conversation is what makes the project legible
  to a non-expert (a recruiter or a hiring manager).
- Full control of the loop: subagents, tool sets, model choice, attempt
  provenance.

**Against**
- Owning an agent UI is a race against Claude Code, Cursor and Codex, with a
  team of one.
- Self-hosting it is the highest-friction path of the three.

## C. Hosted sandbox: anyone picks plugins and designs a chip

**What it is.** B, on the hosted backend, open to anyone with a sign-in. Plus
a per-session plugin picker over an **operator-vetted catalogue** (in v1, not
arbitrary user uploads).

**What the plugin harness already gives it.** The same registry serves every
tenant. Command tools run through the ToolEngine with a scrubbed environment
in the tenant's own workspace, MCP plugin servers run one process per call
with the tenant's workspace as cwd, and code plugins are off on hosted
without an explicit operator flag. What C still needs:
1. **Per-session plugin selection.** Today enablement is per server. This
   should be a session-level filter in the same shape as `tool_sets.yaml`
   (focus, not authority). It is a small change on top of the registry.
2. **Stronger isolation for command and MCP plugins on Cloud Run.** Native
   mode is a subprocess in the API container. The right home is the existing
   ORFS pattern: a Cloud Run Job per heavy run (already built for synthesis),
   or gVisor/Firecracker-class sandboxes for interactive tools.
3. **Cost controls.** These exist for tokens (`quotas.py`: per-user
   tokens/day, a global cost ceiling) and need an EDA-compute twin
   (CPU-seconds per user per day). For scale, third-party agent sandboxes
   list roughly $0.05 per vCPU-hour wall-clock (E2B and Daytona, per
   Fly.io's October 2026 comparison). A 4-vCPU ORFS run of 15 minutes is
   about $0.05 of compute. Tokens, not EDA, dominate the bill unless
   synthesis is free and unlimited.

**For it**
- Zero install. A link that ends in a routed chip is the strongest possible
  demo, and the strongest artefact for a job search.

**Against**
- Most expensive and most security-sensitive. Arbitrary designs drive EDA
  binaries on shared infra, and a free tier attracts abuse.
- Agentic chip design is a funded commercial category (e.g. ChipAgents raised
  a $50M Series A1 in February 2026, $74M total). A free hosted sandbox from
  a single developer will not out-feature that. What it can do is show
  engineering judgement in public.

## Recommendation

**Make A the primary distribution channel, keep B as the showcase, and build
C as a narrow, rate-limited demo, not a product.**

1. **A first (small effort, already mostly built).** Ship the exported
   Claude Code / Codex plugin, pointing at the hosted MCP (`--remote`) with
   the local stdio server as the self-host option. Publish it to a
   marketplace repo so `plugin install` is one line. It is the lowest-cost
   way to get real users, and it makes the plugin harness pay off
   immediately: a contributor writes a 30-line `siliconcrew-plugin.yaml`, and
   every Claude Code / Codex user of SiliconCrew gets the tool *and* the skill
   that teaches it.
2. **B stays the place where results are shown.** Add one thing:
   deep links from MCP tool results to the hosted workbench (`/w/<sid>`), so
   an A user can click through to see waveforms and layouts. That links A and
   B without rebuilding chat in a terminal.
3. **C as a demo with hard caps.** Curated plugins only (sby, xls,
   yosys-stat, plus Verilator/Verible ported as command plugins), per-session
   plugin selection as a focus filter, EDA-compute quotas mirroring the token
   quotas, and synthesis kept on the existing Cloud Run Job sandbox. No user
   uploads of Python or MCP plugins on hosted. The trust model already
   refuses them without an operator flag.

Why this order: A gets usage, B shows design quality, and C is the memorable
link. Building C first spends the most money and the most security effort on
the least-proven path.

## Next steps this PR enables (not in it)

- `Verilator`, `Verible`, `sv2v`, `OpenSTA` as declarative command plugins
  (each is roughly one manifest, as `plugins/yosys-stat` shows).
- Per-session plugin selection (focus filter over the registry).
- `--network none` for plugin containers in `run_docker_command`. The
  current docker path, shared with sby/xls/cocotb, does not restrict network.
- A pooled MCP process per (plugin, workspace) if per-call spawn latency
  matters.
- A marketplace repo with the exported Claude Code / Codex plugin.

Sources: Claude Code plugins reference (code.claude.com/docs/en/plugins-reference);
Codex plugin build guide (developers.openai.com/codex/plugins/build);
MCP4EDA (arxiv.org/abs/2507.19570); mcp4eda listing (mcpservers.org/servers/ssql2014/mcp4eda);
ChipAgents funding (siliconangle.com, 2026-02-18); Fly.io AI sandbox pricing comparison
(fly.io/learn/ai-sandbox-pricing, rates checked 2026-10-05).
