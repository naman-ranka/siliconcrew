"""The plugin manifest — ``siliconcrew-plugin.yaml`` — parsed and validated.

A plugin is a directory. The manifest is the one file that says what the
directory contributes; everything else in it (Python modules, a Dockerfile,
skills, an MCP lock file) is referenced FROM the manifest, never discovered by
guessing. Validation is strict and loud for the same reason the skill loader
and the tool-set loader are: a plugin that half-loads looks like a bad model,
not a bad config, and costs an afternoon to find.

Layout (deliberately close to a Claude Code plugin, so one directory can be
both — see docs/PLUGINS.md "Exporting to Claude Code"):

    <plugin>/
      siliconcrew-plugin.yaml   the manifest (this module)
      tools.py                  optional: in-process LangChain tools (@tool + @policy)
      Dockerfile                optional: the image the plugin's tools run in
      skills/<name>/SKILL.md    optional: Agent Skills this plugin contributes
      .mcp.json                 optional: MCP servers, in the Claude Code format
      mcp-tools.lock.json       written by `python -m src.plugins sync`: the
                                pinned tool list of every MCP server above

Three ways for a plugin to contribute tools, from most to least integrated:

  1. ``python``  — ``"module:attr"`` naming a LangChain tool in the plugin's own
                   package. Policy is declared ON the tool with ``@policy`` (the
                   repo's one rule — policy lives at the definition site).
  2. ``command`` — a declarative wrapper around any CLI: an argument schema and
                   a command template, run in the plugin's image through the
                   ToolEngine. Policy is declared in the manifest, because the
                   manifest IS the definition site. No Python required.
  3. ``mcp``     — an MCP server the plugin ships or names. Its tools are
                   proxied under a prefix, from a pinned lock file, with
                   policy defaults declared per server in the manifest.
"""
from __future__ import annotations

import json
import re
import string
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from src.tools.policy import ATTEMPT_ROLES, SURFACE_NAMES

MANIFEST_FILENAME = "siliconcrew-plugin.yaml"
MCP_JSON_FILENAME = ".mcp.json"
MCP_LOCK_FILENAME = "mcp-tools.lock.json"
SCHEMA_VERSION = 1

#: Plugin names become Python package segments, Docker name prefixes and tool
#: prefixes, so they are the most restrictive of the three.
PLUGIN_NAME = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
#: Tool names: what every MCP client accepts (<=64, [A-Za-z0-9_-]).
TOOL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
#: Python entry points: ``module.sub:attr`` inside the plugin package.
PY_ENTRY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$")
#: Image references we are willing to hand to ``docker run``.
IMAGE_REF = re.compile(r"^[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?(@sha256:[0-9a-f]{64})?$")

_TOP_KEYS = frozenset({
    "schema_version", "name", "version", "description", "license", "homepage",
    "upstream", "enabled_by_default", "runtime", "tools", "mcp_servers", "skills",
})
_RUNTIME_KEYS = frozenset({"image", "dockerfile", "native_binaries"})
_UPSTREAM_KEYS = frozenset({"name", "url", "license"})
_CMD_KEYS = frozenset({"name", "description", "command", "args", "timeout", "policy", "success", "report"})
_REPORT_KEYS = frozenset({"check", "metrics", "findings"})
_REPORT_CHECK_KEYS = frozenset({"id", "label"})
_REPORT_METRIC_KEYS = frozenset({"id", "label", "regex", "pick", "unit", "better"})
_REPORT_FINDINGS_KEYS = frozenset({"regex"})
#: How several matches of one metric regex become one number. Required: a
#: tool that prints a count once per module must say which one it means.
METRIC_PICKS = ("first", "last", "sum", "max", "min")
REPORT_ID = re.compile(r"^[a-z][a-z0-9_.-]{0,39}$")
MAX_REPORT_REGEX = 300
_ARG_KEYS = frozenset({"type", "description", "required", "default", "choices", "exts", "flag", "min", "max"})
_SUCCESS_KEYS = frozenset({"exit_codes", "pass_regex", "fail_regex"})
_MCP_KEYS = frozenset({"command", "args", "env", "tool_prefix", "policy", "include", "timeout", "type"})
_POLICY_KEYS = frozenset({"category", "protected", "mutates", "async_job", "surfaces", "attempt_role"})

