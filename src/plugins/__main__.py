"""``python -m src.plugins`` — manage SiliconCrew plugins.

    list                       every plugin found, where it came from, on/off, tools
    validate <dir>             parse a plugin directory and report what it contributes
    enable <name> / disable <name>
                               edit enabled.yaml in the user plugins dir
    sync <name>                start the plugin's MCP server(s) once and pin their
                               tools in mcp-tools.lock.json (review the diff!)
    build <name>               docker build the plugin's image from its Dockerfile
    doctor [<name>]            can each enabled plugin actually run here?
    new <name> [--dir D]       scaffold a declarative (command-tool) plugin
    export <target> --out D    package SiliconCrew (MCP server + every enabled
                               plugin's skills) as a Claude Code or Codex plugin

Exit status is non-zero on any error, so ``validate`` and ``doctor`` work in CI.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from src.plugins.loader import (
    BUNDLED_ROOT,
    load_registry,
    read_enabled,
    user_plugins_dir,
    write_enabled,
)
from src.plugins.manifest import MANIFEST_FILENAME, PluginError, PluginManifest, load_manifest


def _find(name: str) -> PluginManifest:
    for root in (BUNDLED_ROOT, user_plugins_dir()):
        d = root / name
        if (d / MANIFEST_FILENAME).is_file():
            return load_manifest(d)
    raise PluginError(f"no plugin named {name!r} in {BUNDLED_ROOT} or {user_plugins_dir()}")


def _core_names() -> List[str]:
    from src.tools.wrappers import CORE_TOOLS

    return [t.name for t in CORE_TOOLS]


def cmd_list(args) -> int:
    reg = load_registry(reserved_names=_core_names())
    if args.json:
        print(json.dumps([{
            "name": p.name, "version": p.manifest.version, "source": p.source,
            "enabled": p.enabled, "reason": p.reason, "error": p.error,
            "tools": [t.name for t in p.tools],
            "skills_dir": str(p.manifest.skills_dir) if p.manifest.skills_dir else None,
        } for p in reg.plugins], indent=2))
    else:
        for p in reg.plugins:
            state = "ERROR" if p.error else ("on" if p.enabled else "off")
            print(f"{p.name:<20} {p.manifest.version:<10} {p.source:<8} {state:<5} "
                  f"{', '.join(t.name for t in p.tools) or '-'}")
            if p.reason or p.error:
                print(f"{'':<20} -> {p.error or p.reason}")
    for e in reg.errors:
        print(f"error: {e}", file=sys.stderr)
    for w in reg.warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 1 if (reg.errors or any(p.error for p in reg.plugins)) else 0


def cmd_validate(args) -> int:
    from src.plugins.command_tool import build_command_tool
    from src.plugins.mcp_proxy import build_mcp_tools
    from src.plugins.loader import _python_tools

    m = load_manifest(Path(args.directory))
    tools = _python_tools(m) + [build_command_tool(m, s) for s in m.command_tools]
    proxied, warnings = build_mcp_tools(m)
    tools += proxied
    print(f"{m.name} {m.version}: OK")
    for t in tools:
        print(f"  tool  {t.name}")
    for s in m.mcp_servers:
        print(f"  mcp   {s.name}: {s.command} {' '.join(s.args)} (prefix {s.tool_prefix}_)")
    if m.skills_dir:
        from src.utils.skills import discover_skills

        for sk in discover_skills(m.skills_dir):
            print(f"  skill {sk.name}")
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0


def cmd_enable(args, on: bool) -> int:
    m = _find(args.name)   # refuse to enable a name that does not exist
    state = read_enabled()
    enabled, disabled = set(state["enabled"]), set(state["disabled"])
    if on:
        enabled.add(m.name)
        disabled.discard(m.name)
    else:
        disabled.add(m.name)
        enabled.discard(m.name)
    path = write_enabled({"enabled": sorted(enabled), "disabled": sorted(disabled)})
    print(f"{'enabled' if on else 'disabled'} {m.name} ({path}); restart the server to apply")
    return 0


def cmd_sync(args) -> int:
    from src.plugins.mcp_proxy import read_lock, sync_lock

    m = _find(args.name)
    if not m.mcp_servers:
        print(f"{m.name} declares no MCP servers; nothing to sync")
        return 0
    before = read_lock(m)
    after = sync_lock(m, timeout=args.timeout)

    def digests(lock):
        return {(s, t["name"]): t["digest"] for s, v in (lock.get("servers") or {}).items() for t in v["tools"]}

    b, a = digests(before), digests(after)
    for key in sorted(set(a) - set(b)):
        print(f"+ {key[0]}/{key[1]}")
    for key in sorted(set(b) - set(a)):
        print(f"- {key[0]}/{key[1]}")
    for key in sorted(set(a) & set(b)):
        if a[key] != b[key]:
            print(f"~ {key[0]}/{key[1]} (description or schema changed — review it)")
    print(f"wrote {m.lock_path}")
    return 0


def cmd_build(args) -> int:
    m = _find(args.name)
    if not (m.runtime.image and m.runtime.dockerfile):
        print(f"{m.name} has no runtime.dockerfile to build", file=sys.stderr)
        return 1
    if not shutil.which("docker"):
        print("docker is not on PATH", file=sys.stderr)
        return 1
    cmd = ["docker", "build", "-t", m.runtime.image, "-f", str(m.directory / m.runtime.dockerfile), str(m.directory)]
    print(" ".join(cmd))
    return subprocess.call(cmd) if not args.dry_run else 0


def cmd_doctor(args) -> int:
    from src.platform_engines.tool_engine import get_tool_engine, local_image_exists

    reg = load_registry(reserved_names=_core_names())
    mode = getattr(get_tool_engine(), "mode", "?")
    bad = 0
    for p in reg.plugins:
        if args.name and p.name != args.name:
            continue
        if not p.enabled:
            print(f"{p.name}: off ({p.reason})")
            continue
        if p.error:
            print(f"{p.name}: FAILED to load: {p.error}")
            bad += 1
            continue
        rt = p.manifest.runtime
        problems = []
        if mode == "native":
            missing = [b for b in rt.native_binaries if shutil.which(b) is None]
            if missing:
                problems.append(f"missing on PATH: {', '.join(missing)}")
        elif rt.image:
            have = local_image_exists(rt.image)
            if have is False:
                problems.append(f"image {rt.image} not built (python -m src.plugins build {p.name})")
            elif have is None:
                problems.append("docker daemon not reachable")
        if p.manifest.mcp_servers and not p.manifest.lock_path.is_file():
            problems.append(f"no MCP lock (python -m src.plugins sync {p.name})")
        if problems:
            bad += 1
            print(f"{p.name}: NOT READY ({mode}): " + "; ".join(problems))
        else:
            print(f"{p.name}: ready ({mode}) — {', '.join(t.name for t in p.tools) or 'skills only'}")
    return 1 if bad else 0


_SCAFFOLD = """# {name} — a SiliconCrew plugin. Format: docs/PLUGINS.md
# Validate:  python -m src.plugins validate {path}
# Enable:    python -m src.plugins enable {name}
schema_version: 1
name: {name}
version: 0.1.0
description: >-
  One sentence: what this tool does for a hardware designer.
