"""Declarative command tools — any CLI EDA tool, wrapped by a manifest entry.

This is the "as easy as adding an MCP server" path for the long tail of
open-source EDA: Verilator, Yosys passes, Verible, sv2v, OpenSTA, Netgen,
Magic DRC... Each is a binary that takes files and flags and prints a log. A
plugin author writes the argument schema and a command template; this module
turns that into a registry tool with the same contract every built-in tool has:

  * arguments are validated by a pydantic model (``schema.py``), on every
    surface — MCP, the agent, the Command Surface;
  * file arguments go through the repo's one resolver
    (``resolve_workspace_file(s)``): workspace-relative, basename or stem, and
    never outside the workspace;
  * values are substituted by TYPE: string/file values are ``shlex.quote``d,
    identifier/integer/number/enum values are inserted bare only after a
    validation that admits no shell metacharacter (``manifest.template_fields``
    already refused a quoted type inside quotes at load);
  * execution goes through the ToolEngine seam (docker locally, native when
    hosted) with the workspace as cwd — the same seam sby, xls and cocotb use;
  * native runs get a scrubbed base environment (no backend secrets), exactly
    like the cocotb runner, because the binary is reading user-authored files.

The result is JSON with a machine verdict (``status``) and tails of the output,
not prose — the same reason cocotb_tool returns JSON: raw tool logs contain the
word "Error" in passing runs.
"""
from __future__ import annotations

import json
import math
import os
import shlex
import shutil
from typing import Any, Callable, Dict, List

from langchain_core.tools import StructuredTool

from src.plugins.manifest import (
    ENUM_VALUE,
    IDENTIFIER,
    CommandToolSpec,
    PluginManifest,
)
from src.plugins.schema import model_for_command_args
from src.tools.policy import policy

_TAIL = 6000

#: Environment a native plugin command keeps. Everything else (API keys,
#: database URLs, cloud credentials) is dropped before the binary starts.
_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "USER", "LOGNAME", "SHELL", "TERM")


def scrubbed_env(cwd: str) -> Dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    env["HOME"] = cwd
    return env


class CommandArgError(ValueError):
    pass


def render_command(spec: CommandToolSpec, values: Dict[str, Any], workspace: str) -> str:
    """Substitute validated, typed values into the template. Raises CommandArgError."""
    from src.tools.file_resolver import (
        FileResolutionError,
        resolve_workspace_file,
        resolve_workspace_files,
    )

    rendered: Dict[str, str] = {}
    for a in spec.args:
        v = values.get(a.name)
        if v is None:
            v = a.default
        if v is None and a.type == "boolean":
            v = False
        if v is None:
            if a.required:
                raise CommandArgError(f"'{a.name}' is required")
            rendered[a.name] = ""
            continue
        try:
            if a.type == "file":
                rel = resolve_workspace_file(workspace, str(v), exts=a.exts or None)
                rendered[a.name] = shlex.quote(_not_an_option(rel))
            elif a.type == "files":
                items = v if isinstance(v, list) else [v]
                rels = resolve_workspace_files(workspace, [str(x) for x in items], exts=a.exts or None)
                if not rels and a.required:
                    raise CommandArgError(f"'{a.name}' needs at least one file")
                rendered[a.name] = " ".join(shlex.quote(_not_an_option(r)) for r in rels)
            elif a.type == "string":
                if str(v).startswith("-"):
                    # shlex.quote stops shell injection, not OPTION injection:
                    # '--output=/x' is one token the tool still parses as a flag.
                    raise CommandArgError(f"'{a.name}' must not start with '-'")
                rendered[a.name] = shlex.quote(str(v))
            elif a.type == "identifier":
                if not isinstance(v, str) or not IDENTIFIER.match(v):
                    raise CommandArgError(f"'{a.name}' must be an HDL identifier, got {v!r}")
                rendered[a.name] = v
            elif a.type == "integer":
                if isinstance(v, bool) or not isinstance(v, int):
                    raise CommandArgError(f"'{a.name}' must be an integer")
                _check_bounds(a, v)
                rendered[a.name] = str(v)
            elif a.type == "number":
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                    raise CommandArgError(f"'{a.name}' must be a finite number")
                _check_bounds(a, v)
                rendered[a.name] = repr(float(v))
            elif a.type == "enum":
                if v not in a.choices or not ENUM_VALUE.match(str(v)):
                    raise CommandArgError(f"'{a.name}' must be one of {list(a.choices)}")
                rendered[a.name] = str(v)
            elif a.type == "boolean":
                if not isinstance(v, bool):
                    raise CommandArgError(f"'{a.name}' must be true or false")
                rendered[a.name] = (a.flag or "1") if v else ("" if a.flag else "0")
        except FileResolutionError as exc:
            raise CommandArgError(str(exc)) from None
    return spec.command.format(**rendered)