#: Argument types a command tool may declare, and whether a value of that type
#: is shell-QUOTED when substituted (True) or inserted bare after strict
#: validation (False). Bare types can never contain a shell metacharacter —
#: that is what the validation guarantees — so they are safe inside a quoted
#: script (e.g. a yosys ``-p '...; synth -top {top}'``); quoted types are not,
#: and the template check below refuses them inside quotes.
ARG_TYPES: Dict[str, bool] = {
    "string": True,
    "file": True,
    "files": True,
    "identifier": False,
    "integer": False,
    "number": False,
    "boolean": False,
    "enum": False,
}
#: No ``$``: a bare ``a$HOME`` would be expanded by the shell, quoted or not.
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
ENUM_VALUE = re.compile(r"^[A-Za-z0-9_.+-]{1,64}$")
FLAG_VALUE = re.compile(r"^-{1,2}[A-Za-z0-9][A-Za-z0-9_-]*(=[A-Za-z0-9_.+-]+)?$")

DEFAULT_TIMEOUT = 110       # under codex's ~120s MCP tool-call ceiling, same as sby/xls
MAX_TIMEOUT = 3600


class PluginError(ValueError):
    """A plugin directory or manifest is invalid. The message names the file."""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PolicySpec:
    """Policy for a tool whose definition site is the manifest (command / mcp)."""

    category: str = "plugins"
    protected: bool = True
    mutates: bool = True
    async_job: bool = False
    surfaces: Tuple[str, ...] = ("agent", "mcp", "ui")
    attempt_role: Optional[str] = None


@dataclass(frozen=True)
class ArgSpec:
    name: str
    type: str
    description: str = ""
    required: bool = False
    default: Any = None
    choices: Tuple[str, ...] = ()
    exts: Tuple[str, ...] = ()
    flag: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None

    @property
    def quoted(self) -> bool:
        return ARG_TYPES[self.type]


@dataclass(frozen=True)
class SuccessSpec:
    exit_codes: Tuple[int, ...] = (0,)
    pass_regex: Optional[str] = None
    fail_regex: Optional[str] = None


@dataclass(frozen=True)
class ReportMetricSpec:
    id: str
    label: str
    regex: str            # matched one LINE at a time; group 1 is the number
    pick: str             # one of METRIC_PICKS
    unit: str = ""
    better: Optional[str] = None


@dataclass(frozen=True)
class ReportSpec:
    """What a command tool's output means for the report (docs/PLUGINS.md).

    Absent, the tool still gets a run report (status, command, output); it
    just contributes no metric, finding or check. ``check_id`` is set ONLY
    when the manifest says this tool judges the design: an exit code alone is
    not a statement about a design.
    """
    check_id: Optional[str] = None
    check_label: str = ""
    metrics: Tuple[ReportMetricSpec, ...] = ()
    findings_regex: Optional[str] = None


@dataclass(frozen=True)
class CommandToolSpec:
    name: str
    description: str
    command: str
    args: Tuple[ArgSpec, ...]
    timeout: int
    policy: PolicySpec
    success: SuccessSpec
    report: ReportSpec = ReportSpec()


@dataclass(frozen=True)
class McpServerSpec:
    name: str
    command: str
    args: Tuple[str, ...] = ()
    env: Tuple[Tuple[str, str], ...] = ()
    tool_prefix: str = ""
    policy: PolicySpec = PolicySpec()
    include: Tuple[str, ...] = ()       # empty = every tool in the lock
    timeout: int = DEFAULT_TIMEOUT


@dataclass(frozen=True)
class RuntimeSpec:
    image: Optional[str] = None
    dockerfile: Optional[str] = None
    native_binaries: Tuple[str, ...] = ()


