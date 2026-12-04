# SiliconCrew as an MCP App: the workspace inside Claude and ChatGPT

Status: prototype (this PR). Researched 2026-12-04 against the MCP Apps spec
2026-01-26 and the Claude and ChatGPT developer docs of that week.

## What an MCP App is, in plain words

Today an MCP tool returns text. The assistant reads it, and you read the
assistant's summary of it. An **MCP App** lets the same tool also say "and here
is a page that shows this result". The page is an HTML file the MCP server
serves under a `ui://` address. The chat app (Claude, ChatGPT, VS Code, Goose,
Cursor) loads it in a locked-down iframe next to the tool call, hands it the
tool's input and result, and lets it ask the server for more data.

Three pieces, all standard since January 2026 (extension id
`io.modelcontextprotocol/ui`):

1. **A tool points at a page.** `tools/list` puts
   `_meta.ui.resourceUri = "ui://siliconcrew/workspace.html"` on a tool.
2. **The server serves the page.** `resources/read` of that address returns
   HTML with MIME type `text/html;profile=mcp-app`.
3. **The page and the chat talk over `postMessage`** using MCP's own JSON-RPC:
   the page receives the tool's arguments and result, can call the server's
   tools (`tools/call`), can ask to be moved to a bigger area
   (`ui/request-display-mode`), and can post a message into the chat as the
   user (`ui/message`). Tools marked `visibility: ["app"]` are callable by the
   page but hidden from the model.

A client that does not support the extension ignores the metadata, so the same
server keeps working unchanged in Claude Code, Codex or any plain MCP client.

## What each host supports today

| | Claude (web, desktop) | ChatGPT | Claude Code / Codex CLI |
|---|---|---|---|
| Renders MCP Apps | Yes, since Jan 2026 | Yes, "fully compatible with the MCP Apps spec" since Feb 2026 | No place to draw an iframe; tools work as text |
| Inline view in the conversation | Yes | Yes (cards, carousels) | |
| **Side panel next to the chat** | Yes: `fullscreen` mode opens in a right-hand panel in the unified Chat/Cowork experience; a server can ask for it with `_meta.ui.preferredDisplayMode: "fullscreen"`. Not in every organization yet. | Fullscreen (composer stays) and picture-in-picture. A thread side panel exists through OpenAI's own `"openai/ui"` entrypoints extension (`{type: "thread"}`), not the standard. | |
| Each new tool call | Opens a new view; in the side panel it **replaces** the previous view from the same connector | New widget per call | |
| Page calls server tools | Yes (`callServerTool`, no approval prompt) | Yes | |
| Model calls tools the page registers | Yes, remote connectors only, limited rollout | Not documented | |
| Embed an existing website in the view | Only for Verified directory connectors, or custom connectors in a limited set of orgs, after the user allows the origin; no IP/localhost | Not covered | |
| Local (stdio) servers | Render in Claude Desktop | Needs a public HTTPS URL | |