def _not_an_option(rel: str) -> str:
    """A workspace path that a tool cannot mistake for a flag (a file named '-rf')."""
    return "./" + rel if rel.startswith("-") else rel


def _check_bounds(a, v) -> None:
    if a.min is not None and v < a.min:
        raise CommandArgError(f"'{a.name}' must be >= {a.min}")
    if a.max is not None and v > a.max:
        raise CommandArgError(f"'{a.name}' must be <= {a.max}")


def _verdict(spec: CommandToolSpec, res: Dict[str, Any], hits: Dict[str, Any] | None = None) -> str:
    """``ok`` | ``failed`` | ``timeout`` | ``error``. The manifest's success
    regexes are third-party input: they are evaluated in the bounded child
    (:func:`evaluate_bounded`), never in this process. ``hits`` is that
    child's answer (``{"fail_regex": bool, "pass_regex": bool}``); ``None``
    evaluates it now. A check that did not finish makes the status ``error``,
    never ``ok``."""
    if res.get("timed_out"):
        return "timeout"
    if hits is None:
        hits = evaluate_bounded(spec, res, report=False)["success"]
    if hits is None:
        return "error"
    if spec.success.fail_regex and hits.get("fail_regex"):
        return "failed"
    rc = res.get("returncode")
    if rc is None:
        rc = 0 if res.get("success") else 1
    if rc not in spec.success.exit_codes:
        return "failed"
    if spec.success.pass_regex and not hits.get("pass_regex"):
        return "failed"
    return "ok"


def _preflight(plugin: PluginManifest, engine) -> str | None:
    """Why this command cannot run on the current engine, or None."""
    from src.platform_engines.tool_engine import local_image_exists

    mode = getattr(engine, "mode", "")
    rt = plugin.runtime
    if mode == "native":
        missing = [b for b in rt.native_binaries if shutil.which(b) is None]
        if not rt.native_binaries:
            return (f"plugin '{plugin.name}' declares no native_binaries, so it only runs in its "
                    f"image ({rt.image}); this server runs tools natively (SIM_ENGINE=native).")
        if missing:
            return (f"plugin '{plugin.name}' needs {', '.join(missing)} on PATH for native runs; "
                    "install them or run with SIM_ENGINE=docker.")
        return None
    if not rt.image:
        return (f"plugin '{plugin.name}' runs natively only (no runtime.image); "
                "set SIM_ENGINE=native on a host with "
                f"{', '.join(rt.native_binaries)} installed.")
    if local_image_exists(rt.image) is False and rt.dockerfile:
        return (f"image '{rt.image}' is not built on this server. Build it with: "
                f"python -m src.plugins build {plugin.name}")
    return None


def build_command_tool(plugin: PluginManifest, spec: CommandToolSpec) -> StructuredTool:
    """One registry tool for one manifest ``command`` entry."""
    model = model_for_command_args(spec.name, spec.args)
    p = spec.policy

    def run(**kwargs: Any) -> str:
        from src.platform_engines.tool_engine import get_tool_engine
        from src.utils.workspace import get_workspace_path

        workspace = get_workspace_path()
        try:
            command = render_command(spec, kwargs, workspace)
        except CommandArgError as exc:
            return json.dumps({"status": "error", "summary": f"Invalid arguments: {exc}"}, indent=2)
        engine = get_tool_engine()
        reason = _preflight(plugin, engine)
        if reason:
            return json.dumps({"status": "error", "summary": reason, "command": command}, indent=2)
        res = engine.run(
            image=plugin.runtime.image or "",
            command=command,
            cwd=workspace,
            timeout=spec.timeout,
            name_prefix=f"sc_plg_{plugin.name.replace('-', '_')}",
            base_env=scrubbed_env(workspace),
        )
        # ONE bounded child per run: success regexes and report regexes together.
        evaluated = evaluate_bounded(spec, res)
        status = _verdict(spec, res, evaluated["success"])
        record_id = _emit_record(plugin, spec, kwargs, workspace, command, res, status, evaluated)
        summary = {
            "ok": f"{spec.name} finished OK.",
            "failed": f"{spec.name} reported a failure — read output_tail.",
            "timeout": (f"{spec.name} did not finish within {spec.timeout}s — treat it as a "
                        "failure, not an inconclusive result."),
            "error": (f"{spec.name} ran, but its success check could not be evaluated "
                      f"({evaluated['success_problem']}): the outcome is unknown — treat it as "
                      "a failure, not a pass."),
        }[status]
        payload: Dict[str, Any] = {
            "status": status,
            "summary": summary,
            "plugin": f"{plugin.name}@{plugin.version}",
            "command": command,
            "returncode": res.get("returncode"),
            "output_tail": (str(res.get("stdout") or "")[-_TAIL:]).strip(),
        }
        err = str(res.get("stderr") or "").strip()
        if err:
            payload["stderr_tail"] = err[-_TAIL:]
        if record_id:
            payload["record"] = record_id
        return json.dumps(payload, indent=2)

    run.__name__ = spec.name
    run.__doc__ = spec.description
    policy(
        category=p.category, protected=p.protected, mutates=p.mutates, async_job=p.async_job,
        surfaces=p.surfaces, requires_session=True, attempt_role=p.attempt_role,
    )(run)
    return StructuredTool.from_function(
        func=run, name=spec.name, description=_describe(plugin, spec), args_schema=model,
    )