@dataclass(frozen=True)
class PluginManifest:
    name: str
    version: str
    description: str
    directory: Path
    license: str = ""
    homepage: str = ""
    upstream: Dict[str, str] = field(default_factory=dict)
    enabled_by_default: bool = False
    runtime: RuntimeSpec = RuntimeSpec()
    python_tools: Tuple[str, ...] = ()
    command_tools: Tuple[CommandToolSpec, ...] = ()
    mcp_servers: Tuple[McpServerSpec, ...] = ()
    skills_dir: Optional[Path] = None

    @property
    def package(self) -> str:
        """The synthetic Python package this plugin's modules import under."""
        return "siliconcrew_plugins." + self.name.replace("-", "_")

    @property
    def runs_code(self) -> bool:
        """Does enabling this plugin run code outside a container?

        Python tools run in the server process; MCP servers run as host
        subprocesses. Command tools run in the plugin's image (or, with
        SIM_ENGINE=native, as a scrubbed-env subprocess of a binary the
        operator installed) — they never execute plugin-supplied code on the
        host, which is why they alone are allowed where code plugins are not.
        """
        return bool(self.python_tools or self.mcp_servers)

    @property
    def lock_path(self) -> Path:
        return self.directory / MCP_LOCK_FILENAME


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _fail(path: Path, msg: str) -> PluginError:
    return PluginError(f"{path}: {msg}")


def _check_keys(path: Path, where: str, data: Any, allowed: frozenset) -> dict:
    if not isinstance(data, dict):
        raise _fail(path, f"{where} must be a mapping")
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _fail(path, f"{where} has unknown key(s) {unknown}; allowed: {sorted(allowed)}")
    return data


def _str(path: Path, where: str, value: Any, *, required: bool = False, default: str = "") -> str:
    if value is None:
        if required:
            raise _fail(path, f"{where} is required")
        return default
    if not isinstance(value, str):
        raise _fail(path, f"{where} must be a string")
    if required and not value.strip():
        raise _fail(path, f"{where} must not be empty")
    return value