Sources: [MCP Apps announcement](https://blog.modelcontextprotocol.io/posts/2026-01-26-mcp-apps/),
[spec 2026-01-26](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx),
[Claude: display modes and side panel](https://claude.com/docs/connectors/building/mcp-apps/display-modes),
[Claude: app tools](https://claude.com/docs/connectors/building/mcp-apps/app-tools),
[Claude: embedded sites](https://claude.com/docs/connectors/building/mcp-apps/embedded-sites),
[Claude: troubleshooting and size limits](https://claude.com/docs/connectors/building/mcp-apps/troubleshooting),
[ChatGPT: MCP Apps in ChatGPT](https://developers.openai.com/apps-sdk/mcp-apps-in-chatgpt),
[ChatGPT: extensions (sidebar, thread, file)](https://developers.openai.com/apps-sdk/build/extensions),
[ChatGPT Apps SDK changelog](https://developers.openai.com/apps-sdk/changelog).

Limits that matter for EDA data:

* The page runs under a default CSP with **no network** (`connect-src 'none'`).
  Everything comes through tool calls, which is what this prototype does.
* Claude moves model-visible tool results over ~150,000 characters out of the
  conversation, and the view then never hydrates. So big data (VCDs, layouts)
  must come from app-only tools the page calls, never from the design tool's
  own result. This prototype follows that rule.
* The page restarts from its HTML whenever it reloads. State lives on the
  server (here it already does: the run directory is the database).

## Feasibility verdict

**Claude: yes, and it matches the ask closely.** A run-producing tool call
opens the workspace in the right-hand side panel; each later call from
SiliconCrew replaces it with a view focused on the new run; the panel keeps a
live run fresh while it is running. Waveforms and layouts render inside it.
Two honest caveats: the side panel is not yet in every organization or
conversation (it falls back to full screen or inline), and it needs the
unified Chat/Cowork experience.

**ChatGPT: yes for the views, partly for the panel.** The same server and page
render as inline cards with a fullscreen and picture-in-picture mode. A
persistent right-hand panel needs OpenAI's own `"openai/ui"` thread entrypoint,
a small ChatGPT-only addition on top (deferred, see below).

**"The whole workbench UI on the right" (embed the Next.js app): not now.**
Embedding a website is gated (Verified directory listing, or a limited set of
orgs for custom connectors), refuses localhost and IPs, needs a public HTTPS
deployment with `frame-ancestors` set for Claude's sandbox host, and needs a
token hand-off for sign-in. Hosted SiliconCrew is not deployed. The native
page in this PR gets the same core value (watch runs, open waveforms and
layouts) with none of those dependencies, and it also works for self-hosters.

**Does a UI make the tools more compelling than bash?** Not to the model. The
recent plugin-vs-bash experiment showed Claude preferring bash when both were
available; a page does not change which tool the model picks, because the model
never sees the page. What it changes is the **user's** experience, which is the
argument for running SiliconCrew as a connector in Claude or ChatGPT (no bash
there at all, so the tools are the only way in) rather than inside a coding
agent. That is the right home for the app.

## What this PR builds

```
 assistant calls run_simulation / start_synthesis / get_synthesis_status / ...
        │   tools/list put _meta.ui.resourceUri on these tools
        ▼   (declared per tool: @policy(opens_view=True))
 host reads ui://siliconcrew/workspace.html  (static page, no network)
        │
        ▼   page ⇄ host: postMessage JSON-RPC
 ┌────────────── workspace view (side panel) ───────────────┐
 │ Runs (status chips)     Overview | Waveform | Layout | File │
 │ Files (tree)            canvas VCD viewer, GDS as SVG       │
 │ Activity (the same attempt_events.jsonl as the workbench)  │
 └───────────────────────────────────────────────────────────┘
        │  tools/call (app-only, hidden from the model)
        ▼
 ui_workspace_snapshot  ui_waveform_data  ui_layout_svg   (+ read_file)
        │  same session checks as every tool; no events, no sync
        ▼
 the run directory (run_meta.json, VCD, GDS)
```

* `src/mcp_app/__init__.py`: negotiation helper, tool metadata, the view
  resource, and the three app-only read tools.
* `src/mcp_app/workspace.html`: the page. Vanilla JS, about 60 lines of
  protocol, no SDK bundle, no build step, no CDN.
* `src/utils/vcd_view.py`, `src/utils/layout_view.py`: the VCD parse and the
  GDS→SVG render moved out of `api.py` so the workbench and the view share one
  implementation.
* `ToolPolicy.opens_view` and the derived `tool_catalog.OPENS_VIEW`: which tools
  open the view is declared on each tool, not listed in the MCP layer.

Invariants kept: the page is a viewer and never runs a design tool by itself
(its one write to the conversation is the "Ask about this run" button, a
user click); it refreshes only while a run is live and shows "checked Ns ago";
the app-only tools pass the same bound-session, handle-ownership and hosted
ownership checks as every session tool; plain clients see no new tools.

## Deferred

* Test in real Claude and ChatGPT. This PR was verified with unit tests and a
  mock host in Playwright (screenshots in the PR), not in a live host: that
  needs the server reachable over HTTPS as a custom connector.
* `ui.domain` (stable sandbox origin) for the hosted connector URL.
* ChatGPT's `"openai/ui": {entrypoints: [{type: "thread"}]}` for a persistent
  panel there.
* App tools for Claude (`app.registerTool`), so the model can say "show
  `dut.state` at 400 ns" and the open waveform obeys. Needs a remote connector.
* Instance supersession: older inline copies keep their last snapshot.
* Synthesis stage reports and metrics charts in the view; schematic tab.
* Embedding the full Next.js workbench, once hosted is redeployed and Claude
  opens embedded sites for custom connectors more widely.
* MCP SDK v2 (PR #135): only `RTLDesignMCPServer.client_supports_ui()` reads
  client capabilities; point it at the per-request `_meta` capabilities there.