# ---------------------------------------------------------------------------
# Report record (src/reports) — what this run means, from the manifest
# ---------------------------------------------------------------------------

def _report_spec(spec: CommandToolSpec) -> Dict[str, Any]:
    rep = spec.report
    return {
        "metrics": [{"id": m.id, "label": m.label, "regex": m.regex, "pick": m.pick,
                     "unit": m.unit, "better": m.better} for m in rep.metrics],
        "findings_regex": rep.findings_regex,
    }


def _to_records(spec: CommandToolSpec, parsed: Dict[str, Any]):
    from src.reports.model import Finding, Metric

    metrics = [Metric(source=spec.name, **m) for m in parsed.get("metrics") or []]
    findings = [Finding(**f) for f in parsed.get("findings") or []]
    return metrics, findings


def parse_report(spec: CommandToolSpec, output: str):
    """``(metrics, findings)`` from a command's full output, per ``spec.report``,
    IN THIS PROCESS. For unit tests and trusted specs only: a pathological
    manifest regex runs unbounded here. The tool uses
    :func:`parse_report_bounded`."""
    from src.plugins.report_parse import parse

    return _to_records(spec, parse(_report_spec(spec), output))


#: Hard deadline for applying a manifest's report regexes, and never more than
#: the tool's own timeout.
REPORT_PARSE_TIMEOUT_SEC = 5.0


_CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report_parse.py")


def _run_child(payload: Dict[str, Any], budget: float):
    """``(answers, problem)``: :mod:`report_parse` run as an isolated child,
    by path (``-I``: no ``src`` package import, no ``PYTHONPATH``, no user
    site), with the sandbox's minimal environment, killed at ``budget``.
    ``answers`` holds every JSON line the child finished, even when it was
    killed afterwards."""
    import subprocess
    import sys

    from src.platform_engines.sandbox import untrusted_env

    cwd = os.path.dirname(_CHILD)
    problem = None
    try:
        proc = subprocess.run(
            [sys.executable, "-I", _CHILD], input=json.dumps(payload), capture_output=True,
            text=True, timeout=budget, cwd=cwd, env=untrusted_env(cwd),
        )
        out = proc.stdout or ""
        if proc.returncode != 0:
            problem = "failed: " + ((proc.stderr or "").strip().splitlines() or ["?"])[-1][:200]
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        out = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
        problem = f"timed out after {budget:g} s"
    except OSError as exc:
        return {}, f"could not start: {exc}"
    answers: Dict[str, Any] = {}
    for line in out.splitlines():
        try:
            answers.update(json.loads(line))
        except ValueError:
            continue
    return answers, problem


def evaluate_bounded(spec: CommandToolSpec, res: Dict[str, Any], report: bool = True,
                     timeout: float | None = None) -> Dict[str, Any]:
    """The manifest's regexes over one run's output, in ONE bounded child.

    Returns ``{"success": {"fail_regex"?, "pass_regex"?: bool} | None,
    "success_problem": str | None, "metrics", "findings", "problem"}``.
    ``success`` is ``None`` only when the success regexes could not be
    evaluated (deadline, crash); the child answers the success check first,
    so a slow REPORT regex costs the metrics, never the verdict."""
    out = f"{res.get('stdout') or ''}\n{res.get('stderr') or ''}"
    succ = {k: v for k, v in (("fail_regex", spec.success.fail_regex),
                              ("pass_regex", spec.success.pass_regex)) if v}
    rep = getattr(spec, "report", None)
    want_report = report and rep is not None and bool(rep.metrics or rep.findings_regex)
    result: Dict[str, Any] = {"success": {}, "success_problem": None, "metrics": [],
                              "findings": [], "problem": None}
    if not succ and not want_report:
        return result
    budget = timeout if timeout is not None else min(
        REPORT_PARSE_TIMEOUT_SEC, float(getattr(spec, "timeout", REPORT_PARSE_TIMEOUT_SEC)))
    payload: Dict[str, Any] = {"output": out}
    if succ:
        payload["success"] = succ
    if want_report:
        payload["spec"] = _report_spec(spec)
    answers, problem = _run_child(payload, budget)
    if succ:
        if isinstance(answers.get("success"), dict):
            result["success"] = answers["success"]
        else:
            result["success"] = None
            result["success_problem"] = f"the success regexes {problem or 'gave no answer'}"
    if want_report:
        if isinstance(answers.get("report"), dict):
            try:
                result["metrics"], result["findings"] = _to_records(spec, answers["report"])
            except Exception as exc:  # noqa: BLE001 - a bad child reply is a parse failure
                result["problem"] = f"report parsing failed: {exc}"
        else:
            result["problem"] = (f"report parsing {problem or 'gave no answer'}"
                                 + (": no metrics or findings were read" if problem and "timed out" in problem else ""))
    return result


