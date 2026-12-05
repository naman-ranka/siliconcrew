"""Plugin discovery, enablement, import, and the registry contribution.

Two roots, one code path:

  * **bundled** — ``plugins/`` at the repo root. Ships with SiliconCrew, is
    reviewed like any other code, and is on when its manifest says
    ``enabled_by_default: true`` (the ported sby and xls plugins are, so
    porting them changed no behaviour).
  * **user** — ``$SILICONCREW_PLUGINS_DIR`` (default
    ``~/.siliconcrew/plugins``). Installed by whoever runs the server. A user
    plugin is NEVER on just because its directory exists: it must be named in
    ``enabled.yaml`` beside it (``python -m src.plugins enable <name>``). A
    cloned repo or an unpacked archive that happens to contain a plugin
    directory therefore runs nothing.

``enabled.yaml`` also turns bundled plugins OFF (``disabled: [xls]``), so an
operator who does not want a toolchain does not get its tools in every prompt.

On a hosted deployment, a user plugin that runs code on the host (Python tools
or an MCP server) additionally needs ``SILICONCREW_PLUGINS_ALLOW_CODE=1``.
Declarative command tools are allowed without it: they run a binary the
operator installed, in the plugin's image or a scrubbed environment, against
validated arguments — they never execute plugin-supplied code.

The loader is FAIL-LOUD for bundled plugins (a broken bundled plugin is a
broken build; tests catch it) and FAIL-SOFT for user plugins (a broken
third-party plugin is reported by ``python -m src.plugins list`` and in the
registry's warnings, and its tools are absent — it must not take the server
down with it).
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import yaml

from src.plugins.manifest import MANIFEST_FILENAME, PluginError, PluginManifest, load_manifest

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
BUNDLED_ROOT = REPO_ROOT / "plugins"
ENABLED_FILENAME = "enabled.yaml"
PACKAGE_ROOT = "siliconcrew_plugins"

BUNDLED = "bundled"
USER = "user"


def user_plugins_dir() -> Path:
    raw = os.environ.get("SILICONCREW_PLUGINS_DIR")
    return Path(raw).expanduser() if raw else Path.home() / ".siliconcrew" / "plugins"


def _allow_code() -> bool:
    return os.environ.get("SILICONCREW_PLUGINS_ALLOW_CODE", "").strip().lower() in ("1", "true", "yes")


def _hosted() -> bool:
    # The one answer to "is this hosted" — a private parse here once disagreed
    # with settings on spellings like "on" and let code plugins through.
    from src.platform_engines.settings import get_settings

    return get_settings().hosted


@dataclass
class LoadedPlugin:
    manifest: PluginManifest
    source: str                       # BUNDLED | USER
    enabled: bool
    reason: str = ""                  # why it is off, or why it failed
    tools: List[object] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def name(self) -> str:
        return self.manifest.name


@dataclass
class PluginRegistry:
    plugins: List[LoadedPlugin]
    errors: List[str]                 # directories that did not even parse
    warnings: List[str]

    def tools(self) -> List[object]:
        return [t for p in self.plugins if p.enabled and not p.error for t in p.tools]

    def provenance(self) -> Dict[str, str]:
        """{tool name: 'plugin@version'} for every plugin-contributed tool."""
        return {t.name: f"{p.name}@{p.manifest.version}"
                for p in self.plugins if p.enabled and not p.error for t in p.tools}

    def get(self, name: str) -> Optional[LoadedPlugin]:
        return next((p for p in self.plugins if p.name == name), None)

    def skill_dirs(self) -> List[Tuple[str, Path]]:
        return [(p.name, p.manifest.skills_dir) for p in self.plugins
                if p.enabled and not p.error and p.manifest.skills_dir is not None]


# ---------------------------------------------------------------------------
# Enablement state
# ---------------------------------------------------------------------------

def read_enabled(root: Optional[Path] = None) -> Dict[str, List[str]]:
    path = (root or user_plugins_dir()) / ENABLED_FILENAME
    if not path.is_file():
        return {"enabled": [], "disabled": []}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise PluginError(f"{path}: could not be read: {exc}") from None
    if not isinstance(data, dict) or set(data) - {"enabled", "disabled"}:
        raise PluginError(f"{path}: must be a mapping with 'enabled' and/or 'disabled' lists")
    out = {}
    for key in ("enabled", "disabled"):
        vals = data.get(key) or []
        if not isinstance(vals, list) or not all(isinstance(v, str) for v in vals):
            raise PluginError(f"{path}: '{key}' must be a list of plugin names")
        out[key] = vals
    both = set(out["enabled"]) & set(out["disabled"])
    if both:
        raise PluginError(f"{path}: {sorted(both)} listed as both enabled and disabled")
    return out


def write_enabled(state: Dict[str, List[str]], root: Optional[Path] = None) -> Path:
    base = root or user_plugins_dir()
    base.mkdir(parents=True, exist_ok=True)
    path = base / ENABLED_FILENAME
    clean = {k: sorted(set(state.get(k) or [])) for k in ("enabled", "disabled")}
    path.write_text("# Managed by `python -m src.plugins enable|disable`.\n"
                    + yaml.safe_dump(clean, sort_keys=True), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Import machinery
# ---------------------------------------------------------------------------

def _ensure_package(manifest: PluginManifest) -> str:
    """Register ``siliconcrew_plugins.<name>`` as a package rooted at the plugin dir.

    Plugins are not installed distributions, and two plugins may both have a
    ``tools.py``; a synthetic package per plugin gives each one its own
    namespace and makes relative imports (``from .engine import ...``) work.
    """
    if PACKAGE_ROOT not in sys.modules:
        root = types.ModuleType(PACKAGE_ROOT)
        root.__path__ = []  # type: ignore[attr-defined]
        sys.modules[PACKAGE_ROOT] = root
    pkg_name = manifest.package
    existing = sys.modules.get(pkg_name)
    if existing is not None:
        if list(getattr(existing, "__path__", [])) == [str(manifest.directory)]:
            return pkg_name
        # Same name, different directory: a reload (load_registry with other
        # roots — tests, the CLI). Duplicates WITHIN one load are refused before
        # this point, so dropping the stale package and its modules is safe.
        for mod in [m for m in sys.modules if m == pkg_name or m.startswith(pkg_name + ".")]:
            del sys.modules[mod]
    init = manifest.directory / "__init__.py"
    if init.is_file():
        spec = importlib.util.spec_from_file_location(
            pkg_name, init, submodule_search_locations=[str(manifest.directory)])
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        sys.modules[pkg_name] = module
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    else:
        module = types.ModuleType(pkg_name)
        module.__path__ = [str(manifest.directory)]  # type: ignore[attr-defined]
        module.__file__ = None
        sys.modules[pkg_name] = module
    return pkg_name


def plugin_module(plugin_name: str, module: str, root: Optional[Path] = None):
    """Import (or fetch) ``<module>`` from a plugin by name — for tests and the CLI."""
    base = root or BUNDLED_ROOT
    directory = base / plugin_name
    if not directory.is_dir():
        directory = user_plugins_dir() / plugin_name
    manifest = load_manifest(directory)
    pkg = _ensure_package(manifest)
    return importlib.import_module(f"{pkg}.{module}")


def _python_tools(manifest: PluginManifest) -> List[object]:
    from src.tools.policy import tool_policy

    out: List[object] = []
    if not manifest.python_tools:
        return out
    pkg = _ensure_package(manifest)
    for entry in manifest.python_tools:
        mod_name, attr = entry.split(":", 1)
        module = importlib.import_module(f"{pkg}.{mod_name}")
        obj = getattr(module, attr, None)
        if obj is None or not hasattr(obj, "name") or not hasattr(obj, "invoke"):
            raise PluginError(f"{manifest.directory}: {entry!r} is not a LangChain tool "
                              "(decorate it with @tool and @policy)")
        tool_policy(obj)  # raises if the tool declares no @policy
        out.append(obj)
    return out


def _build_tools(manifest: PluginManifest) -> Tuple[List[object], List[str]]:
    from src.plugins.command_tool import build_command_tool
    from src.plugins.mcp_proxy import build_mcp_tools

    tools: List[object] = list(_python_tools(manifest))
    tools.extend(build_command_tool(manifest, spec) for spec in manifest.command_tools)
    proxied, warnings = build_mcp_tools(manifest)
    tools.extend(proxied)
    names = [t.name for t in tools]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise PluginError(f"{manifest.directory}: declares tool name(s) {dupes} more than once")
    return tools, warnings


# ---------------------------------------------------------------------------
# Discovery + load
# ---------------------------------------------------------------------------

def _candidate_dirs(root: Path) -> List[Path]:
    if not root.is_dir():
        return []
    return [d for d in sorted(root.iterdir(), key=lambda p: p.name)
            if d.is_dir() and not d.name.startswith((".", "_")) and (d / MANIFEST_FILENAME).is_file()]


def load_registry(
    *,
    bundled_root: Optional[Path] = None,
    user_root: Optional[Path] = None,
    reserved_names: Sequence[str] = (),
) -> PluginRegistry:
    """Discover, enable and import every plugin. ``reserved_names`` are core tool
    names a plugin may not take (a plugin cannot shadow ``write_file``)."""
    bundled_root = bundled_root if bundled_root is not None else BUNDLED_ROOT
    user_root = user_root if user_root is not None else user_plugins_dir()
    errors: List[str] = []
    warnings: List[str] = []
    try:
        state = read_enabled(user_root)
    except PluginError as exc:
        # An unreadable enablement file must not switch user plugins ON.
        errors.append(str(exc))
        state = {"enabled": [], "disabled": []}

    plugins: List[LoadedPlugin] = []
    seen: Dict[str, str] = {}
    for source, root in ((BUNDLED, bundled_root), (USER, user_root)):
        for directory in _candidate_dirs(root):
            try:
                manifest = load_manifest(directory)
            except PluginError as exc:
                if source == BUNDLED:
                    raise
                errors.append(str(exc))
                continue
            if manifest.name in seen:
                msg = (f"plugin '{manifest.name}' in {directory} duplicates the {seen[manifest.name]} "
                       "plugin of the same name; ignored")
                if source == BUNDLED:
                    raise PluginError(msg)
                errors.append(msg)
                continue
            seen[manifest.name] = source
            if source == USER and manifest.name in _reserved_plugin_names():
                # A user plugin named after a core check namespace ("sim",
                # "lint", "sby") would read as the platform's own work.
                errors.append(f"plugin '{manifest.name}' in {directory}: the name is reserved "
                              "for the platform's own checks; ignored")
                continue
            if manifest.name in state["disabled"]:
                enabled, reason = False, f"disabled in {ENABLED_FILENAME}"
            elif source == BUNDLED:
                enabled = manifest.enabled_by_default or manifest.name in state["enabled"]
                reason = "" if enabled else "off by default (enable it to use it)"
            else:
                enabled = manifest.name in state["enabled"]
                reason = "" if enabled else f"not enabled (add it to {ENABLED_FILENAME})"
            if enabled and source == USER and manifest.runs_code and _hosted() and not _allow_code():
                enabled, reason = False, ("runs code on the host (Python tools / MCP server); "
                                          "hosted needs SILICONCREW_PLUGINS_ALLOW_CODE=1")
            plugins.append(LoadedPlugin(manifest=manifest, source=source, enabled=enabled, reason=reason))

    taken = set(reserved_names)
    for p in plugins:
        if not p.enabled:
            continue
        try:
            tools, w = _build_tools(p.manifest)
            warnings.extend(w)
            clash = sorted(t.name for t in tools if t.name in taken)
            if clash:
                raise PluginError(f"plugin '{p.name}' declares tool name(s) {clash}, already "
                                  "taken by the core registry or an earlier plugin")
            taken.update(t.name for t in tools)
            p.tools = tools
        except Exception as exc:  # noqa: BLE001 - see FAIL-LOUD / FAIL-SOFT above
            if p.source == BUNDLED:
                raise
            p.error = f"{type(exc).__name__}: {exc}"
            log.warning("plugin %s failed to load: %s", p.name, p.error)
    for w in warnings:
        log.info("%s", w)
    return PluginRegistry(plugins=plugins, errors=errors, warnings=warnings)


def _reserved_plugin_names() -> frozenset:
    from src.reports.model import CORE_CHECK_ROOTS

    return CORE_CHECK_ROOTS


_REGISTRY: Optional[PluginRegistry] = None


def get_registry(reserved_names: Sequence[str] = ()) -> PluginRegistry:
    """The process-wide registry (loaded once, like the tool registry itself)."""
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = load_registry(reserved_names=reserved_names)
    return _REGISTRY


def reset_registry() -> None:
    global _REGISTRY
    _REGISTRY = None
