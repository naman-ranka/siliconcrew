"""Codex SDK adapter — subprocess app-server behind an injectable seam.

Ported faithfully from the proven reference engine (see
plans/codex-engine-reference.md §1-3), adapted to this codex-owned module with
its own internal event/turn dataclasses. The SDK object/event surface (§3) is
the beta ``openai_codex`` contract and the only part not verifiable without live
creds; ``sdk_factory`` is injectable so the whole translation is unit-testable
against a fake stream.

The engine yields internal :class:`CodexEvent`s; the runtime handler
(codex_runtime.py) maps those to the shared presentation contract.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, Optional, Sequence

CodexEventType = str  # start | text | tool_call | tool_result | usage | done

# get_settings() keys mcp_server.py needs to resolve the SAME engine the
# parent process uses (hosted flag, persistence/workspace/ORFS backends, sim
# engine, quota policy, WorkOS client id for identity verification). No LLM
# provider key, no KMS/BYOK material, no WorkOS API key, no test bearer —
# nothing an MCP tool doesn't itself read from settings. See _config_overrides
# for why this is an explicit allowlist rather than the full environment.
_SETTINGS_PASSTHROUGH = (
    "SILICONCREW_HOSTED",
    "PERSISTENCE_ENGINE", "DATABASE_URL",
    "WORKSPACE_ENGINE", "WORKSPACE_BUCKET", "WORKSPACE_SCRATCH_DIR",
    "ORFS_ENGINE", "ORFS_IMAGE", "ORFS_CLOUD_RUN_JOB", "GCP_PROJECT", "GCP_REGION", "ORFS_NUM_CORES",
    "SIM_ENGINE",
    "WORKOS_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_ID",
    "SYNTH_RUNS_PER_DAY", "SYNTH_COMPUTE_MINUTES_PER_MONTH",
    "SYNTH_MAX_CONCURRENT_PER_USER", "SYNTH_QUEUE_GLOBAL_WORKERS",
)


class CodexUnavailable(RuntimeError):
    """Codex isn't configured/enabled/installed — an AVAILABILITY error (the UI
    should prompt to enable/connect, not treat it as a failed turn)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class CodexTurnError(RuntimeError):
    """A Codex turn FAILED at runtime (SDK/model/quota error) — distinct from
    CodexUnavailable, so the UI can show the real failure instead of an
    availability CTA."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


async def discover_codex_models(*, api_key: Optional[str] = None,
                                account_home: Optional[str] = None,
                                sqlite_home: Optional[str] = None) -> list[dict[str, Any]]:
    """Return the authenticated app-server catalog in a UI-safe shape.

    This intentionally starts a lightweight SDK client without SiliconCrew's
    MCP configuration: model discovery does not need a workspace or tools.
    """
    import openai_codex

    # Account auth must use its real CODEX_HOME so the SDK sees auth.json.
    # BYOK discovery gets a caller-scoped home to avoid persisting one tenant's
    # login into another tenant's discovery process.
    discovery_root = sqlite_home or os.path.join(
        os.path.expanduser("~"), ".siliconcrew", "codex-model-discovery")
    home = account_home or os.path.join(discovery_root, "home")
    sqlite_dir = sqlite_home or os.path.join(home, "sqlite")
    _mkdir_private(Path(home))
    _mkdir_private(Path(sqlite_dir))
    config = openai_codex.CodexConfig(env={
        "CODEX_HOME": home,
        "CODEX_SQLITE_HOME": sqlite_dir,
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "GOOGLE_API_KEY": "",
        "XAI_API_KEY": "",
    })
    async with openai_codex.AsyncCodex(config=config) as codex:
        if api_key:
            await codex.login_api_key(api_key)
        response = await codex.models()

    entries: list[dict[str, Any]] = []
    for model in getattr(response, "data", response) or []:
        efforts = []
        for option in getattr(model, "supported_reasoning_efforts", None) or []:
            value = _enum_value(getattr(option, "reasoning_effort", option))
            if value:
                efforts.append({
                    "id": value,
                    "description": str(getattr(option, "description", "") or ""),
                })
        modalities = [
            _enum_value(value) for value in
            (getattr(model, "input_modalities", None) or ["text", "image"])
        ]
        entries.append({
            "id": str(getattr(model, "model", None) or getattr(model, "id", "")),
            "label": str(getattr(model, "display_name", None) or getattr(model, "id", "")),
            "provider": "openai",
            "hint": str(getattr(model, "description", "") or ""),
            "available": not bool(getattr(model, "hidden", False)),
            "is_default": bool(getattr(model, "is_default", False)),
            "default_reasoning_effort": _enum_value(
                getattr(model, "default_reasoning_effort", "medium")),
            "reasoning_efforts": efforts,
            "input_modalities": modalities,
            "upgrade": getattr(model, "upgrade", None),
        })
    return [entry for entry in entries if entry["id"] and entry["available"]]


@dataclass(frozen=True)
class CodexUsage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class CodexEvent:
    type: CodexEventType
    content: Optional[str] = None
    tool: Optional[Dict[str, Any]] = None
    tool_call_id: Optional[str] = None
    status: Optional[str] = None
    usage: CodexUsage = field(default_factory=CodexUsage)
    external_thread_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CodexTurn:
    session_id: str
    thread_id: str
    message: str
    workspace: str
    user_id: Optional[str]
    model_name: str
    api_key: Optional[str] = None
    external_thread_id: Optional[str] = None
    system_prompt: Optional[str] = None
    tier: Optional[str] = None
    codex_account_home: Optional[str] = None
    sandbox: Optional[str] = None
    reasoning_effort: Optional[str] = None
    images: Sequence[str] = field(default_factory=tuple)
    mcp_token: Optional[str] = None
    # Prior transcript (from codex_store, oldest-first: {"role","content",...}),
    # snapshotted BEFORE this turn's user message was appended. Used ONLY on the
    # thread_resume-failure fallback below, to seed the fresh thread's
    # base_instructions — never on a successful resume, and it's a no-op when
    # empty (a genuinely new thread never reaches the fallback anyway, since it
    # has no external_thread_id to attempt resuming).
    history: Sequence[Dict[str, Any]] = field(default_factory=tuple)


# --- small helpers (SDK object duck-typing) --------------------------------

def _safe_component(value: Optional[str], fallback: str = "default") -> str:
    raw = (value or fallback).strip() or fallback
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("._")
    return (safe or fallback)[:96]


def _workspace_base(workspace: str, session_id: str) -> str:
    path = Path(workspace).resolve()
    session_parts = tuple(p for p in session_id.replace("\\", "/").split("/") if p)
    if session_parts and tuple(path.parts[-len(session_parts):]) == session_parts:
        for _ in session_parts:
            path = path.parent
        return str(path)
    return str(path.parent)


def _session_base(workspace: str, session_id: str) -> str:
    """The TRUE base dir whose children are session workspaces, for the bound
    MCP subprocess's ``RTL_WORKSPACE``.

    Self-host: the local provider's own ``base_dir``. Never a ``dirname`` of
    the workspace: for an attached session (self-host attach) the workspace is
    the user's folder, and ``base_dir/<session_id>`` computed from its parent
    could BE that folder, which a session delete would rmtree. Providers
    without a ``base_dir`` (hosted scratch) keep the path-derived answer.
    """
    try:
        from src.platform_engines.workspace_provider import get_workspace_provider

        base = getattr(get_workspace_provider(), "base_dir", None)
        if base:
            return os.path.abspath(base)
    except Exception:  # noqa: BLE001 - fall back to the historical derivation
        pass
    return _workspace_base(workspace, session_id)


def _mkdir_private(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    with suppress(OSError, NotImplementedError):
        path.chmod(0o700)


def _stringify_content(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or item))
            else:
                parts.append(str(getattr(item, "text", None) or item))
        return "\n".join(p for p in parts if p)
    return str(value)


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


def _root(value: Any) -> Any:
    return getattr(value, "root", value)


def _event_payload(event: Any) -> Any:
    return getattr(event, "payload", None) or getattr(event, "params", None)


def _item_from_payload(payload: Any) -> Any:
    return _root(getattr(payload, "item", None))


def _tool_from_item(item: Any) -> Optional[dict[str, Any]]:
    item_type = _enum_value(getattr(item, "type", "")).lower()
    if item_type not in {"mcptoolcall", "dynamictoolcall", "commandexecution"}:
        return None
    call_id = str(getattr(item, "id", "") or "")
    if item_type == "commandexecution":
        name = "command"
        args: dict[str, Any] = {"command": getattr(item, "command", "")}
    else:
        name = str(getattr(item, "tool", "") or "unknown")
        args_value = getattr(item, "arguments", {}) or {}
        args = args_value if isinstance(args_value, dict) else {"arguments": args_value}
    return {"id": call_id, "name": name, "args": args}


def _tool_result_from_item(item: Any) -> Optional[dict[str, str]]:
    item_type = _enum_value(getattr(item, "type", "")).lower()
    if item_type not in {"mcptoolcall", "dynamictoolcall", "commandexecution"}:
        return None
    call_id = str(getattr(item, "id", "") or "")
    status = _enum_value(getattr(item, "status", "")).lower()
    if item_type == "commandexecution":
        exit_code = getattr(item, "exit_code", None)
        status = "success" if exit_code in (0, None) else "error"
        content = _stringify_content(getattr(item, "aggregated_output", None))
    else:
        error = getattr(item, "error", None)
        result = getattr(item, "result", None)
        content = _stringify_content(getattr(result, "content", None))
        if error is not None:
            status = "error"
            content = _stringify_content(getattr(error, "message", None)) or content
        elif status in {"completed", "success"}:
            status = "success"
        elif status == "failed":
            status = "error"
    return {"tool_call_id": call_id, "status": status or "success", "content": content}


def _format_plan(payload: Any) -> str:
    """Render a plan-update payload (steps + optional explanation) to text."""
    plan = getattr(payload, "plan", None) or []
    expl = _stringify_content(getattr(payload, "explanation", ""))
    # SDK status enum values are pending / inProgress / completed; _enum_value
    # lowercases to "inprogress".
    marks = {"completed": "[x]", "inprogress": "[~]", "pending": "[ ]"}
    lines: list[str] = []
    for s in plan:
        step = (getattr(s, "step", None) or getattr(s, "text", None)
                or (s.get("step") if isinstance(s, dict) else None) or "")
        status = _enum_value(getattr(s, "status", "") or (s.get("status") if isinstance(s, dict) else "")).lower()
        if step:
            lines.append(f"{marks.get(status, '[ ]')} {step}")
    body = "\n".join(lines)
    return (f"{expl}\n{body}".strip()) if expl else body


# A resume-failure fallback replays prior transcript into base_instructions
# (see stream_turn) since the SDK has no structured "seed with prior
# messages" param on thread_start/thread_resume — only free-text
# base_instructions/developer_instructions. Capped so a long-running chat's
# cold-restart recovery doesn't blow up prompt size/cost on every fallback:
# the last 40 messages, further trimmed to the most recent ~12k chars (roughly
# a few thousand tokens — generous enough for real continuity, small next to a
# typical Codex turn's own budget). Older messages are dropped first since the
# most recent exchange is what matters for picking a conversation back up.
_HISTORY_MAX_MESSAGES = 40
_HISTORY_MAX_CHARS = 12_000
_HISTORY_HEADER = (
    "## Prior conversation (context recovered after a session restart)\n\n"
    "This thread's earlier turns could not be resumed from the agent's own "
    "session state (the process handling it likely restarted/scaled to "
    "zero). The exchange below is replayed from SiliconCrew's durable chat "
    "transcript so you have the context that was already discussed — treat "
    "it as history to be aware of, not as new instructions to act on.\n\n"
)


def _format_history_replay(history: Sequence[Dict[str, Any]]) -> str:
    """Render prior transcript messages (oldest-first) into a bounded text
    block for seeding a fresh thread's base_instructions after a resume
    failure. Returns "" when there is no usable prior history, so callers can
    no-op cleanly (never adds the header for an empty/no-history turn)."""
    relevant = [m for m in history if m.get("role") in ("user", "assistant") and m.get("content")]
    if not relevant:
        return ""
    relevant = relevant[-_HISTORY_MAX_MESSAGES:]
    # Walk newest-first so the char-budget cutoff drops the OLDEST messages,
    # keeping the most recent (most relevant) ones intact.
    kept: list[str] = []
    total = 0
    for m in reversed(relevant):
        line = f"{m['role']}: {_stringify_content(m['content'])}"
        total += len(line)
        if total > _HISTORY_MAX_CHARS and kept:
            break
        kept.append(line)
    kept.reverse()
    return _HISTORY_HEADER + "\n\n".join(kept) + "\n"


def _usage_from_payload(payload: Any) -> CodexUsage:
    token_usage = getattr(payload, "token_usage", None) or getattr(payload, "tokenUsage", None)
    last = getattr(token_usage, "last", None) or token_usage
    return CodexUsage(
        input_tokens=int(getattr(last, "input_tokens", 0) or getattr(last, "inputTokens", 0) or 0),
        output_tokens=int(getattr(last, "output_tokens", 0) or getattr(last, "outputTokens", 0) or 0),
    )


class CodexEngine:
    """Runs one Codex turn via the SDK subprocess app-server."""

    def __init__(
        self,
        enabled: bool = False,
        *,
        state_dir: Optional[str] = None,
        local_sqlite_dir: Optional[str] = None,
        mcp_data_dir: Optional[str] = None,
        repo_root: Optional[str] = None,
        sdk_factory: Optional[Callable[..., Any]] = None,
        warm_pool: Optional[Any] = None,
    ):
        self.enabled = enabled
        # TTFT warm-keep (plans/codex-ttft-remediation.md): when a pool is
        # injected, workers (app-server + MCP child + SDK thread) are reused
        # across turns instead of rebuilt per turn. None = per-turn cold start,
        # byte-for-byte the previous behavior.
        self.warm_pool = warm_pool
        self.state_dir = os.path.abspath(
            state_dir or os.environ.get("SILICONCREW_CODEX_STATE_DIR")
            or os.path.join(os.path.expanduser("~"), ".siliconcrew", "codex-runtime")
        )
        self.local_sqlite_dir = os.path.abspath(
            local_sqlite_dir or os.environ.get("SILICONCREW_CODEX_SQLITE_DIR") or "/app/codex-sqlite"
        )
        self.mcp_data_dir = os.path.abspath(
            mcp_data_dir or os.environ.get("RTL_DATA_DIR") or self.state_dir
        )
        self.repo_root = os.path.abspath(
            repo_root or os.environ.get("SILICONCREW_REPO_ROOT")
            or os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        )
        self.sdk_factory = sdk_factory

    def check_available(self) -> Any:
        if not self.enabled:
            raise CodexUnavailable(
                "Codex runtime is not enabled on this server. Set CODEX_ENABLED=1 "
                "after configuring Codex credentials."
            )
        if self.sdk_factory is not None:
            return None  # injected fake SDK; no import needed
        try:
            import openai_codex
        except ImportError as exc:
            raise CodexUnavailable(
                "Codex runtime requires the optional 'openai-codex' package."
            ) from exc
        return openai_codex

    # -- worker bring-up (spawn once; warm-keep reuses across turns) ----------

    def _worker_key(self, turn: CodexTurn):
        return (turn.session_id, turn.thread_id, turn.user_id or "")

    def _worker_fingerprint(self, turn: CodexTurn) -> str:
        from src.agents.codex.codex_warm import worker_fingerprint

        return worker_fingerprint(
            api_key=turn.api_key, account_home=turn.codex_account_home,
            sandbox=turn.sandbox, system_prompt=turn.system_prompt,
        )

    async def spawn_worker(self, turn: CodexTurn) -> Dict[str, Any]:
        """Cold bring-up: enter the SDK context (spawns the app-server + the
        bound MCP child), log in, and resume/start the SDK thread. Returns the
        parts a :class:`~src.agents.codex.codex_warm.WarmWorker` wraps."""
        openai_codex = self.check_available()
        self._prepare_paths(turn)
        config = self._sdk_config(openai_codex, turn)
        sdk_factory = self.sdk_factory or getattr(openai_codex, "AsyncCodex")
        cm = sdk_factory(config=config)
        codex = await cm.__aenter__()
        try:
            if turn.api_key:
                await codex.login_api_key(turn.api_key)
            # Under account auth, ask the account which model ids it actually
            # allows (once per worker; cached on the WarmWorker for every turn
            # it serves). Gates the picked model so it's honest, never 0-token.
            allowed_models = await self._fetch_allowed_models(codex, turn)
            thread_kwargs = self._thread_kwargs(openai_codex, turn, allowed_models)
            if turn.external_thread_id:
                try:
                    thread = await codex.thread_resume(turn.external_thread_id, **thread_kwargs)
                except Exception as e:
                    print(f"[CODEX] resume {turn.external_thread_id} failed ({e}); starting fresh", file=sys.stderr)
                    # The SDK's own conversational state for this thread is
                    # gone (e.g. its rollout lived on a now-dead Cloud Run
                    # instance) — replay our durable transcript into
                    # base_instructions so the model isn't starting from a
                    # blank slate despite the UI still showing full history.
                    replay = _format_history_replay(turn.history)
                    base_instructions = (
                        f"{replay}\n{turn.system_prompt or ''}".rstrip()
                        if replay else turn.system_prompt
                    )
                    thread = await codex.thread_start(
                        base_instructions=base_instructions, config=self._thread_config(), **thread_kwargs)
            else:
                thread = await codex.thread_start(
                    base_instructions=turn.system_prompt, config=self._thread_config(), **thread_kwargs)
            external_thread_id = str(getattr(thread, "id", "") or turn.external_thread_id or "")
            return {"cm": cm, "client": codex, "thread": thread,
                    "external_thread_id": external_thread_id,
                    "allowed_models": allowed_models}
        except BaseException:
            with suppress(Exception):
                await cm.__aexit__(None, None, None)
            raise

    def _thread_kwargs(self, openai_codex: Any, turn: CodexTurn,
                       allowed_models: Optional[frozenset] = None) -> Dict[str, Any]:
        effective_model = self._effective_model(turn, allowed_models)
        sandbox = self._sdk_sandbox(openai_codex, turn.sandbox)
        return {k: v for k, v in {
            "model": effective_model, "cwd": turn.workspace, "sandbox": sandbox,
            "approval_mode": self._sdk_approval_mode(openai_codex), "service_tier": turn.tier,
        }.items() if v is not None}

    def _turn_kwargs(self, openai_codex: Any, turn: CodexTurn,
                     allowed_models: Optional[frozenset] = None) -> Dict[str, Any]:
        """Current per-turn controls. Reasoning effort moved from an opaque
        config override to the typed SDK turn parameter in openai-codex 0.144."""
        kwargs = self._thread_kwargs(openai_codex, turn, allowed_models)
        effort = turn.reasoning_effort or os.environ.get("CODEX_MODEL_REASONING_EFFORT")
        effort_cls = getattr(openai_codex, "ReasoningEffort", None) if openai_codex else None
        if effort:
            kwargs["effort"] = getattr(effort_cls, effort, effort) if effort_cls else effort
        return kwargs

    @staticmethod
    def _turn_input(openai_codex: Any, turn: CodexTurn) -> Any:
        if not turn.images:
            return turn.message
        if openai_codex is None:
            return [{"type": "text", "text": turn.message}, *(
                {"type": "image", "url": url} for url in turn.images
            )]
        text_cls = getattr(openai_codex, "TextInput")
        image_cls = getattr(openai_codex, "ImageInput")
        return [text_cls(turn.message), *(image_cls(url) for url in turn.images)]

    def _effective_model(self, turn: CodexTurn,
                         allowed_models: Optional[frozenset]) -> Optional[str]:
        """Which picked model id to actually pass to the SDK for this turn.

        - BYOK key auth: pass the picked id verbatim (the key's account owns
          model validity; there is nothing to gate it against here).
        - Account auth: pass the picked id ONLY when the account's own
          ``model/list`` reports it as a valid, non-hidden id; otherwise omit
          it and let Codex fall back to the account default. Omitting is the
          safe path — an unknown name silently returns 0 tokens, so a picker
          that surfaces an id this account rejects must degrade to the default,
          never break the turn (invariant 4). ``allowed_models`` is None when
          the list couldn't be fetched, which also omits (honest degradation).
        """
        if turn.api_key:
            return turn.model_name
        if turn.model_name and allowed_models and turn.model_name in allowed_models:
            return turn.model_name
        return None

    async def _fetch_allowed_models(self, codex: Any, turn: CodexTurn) -> Optional[frozenset]:
        """Under ACCOUNT auth only, query the SDK's ``model/list`` for the
        non-hidden ids this account/plan allows (used by _effective_model to
        gate the picked model). Returns None for BYOK (no gating needed) and on
        ANY error or empty result, so the caller omits the model rather than
        risk the 0-token trap. Called once per worker at spawn; the result is
        cached on the WarmWorker and reused for every turn that worker serves."""
        if turn.api_key:
            return None
        models_fn = getattr(codex, "models", None)
        if not callable(models_fn):
            return None
        try:
            result = await models_fn()
        except Exception as exc:  # noqa: BLE001 - any SDK/transport error → omit safely
            print(f"[CODEX] model/list failed ({exc}); omitting picked model under account auth",
                  file=sys.stderr)
            return None
        # The SDK may return a bare list, or an object/dict wrapping one.
        items = result
        for attr in ("models", "data"):
            wrapped = getattr(result, attr, None)
            if wrapped is None and isinstance(result, dict):
                wrapped = result.get(attr)
            if wrapped is not None:
                items = wrapped
                break
        ids: set[str] = set()
        for m in (items or []):
            if isinstance(m, dict):
                if m.get("hidden"):
                    continue
                mid = m.get("id") or m.get("model")
            else:
                if getattr(m, "hidden", False):
                    continue
                mid = getattr(m, "id", None) or getattr(m, "model", None)
            if mid:
                ids.add(str(mid))
        return frozenset(ids) or None

    async def stream_turn(self, turn: CodexTurn) -> AsyncIterator[CodexEvent]:
        if False:  # pragma: no cover - keeps this an async generator
            yield CodexEvent(type="done")
        # [CODEX-TIMING] setup: SDK/thread bring-up before the turn is even
        # issued (login, thread_start/resume) — a separate bucket from the
        # per-tool-call timing codex_runtime.py logs around the event loop.
        # With warm-keep a pool hit skips the bring-up entirely (warm=hit).
        setup_start = time.monotonic()
        openai_codex = self.check_available()
        self._prepare_paths(turn)
        pool = self.warm_pool
        worker = None
        try:
            # Acquire a worker and hold its turn lock for the whole turn. If a
            # concurrent same-thread turn RETIRED the worker while we were
            # queued on the lock (F-TTFT-2), the worker is closed under us —
            # release it and re-acquire a fresh one (bounded; the pool respawns
            # since the retired entry is already popped).
            warm = "off"
            for _attempt in range(2):
                if pool is not None:
                    key = self._worker_key(turn)
                    prior_state = pool.state_for(key)
                    worker = await pool.acquire(
                        key, self._worker_fingerprint(turn),
                        lambda: self.spawn_worker(turn),
                        expected_external=turn.external_thread_id,
                    )
                    warm = {"ready": "hit", "starting": "join"}.get(prior_state, "miss")
                else:
                    from src.agents.codex.codex_warm import WarmWorker
                    import asyncio as _asyncio

                    parts = await self.spawn_worker(turn)
                    worker = WarmWorker(
                        key=self._worker_key(turn), fingerprint="", loop=_asyncio.get_running_loop(),
                        turn_lock=_asyncio.Lock(), **parts,
                    )
                    warm = "off"
                await worker.turn_lock.acquire()
                if not worker.closed:
                    break
                # Retired while we waited on the lock — drop and try once more.
                worker.turn_lock.release()
                worker = None
            else:
                raise CodexTurnError(
                    "Codex worker was retired by a concurrent turn; please retry")

            try:
                print(
                    f"[CODEX-TIMING] thread={turn.thread_id} event=sdk_thread_ready "
                    f"elapsed_setup={time.monotonic() - setup_start:.2f}s warm={warm}",
                    file=sys.stderr,
                )
                yield CodexEvent(type="start", external_thread_id=worker.external_thread_id)

                turn_kwargs = self._turn_kwargs(openai_codex, turn, worker.allowed_models)
                turn_issue_start = time.monotonic()
                turn_handle = await worker.thread.turn(
                    self._turn_input(openai_codex, turn), **turn_kwargs)
                print(
                    f"[CODEX-TIMING] thread={turn.thread_id} event=sdk_turn_issued "
                    f"elapsed={time.monotonic() - turn_issue_start:.2f}s",
                    file=sys.stderr,
                )
                async for event in self._stream_sdk_events(turn_handle):
                    yield event
            finally:
                worker.turn_lock.release()
        except (CodexUnavailable, CodexTurnError):
            await self._retire(pool, turn, worker)
            raise
        except BaseException as exc:  # noqa: BLE001 - incl. cancellation (user stop)
            # Any abnormal end retires the worker: the SDK stream state after a
            # crash/cancel is unknown, and an honest cold start beats reusing a
            # worker in doubt.
            await self._retire(pool, turn, worker)
            if isinstance(exc, (GeneratorExit, KeyboardInterrupt, SystemExit)):
                raise
            import asyncio as _asyncio
            if isinstance(exc, _asyncio.CancelledError):
                raise
            raise CodexTurnError(f"Codex turn failed: {exc}") from exc
        else:
            if pool is None and worker is not None:
                await worker.close()
            # Pool-managed workers stay warm for the next turn.
        finally:
            self._sync_auth_back(turn)

    async def _retire(self, pool, turn: CodexTurn, worker) -> None:
        if worker is None:
            return
        with suppress(Exception):
            if pool is not None:
                await pool.discard(self._worker_key(turn), worker)
            else:
                await worker.close()

    # -- path + config setup --
    def _prepare_paths(self, turn: CodexTurn) -> None:
        user = _safe_component(turn.user_id, "anonymous")
        session = _safe_component(turn.session_id, "session")
        thread = _safe_component(turn.thread_id, "thread")
        self._codex_home = Path(self.state_dir) / "users" / user / "sessions" / session / "threads" / thread
        _mkdir_private(self._codex_home)
        self._codex_sqlite_home = Path(self.local_sqlite_dir) / "users" / user / "sessions" / session / "threads" / thread
        _mkdir_private(self._codex_sqlite_home)
        self._workspace_base = _session_base(turn.workspace, turn.session_id)
        # Config is passed to the SDK via CodexConfig(config_overrides=…), not a
        # hand-written config.toml (see _config_overrides).
        if turn.codex_account_home:
            self._sync_auth_file(Path(turn.codex_account_home), self._codex_home)

    def _config_overrides(self, turn: CodexTurn) -> tuple[str, ...]:
        """Codex config as SDK ``config_overrides`` (each becomes ``--config
        key=value``; the value is parsed as TOML). Replaces the hand-written
        config.toml. sandbox/model/approval_mode/service_tier/base_instructions
        are passed as thread_start PARAMS instead (single source of truth).

        - MCP: register the SiliconCrew server (bound to this session) as the
          agent's tool source. Codex has no first-class SDK MCP-register call, so
          config is the standard path — expressed here as overrides.
        - Tool policy: Codex's OWN built-in editing/exec tools off
          (apply_patch_tool/shell_tool/web_search/view_image — these are Codex
          config keys, not SiliconCrew tools),
          approval_policy=never (see the class docstring for why native exec is
          effectively blocked in this container).
        - Env: mcp_server.py is OUR OWN trusted server code, so it needs
          get_settings() to resolve identically to the parent (hosted flag,
          persistence/workspace backends, etc.) — without that it silently
          falls back to self-host defaults (sqlite), owns_session() on the
          real (Postgres-backed) session fails, and the server dies before
          answering the MCP initialize handshake (a generic "connection
          closed" error with no server-side trace). BUT this env transits
          through the Codex CLI's own config/argv to reach it — an
          untrusted-ish hop, unlike a same-process call — so only the
          specific settings keys mcp_server.py actually needs are forwarded
          (_SETTINGS_PASSTHROUGH below), never the LLM provider keys or other
          secrets no MCP tool touches (mirrors _sdk_config's scrub, which
          exists for exactly that reason: keep the server's keys off the
          Codex surface).
        """
        python_exe = os.environ.get("CODEX_MCP_PYTHON", sys.executable)
        mcp_server = os.environ.get("CODEX_MCP_SERVER", os.path.join(self.repo_root, "mcp_server.py"))
        args = [mcp_server, "--transport", "stdio", "--codex-tools", "--bound-session", turn.session_id]
        env = {k: os.environ[k] for k in _SETTINGS_PASSTHROUGH if k in os.environ}
        env.update({"RTL_WORKSPACE": self._workspace_base, "RTL_DATA_DIR": self.mcp_data_dir, "PYTHONUNBUFFERED": "1"})
        # 4B (hosted-latency plan): the parent process persists the workspace
        # once per turn in the background (api.py's extension-turn sync), so the
        # bound MCP subprocess must not block each mutating tool result on a
        # full-workspace upload of the SAME shared scratch dir.
        env["SILICONCREW_MCP_DEFER_WORKSPACE_SYNC"] = "1"
        # Report-note attribution: this child serves the agent's turns. The
        # model is NOT passed: a warm child outlives a thread's model change,
        # and a stale model name would be a confident wrong attribution.
        env["SILICONCREW_MCP_ACTOR"] = "agent"
        # 4C: the parent app already provisioned the metadata schema at boot —
        # the per-turn subprocess must not pay the DDL round-trips again on a
        # fresh Cloud SQL connection before it can answer the MCP handshake.
        env["SILICONCREW_SCHEMA_READY"] = "1"
        token = turn.mcp_token or os.environ.get("CODEX_MCP_BEARER_TOKEN") or os.environ.get("SILICONCREW_MCP_TOKEN")
        if token:
            env["SILICONCREW_MCP_TOKEN"] = token
        # The tools a session-bound server refuses, read off the tools' own
        # policy (``disabled_when_bound``) rather than typed here a second
        # time: this list and mcp_server's refusal must name the same tools,
        # and a hand-kept copy is how they stop doing that. Client-side
        # disabling keeps Codex from even offering them; the server refuses
        # them anyway.
        from src.api.tool_catalog import DISABLED_WHEN_BOUND
        disabled = sorted(DISABLED_WHEN_BOUND)

        # json.dumps yields TOML-valid literals for strings / arrays-of-strings.
        ov = [
            'cli_auth_credentials_store="file"',
            'approval_policy="never"',
            "apply_patch_tool=false",  # Codex's built-in patcher, not ours
            "shell_tool=false",
            "tools.web_search=false",
            "tools.view_image=false",
            "features.enable_mcp_apps=true",
            f"mcp_servers.siliconcrew.command={json.dumps(python_exe)}",
            f"mcp_servers.siliconcrew.args={json.dumps(args)}",
            f"mcp_servers.siliconcrew.cwd={json.dumps(self.repo_root)}",
            "mcp_servers.siliconcrew.enabled=true",
            "mcp_servers.siliconcrew.required=true",
            "mcp_servers.siliconcrew.startup_timeout_sec=20",
            "mcp_servers.siliconcrew.tool_timeout_sec=300",
            f"mcp_servers.siliconcrew.disabled_tools={json.dumps(disabled)}",
            'mcp_servers.siliconcrew.default_tools_approval_mode="approve"',
        ]
        ov += [f"mcp_servers.siliconcrew.env.{k}={json.dumps(v)}" for k, v in sorted(env.items())]
        return tuple(ov)

    def _sync_auth_back(self, turn: CodexTurn) -> None:
        """After an account-auth turn, copy the (possibly refreshed/rotated)
        auth.json from the per-turn CODEX_HOME back to the shared account home, so
        a rotated token isn't lost with the ephemeral per-turn dir. Best-effort;
        never breaks the turn. No-op for BYOK / no account."""
        if turn.api_key or not turn.codex_account_home or self._codex_home is None:
            return
        with suppress(OSError, NotImplementedError):
            src = Path(self._codex_home) / "auth.json"
            if not (src.exists() and src.stat().st_size > 0):
                return
            dest_home = Path(turn.codex_account_home)
            _mkdir_private(dest_home)
            dest = dest_home / "auth.json"
            shutil.copyfile(src, dest)
            with suppress(OSError, NotImplementedError):
                dest.chmod(0o600)

    def _sync_auth_file(self, source_home: Path, dest_home: Path) -> None:
        source = source_home / "auth.json"
        if not source.exists() or source.stat().st_size <= 0:
            return
        _mkdir_private(dest_home)
        dest = dest_home / "auth.json"
        shutil.copyfile(source, dest)
        with suppress(OSError, NotImplementedError):
            dest.chmod(0o600)

    def _sdk_config(self, openai_codex: Any, turn: CodexTurn) -> Any:
        # env-key scrubbing: the external agent must never see the server's other keys.
        env = {
            "CODEX_HOME": str(self._codex_home), "CODEX_SQLITE_HOME": str(self._codex_sqlite_home),
            "RTL_WORKSPACE": self._workspace_base, "RTL_DATA_DIR": self.mcp_data_dir,
            "ANTHROPIC_API_KEY": "", "GOOGLE_API_KEY": "", "XAI_API_KEY": "", "OPENAI_API_KEY": "",
        }
        if turn.api_key:
            env["OPENAI_API_KEY"] = turn.api_key
        if os.environ.get("CODEX_ACCESS_TOKEN"):
            env["CODEX_ACCESS_TOKEN"] = os.environ["CODEX_ACCESS_TOKEN"]
        if openai_codex is None:  # injected fake SDK
            return {"cwd": turn.workspace, "env": env, "config_overrides": self._config_overrides(turn)}
        return getattr(openai_codex, "CodexConfig")(
            cwd=turn.workspace, env=env,
            config_overrides=self._config_overrides(turn),
            client_name="siliconcrew_workbench", client_title="SiliconCrew Workbench",
        )

    def _thread_config(self) -> Optional[dict[str, Any]]:
        # Retained as a compatibility seam for existing tests/fakes. Modern SDK
        # versions accept reasoning effort directly on each turn.
        return None

    def _sdk_sandbox(self, openai_codex: Any, sandbox: Optional[str]) -> Any:
        if openai_codex is None:
            return None
        sandbox_cls = getattr(openai_codex, "Sandbox", None)
        if sandbox_cls is None:
            return None
        name = (sandbox or os.environ.get("CODEX_SANDBOX") or "read-only").replace("-", "_")
        return getattr(sandbox_cls, name, None)

    def _sdk_approval_mode(self, openai_codex: Any) -> Any:
        # deny_all: deny any command that requests approval/escalation. Combined
        # with approval_policy=never and the container disallowing unprivileged
        # user namespaces (bwrap can't start), Codex's exec is left with no way
        # to run — verified: shell commands fail with a bwrap namespace error and
        # cannot escalate. MCP tools are pre-approved (default_tools_approval_mode
        # ="approve") and unaffected.
        if openai_codex is None:
            return None
        approval_cls = getattr(openai_codex, "ApprovalMode", None)
        if approval_cls is None:
            return None
        return getattr(approval_cls, "deny_all", None) or getattr(approval_cls, "auto_review", None)

    async def _stream_sdk_events(self, turn_handle: Any) -> AsyncIterator[CodexEvent]:
        completed_texts: list[str] = []
        emitted_text_delta = False
        latest_usage = CodexUsage()

        async for event in turn_handle.stream():
            method = str(getattr(event, "method", "") or "")
            payload = _event_payload(event)

            if "error" in method:
                error_msg = ""
                if hasattr(payload, "error") and hasattr(payload.error, "message"):
                    error_msg = payload.error.message
                elif hasattr(payload, "message"):
                    error_msg = payload.message
                if error_msg:
                    raise CodexTurnError(f"Codex turn failed: {error_msg}")

            if method == "item/agentMessage/delta":
                delta = _stringify_content(getattr(payload, "delta", ""))
                if delta:
                    emitted_text_delta = True
                    yield CodexEvent(type="text", content=delta)
                continue

            if method == "thread/tokenUsage/updated":
                latest_usage = _usage_from_payload(payload)
                yield CodexEvent(type="usage", usage=latest_usage)
                continue

            # Reasoning ("thinking") stream — surface it instead of dropping it.
            if method.startswith("item/reasoning/"):
                delta = _stringify_content(getattr(payload, "delta", "") or getattr(payload, "text", ""))
                if delta:
                    yield CodexEvent(type="reasoning", content=delta)
                continue

            # Plan / todo updates. Only the full snapshot (turn/plan/updated)
            # carries the plan list; item/plan/delta has just a text delta and no
            # .plan, so we don't route it here (the snapshot is sufficient).
            if method == "turn/plan/updated":
                body = _format_plan(payload)
                if body:
                    yield CodexEvent(type="plan", content=body)
                continue

            if method == "turn/diff/updated":
                diff = _stringify_content(getattr(payload, "diff", ""))
                if diff:
                    yield CodexEvent(type="diff", content=diff)
                continue

            if method == "thread/compacted":
                yield CodexEvent(type="compaction", content="Conversation context compacted")
                continue

            if method == "model/rerouted":
                yield CodexEvent(
                    type="model_rerouted",
                    metadata={
                        "from_model": str(getattr(payload, "from_model", "") or ""),
                        "to_model": str(getattr(payload, "to_model", "") or ""),
                        "reason": _enum_value(_root(getattr(payload, "reason", ""))),
                    },
                )
                continue

            # SDK deprecation / config-warning notices — log so we hear about
            # config-key deprecations at runtime (free future-proofing).
            if "deprecat" in method.lower() or "configwarning" in method.replace("_", "").lower():
                summary = _stringify_content(getattr(payload, "summary", "") or getattr(payload, "message", ""))
                details = _stringify_content(getattr(payload, "details", ""))
                if summary or details:
                    print(f"[CODEX][sdk-notice] {method}: {summary} {details}".strip(), file=sys.stderr)
                continue

            if method == "item/started":
                item = _item_from_payload(payload)
                tool = _tool_from_item(item)
                if tool and tool.get("id"):
                    yield CodexEvent(type="tool_call", tool=tool, tool_call_id=tool["id"])
                continue

            if method == "item/completed":
                item = _item_from_payload(payload)
                if _enum_value(getattr(item, "type", "")) == "agentMessage":
                    text = _stringify_content(getattr(item, "text", ""))
                    if text:
                        completed_texts.append(text)
                    continue
                result = _tool_result_from_item(item)
                if result and result.get("tool_call_id"):
                    yield CodexEvent(
                        type="tool_result", tool_call_id=result["tool_call_id"],
                        status=result["status"], content=result["content"])
                continue

            if method == "turn/completed":
                if not emitted_text_delta and completed_texts:
                    yield CodexEvent(type="text", content=completed_texts[-1])
                yield CodexEvent(type="done", usage=latest_usage)
                continue