def parse_report_bounded(spec: CommandToolSpec, output: str,
                         timeout: float | None = None):
    """``(metrics, findings, problem)``: the report regexes applied in the
    bounded child (see :func:`evaluate_bounded`). On a deadline or a crash,
    ``problem`` says so and there are no metrics or findings."""
    class _NoSuccess:
        fail_regex = None
        pass_regex = None

    class _Spec:
        pass

    view = _Spec()
    view.success, view.report, view.timeout, view.name = _NoSuccess(), spec.report, spec.timeout, spec.name
    r = evaluate_bounded(view, {"stdout": output}, timeout=timeout)
    if r["problem"]:
        return [], [], r["problem"]
    return r["metrics"], r["findings"], None


def _emit_record(plugin: PluginManifest, spec: CommandToolSpec, values: Dict[str, Any],
                 workspace: str, command: str, res: Dict[str, Any], status: str,
                 evaluated: Dict[str, Any] | None = None):
    """Leave this run's report record on the event log. Never raises.
    ``evaluated``: the run's :func:`evaluate_bounded` answer (one child per
    run); ``None`` parses the report now."""
    try:
        from src.reports.model import Check, Finding
        from src.reports.producers import emit_generic
        from src.tools.file_resolver import resolve_workspace_files

        out = f"{res.get('stdout') or ''}\n{res.get('stderr') or ''}"
        metrics, findings, problem = [], [], None
        if evaluated is not None:
            metrics, findings, problem = evaluated["metrics"], evaluated["findings"], evaluated["problem"]
            if problem:
                metrics, findings = [], []
        elif spec.report.metrics or spec.report.findings_regex:
            metrics, findings, problem = parse_report_bounded(spec, out)
        if problem:
            findings = [Finding(severity="info", message=problem)]
        if evaluated is not None and evaluated.get("success_problem"):
            findings = findings + [Finding(severity="error", message=evaluated["success_problem"])]
        files, params = [], {}
        for a in spec.args:
            v = values.get(a.name, a.default)
            if v is None:
                continue
            if a.type in ("file", "files"):
                try:
                    files += resolve_workspace_files(
                        workspace, [str(x) for x in (v if isinstance(v, list) else [v])],
                        exts=a.exts or None)
                except Exception:
                    pass
            else:
                params[a.name] = v
        checks = []
        if spec.report.check_id:
            # Namespaced under "plugin.<name>.", which no core id uses: a
            # manifest named "sim" declaring check "rtl" must not write a row
            # that reads as the platform's own "sim.rtl".
            from src.reports.model import plugin_check_id

            checks.append(Check(
                id=plugin_check_id(plugin.name, spec.report.check_id),
                label=spec.report.check_label or spec.report.check_id,
                verdict="pass" if status == "ok" else "fail",
                detail={"ok": "finished OK", "failed": "reported a failure",
                        "timeout": f"did not finish within {spec.timeout}s",
                        "error": "the success check could not be evaluated"}[status],
                source=spec.name,
            ))
        return emit_generic(
            workspace, kind="command", tool=spec.name,
            plugin=f"{plugin.name}@{plugin.version}",
            status="passed" if status == "ok" else "failed",
            note=None if status == "ok" else (
                f"did not finish within {spec.timeout}s" if status == "timeout"
                else "the success check could not be evaluated" if status == "error"
                else "the tool reported a failure"),
            files=files, params=params, checks=checks, metrics=metrics, findings=findings,
            output_tail=f"$ {command}\n{out.strip()[-3500:]}",
        )
    except Exception:
        return None


def _describe(plugin: PluginManifest, spec: CommandToolSpec) -> str:
    upstream = plugin.upstream.get("name") or plugin.name
    return f"{spec.description}\n\n(Plugin '{plugin.name}' — runs {upstream} server-side in the session workspace.)"


#: Exposed for the loader's type hints.
ToolFactory = Callable[[PluginManifest, CommandToolSpec], StructuredTool]
__all__: List[str] = ["build_command_tool", "render_command", "CommandArgError", "scrubbed_env"]
