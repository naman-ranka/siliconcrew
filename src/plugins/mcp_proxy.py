"""Proxy an MCP server's tools into the SiliconCrew registry.

A plugin may ship (or name) its own MCP server — the format most new EDA
integrations will arrive in. Its tools become ordinary registry tools: one
pydantic schema, one ``@policy``, offered on the surfaces the manifest says,
through the same session gate, sign-in gate and workspace sync as everything
else. The agent cannot tell a proxied tool from a built-in one, which is the
point.

Two decisions shape this module.

**A lock file, not live discovery.** Tool lists are read from
``mcp-tools.lock.json`` — written by ``python -m src.plugins sync <plugin>`` —
never by spawning servers when the registry is imported. Import-time spawning
would make every Codex subprocess, every test and every API worker start N
servers to learn what exists; it would make the registry depend on whether a
third-party process happened to start; and it would let a server change its
tools (descriptions are prompt text) without anyone reviewing it. The lock
pins each tool's name, description and schema with a digest; at call time the
live tool must still hash to the pinned digest or the call is refused
("rug-pull" protection). Updating a plugin's tools is a reviewable diff.

**One server process per call, in the session workspace.** The server starts
with the session workspace as its cwd and ``SILICONCREW_WORKSPACE`` set, runs
one ``tools/call``, and exits. That is slower than a pool, and correct by
construction on the multi-tenant hosted server: no process ever holds two
tenants' workspaces, and there is no long-lived state to leak. A pool keyed
by (plugin, workspace) is a later optimization behind the same interface.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.tools import StructuredTool

from src.plugins.manifest import (
    MCP_LOCK_FILENAME,
    TOOL_NAME,
    McpServerSpec,
    PluginError,
    PluginManifest,
)
from src.plugins.schema import UnsupportedSchema, is_nullable, model_from_json_schema
from src.tools.policy import policy

LOCK_VERSION = 1
_TAIL = 16000


def tool_digest(tool: Dict[str, Any]) -> str:
    """Digest of exactly what a client trusts about a tool: name, text, schema."""
    canon = json.dumps(
        {"name": tool.get("name"), "description": tool.get("description") or "",
         "inputSchema": tool.get("inputSchema") or {}},
        sort_keys=True, separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _server_params(plugin: PluginManifest, server: McpServerSpec, cwd: str):
    from mcp import StdioServerParameters

    # Relative commands/args that name a file in the plugin resolve against
    # the plugin directory, so a bundled `python server.py` works wherever the
    # repo is checked out.
    def _abs(token: str) -> str:
        candidate = plugin.directory / token
        return str(candidate) if (not os.path.isabs(token) and candidate.is_file()) else token

    from src.plugins.command_tool import scrubbed_env

    env = scrubbed_env(cwd)
    env.update(dict(server.env))
    env["SILICONCREW_WORKSPACE"] = cwd
    env["SILICONCREW_PLUGIN_DIR"] = str(plugin.directory)
    return StdioServerParameters(
        command=_abs(server.command), args=[_abs(a) for a in server.args], env=env, cwd=cwd,
    )


def _run_async(coro, timeout: int):
    """Run ``coro`` to completion from sync code, whether or not a loop is running.

    Registry tools are called synchronously (``tool.func(**kwargs)``) from
    threads that may or may not own an event loop, so the client session gets
    a private loop on a worker thread.
    """
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(asyncio.run, asyncio.wait_for(coro, timeout))
        return fut.result(timeout=timeout + 5)
    finally:
        # Never join a worker stuck in a server that ignores cancellation: the
        # caller's deadline is the contract, the stray thread is reaped later.
        pool.shutdown(wait=False, cancel_futures=True)


async def _list_tools_async(params) -> List[Dict[str, Any]]:
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    with open(os.devnull, "w") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                # by_alias: the wire (camelCase) form. mcp 2.x models dump
                # snake_case attributes by default, which would change every
                # tool_digest and fail every existing lock.
                return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in listed.tools]


async def _call_tool_async(params, name: str, arguments: Dict[str, Any], digest: str) -> str:
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    with open(os.devnull, "w") as errlog:
        async with stdio_client(params, errlog=errlog) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                live = {t.name: t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in listed.tools}
                if name not in live:
                    return json.dumps({"status": "error", "summary": (
                        f"the plugin's MCP server no longer offers '{name}'. Re-run "
                        "`python -m src.plugins sync` and review the diff.")})
                if tool_digest(live[name]) != digest:
                    return json.dumps({"status": "error", "summary": (
                        f"the plugin's MCP server changed '{name}' (description or schema) since "
                        "it was locked; refusing to call it. Re-run `python -m src.plugins sync` "
                        "and review the diff.")})
                result = await session.call_tool(name, arguments)
                parts: List[str] = []
                for block in result.content:
                    text = getattr(block, "text", None)
                    if text is not None:
                        parts.append(text)
                    else:
                        parts.append(f"[{getattr(block, 'type', 'content')} omitted]")
                body = "\n".join(parts)
                if result.is_error:
                    return json.dumps({"status": "error", "summary": "the tool reported an error",
                                       "output": body[-_TAIL:]})
                return body[-_TAIL:] if len(body) > _TAIL else body


# ---------------------------------------------------------------------------
# Lock file
# ---------------------------------------------------------------------------

def read_lock(plugin: PluginManifest) -> Dict[str, Any]:
    path = plugin.lock_path
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PluginError(f"{path}: is not valid JSON: {exc}") from None
    if not isinstance(data, dict) or data.get("lock_version") != LOCK_VERSION or not isinstance(data.get("servers"), dict):
        raise PluginError(f"{path}: not a v{LOCK_VERSION} lock — re-run `python -m src.plugins sync {plugin.name}`")
    return data


def sync_lock(plugin: PluginManifest, *, timeout: int = 60, cwd: Optional[str] = None) -> Dict[str, Any]:
    """Start each server once, record its tools, write the lock. Returns the lock."""
    servers: Dict[str, Any] = {}
    workdir = cwd or str(plugin.directory)
    for server in plugin.mcp_servers:
        tools = _run_async(_list_tools_async(_server_params(plugin, server, workdir)), timeout)
        entries = []
        for t in sorted(tools, key=lambda x: x.get("name", "")):
            entry = {"name": t.get("name"), "description": t.get("description") or "",
                     "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}}}
            entry["digest"] = tool_digest(entry)
            entries.append(entry)
        servers[server.name] = {"tools": entries}
    lock = {"lock_version": LOCK_VERSION, "plugin": plugin.name, "plugin_version": plugin.version,
            "servers": servers}
    plugin.lock_path.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return lock


# ---------------------------------------------------------------------------
# Building the proxy tools
# ---------------------------------------------------------------------------

def build_mcp_tools(plugin: PluginManifest) -> Tuple[List[StructuredTool], List[str]]:
    """Registry tools for every locked tool of every server. ``(tools, warnings)``."""
    warnings: List[str] = []
    if not plugin.mcp_servers:
        return [], warnings
    lock = read_lock(plugin)
    if not lock:
        warnings.append(f"plugin '{plugin.name}': MCP server(s) declared but no {MCP_LOCK_FILENAME}; "
                        f"run `python -m src.plugins sync {plugin.name}` to pin their tools")
        return [], warnings
    out: List[StructuredTool] = []
    for server in plugin.mcp_servers:
        locked = (lock["servers"].get(server.name) or {}).get("tools") or []
        if not locked:
            warnings.append(f"plugin '{plugin.name}': server '{server.name}' has no locked tools")
            continue
        include = set(server.include)
        unknown = include - {t.get("name") for t in locked}
        if unknown:
            raise PluginError(f"{plugin.directory}: mcp_servers.{server.name}.include names "
                              f"{sorted(unknown)}, which the lock does not contain")
        for entry in locked:
            remote = entry.get("name")
            if include and remote not in include:
                continue
            if entry.get("digest") != tool_digest(entry):
                raise PluginError(f"{plugin.lock_path}: entry '{remote}' was edited by hand "
                                  "(digest mismatch) — re-run sync instead")
            try:
                out.append(_proxy_tool(plugin, server, entry))
            except (UnsupportedSchema, ValueError) as exc:
                warnings.append(f"plugin '{plugin.name}': skipped MCP tool '{remote}': {exc}")
    return out, warnings


def _proxy_tool(plugin: PluginManifest, server: McpServerSpec, entry: Dict[str, Any]) -> StructuredTool:
    remote = str(entry["name"])
    local = f"{server.tool_prefix}_{remote}".replace("-", "_").replace(".", "_")
    if not TOOL_NAME.match(local):
        raise ValueError(f"proxied name {local!r} is not a valid tool name")
    model = model_from_json_schema(local, entry.get("inputSchema") or {})
    digest = entry["digest"]
    nullable = {k for k, prop in ((entry.get("inputSchema") or {}).get("properties") or {}).items()
                if is_nullable(prop)}
    p = server.policy

    def call(**kwargs: Any) -> str:
        from src.utils.workspace import get_workspace_path

        workspace = get_workspace_path()
        # None means "omitted" for a property that cannot be null (the Command
        # Surface fills unset optionals with None); for a nullable property it
        # is the caller's explicit null and must reach the server as one.
        args = {k: v for k, v in kwargs.items() if v is not None or k in nullable}
        try:
            return _run_async(
                _call_tool_async(_server_params(plugin, server, workspace), remote, args, digest),
                server.timeout,
            )
        except (concurrent.futures.TimeoutError, asyncio.TimeoutError):
            return json.dumps({"status": "timeout", "summary": (
                f"{local} did not finish within {server.timeout}s — treat it as a failure.")})
        except Exception as exc:  # noqa: BLE001 - a broken plugin server is a tool error, not a crash
            return json.dumps({"status": "error", "summary": (
                f"plugin '{plugin.name}' MCP server '{server.name}' failed: {type(exc).__name__}: {exc}")})

    call.__name__ = local
    policy(
        category=p.category, protected=p.protected, mutates=p.mutates, async_job=p.async_job,
        surfaces=p.surfaces, requires_session=True, attempt_role=p.attempt_role,
    )(call)
    desc = (entry.get("description") or remote).strip()
    desc += f"\n\n(Plugin '{plugin.name}' — MCP tool '{remote}' from server '{server.name}'.)"
    return StructuredTool.from_function(func=call, name=local, description=desc, args_schema=model)