def _bool(path: Path, where: str, value: Any, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _fail(path, f"{where} must be true or false")
    return value


def _timeout(path: Path, where: str, value: Any) -> int:
    if value is None:
        return DEFAULT_TIMEOUT
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_TIMEOUT:
        raise _fail(path, f"{where} must be an integer number of seconds in 1..{MAX_TIMEOUT}")
    return value


def _within(path: Path, base: Path, rel: str, where: str) -> Path:
    target = (base / rel).resolve()
    try:
        target.relative_to(base.resolve())
    except ValueError:
        raise _fail(path, f"{where} {rel!r} points outside the plugin directory") from None
    return target


def parse_policy(path: Path, where: str, data: Any, *, defaults: PolicySpec = PolicySpec()) -> PolicySpec:
    if data is None:
        return defaults
    data = _check_keys(path, where, data, _POLICY_KEYS)
    category = _str(path, f"{where}.category", data.get("category"), default=defaults.category)
    if not re.match(r"^[a-z][a-z0-9_-]{0,31}$", category):
        raise _fail(path, f"{where}.category {category!r} must be a short lower-case name")
    surfaces = data.get("surfaces", list(defaults.surfaces))
    if not isinstance(surfaces, list) or not surfaces or not all(isinstance(s, str) for s in surfaces):
        raise _fail(path, f"{where}.surfaces must be a non-empty list")
    unknown = sorted(set(surfaces) - SURFACE_NAMES)
    if unknown:
        raise _fail(path, f"{where}.surfaces has unknown surface(s) {unknown}; known: {sorted(SURFACE_NAMES)}")
    role = data.get("attempt_role", defaults.attempt_role)
    if role is not None and role not in ATTEMPT_ROLES:
        raise _fail(path, f"{where}.attempt_role {role!r} unknown; known: {sorted(ATTEMPT_ROLES)}")
    return PolicySpec(
        category=category,
        protected=_bool(path, f"{where}.protected", data.get("protected"), defaults.protected),
        mutates=_bool(path, f"{where}.mutates", data.get("mutates"), defaults.mutates),
        async_job=_bool(path, f"{where}.async_job", data.get("async_job"), defaults.async_job),
        surfaces=tuple(surfaces),
        attempt_role=role,
    )


def _parse_arg(path: Path, where: str, name: str, data: Any) -> ArgSpec:
    if not re.match(r"^[a-z][a-z0-9_]{0,63}$", name):
        raise _fail(path, f"{where}: argument name {name!r} must be snake_case")
    data = _check_keys(path, f"{where}.{name}", data, _ARG_KEYS)
    typ = data.get("type", "string")
    if typ not in ARG_TYPES:
        raise _fail(path, f"{where}.{name}.type {typ!r} unknown; known: {sorted(ARG_TYPES)}")
    choices = data.get("choices") or []
    if typ == "enum":
        if not isinstance(choices, list) or not choices:
            raise _fail(path, f"{where}.{name}: an enum argument needs a non-empty 'choices' list")
        for c in choices:
            if not isinstance(c, str) or not ENUM_VALUE.match(c):
                raise _fail(path, f"{where}.{name}: enum choice {c!r} must match {ENUM_VALUE.pattern}")
    elif choices:
        raise _fail(path, f"{where}.{name}: 'choices' is only valid with type: enum")
    exts = data.get("exts") or []
    if exts and typ not in ("file", "files"):
        raise _fail(path, f"{where}.{name}: 'exts' is only valid with type: file / files")
    if not isinstance(exts, list) or not all(isinstance(e, str) and e.startswith(".") for e in exts):
        raise _fail(path, f"{where}.{name}.exts must be a list like ['.v', '.sv']")
    flag = data.get("flag")
    if flag is not None:
        if typ != "boolean":
            raise _fail(path, f"{where}.{name}: 'flag' is only valid with type: boolean")
        if not isinstance(flag, str) or not FLAG_VALUE.match(flag):
            raise _fail(path, f"{where}.{name}.flag {flag!r} must look like '-x' or '--long-flag'")
    bounds = {}
    for key in ("min", "max"):
        val = data.get(key)
        if val is not None:
            if typ not in ("integer", "number"):
                raise _fail(path, f"{where}.{name}: '{key}' is only valid with type: integer / number")
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise _fail(path, f"{where}.{name}.{key} must be a number")
        bounds[key] = val
    required = _bool(path, f"{where}.{name}.required", data.get("required"), False)
    default = data.get("default")
    if required and default is not None:
        raise _fail(path, f"{where}.{name}: a required argument cannot have a default")
    return ArgSpec(
        name=name, type=typ,
        description=_str(path, f"{where}.{name}.description", data.get("description")),
        required=required, default=default, choices=tuple(choices), exts=tuple(exts), flag=flag,
        min=bounds["min"], max=bounds["max"],
    )


def template_fields(template: str) -> List[Tuple[str, bool]]:
    """``[(field_name, inside_quotes)]`` for every ``{placeholder}`` in a template.

    Quote state is tracked the way POSIX sh tracks it (single quotes are
    literal, double quotes allow escapes) so the validator can refuse a QUOTED
    type substituted inside quotes — ``shlex.quote`` output inside ``'...'``
    ends the outer quote, which is an injection, not a formatting nit.
    """
    out: List[Tuple[str, bool]] = []
    # Walk literal text and fields in order, tracking quote state through literals.
    quote: Optional[str] = None
    for literal, fname, spec, conv in string.Formatter().parse(template):
        i = 0
        while i < len(literal):
            ch = literal[i]
            if quote is None:
                if ch == "\\":
                    i += 1
                elif ch in ("'", '"'):
                    quote = ch
            elif quote == "'":
                if ch == "'":
                    quote = None
            else:  # inside double quotes
                if ch == "\\":
                    i += 1
                elif ch == '"':
                    quote = None
            i += 1
        if fname is not None:
            if spec or conv:
                raise ValueError(f"placeholder {{{fname}}} must not use a format spec or conversion")
            out.append((fname, quote is not None))
    if quote is not None:
        raise ValueError("unterminated quote in command template")
    return out


def _report_regex(path: Path, where: str, value: Any) -> "re.Pattern":
    rx = _str(path, where, value, required=True)
    if len(rx) > MAX_REPORT_REGEX:
        raise _fail(path, f"{where} is longer than {MAX_REPORT_REGEX} characters")
    try:
        return re.compile(rx)
    except re.error as exc:
        raise _fail(path, f"{where} is not a valid regex: {exc}") from None


def _parse_report(path: Path, where: str, data: Any) -> ReportSpec:
    if data is None:
        return ReportSpec()
    data = _check_keys(path, where, data, _REPORT_KEYS)
    check_id, check_label = None, ""
    if data.get("check") is not None:
        chk = _check_keys(path, f"{where}.check", data["check"], _REPORT_CHECK_KEYS)
        check_id = _str(path, f"{where}.check.id", chk.get("id"), required=True)
        if not REPORT_ID.match(check_id):
            raise _fail(path, f"{where}.check.id {check_id!r} must match {REPORT_ID.pattern}")
        check_label = _str(path, f"{where}.check.label", chk.get("label"), default=check_id)
    metrics: List[ReportMetricSpec] = []
    raw_metrics = data.get("metrics") or []
    if not isinstance(raw_metrics, list):
        raise _fail(path, f"{where}.metrics must be a list")
    seen = set()
    for i, raw in enumerate(raw_metrics):
        mw = f"{where}.metrics[{i}]"
        raw = _check_keys(path, mw, raw, _REPORT_METRIC_KEYS)
        mid = _str(path, f"{mw}.id", raw.get("id"), required=True)
        if not REPORT_ID.match(mid):
            raise _fail(path, f"{mw}.id {mid!r} must match {REPORT_ID.pattern}")
        if mid in seen:
            raise _fail(path, f"{mw}.id {mid!r} is declared twice")
        seen.add(mid)
        rx = _report_regex(path, f"{mw}.regex", raw.get("regex"))
        if rx.groups < 1:
            raise _fail(path, f"{mw}.regex needs one capture group around the number")
        pick = raw.get("pick")
        if pick not in METRIC_PICKS:
            raise _fail(path, f"{mw}.pick is required and must be one of {list(METRIC_PICKS)} "
                              "(a tool may print the value more than once)")
        better = raw.get("better")
        if better not in (None, "lower", "higher"):
            raise _fail(path, f"{mw}.better must be 'lower' or 'higher'")
        metrics.append(ReportMetricSpec(
            id=mid, label=_str(path, f"{mw}.label", raw.get("label"), default=mid),
            regex=rx.pattern, pick=pick,
            unit=_str(path, f"{mw}.unit", raw.get("unit")), better=better,
        ))
    findings_regex = None
    if data.get("findings") is not None:
        fnd = _check_keys(path, f"{where}.findings", data["findings"], _REPORT_FINDINGS_KEYS)
        rx = _report_regex(path, f"{where}.findings.regex", fnd.get("regex"))
        if "message" not in rx.groupindex:
            raise _fail(path, f"{where}.findings.regex needs a (?P<message>...) group")
        extra = sorted(set(rx.groupindex) - {"message", "severity", "file", "line", "code"})
        if extra:
            raise _fail(path, f"{where}.findings.regex has unknown group(s) {extra}; "
                              "known: message, severity, file, line, code")
        findings_regex = rx.pattern
    return ReportSpec(check_id=check_id, check_label=check_label,
                      metrics=tuple(metrics), findings_regex=findings_regex)


def _parse_command_tool(path: Path, idx: int, data: Any) -> CommandToolSpec:
    where = f"tools[{idx}]"
    data = _check_keys(path, where, data, _CMD_KEYS)
    name = _str(path, f"{where}.name", data.get("name"), required=True)
    if not TOOL_NAME.match(name):
        raise _fail(path, f"{where}.name {name!r} must match {TOOL_NAME.pattern}")
    where = f"tool {name!r}"
    description = _str(path, f"{where}.description", data.get("description"), required=True).strip()
    command = _str(path, f"{where}.command", data.get("command"), required=True).strip()
    raw_args = data.get("args") or {}
    if not isinstance(raw_args, dict):
        raise _fail(path, f"{where}.args must be a mapping of argument name -> spec")
    args = tuple(_parse_arg(path, f"{where}.args", k, v) for k, v in raw_args.items())
    by_name = {a.name: a for a in args}
    try:
        fields = template_fields(command)
    except ValueError as exc:
        raise _fail(path, f"{where}.command: {exc}") from None
    for fname, in_quotes in fields:
        if fname not in by_name:
            raise _fail(path, f"{where}.command uses {{{fname}}}, which is not a declared argument")
        if in_quotes and by_name[fname].quoted:
            raise _fail(
                path,
                f"{where}.command puts {{{fname}}} (type {by_name[fname].type}) inside quotes. "
                "string/file values are shell-quoted on substitution, which cannot nest inside "
                "another quote — move it outside the quotes, or use a validated type "
                "(identifier / integer / number / enum).",
            )
    unused = sorted(set(by_name) - {f for f, _ in fields})
    if unused:
        raise _fail(path, f"{where}: argument(s) {unused} are declared but never used in the command")
    success_raw = _check_keys(path, f"{where}.success", data.get("success") or {}, _SUCCESS_KEYS)
    codes = success_raw.get("exit_codes", [0])
    if not isinstance(codes, list) or not codes or not all(isinstance(c, int) for c in codes):
        raise _fail(path, f"{where}.success.exit_codes must be a non-empty list of integers")
    for key in ("pass_regex", "fail_regex"):
        rx = success_raw.get(key)
        if rx is not None:
            try:
                re.compile(rx)
            except (re.error, TypeError) as exc:
                raise _fail(path, f"{where}.success.{key} is not a valid regex: {exc}") from None
    return CommandToolSpec(
        name=name, description=description, command=command, args=args,
        report=_parse_report(path, f"{where}.report", data.get("report")),
        timeout=_timeout(path, f"{where}.timeout", data.get("timeout")),
        policy=parse_policy(path, f"{where}.policy", data.get("policy")),
        success=SuccessSpec(
            exit_codes=tuple(codes),
            pass_regex=success_raw.get("pass_regex"),
            fail_regex=success_raw.get("fail_regex"),
        ),
    )


def _parse_mcp_server(path: Path, name: str, data: Any, plugin_name: str) -> McpServerSpec:
    where = f"mcp_servers.{name}"
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$", name):
        raise _fail(path, f"{where}: server name must be short and [A-Za-z0-9_-]")
    data = _check_keys(path, where, data, _MCP_KEYS)
    transport = data.get("type", "stdio")
    if transport != "stdio":
        raise _fail(path, f"{where}.type {transport!r}: only stdio servers are supported "
                          "(a remote server is a connector on the client, not a plugin)")
    command = _str(path, f"{where}.command", data.get("command"), required=True)
    args = data.get("args") or []
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise _fail(path, f"{where}.args must be a list of strings")
    env = data.get("env") or {}
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        raise _fail(path, f"{where}.env must be a mapping of strings")
    default_prefix = (plugin_name if name in (plugin_name, "default") else f"{plugin_name}_{name}")
    prefix = _str(path, f"{where}.tool_prefix", data.get("tool_prefix"),
                  default=default_prefix).replace("-", "_")
    if not re.match(r"^[A-Za-z][A-Za-z0-9_]{0,31}$", prefix):
        raise _fail(path, f"{where}.tool_prefix {prefix!r} must be [A-Za-z][A-Za-z0-9_]*")
    include = data.get("include") or []
    if not isinstance(include, list) or not all(isinstance(i, str) for i in include):
        raise _fail(path, f"{where}.include must be a list of tool names")
    return McpServerSpec(
        name=name, command=command, args=tuple(args), env=tuple(sorted(env.items())),
        tool_prefix=prefix,
        policy=parse_policy(path, f"{where}.policy", data.get("policy")),
        include=tuple(include),
        timeout=_timeout(path, f"{where}.timeout", data.get("timeout")),
    )


def _read_mcp_json(directory: Path) -> Dict[str, Any]:
    """Servers from a Claude Code style ``.mcp.json`` (``{"mcpServers": {...}}``)."""
    path = directory / MCP_JSON_FILENAME
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _fail(path, f"is not valid JSON: {exc}") from None
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise _fail(path, "must be an object with an 'mcpServers' mapping")
    return servers


def load_manifest(directory: Path) -> PluginManifest:
    """Parse and validate ``<directory>/siliconcrew-plugin.yaml``."""
    directory = Path(directory)
    path = directory / MANIFEST_FILENAME
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise _fail(path, f"could not be read: {exc}") from None
    except yaml.YAMLError as exc:
        raise _fail(path, f"is not valid YAML: {exc}") from None
    data = _check_keys(path, "the manifest", data, _TOP_KEYS)

    sv = data.get("schema_version")
    if sv != SCHEMA_VERSION:
        raise _fail(path, f"schema_version must be {SCHEMA_VERSION} (got {sv!r})")
    name = _str(path, "name", data.get("name"), required=True)
    if not PLUGIN_NAME.match(name):
        raise _fail(path, f"name {name!r} must match {PLUGIN_NAME.pattern}")
    if directory.name != name:
        raise _fail(path, f"name {name!r} must equal its directory name {directory.name!r}")
    version = str(data.get("version") or "").strip()
    if not re.match(r"^\d+\.\d+\.\d+([.+-][A-Za-z0-9.+-]+)?$", version):
        raise _fail(path, f"version {version!r} must be semver (e.g. 1.0.0)")
    description = _str(path, "description", data.get("description"), required=True).strip()

    upstream = _check_keys(path, "upstream", data.get("upstream") or {}, _UPSTREAM_KEYS)
    if not all(isinstance(v, str) for v in upstream.values()):
        raise _fail(path, "upstream values must be strings")

    rt = _check_keys(path, "runtime", data.get("runtime") or {}, _RUNTIME_KEYS)
    image = rt.get("image")
    if image is not None and (not isinstance(image, str) or not IMAGE_REF.match(image)):
        raise _fail(path, f"runtime.image {image!r} is not a valid image reference")
    dockerfile = rt.get("dockerfile")
    if dockerfile is not None:
        if not isinstance(dockerfile, str) or not _within(path, directory, dockerfile, "runtime.dockerfile").is_file():
            raise _fail(path, f"runtime.dockerfile {dockerfile!r} is not a file in the plugin")
        if image is None:
            raise _fail(path, "runtime.dockerfile needs runtime.image (the tag it builds)")
    binaries = rt.get("native_binaries") or []
    if not isinstance(binaries, list) or not all(isinstance(b, str) and re.match(r"^[A-Za-z0-9._+-]+$", b) for b in binaries):
        raise _fail(path, "runtime.native_binaries must be a list of executable names")
    runtime = RuntimeSpec(image=image, dockerfile=dockerfile, native_binaries=tuple(binaries))

    tools = data.get("tools") or []
    if not isinstance(tools, list):
        raise _fail(path, "tools must be a list")
    python_tools: List[str] = []
    command_tools: List[CommandToolSpec] = []
    for i, entry in enumerate(tools):
        if isinstance(entry, str):
            if not PY_ENTRY.match(entry):
                raise _fail(path, f"tools[{i}] {entry!r} must be 'module:attr' (e.g. 'tools:my_tool')")
            module = entry.split(":", 1)[0].replace(".", "/")
            if not ((directory / f"{module}.py").is_file() or (directory / module / "__init__.py").is_file()):
                raise _fail(path, f"tools[{i}] {entry!r}: no module {module}.py in the plugin")
            python_tools.append(entry)
        else:
            command_tools.append(_parse_command_tool(path, i, entry))
    if command_tools and image is None and not binaries:
        raise _fail(path, "command tools need runtime.image (docker) and/or runtime.native_binaries")

    servers_raw = dict(_read_mcp_json(directory))
    inline = data.get("mcp_servers") or {}
    if not isinstance(inline, dict):
        raise _fail(path, "mcp_servers must be a mapping of server name -> spec")
    for sname, spec in inline.items():
        if sname in servers_raw:
            raise _fail(path, f"MCP server {sname!r} is declared in both the manifest and {MCP_JSON_FILENAME}")
        servers_raw[sname] = spec
    servers = tuple(_parse_mcp_server(path, k, v, name) for k, v in sorted(servers_raw.items()))
    prefixes = [s.tool_prefix for s in servers]
    if len(set(prefixes)) != len(prefixes):
        raise _fail(path, f"two MCP servers share a tool_prefix: {prefixes}")

    skills_rel = data.get("skills")
    skills_dir: Optional[Path] = None
    if skills_rel is not None:
        if not isinstance(skills_rel, str):
            raise _fail(path, "skills must be a directory path (string)")
        skills_dir = _within(path, directory, skills_rel, "skills")
        if not skills_dir.is_dir():
            raise _fail(path, f"skills directory {skills_rel!r} does not exist")
    elif (directory / "skills").is_dir():
        skills_dir = (directory / "skills").resolve()

    if not (python_tools or command_tools or servers or skills_dir):
        raise _fail(path, "contributes nothing — declare tools, mcp_servers or skills")

    return PluginManifest(
        name=name, version=version, description=description, directory=directory.resolve(),
        license=_str(path, "license", data.get("license")),
        homepage=_str(path, "homepage", data.get("homepage")),
        upstream=dict(upstream),
        enabled_by_default=_bool(path, "enabled_by_default", data.get("enabled_by_default"), False),
        runtime=runtime,
        python_tools=tuple(python_tools),
        command_tools=tuple(command_tools),
        mcp_servers=servers,
        skills_dir=skills_dir,
    )