license: Apache-2.0
upstream:
  name: Example Tool
  url: https://example.org
runtime:
  # The image the command runs in (SIM_ENGINE=docker, the local default) ...
  image: hdlc/verilator:latest
  # ... and/or the binaries it needs on PATH for SIM_ENGINE=native.
  native_binaries: [verilator]
tools:
  - name: {tool}_lint
    description: |
      Lint Verilog/SystemVerilog with Verilator (-Wall). Use after editing RTL,
      before simulation. A non-empty output_tail lists the warnings to fix.
    # string/file values are shell-quoted; identifier/integer/number/enum values
    # are validated and inserted bare. Never put {{a_file}} inside quotes.
    command: "verilator --lint-only -Wall --top-module {{top_module}} {{verilog_files}}"
    args:
      verilog_files: {{type: files, exts: [.v, .sv], required: true, description: "RTL sources (workspace-relative)."}}
      top_module: {{type: identifier, required: true, description: "Top-level module name."}}
    timeout: 60
    policy: {{category: verification, protected: false, mutates: false}}
    success: {{exit_codes: [0]}}
"""


def cmd_new(args) -> int:
    from src.plugins.manifest import PLUGIN_NAME

    if not PLUGIN_NAME.match(args.name):
        print(f"plugin name must match {PLUGIN_NAME.pattern}", file=sys.stderr)
        return 1
    root = Path(args.dir) if args.dir else user_plugins_dir()
    d = root / args.name
    if d.exists():
        print(f"{d} already exists", file=sys.stderr)
        return 1
    d.mkdir(parents=True)
    (d / MANIFEST_FILENAME).write_text(
        _SCAFFOLD.format(name=args.name, tool=args.name.replace("-", "_"), path=d), encoding="utf-8")
    print(f"created {d / MANIFEST_FILENAME}")
    return 0


def cmd_export(args) -> int:
    from src.plugins.export import export_package

    out = export_package(args.target, Path(args.out), python=args.python,
                         repo=Path(args.repo) if args.repo else None, remote=args.remote)
    print(f"wrote {args.target} plugin to {out}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.plugins", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("validate"); p.add_argument("directory")
    p = sub.add_parser("enable"); p.add_argument("name")
    p = sub.add_parser("disable"); p.add_argument("name")
    p = sub.add_parser("sync"); p.add_argument("name"); p.add_argument("--timeout", type=int, default=60)
    p = sub.add_parser("build"); p.add_argument("name"); p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("doctor"); p.add_argument("name", nargs="?")
    p = sub.add_parser("new"); p.add_argument("name"); p.add_argument("--dir")
    p = sub.add_parser("export")
    p.add_argument("target", choices=["claude-code", "codex"])
    p.add_argument("--out", required=True)
    p.add_argument("--python", default="python3", help="interpreter the client runs the MCP server with")
    p.add_argument("--repo", help="SiliconCrew checkout the client will run (default: this one)")
    p.add_argument("--remote", help="use the hosted MCP endpoint at this URL instead of a local server")
    args = ap.parse_args(argv)
    try:
        return {
            "list": cmd_list, "validate": cmd_validate, "sync": cmd_sync, "build": cmd_build,
            "doctor": cmd_doctor, "new": cmd_new, "export": cmd_export,
            "enable": lambda a: cmd_enable(a, True), "disable": lambda a: cmd_enable(a, False),
        }[args.cmd](args)
    except (PluginError, FileExistsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
