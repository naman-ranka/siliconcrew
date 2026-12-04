"""
SiliconCrew Architect - FastAPI Backend

Production-grade API server for the RTL Design Agent.
Provides REST endpoints and WebSocket streaming for the Next.js frontend.
"""

import os
import sys
import time
import json
import uuid
import asyncio
from datetime import datetime
from typing import Optional, List, Dict, Any, Union, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
import yaml

from dotenv import load_dotenv
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, ToolMessage
# The checkpointer (sqlite self-host / pooled Postgres hosted) is engine-selected
# in src/platform_engines/checkpointer.py; api.py imports open_checkpointer below.

from src.agents.architect import (
    MODEL_NODE,
    TOOLS_NODE,
    create_architect_agent,
    load_system_prompt,
)
from src.agents import runtime_registry
from src.model_catalog import (
    CODEX_DEFAULT_MODEL,
    DEFAULT_MODEL,
    PRICING,
    codex_catalog_entries,
    normalize_model_name,
    model_catalog_entries,
)
from src.utils.session_manager import SessionManager
from src.utils.session_context import SessionContext, set_current_session, session_scope
from src.utils.paths import is_within
from src.utils.attached import AttachedFolderMissing, data_dir
from src.platform_engines.workspace_provider import get_workspace_provider
from src.platform_engines.workspace_flusher import get_workspace_flusher
from src.platform_engines.identity import Action, AuthError, Identity
from src.platform_engines.provenance import (
    reset_agent_provenance,
    resolve_agent_provenance,
    set_agent_provenance,
)
from src.platform_engines import auth as auth_engine
from src.platform_engines.llm_keys import (
    build_key_vault,
    build_llm_key_provider,
    HostedTierExhausted,
    VALID_PROVIDERS,
)
from src.platform_engines.settings import get_settings
from src.utils.attempt_logger import log_tool_call, log_tool_result
from src.tools.design_report import save_design_report
from src.tools.synthesis_manager import get_run_dir, list_synthesis_runs
from src.tools import manifest as manifest_mod
from src.api.actions import build_actions_router
from src.api import workspace_fs
from src.utils import skills as skills_mod
from src.utils import templates as templates_mod
from src.platform_engines import template_source as template_source_mod

# Load environment
load_dotenv()

# =============================================================================
# CONFIGURATION
# =============================================================================

BASE_DIR = os.path.dirname(__file__)
WORKSPACE_DIR = os.environ.get("RTL_WORKSPACE") or os.path.join(BASE_DIR, "workspace")
_DATA_DIR = data_dir()
os.makedirs(_DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(_DATA_DIR, "state.db")

# Initialize Session Manager
session_manager = SessionManager(base_dir=WORKSPACE_DIR, db_path=DB_PATH)

# BYOK vault (envelope-encrypted user API keys). None when BYOK isn't configured
# (no KMS / master key) — the /api/keys endpoints then return 503.
_KEY_VAULT = build_key_vault(get_settings(), db_path=os.path.join(_DATA_DIR, "byok.db"))

# The single LLM-key resolution point: env keys (self-host) or BYOK + capped
# hosted Gemini (hosted). The chat path asks this for a request-scoped key per
# turn so the agent uses the RIGHT key (the user's, the container env, or the
# capped hosted tier) instead of always reading process env.
_LLM_KEY_PROVIDER = build_llm_key_provider(get_settings(), _KEY_VAULT)

# --- Codex runtime extension (optional, flag-gated, removable) --------------
# The ONE sanctioned point where shared code names the Codex package. Guarded by
# the CODEX_ENABLED flag AND a try/except import: with the flag off (or the
# src/agents/codex package deleted) the app is exactly the native-only workbench.
# Nothing else in the shared path imports codex.
_CODEX_AUTH_MANAGER = None
_CODEX_STORE = None
if get_settings().codex_enabled:
    try:
        from src.agents.codex.codex_auth import CodexAccountAuthManager, VaultCodexCredentialStore
        from src.agents.codex.register import register_codex_runtime

        # Durable per-user credential store (hosted): reuse the encrypted,
        # tenant-keyed BYOK vault so the ChatGPT login survives redeploy/scale.
        # None in self-host (no vault) → the local auth_home file is the durable
        # copy, i.e. today's behavior.
        _codex_creds = VaultCodexCredentialStore(_KEY_VAULT) if _KEY_VAULT is not None else None
        _CODEX_AUTH_MANAGER = CodexAccountAuthManager(_DATA_DIR, credential_store=_codex_creds)

        def _codex_account_home_for(uid):
            # Normalize to match the /api/codex/auth endpoints, which store the
            # login under (uid or "anonymous"). In self-host uid is None, so
            # without this the turn would look up None, miss the "anonymous"
            # login, and wrongly fall back to a BYOK key.
            uid = uid or "anonymous"
            # DEFAULT path: the per-user ChatGPT login the user completed via the
            # in-app device-auth flow (/api/codex/auth). This is the only account
            # source out of the box — no credential copying.
            if _CODEX_AUTH_MANAGER and _CODEX_AUTH_MANAGER.is_connected(uid):
                # Restore the durable credential to local disk (hosted) / use the
                # local file (self-host). ensure_local returns None if the
                # credential can't be staged — do NOT fall back to an empty home
                # (that would run an account turn with no auth.json); let it
                # resolve BYOK / fail cleanly instead.
                staged = _CODEX_AUTH_MANAGER.ensure_local(uid)
                if staged:
                    return staged
            # ADVANCED, OFF BY DEFAULT: point CODEX_ACCOUNT_HOME at a
            # pre-provisioned CODEX_HOME (e.g. a mounted service-account login for
            # headless/CI). Unset by default; never mounts a user's personal
            # ~/.codex — the device-auth flow above is the intended path.
            host = os.environ.get("CODEX_ACCOUNT_HOME")
            if host and os.path.exists(os.path.join(host, "auth.json")):
                return host
            return None

        _CODEX_STORE = register_codex_runtime(
            db_path=DB_PATH,
            session_manager=session_manager,
            llm_key_resolve=lambda uid, model: _LLM_KEY_PROVIDER.resolve(uid, model),
            account_home_for=_codex_account_home_for,
            system_prompt_loader=load_system_prompt,
            # Codex is an OpenAI runtime: a thread with no model pinned must
            # fall back to a Codex model, never the app-wide (Gemini) default —
            # that default would resolve a Gemini key and hand it to Codex.
            default_model=CODEX_DEFAULT_MODEL,
            normalize_model=normalize_model_name,
            enabled=True,
            persist_credential=lambda uid: _CODEX_AUTH_MANAGER.persist(uid),
        )
        print("[API] Codex runtime extension: ENABLED")
    except Exception as exc:  # noqa: BLE001 - codex wiring must never break startup
        print(f"[API] Codex runtime extension disabled (wiring failed): {exc}")
        _CODEX_AUTH_MANAGER = None
        _CODEX_STORE = None


# =============================================================================
# PYDANTIC MODELS
# =============================================================================

class ProjectCreate(BaseModel):
    name: str


class ProjectPatch(BaseModel):
    # Rename only. The project id/slug is immutable (sessions reference it).
    name: str


class ProjectResponse(BaseModel):
    id: str
    name: str
    created_at: Optional[str] = None


class SessionCreate(BaseModel):
    name: str
    model: str = DEFAULT_MODEL
    project_id: Optional[str] = None


class SessionPatch(BaseModel):
    # Both fields optional; a PATCH must provide at least one (else 400).
    # ``name`` is a DISPLAY-ONLY rename: the session id and its workspace
    # directory never change (files/runs/threads all stay keyed by session_id).
    name: Optional[str] = None
    # project_id: None = remove from project. Only applied when the field is
    # actually present in the payload (model_fields_set), so a pure rename
    # never clears the project assignment.
    project_id: Optional[str] = None


class SessionResponse(BaseModel):
    id: str
    name: Optional[str] = None
    model_name: Optional[str] = None
    project_id: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    total_tokens: int = 0
    total_cost: float = 0.0
    # Honest COUNT of chat_threads rows for this session. A fresh session shows
    # 0 until its default "Chat 1" row is created (first thread list / connect);
    # the UI treats 0 as "no chats yet". Never triggers workspace hydration.
    thread_count: int = 0
    # Provenance for a session forked from a template bundle (Wave 11):
    # {id, name, forked_at}. Resolved store-first (the durable session-row copy,
    # the only source reachable on hosted list endpoints) then the workspace
    # ``.source_template.json`` file. None for a normal session.
    source_template: Optional[Dict[str, Any]] = None
    # Self-host attach: the existing folder this session's workspace IS
    # (absolute). None for a normal session, and always on hosted. Deleting a
    # session with one only detaches it; the folder is never touched.
    attached_root: Optional[str] = None


def _source_template(
    meta: Optional[Dict[str, Any]],
    workspace_path: "Union[str, Callable[[], str]]",
) -> Optional[Dict[str, Any]]:
    """Resolve a fork's provenance for the "forked from" chip (D8).

    The metadata-store row first — its durable copy is the ONLY source reachable
    from a list endpoint on hosted (no workspace hydration there) — then the
    workspace ``.source_template.json`` file, which covers pre-existing self-host
    forks that predate the store column. A null/malformed stored value falls
    through to the file. Read-only: never hydrates or mutates a workspace.

    ``workspace_path`` may be a callable resolved LAZILY: the list endpoint pays
    the per-session workspace lookup + disk stat only for the rare legacy row
    whose stored ``source_template`` is empty, not once per session.
    """
    raw = (meta or {}).get("source_template")
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except (TypeError, ValueError):
            pass
    ws = workspace_path() if callable(workspace_path) else workspace_path
    return templates_mod.read_provenance(ws)


class MessageResponse(BaseModel):
    role: str
    content: str
    tool_calls: Optional[List[Dict[str, Any]]] = None
    tool_results: Optional[List[Dict[str, Any]]] = None
    blocks: Optional[List[Dict[str, Any]]] = None


class ThreadCreate(BaseModel):
    title: Optional[str] = None
    model: Optional[str] = None
    runtime: Optional[str] = None  # 'langchain' (default) | 'codex'


class ThreadPatch(BaseModel):
    title: Optional[str] = None
    model: Optional[str] = None
    reasoning_effort: Optional[str] = None


class MCPConnectComplete(BaseModel):
    external_auth_id: str


class ThreadResponse(BaseModel):
    id: str
    session_id: str
    title: Optional[str] = None
    model: Optional[str] = None
    runtime: Optional[str] = None
    reasoning_effort: Optional[str] = None
    created_at: Optional[str] = None
    last_active: Optional[str] = None


def _thread_to_response(t: dict) -> "ThreadResponse":
    return ThreadResponse(
        id=t["id"],
        session_id=t.get("session_id"),
        title=t.get("title"),
        model=t.get("model"),
        runtime=t.get("runtime"),
        reasoning_effort=t.get("reasoning_effort"),
        created_at=str(t["created_at"]) if t.get("created_at") else None,
        last_active=str(t["last_active"]) if t.get("last_active") else None,
    )


class FileInfo(BaseModel):
    name: str
    path: str
    type: str
    size: int
    modified: str
    # Manifest role. Generated from the FileRole Literal (src/tools/manifest.py)
    # so this description can't drift from the roles that actually exist; typed
    # as a plain str so a client never fails on a role it doesn't know yet.
    role: Optional[str] = Field(default=None, description=f"manifest role: {'|'.join(manifest_mod.ROLES)}")


class SpecResponse(BaseModel):
    filename: str
    content: str
    parsed: Optional[Dict[str, Any]] = None


class CodeFile(BaseModel):
    filename: str
    content: str
    language: str = "verilog"


class SynthesisRunResponse(BaseModel):
    run_id: str
    status: str
    updated_at: Optional[str] = None
    created_at: Optional[str] = None
    finished_at: Optional[str] = None
    top_module: Optional[str] = None
    platform: Optional[str] = None
    elapsed_sec: Optional[float] = None
    summary_metrics: Optional[Dict[str, Any]] = None
    auto_checks: Optional[Dict[str, Any]] = None
    current_stage: Optional[str] = None
    check_notes: Optional[str] = None
    report_available: bool = False
    report_filename: Optional[str] = None


class ReportResponse(BaseModel):
    filename: str
    content: str
    run_id: Optional[str] = None


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================

def get_clean_content(msg) -> str:
    """Extract clean text content from a message."""
    content = msg.content
    if isinstance(content, list):
        text_blocks = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    text_blocks.append(block.get("text", ""))
            elif isinstance(block, str):
                text_blocks.append(block)
        return "\n".join(text_blocks)
    return str(content) if content else ""


def calculate_cost(input_tokens: int, output_tokens: int, model_name: str) -> float:
    """Calculate cost based on token usage."""
    canonical_model = normalize_model_name(model_name)
    rates = PRICING.get(canonical_model, PRICING[DEFAULT_MODEL])
    return (input_tokens / 1_000_000 * rates["input"]) + (output_tokens / 1_000_000 * rates["output"])


def format_tool_call_for_api(tool_call: dict) -> dict:
    """Format a tool call for API response."""
    return {
        "id": tool_call.get("id", ""),
        "name": tool_call.get("name", "unknown"),
        "args": tool_call.get("args", {})
    }


def format_tool_result_for_api(content: str) -> dict:
    """Format a tool result for API response."""
    status = "success"

    # Prefer structured tool statuses when the tool returned JSON.
    try:
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            parsed_status = parsed.get("status")
            parsed_success = parsed.get("success")
            if isinstance(parsed_status, str) and parsed_status.strip():
                status = parsed_status.strip()
            elif isinstance(parsed_success, bool):
                status = "success" if parsed_success else "error"
    except Exception:
        if "Error" in content or "FAILED" in content or "Fail" in content:
            status = "error"
        elif "Success" in content or "PASSED" in content or "Pass" in content:
            status = "success"

    return {
        "status": status,
        "content": content[:5000] if len(content) > 5000 else content
    }


def classify_result_status(result: dict) -> str:
    """Activity-event status ("success"/"error") for a formatted tool result.

    The event answers "did the tool CALL complete", not "did the design pass" —
    domain verdicts (`test_passed`, `queued`) live in the payload and must not
    render as errors. So only statuses that name a failure are errors; anything
    else, including a status this code has never seen, is a success.
    """
    status = str(result.get("status", "")).strip().lower()
    if "fail" in status or "error" in status:
        return "error"
    if status in {"timeout", "cancelled", "rejected", "denied"}:
        return "error"
    return "success"


def resolve_report_path(workspace: str, run_id: Optional[str] = None) -> tuple[Optional[str], Optional[str]]:
    if run_id:
        run_dir = get_run_dir(workspace, run_id)
        if run_dir:
            report_path = os.path.join(run_dir, "design_report.md")
            if os.path.exists(report_path):
                return report_path, run_id
            return None, run_id
        return None, None

    latest_run_dir = get_run_dir(workspace, None)
    if latest_run_dir:
        report_path = os.path.join(latest_run_dir, "design_report.md")
        if os.path.exists(report_path):
            return report_path, os.path.basename(latest_run_dir)

    report_files = sorted(
        [f for f in os.listdir(workspace) if f.endswith("_report.md")],
        key=lambda x: os.path.getmtime(os.path.join(workspace, x)),
        reverse=True
    )
    if report_files:
        return os.path.join(workspace, report_files[0]), None

    return None, None


# Engine-selected checkpointer (Wave 10): SQLite per-call on self-host, a
# shared app-scoped pooled AsyncPostgresSaver on hosted so conversation content
# survives restart/redeploy/scale and is shared across instances. The seam is
# unchanged for callers — `create_architect_agent(checkpointer=…)` and the
# thread-history reads stay engine-agnostic.
from src.platform_engines.checkpointer import open_checkpointer  # noqa: E402,F401


# =============================================================================
# LIFESPAN
# =============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events."""
    # Startup
    print(f"[API] Starting SiliconCrew API server")
    print(f"[API] Workspace: {WORKSPACE_DIR}")
    print(f"[API] Database: {DB_PATH}")

    if not os.path.exists(WORKSPACE_DIR):
        os.makedirs(WORKSPACE_DIR)

    # Single wiring point: select + bind cloud engines (quota store, per-user
    # job queue, ORFS runner, BYOK vault) from settings. No-op in self-host.
    from src.platform_engines.settings import apply_platform_wiring
    apply_platform_wiring()

    # Mount and run MCP server if in hosted mode
    from src.platform_engines.settings import get_settings
    settings = get_settings()

    # Durable checkpointer: build the shared Postgres pool + saver (hosted).
    # Fail-fast — a checkpointer that can't init must abort startup rather than
    # silently run on ephemeral SQLite in production (the data-loss bug). No-op
    # in self-host (stays SQLite per-call).
    from src.platform_engines.checkpointer import init_checkpointer, close_checkpointer
    await init_checkpointer(settings)
    if settings.hosted:
        print("[API] Hosted mode: initializing remote MCP server integration")
        from mcp_server import RTLDesignMCPServer
        mcp_server = RTLDesignMCPServer(codex_tools=True)
        mcp_app, mcp_transport = mcp_server.get_http_app()

        # Store them on app.state
        app.state.mcp_server = mcp_server
        app.state.mcp_transport = mcp_transport

        # Enter the connection context
        mcp_conn_context = mcp_transport.connect()
        streams = await mcp_conn_context.__aenter__()

        # Start the MCP server processing task.
        # stateless=True MUST match get_http_app()'s session-less transport
        # (mcp_session_id=None): the default leaves the long-lived ServerSession
        # NotInitialized, so a client reusing its connection after a Cloud Run
        # revision swap (no re-handshake) hits the SDK's pre-init guard, which
        # its receive loop blanket-maps to -32602 "Invalid request parameters"
        # — the bad-argument lie of F9c, and the reason every deploy broke the
        # claude.ai connector until a manual reconnect (F15). See
        # tests/test_mcp_preinit_error_mapping.py for the mechanism.
        mcp_task = asyncio.create_task(
            mcp_server.server.run(
                streams[0],
                streams[1],
                mcp_server.server.create_initialization_options(),
                stateless=True,
            )
        )
        app.state.mcp_task = mcp_task
        app.state.mcp_conn_context = mcp_conn_context

    yield

    # Shutdown
    print("[API] Shutting down...")
    # Drain pending workspace flushes FIRST — this is the deploy-drain path.
    # Budget (Amendment A4): uvicorn cancels live turns at 3s
    # (--timeout-graceful-shutdown in entrypoint.sh); 3s + 4s drain leaves
    # ~3s of Cloud Run's ~10s grace for close_checkpointer + MCP teardown
    # below. Off the loop: flush_now blocks.
    try:
        _flush_results = await asyncio.to_thread(
            get_workspace_flusher().flush_all, 4.0
        )
        _unflushed = [sid for sid, ok in _flush_results.items() if not ok]
        if _unflushed:
            # Honest loss report — named sessions, never a silent drop.
            print(f"[ERROR] shutdown drain could not flush workspaces: {_unflushed}")
        elif _flush_results:
            print(f"[API] shutdown drain flushed {len(_flush_results)} workspace(s)")
    except Exception as exc:
        print(f"[ERROR] shutdown workspace drain failed: {exc}")
    await close_checkpointer()
    if hasattr(app.state, "mcp_task"):
        print("[API] Stopping remote MCP server...")
        app.state.mcp_task.cancel()
        from contextlib import suppress
        with suppress(asyncio.CancelledError):
            await app.state.mcp_task
        await app.state.mcp_conn_context.__aexit__(None, None, None)


# =============================================================================
# FASTAPI APP
# =============================================================================

app = FastAPI(
    title="SiliconCrew Architect API",
    description="API for the RTL Design Agent",
    version="1.0.0",
    lifespan=lifespan
)

@app.exception_handler(AttachedFolderMissing)
async def _attached_folder_missing(request, exc: AttachedFolderMissing):
    """An attached session whose folder is gone: a plain 409, never a 500 and
    never a silent fallback to the empty placeholder (self-host attach, L6)."""
    return JSONResponse(status_code=409, content={"detail": str(exc)})


# CORS for the Next.js frontend. The browser now talks to the backend directly
# (cross-origin), so the deployed frontend origin must be allowed. Local dev is
# always permitted; extra origins come from CORS_ALLOW_ORIGINS (comma-separated)
# and/or CORS_ALLOW_ORIGIN_REGEX. The regex lets Terraform allow the frontend
# Cloud Run service by name without referencing its URL (avoids a dependency
# cycle, since the URL isn't known until the service is created).
_cors_origins = ["http://localhost:3000", "http://127.0.0.1:3000"]
_cors_origins += [o.strip() for o in os.environ.get("CORS_ALLOW_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=os.environ.get("CORS_ALLOW_ORIGIN_REGEX") or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =============================================================================
# MCP REMOTE SERVICE MOUNTING (HOSTED ONLY)
# =============================================================================

from src.platform_engines.settings import get_settings
if get_settings().hosted:
    from starlette.applications import Starlette
    from starlette.routing import Mount
    from starlette.middleware import Middleware
    from starlette.middleware.cors import CORSMiddleware
    from src.platform_engines.mcp_auth import HostedMCPAuthMiddleware, PROTECTED_RESOURCE_PATH
    from starlette.responses import JSONResponse
    from fastapi import Request

    async def handle_mcp_asgi(scope, receive, send):
        parent_app_state = scope["app"].state.parent_app_state
        transport = parent_app_state.mcp_transport
        await transport.handle_request(scope, receive, send)

    mcp_subapp = Starlette(
        debug=False,
        routes=[
            # Starlette strips "/mcp" prefix, so the sub-app sees it as "/"
            Mount("/", app=handle_mcp_asgi)
        ],
        middleware=[
            Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]),
            Middleware(HostedMCPAuthMiddleware)
        ]
    )
    # Share parent state
    mcp_subapp.state.parent_app_state = app.state

    def mcp_resource_url_from_request(request: Request) -> str:
        scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
        host = request.headers.get("host", request.url.netloc)
        return f"{scheme}://{host}/mcp"

    def mcp_resource_url_from_scope(scope) -> str:
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        scheme = headers.get("x-forwarded-proto", scope.get("scheme", "http"))
        host = headers.get("host")
        if not host:
            server = scope.get("server") or ("localhost", 80)
            host = f"{server[0]}:{server[1]}"
        return f"{scheme}://{host}/mcp"

    def mcp_protected_resource_response(resource_url: str) -> JSONResponse:
        from src.platform_engines.mcp_auth import protected_resource_metadata
        return JSONResponse(protected_resource_metadata(resource_url=resource_url))

    class MCPNoSlashMiddleware:
        def __init__(self, app, mcp_app):
            self.app = app
            self.mcp_app = mcp_app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http" and scope.get("path") == f"/mcp{PROTECTED_RESOURCE_PATH}":
                response = mcp_protected_resource_response(mcp_resource_url_from_scope(scope))
                await response(scope, receive, send)
                return

            if scope["type"] == "http" and scope.get("path") == "/mcp":
                sub_scope = dict(scope)
                sub_scope["path"] = "/"
                root_path = scope.get("root_path", "").rstrip("/")
                sub_scope["root_path"] = f"{root_path}/mcp" if root_path else "/mcp"
                await self.mcp_app(sub_scope, receive, send)
                return

            await self.app(scope, receive, send)

    app.add_middleware(MCPNoSlashMiddleware, mcp_app=mcp_subapp)

    app.mount("/mcp", mcp_subapp)

    @app.get(PROTECTED_RESOURCE_PATH)
    async def get_mcp_protected_resource_metadata(request: Request):
        return mcp_protected_resource_response(mcp_resource_url_from_request(request))

    @app.get(f"{PROTECTED_RESOURCE_PATH}/mcp")
    async def get_mcp_scoped_protected_resource_metadata(request: Request):
        return mcp_protected_resource_response(mcp_resource_url_from_request(request))


# =============================================================================
# AUTH DEPENDENCIES
# =============================================================================

def get_identity(authorization: Optional[str] = Header(default=None)) -> Identity:
    """Resolve the caller's Identity from the Authorization header.

    Self-host: always the trusted local user. Hosted: verified OAuth user, or an
    anonymous trial when no token is present. A *present but invalid* token 401s.
    """
    try:
        return auth_engine.authenticate(auth_engine.parse_bearer(authorization))
    except AuthError as e:
        raise HTTPException(status_code=401, detail={"code": e.code, "message": e.message})


def require_signed_in(identity: Identity = Depends(get_identity)) -> Identity:
    """Dependency for save/synth/MCP endpoints — rejects the anonymous trial."""
    try:
        auth_engine.ensure_signed_in(identity)
    except AuthError as e:
        raise HTTPException(status_code=403, detail={"code": e.code, "message": e.message})
    return identity


def _auth_error_status(exc: AuthError) -> int:
    if exc.code in {"auth_unconfigured"}:
        return 503
    if exc.code in {"workos_complete_failed"}:
        return 502
    if exc.code in {"signin_required"}:
        return 403
    return 400


@app.post("/api/mcp/oauth/complete")
async def complete_mcp_oauth(
    payload: MCPConnectComplete,
    identity: Identity = Depends(require_signed_in),
):
    """Complete WorkOS Standalone Connect after SiliconCrew web sign-in.

    WorkOS redirects the browser to the SiliconCrew frontend Login URI with an
    ``external_auth_id``. The frontend signs the user in using the existing web
    AuthKit path, then calls this endpoint with its bearer token. We tell WorkOS
    which authenticated SiliconCrew user completed the login, and return the
    WorkOS redirect URI that continues the OAuth flow back to the AI client.
    """
    from src.platform_engines.mcp_auth import complete_workos_standalone_connect

    try:
        return await complete_workos_standalone_connect(
            payload.external_auth_id,
            identity,
        )
    except AuthError as exc:
        raise HTTPException(
            status_code=_auth_error_status(exc),
            detail={"code": exc.code, "message": exc.message},
        )


def _uid(identity: Identity) -> Optional[str]:
    """Tenant id to scope metadata by (None in self-host)."""
    return auth_engine.scoped_user_id(identity)


def _require_owned(session_id: str, identity: Identity) -> str:
    """404 unless the caller owns the session; returns the scoped user id."""
    uid = _uid(identity)
    if not session_manager.owns_session(session_id, uid):
        raise HTTPException(status_code=404, detail="Session not found")
    return uid


def verify_session_access(session_id: str, identity: Identity = Depends(get_identity)) -> Optional[str]:
    """Dependency for workspace/artifact reads: enforce tenant ownership (404).

    FastAPI binds ``session_id`` from the route's path param. Attach to any
    ``/api/workspace/{session_id}/...`` endpoint so a tenant can never read
    another tenant's files. Returns the scoped user id for optional use.
    """
    return _require_owned(session_id, identity)


def _resolve_workspace(session_id: str) -> str:
    """Resolve a session's workspace path through the active WorkspaceProvider.

    In hosted mode the provider materializes the session's object-storage tarball
    into local scratch and returns THAT path, so READS see files written on any
    instance — Cloud Run's local disk is ephemeral and per-instance, so a plain
    ``session_manager.get_workspace_path`` 404s on a cold/other instance even
    though the data is safe in object storage. Self-host returns the same
    ``workspace/<sid>`` dir, so behavior is unchanged. Mirrors the action router
    (``build_actions_router``) and the WebSocket agent path
    (``_ws_provider.workspace_for``). Resolved per-call so a
    ``set_workspace_provider()`` override (tests) is honored. Ownership is
    enforced separately by ``verify_session_access`` / ``_require_owned`` (the
    metadata store), so disk presence is no longer the access gate.
    """
    return get_workspace_provider().workspace_for(session_id)


# =============================================================================
# SESSION ENDPOINTS
# =============================================================================

@app.get("/api/sessions", response_model=List[SessionResponse])
async def list_sessions(identity: Identity = Depends(get_identity)):
    """List the caller's sessions (tenant-scoped in hosted mode)."""
    uid = _uid(identity)
    # ONE grouped SELECT for the whole list (full rows, owner-scoped) + ONE
    # grouped COUNT over chat_threads — NOT a per-session query each. The rows
    # already carry every field SessionResponse needs, so the loop below does
    # zero further DB round-trips (was an N+1: one get_session per session,
    # which on hosted Postgres opened a fresh Cloud SQL connection apiece).
    rows = session_manager.list_session_rows(user_id=uid)
    # Honest row count: a fresh session's default "Chat 1" row doesn't exist
    # until the first thread list/connect, so it reports 0 ("no chats yet").
    thread_counts = session_manager.count_threads_by_session(user_id=uid)
    result = []

    for meta in rows:
        session_id = meta["session_id"]
        result.append(SessionResponse(
            id=session_id,
            name=meta.get("session_name"),
            model_name=meta.get("model_name"),
            project_id=meta.get("project_id"),
            created_at=str(meta.get("created_at")) if meta.get("created_at") is not None else None,
            updated_at=str(meta.get("updated_at")) if meta.get("updated_at") else None,
            total_tokens=meta.get("total_tokens", 0) or 0,
            total_cost=meta.get("total_cost", 0.0) or 0.0,
            thread_count=thread_counts.get(session_id, 0),
            # Store-first provenance (durable row copy; file fallback) so the
            # "forked from" chip survives a reload on hosted too — no workspace
            # hydration, no row materialization. The workspace lookup + disk
            # stat is resolved LAZILY: paid only for a legacy row whose stored
            # source_template is empty, never once per session.
            source_template=_source_template(
                meta, lambda sid=session_id, row=meta: session_manager.workspace_path_for_row(sid, row)
            ),
            attached_root=meta.get("attached_root") or None,
        ))

    return result


@app.post("/api/sessions", response_model=SessionResponse)
async def create_session(data: SessionCreate, identity: Identity = Depends(require_signed_in)):
    """Create (save) a new session. Requires sign-in (anonymous → use /trial-session)."""
    uid = _uid(identity)
    try:
        model_name = normalize_model_name(data.model)
        session_id = session_manager.create_session(
            tag=data.name, model_name=model_name, project_id=data.project_id, user_id=uid
        )
        meta = session_manager.get_session_metadata(session_id, user_id=uid)

        return SessionResponse(
            id=session_id,
            name=meta.get("session_name") if meta else data.name,
            model_name=model_name,
            project_id=data.project_id,
            created_at=str(meta.get("created_at")) if meta else None,
            updated_at=str(meta.get("updated_at")) if meta and meta.get("updated_at") else None,
            total_tokens=0,
            total_cost=0.0,
            # Creation seeds "Chat 1" (Wave 8) — report the honest count so
            # the client isn't stale until the next list/GET.
            thread_count=1,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.post("/api/trial-session", response_model=SessionResponse)
async def create_trial_session(data: SessionCreate, identity: Identity = Depends(get_identity)):
    """Anonymous-trial session creation path (lint/sim only).

    Available to anonymous users; the session is owned by the (anonymous)
    identity so tenancy still applies, and synth/save remain blocked downstream
    by quotas + capability gating.
    """
    uid = _uid(identity)
    try:
        model_name = normalize_model_name(data.model)
        session_id = session_manager.create_session(
            tag=data.name, model_name=model_name, project_id=data.project_id, user_id=uid
        )
        meta = session_manager.get_session_metadata(session_id, user_id=uid)
        return SessionResponse(
            id=session_id,
            name=meta.get("session_name") if meta else data.name,
            model_name=model_name,
            project_id=data.project_id,
            created_at=str(meta.get("created_at")) if meta else None,
            updated_at=str(meta.get("updated_at")) if meta and meta.get("updated_at") else None,
            total_tokens=0,
            total_cost=0.0,
            thread_count=1,  # seeded "Chat 1" (Wave 8)
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))


# =============================================================================
# TEMPLATE ENDPOINTS (Wave 11 — read-only bundles you can FORK into a session)
# =============================================================================
#
# Templates are repo-owned bundles under ``examples/<id>/`` (a workspace snapshot
# + a small manifest), not sessions. Listing/preview is PUBLIC (they are example
# content); forking requires a signed-in/self-host identity (it owns the fork).
# The routes use a SINGLE-segment ``{template_id}`` (no ``:path``), so they never
# collide with the greedy ``/api/sessions/{session_id:path}`` catch-all.


class ForkResponse(BaseModel):
    sessionId: str


@app.get("/api/templates")
async def list_templates(identity: Identity = Depends(get_identity)):
    """List curated example bundles (public — no sign-in required).

    Routes through the template-source engine (local ``examples/`` vs a GCS
    index). An unreachable store is an honest 503 — NEVER an empty 200 that would
    read as "no templates" (invariant 4). READ-ONLY: no rows are materialized.
    """
    try:
        return {"templates": template_source_mod.get_template_source().list()}
    except template_source_mod.TemplateStoreUnavailable:
        raise HTTPException(status_code=503, detail="Template gallery is unreachable")


@app.get("/api/templates/{template_id}")
async def get_template(template_id: str, identity: Identity = Depends(get_identity)):
    """One bundle's manifest + a shallow file/conversation preview (public)."""
    try:
        return template_source_mod.get_template_source().get(template_id)
    except templates_mod.TemplateNotFound:
        raise HTTPException(status_code=404, detail="Template not found")
    except template_source_mod.TemplateStoreUnavailable:
        raise HTTPException(status_code=503, detail="Template gallery is unreachable")


@app.post("/api/templates/{template_id}/fork", response_model=ForkResponse)
async def fork_template(template_id: str, identity: Identity = Depends(require_signed_in)):
    """Fork a bundle into a new user-owned session; returns the new session id.

    Self-host and hosted both fork here (Item 3). The fork does real, blocking
    work — a workspace copy/materialize + rewrites + (on cloud) an object-storage
    sync — so it runs off the event loop via ``asyncio.to_thread`` (A2). It is
    owned by the TRUE forking user by construction (``user_id=_uid(identity)``).
    """
    uid = _uid(identity)
    try:
        session_id = await asyncio.to_thread(
            templates_mod.fork_from_template, session_manager, template_id, user_id=uid
        )
    except templates_mod.TemplateNotFound:
        raise HTTPException(status_code=404, detail="Template not found")
    except template_source_mod.TemplateStoreUnavailable:
        # An unreachable gallery, or a gcs bundle that promised binaries it can't
        # deliver (all-or-nothing, A6). Rollback already ran inside the fork.
        raise HTTPException(status_code=503, detail="Template gallery is unreachable")
    except Exception:
        # Guard-ceiling / materialize / sync failure — the fork rolled itself
        # back; report honestly rather than leaking a stack.
        raise HTTPException(status_code=500, detail="Fork failed — please try again")
    return ForkResponse(sessionId=session_id)


# NOTE: the catch-all ``GET /api/sessions/{session_id:path}`` is defined LOWER in
# this file (after the /threads sub-routes). ``session_id`` uses the greedy
# ``:path`` converter (session ids can contain a slash for project-scoped
# sessions), so if this GET were registered before ``GET …/threads`` it would
# shadow it — ``/api/sessions/<sid>/threads`` would bind session_id="<sid>/threads"
# and 404. Keep specific GET sub-routes ABOVE the catch-all. See get_session below.


# =============================================================================
# PROJECT ENDPOINTS
# =============================================================================

@app.get("/api/projects", response_model=List[ProjectResponse])
async def list_projects(identity: Identity = Depends(get_identity)):
    """List the caller's projects (tenant-scoped in hosted mode)."""
    projects = session_manager.get_all_projects(user_id=_uid(identity))
    return [ProjectResponse(id=p["id"], name=p["name"], created_at=str(p.get("created_at") or "")) for p in projects]


@app.post("/api/projects", response_model=ProjectResponse, status_code=201)
async def create_project(data: ProjectCreate, identity: Identity = Depends(require_signed_in)):
    """Create a new project (requires sign-in)."""
    try:
        project = session_manager.create_project(data.name, user_id=_uid(identity))
        return ProjectResponse(id=project["id"], name=project["name"], created_at=str(project["created_at"]))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.patch("/api/projects/{project_id}", response_model=ProjectResponse)
async def rename_project(project_id: str, data: ProjectPatch, identity: Identity = Depends(require_signed_in)):
    """Rename a project (owner only; requires sign-in like create/delete).

    The project id/slug is immutable — only the display name changes; sessions
    keep their project_id unchanged.
    """
    uid = _uid(identity)
    if not session_manager.get_project(project_id, user_id=uid):
        raise HTTPException(status_code=404, detail="Project not found")
    name = (data.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="'name' must be a non-empty string.")
    session_manager.rename_project(project_id, name, user_id=uid)
    p = session_manager.get_project(project_id, user_id=uid)
    return ProjectResponse(id=p["id"], name=p["name"], created_at=str(p.get("created_at") or ""))


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str, identity: Identity = Depends(require_signed_in)):
    """Delete a project (owner only; sessions are kept, unassigned)."""
    uid = _uid(identity)
    if not session_manager.get_project(project_id, user_id=uid):
        raise HTTPException(status_code=404, detail="Project not found")
    session_manager.delete_project(project_id, user_id=uid)
    return {"status": "deleted", "project_id": project_id}


# =============================================================================
# BYOK KEY ENDPOINTS (envelope-encrypted; require sign-in)
# =============================================================================

class KeyUpsert(BaseModel):
    api_key: str


def _byok_user(identity: Identity) -> str:
    """Owner id for a BYOK key. Requires a real (hosted) user id."""
    uid = _uid(identity)
    if uid is None:
        # Self-host uses env keys; BYOK-per-user has no meaning without tenancy.
        raise HTTPException(status_code=400, detail="BYOK is only available in hosted mode.")
    return uid


def _require_vault():
    if _KEY_VAULT is None:
        raise HTTPException(status_code=503, detail="BYOK key storage is not configured on this server.")
    return _KEY_VAULT


@app.get("/api/keys")
async def list_keys(identity: Identity = Depends(require_signed_in)):
    """List which providers the caller has a stored key for (never the keys)."""
    vault = _require_vault()
    uid = _byok_user(identity)
    return {"providers": [p for p in VALID_PROVIDERS if vault.has_key(uid, p)]}


@app.put("/api/keys/{provider}")
async def put_key(provider: str, data: KeyUpsert, identity: Identity = Depends(require_signed_in)):
    """Store (envelope-encrypt) the caller's API key for a provider."""
    if provider not in VALID_PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Unknown provider '{provider}'.")
    if not data.api_key.strip():
        raise HTTPException(status_code=400, detail="api_key must not be empty.")
    vault = _require_vault()
    vault.store_key(_byok_user(identity), provider, data.api_key.strip())
    return {"ok": True, "provider": provider, "stored": True}


@app.delete("/api/keys/{provider}")
async def delete_key(provider: str, identity: Identity = Depends(require_signed_in)):
    """Remove the caller's stored key for a provider."""
    if provider not in VALID_PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Unknown provider '{provider}'.")
    vault = _require_vault()
    uid = _byok_user(identity)
    vault.delete_key(uid, provider)
    return {"ok": True, "provider": provider, "deleted": True}


# =============================================================================
# SKILLS — the built-in pack, and the caller's own layer over it
# =============================================================================
# Two layers and four rules, all of them in src.utils.skills: a user skill with
# the same name replaces the built-in, a name in a small list is off, an updated
# built-in never overrides a replacement, and the two are never auto-merged.
# These routes are a thin owner-scoped shell over that one implementation — they
# add no rule of their own, and they can only ever name the caller's own layer:
# the owner comes from the resolved identity, never from the path or the body.
# There is deliberately no route that reads or imports another owner's skills.

class SkillText(BaseModel):
    text: str


class SkillEnabled(BaseModel):
    enabled: bool


def _skill_entry_payload(entry) -> Dict[str, Any]:
    skill = entry.skill
    return {
        "name": entry.name,
        "layer": entry.layer,
        "enabled": entry.enabled,
        "description": skill.description if skill is not None else None,
        # The one skill with no trigger. The UI marks it differently because its
        # failure mode is silence — nothing ever says "your test was too easy" —
        # and a user turning it off must be doing it on purpose, with the cost
        # in front of them.
        "always_load": bool(skill is not None and skill.always_load),
        "builtin_changed": entry.builtin_changed,
        "error": entry.error,
    }


@app.get("/api/plugins")
async def list_plugins(identity: Identity = Depends(get_identity)):
    """The plugins this server runs: what each contributes and whether it is on.

    Read-only and the same for every caller — plugins are installed and enabled
    by the server operator (``python -m src.plugins``), not per user. Paths and
    load errors stay server-side: a caller learns that a plugin is unavailable,
    not where the operator keeps it.
    """
    from src.plugins import get_registry

    reg = get_registry()
    return {"plugins": [{
        "name": p.name,
        "version": p.manifest.version,
        "description": p.manifest.description,
        "source": p.source,
        "enabled": p.enabled and not p.error,
        "status": "error" if p.error else ("on" if p.enabled else "off"),
        "upstream": p.manifest.upstream,
        "tools": [t.name for t in p.tools],
        "has_skills": p.manifest.skills_dir is not None,
        "mcp_servers": [s.name for s in p.manifest.mcp_servers],
    } for p in reg.plugins]}


@app.get("/api/skills")
async def list_skills_layered(identity: Identity = Depends(get_identity)):
    """Every skill in force for the caller, and which layer answered for it."""
    resolved = skills_mod.resolve_skills(_uid(identity))
    return {
        "skills": [_skill_entry_payload(e) for e in resolved.entries],
        # Names switched off that match nothing — a built-in renamed under a
        # saved choice. Surfaced, never swallowed: silently dropping the entry
        # would turn a skill the user switched off back on with no trace.
        "unmatched_disabled": list(resolved.unmatched_disabled),
    }


@app.get("/api/skills/{name}")
async def read_skill_layered(name: str, identity: Identity = Depends(get_identity)):
    """One skill's full text, plus the shipped text when there is one.

    Both are returned so the page can show what a replacement replaced and
    offer a reset, without a second round trip or a second notion of "the
    built-in version" living in the browser.
    """
    uid = _uid(identity)
    entry = skills_mod.resolve_skills(uid).get(name)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"No skill named '{name}'.")
    shipped = skills_mod.builtin_skills().get(name)
    payload = _skill_entry_payload(entry)
    payload["text"] = entry.skill.raw if entry.skill is not None else None
    payload["builtin_text"] = shipped.raw if shipped is not None else None
    return payload


@app.put("/api/skills/{name}/enabled")
async def set_skill_enabled(
    name: str, data: SkillEnabled, identity: Identity = Depends(require_signed_in)
):
    """On or off. That is the whole vocabulary — no conditions, no ordering."""
    try:
        skills_mod.set_skill_enabled(name, data.enabled, user_id=_uid(identity))
    except skills_mod.SkillError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "name": name, "enabled": data.enabled}


@app.put("/api/skills/{name}")
async def put_skill(
    name: str, data: SkillText, identity: Identity = Depends(require_signed_in)
):
    """Write (or replace) one of the caller's own skills.

    Validated exactly as discovery validates the shipped pack — same parser,
    same spec-only frontmatter rule — so a skill saved here is a skill any
    other Agent Skills client could read.
    """
    try:
        saved = skills_mod.validate_skill_text(data.text)
    except skills_mod.SkillError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if saved.name != name:
        raise HTTPException(
            status_code=400,
            detail=f"The skill names itself '{saved.name}' but was saved as '{name}'.",
        )
    try:
        skills_mod.save_user_skill(data.text, user_id=_uid(identity))
    except (skills_mod.SkillError, PermissionError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "name": name}


@app.delete("/api/skills/{name}")
async def delete_skill(name: str, identity: Identity = Depends(require_signed_in)):
    """Drop the caller's copy. Over a built-in that is "reset to shipped"."""
    try:
        removed = skills_mod.delete_user_skill(name, user_id=_uid(identity))
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not removed:
        raise HTTPException(status_code=404, detail=f"You have no skill named '{name}'.")
    return {"ok": True, "name": name}


# =============================================================================
# CODEX ACCOUNT AUTH (device-auth). Always present; degrade cleanly when the
# Codex extension is off/absent (runtime_enabled=false, not connected).
# =============================================================================

def _codex_auth_payload(status: Dict[str, Any]) -> Dict[str, Any]:
    return {**status, "runtime_enabled": get_settings().codex_enabled}


def _codex_disabled_status() -> Dict[str, Any]:
    return {"connected": False, "in_progress": False, "login_url": None,
            "user_code": None, "message": "Codex runtime is not enabled."}


@app.get("/api/codex/auth")
async def codex_auth_status(identity: Identity = Depends(require_signed_in)):
    if _CODEX_AUTH_MANAGER is None:
        return _codex_auth_payload(_codex_disabled_status())
    return _codex_auth_payload(_CODEX_AUTH_MANAGER.status(_uid(identity) or "anonymous"))


@app.post("/api/codex/auth/device/start")
async def codex_auth_device_start(identity: Identity = Depends(require_signed_in)):
    """Start `codex login --device-auth` for the signed-in user."""
    if _CODEX_AUTH_MANAGER is None:
        raise HTTPException(status_code=409, detail="Codex runtime is not enabled.")
    try:
        return _codex_auth_payload(_CODEX_AUTH_MANAGER.start_device_auth(_uid(identity) or "anonymous"))
    except Exception as exc:  # noqa: BLE001 - structured error, never a 500 page
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/codex/auth/device/cancel")
async def codex_auth_device_cancel(identity: Identity = Depends(require_signed_in)):
    if _CODEX_AUTH_MANAGER is None:
        raise HTTPException(status_code=409, detail="Codex runtime is not enabled.")
    return _codex_auth_payload(_CODEX_AUTH_MANAGER.cancel(_uid(identity) or "anonymous"))


@app.delete("/api/codex/auth")
async def codex_auth_disconnect(identity: Identity = Depends(require_signed_in)):
    _CODEX_MODEL_CACHE.pop(_uid(identity) or "anonymous", None)
    if _CODEX_AUTH_MANAGER is None:
        return _codex_auth_payload(_codex_disabled_status())
    return _codex_auth_payload(_CODEX_AUTH_MANAGER.disconnect(_uid(identity) or "anonymous"))


_CODEX_MODEL_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}


@app.get("/api/codex/models")
async def codex_models(identity: Identity = Depends(get_identity)):
    """Authenticated Codex app-server catalog and model capabilities.

    Unlike the static fallback returned by /api/models, this is authoritative
    for the connected account/API key and is safe to render directly.
    """
    if not get_settings().codex_enabled:
        return {"models": [], "default": CODEX_DEFAULT_MODEL, "source": "disabled"}
    uid = _uid(identity) or "anonymous"
    account_home = None
    api_key = None
    if _CODEX_AUTH_MANAGER and _CODEX_AUTH_MANAGER.is_connected(uid):
        account_home = _CODEX_AUTH_MANAGER.ensure_local(uid)
    if not account_home:
        try:
            resolved = _LLM_KEY_PROVIDER.resolve(_uid(identity), CODEX_DEFAULT_MODEL)
            api_key = getattr(resolved, "api_key", None)
        except Exception:
            api_key = None
    if not account_home and not api_key:
        return {"models": [], "default": CODEX_DEFAULT_MODEL, "source": "unavailable"}
    if account_home:
        cached = _CODEX_MODEL_CACHE.get(uid)
        if cached and time.monotonic() - cached[0] < 30:
            return cached[1]
    try:
        from src.agents.codex.codex_engine import discover_codex_models

        discovery_key = uuid.uuid5(uuid.NAMESPACE_URL, uid).hex
        models = await discover_codex_models(
            api_key=api_key,
            account_home=account_home,
            sqlite_home=os.path.join(_DATA_DIR, "codex-model-discovery", discovery_key),
        )
        if account_home and _CODEX_AUTH_MANAGER:
            _CODEX_AUTH_MANAGER.persist(uid)
        default = next((m["id"] for m in models if m.get("is_default")), CODEX_DEFAULT_MODEL)
        payload = {"models": models, "default": default, "source": "sdk"}
        if account_home:
            _CODEX_MODEL_CACHE[uid] = (time.monotonic(), payload)
        return payload
    except Exception as exc:  # availability degrades to the curated fallback
        print(f"[CODEX] model discovery failed: {exc}", file=sys.stderr)
        return {"models": [], "default": CODEX_DEFAULT_MODEL, "source": "fallback"}


# =============================================================================
# MODELS ENDPOINT (availability from usable provider keys; tenant-scoped)
# =============================================================================

_PROVIDER_ENV = {"gemini": "GOOGLE_API_KEY", "openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


def _usable_providers(identity: Identity) -> set:
    """Which LLM providers are usable for THIS request — so we never offer a
    model that would 500. Self-host: env keys. Hosted: the user's BYOK keys plus
    the capped hosted Gemini tier."""
    settings = get_settings()
    if not settings.hosted:
        return {p for p, env in _PROVIDER_ENV.items() if os.environ.get(env)}
    usable = set()
    uid = identity.user_id
    if _KEY_VAULT is not None and uid:
        for p in VALID_PROVIDERS:
            try:
                if _KEY_VAULT.has_key(uid, p):
                    usable.add(p)
            except Exception:
                pass
    # Also mark a provider as usable if a fallback container environment key is present
    for p, env in _PROVIDER_ENV.items():
        if os.environ.get(env):
            usable.add(p)
    # NOTE: the hosted free tier is deliberately NOT provider-granular any
    # more — the platform key serves only the allowlisted models, so its
    # availability is computed per-model in list_models (onboarding wave, E5).
    return usable


def _free_tier_models() -> set:
    """Normalized model ids the shared platform key serves (hosted only)."""
    settings = get_settings()
    if not (settings.hosted and settings.hosted_gemini_key):
        return set()
    return {
        normalize_model_name(m)
        for m in getattr(settings, "hosted_fallback_models", ())
        if m
    }


@app.get("/api/models")
async def list_models(identity: Identity = Depends(get_identity)):
    """Model registry for the pickers, with per-request availability.

    ``models``/``default`` feed the native (LangChain) picker; ``codex_models``/
    ``codex_default`` feed the separately curated Codex picker. Codex entries'
    ``available`` reflects BYOK/env OpenAI keys only — a connected ChatGPT
    account bypasses key resolution entirely, which the frontend layers on top
    (the account state lives in the Codex auth endpoints, not here).
    """
    usable = _usable_providers(identity)
    free = _free_tier_models()
    # Availability is per-MODEL: a provider key (BYOK/env) unlocks the whole
    # provider; the platform key unlocks only the allowlisted free models —
    # never offer a model that would fail at send time.
    models = [
        {
            **e,
            "available": e["provider"] in usable or e["id"] in free,
            "free": e["id"] in free,
        }
        for e in model_catalog_entries()
    ]
    codex_models = [
        {**e, "available": e["provider"] in usable}
        for e in codex_catalog_entries()
    ]
    return {
        "models": models,
        "default": DEFAULT_MODEL,
        "codex_models": codex_models,
        "codex_default": CODEX_DEFAULT_MODEL,
    }


# =============================================================================
# CHAT ENDPOINTS
# =============================================================================

async def _read_thread_history(thread_id: str, model_name: str, uid: Optional[str] = None) -> List[Dict[str, Any]]:
    """Read one LangGraph thread's messages as API history (keyed by thread_id).

    Shared by the legacy /api/chat/{session_id}/history (thread_id == session_id =
    Chat 1) and the per-thread history endpoint. Workspace is irrelevant here —
    this only reads conversation state (no LLM call is made).

    Building the agent constructs an LLM client, which needs a key — but a user
    may have none yet. Resolve best-effort and tolerate failure (api_key=None);
    if construction still fails for lack of a key the callers treat it as "no
    history" so viewing never 500s.
    """
    # Codex threads persist their own transcript (no checkpointer). Read it from
    # the codex store and return the same history shape the native path yields.
    if _CODEX_STORE is not None:
        _row = session_manager.get_thread(thread_id, user_id=uid)
        if _row and _row.get("runtime") == "codex":
            history: List[Dict[str, Any]] = []
            for m in _CODEX_STORE.list_messages(thread_id):
                if m["role"] == "user":
                    history.append({"role": "user", "content": m["content"]})
                elif m["role"] == "assistant":
                    meta = m.get("tool_metadata") or {}
                    history.append({
                        "role": "assistant", "content": m["content"],
                        "tool_calls": meta.get("tool_calls", []),
                        "tool_results": meta.get("tool_results", []),
                        "blocks": meta.get("blocks"),
                    })
            return history

    api_key: Optional[str] = None
    try:
        api_key = _LLM_KEY_PROVIDER.resolve(uid, model_name).api_key
    except Exception:
        # No key resolvable. This path never calls the LLM — it only reads the
        # checkpoint — but client CONSTRUCTION demands a key string, and with
        # api_key=None the factory falls back to env vars that a hardened
        # hosted deployment no longer carries (E5). A placeholder keeps a
        # keyless user's old transcripts readable instead of silently blank.
        api_key = "history-read-only"
    async with open_checkpointer(DB_PATH) as memory:
        agent_graph = create_architect_agent(checkpointer=memory, model_name=model_name, api_key=api_key)
        config = {"configurable": {"thread_id": thread_id}}
        current_state = await agent_graph.aget_state(config)

        if not current_state.values or "messages" not in current_state.values:
            return []

        messages = current_state.values["messages"]
        history: List[Dict[str, Any]] = []
        for msg in messages:
            if isinstance(msg, SystemMessage):
                continue
            elif isinstance(msg, HumanMessage):
                history.append({"role": "user", "content": get_clean_content(msg)})
            elif isinstance(msg, AIMessage):
                entry = {"role": "assistant", "content": get_clean_content(msg), "tool_calls": []}
                if hasattr(msg, "tool_calls") and msg.tool_calls:
                    entry["tool_calls"] = [format_tool_call_for_api(tc) for tc in msg.tool_calls]
                history.append(entry)
            elif hasattr(msg, "tool_call_id"):
                result = format_tool_result_for_api(msg.content)
                if history and history[-1]["role"] == "assistant":
                    history[-1].setdefault("tool_results", []).append(
                        {"tool_call_id": msg.tool_call_id, **result}
                    )
        return history


def _session_model(session_id: str, uid: Optional[str]) -> str:
    meta = session_manager.get_session_metadata(session_id, user_id=uid)
    return normalize_model_name(meta.get("model_name", DEFAULT_MODEL) if meta else DEFAULT_MODEL)


def _is_missing_llm_error(exc: Exception) -> bool:
    """True when reading history failed only because no LLM is configured.

    A brand-new session legitimately has no history, and reading conversation
    state should not need a live model — but the agent graph is built with one,
    so the absence of an API key / provider package surfaces here. Treat that as
    "no history" (empty), never as a server error. Any other failure is real and
    must still propagate.
    """
    msg = str(exc).lower()
    signatures = (
        "missing api key",
        "no module named 'langchain_google_genai'",
        "no module named 'langchain_anthropic'",
        "no module named 'langchain_openai'",
        "api key",
        "api_key",
    )
    return any(s in msg for s in signatures)


@app.get("/api/chat/{session_id:path}/history")
async def get_chat_history(session_id: str, identity: Identity = Depends(get_identity)) -> List[Dict[str, Any]]:
    """Get chat history for a session's default thread (Chat 1; owner only)."""
    uid = _require_owned(session_id, identity)
    # History is checkpoint-DB-backed, not in the workspace dir — ownership above
    # (metadata store) is the gate; do NOT 404 on ephemeral local-disk absence.
    try:
        # Back-compat: the default thread id == session_id.
        return await _read_thread_history(session_id, _session_model(session_id, uid), uid=uid)
    except Exception as e:
        # A fresh session with no LLM key has no history — return empty, not 500.
        if _is_missing_llm_error(e):
            print(f"[INFO] No history (no LLM configured) for {session_id}: {e}")
            return []
        print(f"[ERROR] Loading history: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# =============================================================================
# CHAT THREAD ENDPOINTS (a chat = a thread_id; many per workspace, owner-scoped)
# =============================================================================

@app.get("/api/sessions/{session_id:path}/threads", response_model=List[ThreadResponse])
async def list_threads(session_id: str, identity: Identity = Depends(get_identity)):
    """List this session's chat threads (newest active first). READ-ONLY:
    browsing never materializes rows — "Chat 1" is seeded at creation."""
    uid = _require_owned(session_id, identity)
    return [_thread_to_response(t) for t in session_manager.list_threads(session_id, user_id=uid)]


@app.post("/api/sessions/{session_id:path}/threads", response_model=ThreadResponse, status_code=201)
async def create_thread(session_id: str, data: ThreadCreate, identity: Identity = Depends(get_identity)):
    """Start a fresh chat in this workspace (own conversation; shared files).

    ``runtime`` picks the agent: native by default, or a registered extension
    (e.g. 'codex'). An unknown/disabled runtime is rejected — you can't create a
    thread for a runtime the server doesn't have.
    """
    uid = _require_owned(session_id, identity)
    model = normalize_model_name(data.model) if data.model else None
    runtime = runtime_registry.NATIVE_RUNTIME
    if data.runtime and data.runtime != runtime_registry.NATIVE_RUNTIME:
        if not runtime_registry.is_registered(data.runtime):
            raise HTTPException(status_code=409, detail=f"Runtime '{data.runtime}' is not enabled on this server.")
        runtime = data.runtime
    t = session_manager.create_thread(session_id, user_id=uid, title=data.title, model=model, runtime=runtime)
    return _thread_to_response(t)


@app.get("/api/sessions/{session_id:path}/threads/{tid}/history")
async def get_thread_history(session_id: str, tid: str, identity: Identity = Depends(get_identity)) -> List[Dict[str, Any]]:
    """History for one thread (owner-checked; thread must belong to the session)."""
    uid = _require_owned(session_id, identity)
    if not session_manager.thread_belongs_to_session(tid, session_id, user_id=uid):
        raise HTTPException(status_code=404, detail="Thread not found")
    try:
        return await _read_thread_history(tid, _session_model(session_id, uid), uid=uid)
    except Exception as e:
        # A thread with no LLM key configured has no readable history — empty, not 500.
        if _is_missing_llm_error(e):
            print(f"[INFO] No thread history (no LLM configured) for {tid}: {e}")
            return []
        print(f"[ERROR] Loading thread history: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/sessions/{session_id:path}/threads/{tid}/runtime/status")
async def thread_runtime_status(session_id: str, tid: str, identity: Identity = Depends(get_identity)):
    """Honest runtime-worker readiness for one thread (TTFT 3C).

    Generic seam: the shell asks the thread's registered runtime IF it exposes
    ``worker_state`` (Codex warm-keep does); native / plain runtimes report
    "unavailable" and the UI shows nothing. States: ready | starting | cold |
    unavailable — never a fake "ready".
    """
    uid = _require_owned(session_id, identity)
    if not session_manager.thread_belongs_to_session(tid, session_id, user_id=uid):
        raise HTTPException(status_code=404, detail="Thread not found")
    row = session_manager.get_thread(tid, user_id=uid)
    handler = runtime_registry.handler_for(runtime_registry.resolve_runtime(row))
    fn = getattr(handler, "worker_state", None) if handler is not None else None
    if fn is None:
        return {"state": "unavailable"}
    return {"state": fn(session_id=session_id, thread_id=tid, user_id=uid)}


@app.post("/api/sessions/{session_id:path}/threads/{tid}/runtime/prewarm")
async def prewarm_thread_runtime(
    session_id: str, tid: str,
    identity: Identity = Depends(get_identity),
    authorization: Optional[str] = Header(default=None),
):
    """Start the thread's runtime worker before the first message (TTFT 3B).

    Fire-and-forget: kicks the spawn and returns the current state immediately
    ("starting"), so the cold start overlaps the user's read-and-type time. An
    early send coalesces onto the same spawn server-side (the turn waits for
    the worker it pre-warmed, never double-spawns). Owner-scoped exactly like
    every other thread route; the caller's bearer is what the worker's bound
    MCP child authenticates with.
    """
    uid = _require_owned(session_id, identity)
    if not session_manager.thread_belongs_to_session(tid, session_id, user_id=uid):
        raise HTTPException(status_code=404, detail="Thread not found")
    row = session_manager.get_thread(tid, user_id=uid)
    handler = runtime_registry.handler_for(runtime_registry.resolve_runtime(row))
    fn = getattr(handler, "prewarm", None) if handler is not None else None
    if fn is None:
        return {"state": "unavailable"}
    # Same workspace resolution as a real turn (hydrates in hosted; off-loop).
    workspace = await asyncio.to_thread(get_workspace_provider().workspace_for, session_id)
    # ...and the same OWNER binding as a real turn. The runtime's system prompt
    # carries the caller's own skill layer, and the prompt is part of the warm
    # worker's fingerprint: pre-warming outside the caller's context would
    # compose the built-in pack alone, and the first real turn would throw away
    # the worker it just paid to start.
    with session_scope(SessionContext(
        session_id=session_id, workspace=workspace, user_id=uid, tier=identity.tier,
    )):
        state = await fn(
            session_id=session_id, thread_id=tid, user_id=uid, workspace=workspace,
            tier=identity.tier, auth_token=auth_engine.parse_bearer(authorization),
            thread_row=row,
        )
    return {"state": state}


# Catch-all single-session GET. MUST stay below the specific /threads GET routes
# above: ``session_id`` is greedy (``:path``), so this would otherwise shadow
# ``GET …/threads`` and ``GET …/threads/{tid}/history`` (binding session_id to
# "<sid>/threads…" → 404). Route match order in FastAPI is definition order.
@app.get("/api/sessions/{session_id:path}", response_model=SessionResponse)
async def get_session(session_id: str, identity: Identity = Depends(get_identity)):
    """Get session details (only if the caller owns it)."""
    uid = _uid(identity)
    meta = session_manager.get_session_metadata(session_id, user_id=uid)
    if not meta:
        raise HTTPException(status_code=404, detail="Session not found")

    return SessionResponse(
        id=session_id,
        name=meta.get("session_name"),
        model_name=meta.get("model_name"),
        project_id=meta.get("project_id"),
        created_at=str(meta.get("created_at")),
        updated_at=str(meta.get("updated_at")) if meta.get("updated_at") else None,
        total_tokens=meta.get("total_tokens", 0),
        total_cost=meta.get("total_cost", 0.0),
        thread_count=session_manager.count_threads(session_id, user_id=uid),
        # Store-first (durable row copy; workspace-file fallback) for the
        # forked-from chip. None for a normal session; never hydrates the workspace.
        source_template=_source_template(
            meta, session_manager.workspace_path_for_row(session_id, meta)
        ),
        attached_root=meta.get("attached_root") or None,
    )


# Known model ids for PATCH-time validation: every id either picker offers
# (native CATALOG + Codex CODEX_CATALOG) plus every id we still price —
# previous-generation ids stay pinnable. A PATCH carrying an id outside this
# set is a typo or stale pick, so we 422 at PICK time rather than letting it
# fail silently when the user later SENDS a message. Aliases are normalized
# first, so their canonical targets (all present here) validate cleanly.
_KNOWN_MODEL_IDS = frozenset(
    {e["id"] for e in model_catalog_entries()}
    | {e["id"] for e in codex_catalog_entries()}
    | set(PRICING)
)


def _valid_dynamic_codex_model_id(model_id: str) -> bool:
    """Codex catalogs are account-specific and can advance independently of
    deployments. Keep native models allowlisted, while allowing a bounded,
    transport-safe SDK model id on Codex-owned threads; the runtime gates
    account-auth ids against Codex's authoritative model/list before use."""
    return bool(model_id) and len(model_id) <= 128 and all(
        char.isalnum() or char in "-._:" for char in model_id
    )


@app.patch("/api/sessions/{session_id:path}/threads/{tid}", response_model=ThreadResponse)
async def patch_thread(session_id: str, tid: str, data: ThreadPatch, identity: Identity = Depends(get_identity)):
    """Rename a thread and/or set its model (owner-checked)."""
    uid = _require_owned(session_id, identity)
    # A PATCH is a deliberate act on the chat (unlike browsing), so the
    # DEFAULT thread only (tid == session_id) may materialize here — legacy
    # sessions predate creation-time seeding and would otherwise have no
    # row to rename / set a model on until their first WS message.
    if tid == session_id:
        session_manager.ensure_default_thread(session_id, user_id=uid)
    if not session_manager.thread_belongs_to_session(tid, session_id, user_id=uid):
        raise HTTPException(status_code=404, detail="Thread not found")
    if data.title is not None:
        session_manager.rename_thread(tid, data.title, user_id=uid)
    if data.model is not None:
        normalized = normalize_model_name(data.model)
        thread = session_manager.get_thread(tid, user_id=uid) or {}
        is_dynamic_codex_id = (
            thread.get("runtime") == "codex"
            and _valid_dynamic_codex_model_id(normalized)
        )
        if normalized not in _KNOWN_MODEL_IDS and not is_dynamic_codex_id:
            raise HTTPException(status_code=422, detail=f"Unknown model id: {data.model!r}")
        session_manager.set_thread_model(tid, normalized, user_id=uid)
    if data.reasoning_effort is not None:
        allowed_efforts = {"none", "low", "medium", "high", "xhigh", "max", "ultra"}
        if data.reasoning_effort not in allowed_efforts:
            raise HTTPException(status_code=422, detail="Unsupported reasoning effort")
        session_manager.set_thread_reasoning_effort(
            tid, data.reasoning_effort, user_id=uid)
    return _thread_to_response(session_manager.get_thread(tid, user_id=uid))


@app.delete("/api/sessions/{session_id:path}/threads/{tid}")
async def delete_thread(session_id: str, tid: str, identity: Identity = Depends(get_identity)):
    """Delete a conversation only — never the workspace files/runs."""
    uid = _require_owned(session_id, identity)
    if not session_manager.thread_belongs_to_session(tid, session_id, user_id=uid):
        raise HTTPException(status_code=404, detail="Thread not found")
    session_manager.delete_thread(tid, user_id=uid)
    return {"status": "deleted", "thread_id": tid}


# NOTE: session-level DELETE/PATCH use the greedy `{session_id:path}` converter
# and MUST be registered AFTER every /threads sub-route above — otherwise
# `PATCH /api/sessions/<sid>/threads/<tid>` binds session_id="<sid>/threads/<tid>"
# and 404s (this shadowing silently broke thread rename/model-set over REST).
@app.delete("/api/sessions/{session_id:path}")
async def delete_session(session_id: str, identity: Identity = Depends(require_signed_in)):
    """Delete a session (owner only)."""
    uid = _require_owned(session_id, identity)
    session_manager.delete_session(session_id, user_id=uid)
    # Only after a SUCCESSFUL delete: drop any pending/retrying background
    # flush so the retry loop stops at the source. Discarding first would
    # silently orphan the session's unsynced writes if the delete raised.
    # The purge→discard window is covered by the provider's missing-scratch
    # guard (sync and delete_workspace share the per-session lock).
    get_workspace_flusher().discard(session_id)
    return {"status": "deleted", "session_id": session_id}


@app.patch("/api/sessions/{session_id:path}", response_model=SessionResponse)
async def patch_session(session_id: str, data: SessionPatch, identity: Identity = Depends(require_signed_in)):
    """Rename a session and/or move it to a different project (owner only).

    Rename is DISPLAY-ONLY: the session id and its workspace directory never
    change — files, runs, threads, and checkpoints all stay keyed by the
    original session_id. At least one of ``name``/``project_id`` is required.
    """
    uid = _require_owned(session_id, identity)
    # model_fields_set distinguishes "field absent" from "explicit null":
    # {"project_id": null} means remove-from-project; {} is an empty patch.
    provided = data.model_fields_set & {"name", "project_id"}
    if not provided:
        raise HTTPException(status_code=400,
                            detail="Provide at least one of 'name' or 'project_id'.")
    if "name" in provided:
        name = (data.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="'name' must be a non-empty string.")
        session_manager.rename_session(session_id, name, user_id=uid)
    if "project_id" in provided:
        try:
            session_manager.move_session_to_project(session_id, data.project_id, user_id=uid)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    meta = session_manager.get_session_metadata(session_id, user_id=uid)
    return SessionResponse(
        id=session_id,
        name=meta.get("session_name"),
        model_name=meta.get("model_name"),
        project_id=meta.get("project_id"),
        created_at=str(meta.get("created_at")),
        updated_at=str(meta.get("updated_at")) if meta.get("updated_at") else None,
        total_tokens=meta.get("total_tokens", 0),
        total_cost=meta.get("total_cost", 0.0),
        thread_count=session_manager.count_threads(session_id, user_id=uid),
        # Rename/move must NOT blank the "forked from" chip (invariant 7:
        # populated data never blanks). The store replaces the session in the
        # list + currentSession with this response, so it carries provenance
        # exactly like the single GET / list do (store-first, file fallback).
        source_template=_source_template(
            meta, session_manager.workspace_path_for_row(session_id, meta)
        ),
        attached_root=meta.get("attached_root") or None,
    )



# Keepalive cadence for the chat stream. LangGraph emits nothing during a long
# tool call (e.g. a 60s+ ORFS synth wait); a `ping` well under the ~30s GCP load
# balancer / proxy idle timeout keeps the connection from being dropped mid-run.
_WS_HEARTBEAT_SEC = 20
# Coalesce token deltas: at most one text_delta frame per interval per turn, so
# a fast stream doesn't flood the socket / React state. The authoritative
# `text` frame carries anything the gate trimmed.
_WS_DELTA_INTERVAL_SEC = 0.05


class _ActiveTurn:
    """Handle to a thread's in-flight agent run.

    Process-local by design: Cloud Run session affinity pins a user's requests
    to one instance, so the runs for a thread land in the same process.
    """

    def __init__(self, task: asyncio.Task, queue: asyncio.Queue):
        self.task = task
        self.queue = queue

    def supersede(self) -> None:
        self.task.cancel()
        try:
            # Wake the run's consumer so it terminates its socket cleanly.
            self.queue.put_nowait(("superseded", None))
        except asyncio.QueueFull:
            pass


# One live run per chat thread. A run can outlive its socket (headless after a
# refresh/drop); without this registry a new message would start a SECOND run
# on the same thread — two writers interleaving on one checkpoint (SQLite lock
# stalls, no reply to the new message, terminal frames never sent).
_ACTIVE_TURNS: Dict[str, _ActiveTurn] = {}


def _pending_tool_call_ids(messages) -> list:
    """Tool-call ids with no matching ToolMessage yet (dangling after an
    interrupted/stopped run)."""
    pending: set = set()
    for msg in messages or []:
        if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
            for tc in msg.tool_calls:
                pending.add(tc.get("id"))
        elif hasattr(msg, "tool_call_id"):
            pending.discard(msg.tool_call_id)
    pending.discard(None)
    return sorted(pending)


def _log_chat_timing(thread_id: str, turn_id: str, event: str, **fields: object) -> None:
    """Emit a `[CHAT-TIMING]` line for the native (LangChain/LangGraph) chat
    turn path, mirroring the `[CODEX-TIMING]` format so Cloud Run logs expose
    where a native turn spends its time — most importantly send->first-token.

    Log-only and defensive: any failure here must NEVER break or delay a turn,
    so the whole body is wrapped and swallowed. Every line carries thread +
    turn so turns 1 vs 2+ in the same conversation can be correlated (the
    implicit-prompt-caching signal). Durations use time.monotonic().
    """
    try:
        extra = "".join(f" {k}={v}" for k, v in fields.items())
        print(
            f"[CHAT-TIMING] thread={thread_id} turn={turn_id} event={event}{extra}",
            file=sys.stderr,
        )
    except Exception:
        pass


def _is_recursion_limit_error(exc: BaseException) -> bool:
    """True when the agent turn died on LangGraph's step budget (E6).

    Checked by type when langgraph is importable, with a message fallback —
    the observed live failure surfaced as a raw stringified error, and tests
    stub the agent stack.
    """
    try:
        from langgraph.errors import GraphRecursionError

        if isinstance(exc, GraphRecursionError):
            return True
    except Exception:
        pass
    return "Recursion limit" in str(exc)


def _friendly_agent_error(exc: BaseException, key_source: Optional[str] = None) -> str:
    """Map raw provider errors to actionable messages (E6/A19).

    A BYOK user with an exhausted account otherwise sees the provider's raw
    4xx body (e.g. Anthropic's "credit balance is too low") with no guidance.
    ``key_source`` disambiguates WHOSE account failed: when the turn ran on
    the shared platform key ("hosted"), blaming "your API key" would be
    dishonest — the user may have no key at all and is already on the free
    model. Everything non-billing passes through unchanged.
    """
    text = str(exc)
    lowered = text.lower()
    billing_markers = (
        "credit balance",
        "insufficient_quota",
        "exceeded your current quota",
        "billing",
        "payment required",
    )
    if any(m in lowered for m in billing_markers):
        if key_source == "hosted":
            return (
                "The free tier is temporarily unavailable "
                f"(provider says: {text.strip()[:300]}). Add your own API key "
                "in Settings to keep going, or try again later."
            )
        return (
            "Your API key's account can't be billed right now "
            f"(provider says: {text.strip()[:300]}). Add a different key in "
            "Settings, or switch to the free model."
        )
    return text


# How long a freshly-accepted chat WebSocket may sit silent before we close it
# unauthenticated. Clients send the auth frame immediately on open, so 10s is
# generous headroom for slow networks without holding unauthenticated sockets.
WS_AUTH_TIMEOUT_SEC = 10.0

# "No replayed handshake frame" marker for the chat WS main loop — distinct
# from None because a legacy client's first frame can be literal JSON null.
_WS_NO_FRAME = object()


@app.websocket("/api/chat/{session_id:path}")
async def chat_websocket(websocket: WebSocket, session_id: str):
    """WebSocket endpoint for streaming chat."""
    await websocket.accept()

    # Authenticate the connection (naman-ranka/siliconcrew-dev#59). Browsers
    # can't set headers on a WebSocket, so the token arrives as the FIRST frame:
    # {"type": "auth", "token": "..."} — never in the URL, where Cloud Run
    # would log it verbatim. The client must send that frame (token null in
    # self-host / signed-out) within WS_AUTH_TIMEOUT_SEC of connecting; the
    # frontend sends it immediately on open, before the first chat message.
    # Self-host needs no token (local trusted user); hosted verifies the OAuth
    # token or grants an anonymous trial — validation is unchanged from the
    # old query-param path.
    #
    # DEPRECATED fallback (#59): a first frame that is NOT an auth frame is an
    # old client mid-deploy — authenticate it from the legacy ?token= query
    # param and replay the frame as its first chat message. Remove this branch
    # (and the query-param read) one release after the handshake ships.
    # Sentinel (not None): a replayed frame can legitimately BE null JSON, and
    # it must reach the main loop's shape check rather than vanish.
    pending_frame = _WS_NO_FRAME
    try:
        first = await asyncio.wait_for(
            websocket.receive_json(), timeout=WS_AUTH_TIMEOUT_SEC
        )
    except asyncio.TimeoutError:
        await websocket.close(code=1008, reason="Auth handshake timeout")
        return
    except WebSocketDisconnect:
        return
    except (ValueError, KeyError):
        # A malformed first frame — non-JSON text (json.JSONDecodeError is a
        # ValueError) or a binary frame (starlette's receive_json raises
        # KeyError('text')) — must be a controlled close, not an unhandled
        # ASGI exception: this runs BEFORE auth, so any unauthenticated
        # client could otherwise trigger server tracebacks at will.
        await websocket.close(code=1008, reason="Invalid handshake frame")
        return

    if isinstance(first, dict) and first.get("type") == "auth":
        token = first.get("token") or None
    else:
        token = websocket.query_params.get("token")
        pending_frame = first

    try:
        identity = auth_engine.authenticate(token, session_hint=session_id)
    except AuthError as e:
        await websocket.send_json({"type": "error", "error": e.message, "code": e.code})
        await websocket.close(code=1008, reason="Authentication failed")
        return
    uid = _uid(identity)

    # Tenant check: the caller must own this session (404 otherwise). In self-host
    # uid is None and this is true for any existing session.
    if not session_manager.owns_session(session_id, uid):
        await websocket.send_json({"type": "error", "error": "Session not found"})
        await websocket.close()
        return

    # The chat thread (LangGraph thread_id) this connection talks to. May be
    # overridden per-message. Defaults to the session's "Chat 1" (id == session_id)
    # for back-compat. The WORKSPACE stays bound from session_id regardless of
    # which thread is active — threads share the live workspace.
    conn_thread_id = websocket.query_params.get("thread_id") or session_id

    # Materialize the workspace via the active WorkspaceProvider. Locally this is
    # the same workspace/<session_id> directory the session manager uses; in
    # hosted mode it stages the session's object-storage tarball into local
    # scratch and returns that POSIX path. The tools never know the difference.
    # F7: hydrate the workspace once on WS connect (session open) so the first
    # artifact read isn't a cold full download — and F6: off the event loop so a
    # cold hydration doesn't block the accept / other connections.
    _ws_provider = get_workspace_provider()
    try:
        workspace = await asyncio.to_thread(_ws_provider.workspace_for, session_id)
    except AttachedFolderMissing as exc:
        await websocket.send_json({"type": "error", "error": str(exc), "code": "attached_folder_missing"})
        await websocket.close()
        return

    # Bind this connection's task to its session/workspace/identity. Each
    # WebSocket runs in its own asyncio task, so this contextvar is task-local
    # and isolated across concurrent users — replacing the process-global
    # RTL_WORKSPACE mutation that raced. The user_id + tier flow to tenant-scoped
    # queries and to quota enforcement around synthesis. Propagation through
    # LangGraph tool execution is covered by tests/test_session_context_propagation.py.
    set_current_session(SessionContext(
        session_id=session_id, workspace=workspace, user_id=uid, tier=identity.tier,
    ))

    # The provenance stamp bound for the turn currently in flight (see the
    # native-turn binding below). Held on the connection so it can be released
    # in LIFO order — before the next turn's, and in the finally below.
    _turn_prov_token = None

    try:
        while True:
            # Receive message from client. A frame replayed from the legacy
            # (no-auth-frame) handshake above is consumed first.
            if pending_frame is not _WS_NO_FRAME:
                data, pending_frame = pending_frame, _WS_NO_FRAME
            else:
                data = await websocket.receive_json()

            # A late `stop` after the turn already ended is a no-op, not an error.
            if isinstance(data, dict) and data.get("type") == "stop":
                continue

            # Valid JSON that isn't an object (string/number/list/null) has no
            # message shape — reject it honestly instead of AttributeError-ing.
            if not isinstance(data, dict):
                await websocket.send_json(
                    {"type": "error", "error": "Expected a JSON object message"}
                )
                continue

            message = data.get("message", "")

            if not message.strip():
                await websocket.send_json({"type": "error", "error": "Empty message"})
                continue

            # Stable per-turn id (client-generated when provided): echoed on
            # every frame of this turn so the UI can correlate frames — and
            # drop stale ones after a stop or reconnect — by id instead of by
            # last-message heuristics.
            turn_id = str(data.get("turn_id") or "") or uuid.uuid4().hex

            # Resolve the chat thread for this turn (per-message override → the
            # connection default → Chat 1). The workspace stays bound to
            # session_id; only the conversation checkpoint key varies. The id
            # is VALIDATED, never trusted: only the default ("Chat 1") is
            # lazily materialized — a stale/crafted id must not create rows.
            requested_tid = data.get("thread_id") or conn_thread_id or session_id
            thread_id = session_manager.resolve_ws_thread(requested_tid, session_id, user_id=uid)
            if thread_id is None:
                await websocket.send_json({"type": "error", "error": "Unknown chat thread"})
                continue
            # Bump activity + auto-title an untitled thread from the first message.
            session_manager.touch_thread(thread_id, user_id=uid, auto_title_from=message)

            # The previous turn's provenance stamp is released HERE, before the
            # runtime dispatch below decides whose turn this is — never later.
            # An extension turn resolves its own stamp inside
            # ``session_request_scope``, and that scope deliberately does not
            # re-resolve over one already bound ("the outermost turn's stamp
            # wins"), so a native stamp left over from the previous message on
            # this socket would be the stamp a Codex run recorded.
            if _turn_prov_token is not None:
                reset_agent_provenance(_turn_prov_token)
                _turn_prov_token = None

            # --- Runtime dispatch seam (plans/codex-runtime-extension.md) ------
            # Extensions (e.g. Codex) register a handler + own a per-thread
            # `runtime` marker; the shell routes their turns here. The native
            # LangChain turn below is the DEFAULT and runs UNCHANGED whenever the
            # thread resolves to native — which is always, until an extension +
            # a `runtime` column land. Shipping with zero extensions registered
            # makes this a no-op today: removability is the default state.
            _turn_thread_row = session_manager.get_thread(thread_id, user_id=uid)
            _ext_runtime = runtime_registry.handler_for(
                runtime_registry.resolve_runtime(_turn_thread_row)
            )
            if _ext_runtime is not None:
                _ext_client_gone = False

                async def _ext_send(frame: dict) -> None:
                    nonlocal _ext_client_gone
                    # Durability mark BEFORE the client-gone gate: the runtime
                    # emits every frame through here even when the socket is
                    # dead (headless turns), and a tool boundary means writes
                    # are sitting on local scratch. The flusher syncs them
                    # incrementally in the background — a deploy draining this
                    # instance mid-turn no longer loses the whole turn.
                    get_workspace_flusher().note_agent_frame(session_id, frame)
                    if _ext_client_gone:
                        return
                    frame.setdefault("turn_id", turn_id)
                    try:
                        await websocket.send_json(frame)
                    except Exception:
                        _ext_client_gone = True  # keep the turn going headless

                # Run the extension turn as a task so we can (a) emit heartbeat
                # pings during long MCP tool calls — else the client's liveness
                # watchdog closes the socket ~45s in and drops the turn — and
                # (b) read a `stop` frame concurrently and cancel mid-run. Mirrors
                # the native path's ping/stop handling.
                _ext_turn = asyncio.create_task(_ext_runtime.run_turn(
                    runtime_registry.RuntimeTurnContext(
                        message=message, turn_id=turn_id, thread_id=thread_id,
                        session_id=session_id, workspace=workspace, user_id=uid,
                        thread_row=_turn_thread_row, send=_ext_send,
                        tier=identity.tier, auth_token=token,
                        images=tuple(
                            image for image in (data.get("images") or [])
                            if isinstance(image, str)
                            and image.startswith((
                                "data:image/png;base64,",
                                "data:image/jpeg;base64,",
                                "data:image/webp;base64,",
                                "data:image/gif;base64,",
                            ))
                            and len(image) <= 8_000_000
                        )[:4],
                    )
                ))

                async def _ext_watch_stop():
                    # Return "stop" on a stop frame, "disconnect" if the socket
                    # drops. Non-stop frames are ignored (UI queues follow-ups).
                    while True:
                        try:
                            frame = await websocket.receive_json()
                        except Exception:
                            return "disconnect"
                        if isinstance(frame, dict) and frame.get("type") == "stop":
                            return "stop"

                _ext_stop = asyncio.create_task(_ext_watch_stop())
                _ext_stopped = False
                try:
                    while True:
                        done, _ = await asyncio.wait(
                            {_ext_turn, _ext_stop},
                            timeout=_WS_HEARTBEAT_SEC,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if not done:
                            await _ext_send({"type": "ping"})
                            continue
                        if _ext_turn in done:
                            break  # turn finished on its own (persisted in run_turn)
                        # The stop-watcher fired first.
                        if _ext_stop.result() == "stop":
                            # Explicit stop: cancel the turn (unless it just finished).
                            if not _ext_turn.done():
                                _ext_stopped = True
                                _ext_turn.cancel()
                            break
                        # Client disconnected: stop framing, but let the turn run to
                        # completion HEADLESS so it still persists and a reload
                        # refetches it — do NOT cancel it (native-parity, inv #9).
                        _ext_client_gone = True
                        try:
                            await _ext_turn
                        except Exception:
                            pass  # run_turn handles its own errors; nothing to send
                        break
                finally:
                    # Only ever cancel the stop-watcher here; the turn was finished,
                    # explicitly cancelled above, or completed headless — never
                    # cancelled on disconnect.
                    if not _ext_stop.done():
                        _ext_stop.cancel()
                    for _t in (_ext_turn, _ext_stop):
                        try:
                            await _t
                        except (asyncio.CancelledError, Exception):
                            pass

                if _ext_stopped:
                    await _ext_send({"type": "stopped", "tokens": {"input": 0, "output": 0}})

                # Turn-end flush through the write-behind flusher — still
                # non-blocking (the terminal frame never waits on an upload;
                # 4B lock), but the work is now TRACKED: the lifespan drain
                # can see and finish it, which a fire-and-forget task could
                # not guarantee. Mid-turn durability came from the per-frame
                # marks in _ext_send; this covers the tail after the last
                # tool frame. Fires for completed, stopped, and headless
                # turns alike. The Codex MCP subprocess still defers its
                # per-tool sync (SILICONCREW_MCP_DEFER_WORKSPACE_SYNC).
                get_workspace_flusher().flush_soon(session_id)
                continue
            # --- native LangChain turn (unchanged) ----------------------------

            # Bind "what is driving this turn" — the prompt identity and the
            # skills in force — for the length of this turn.
            #
            # ``session_request_scope`` is the writer everywhere ELSE (REST
            # actions, MCP calls); this connection never enters it. It binds
            # its SessionContext once, at connect, and runs the agent inline —
            # so the primary experiment path, the native chat turn, dispatched
            # synthesis with NOTHING resolved and ``run_meta.json`` recorded
            # skills_loaded / skills_sha / skills_disabled as ABSENT. Those are
            # the fields that say which knowledge produced a number, and the
            # runs people quote are these runs.
            #
            # Per TURN, not per connection: a user can edit or switch off a
            # skill between two messages on one socket, and the second turn
            # must stamp what the second turn actually ran on. Strict LIFO —
            # the previous turn's token was released above, before this one is
            # taken, and the last one in the WebSocket's `finally` — because
            # contextvar tokens must be reset in the order they were set.
            #
            # Absent stays distinguishable from empty: this binds only what a
            # resolver actually produced, and on failure binds nothing at all
            # rather than an empty stamp that would read as "looked, found
            # none". Provenance must never be the thing that fails a turn.
            #
            # Resolved ONCE and used twice: the same object is stamped here and
            # composed into the system prompt at agent construction below. Two
            # resolutions would be two reads of the skill store, and a skill
            # edited between them would reach the model while the run recorded
            # the digest of what it replaced — a stamp that disagrees with the
            # prompt it claims to describe. On failure both fall back to None:
            # the stamp binds nothing, and construction resolves for itself and
            # raises there if the layer is genuinely unreadable, which is where
            # that refusal belongs.
            _turn_skills = None
            try:
                from src.utils.skills import resolve_skills

                _turn_skills = resolve_skills(uid)
                _turn_prov_token = set_agent_provenance(
                    resolve_agent_provenance(user_id=uid, skills=_turn_skills)
                )
            except Exception as _prov_exc:
                print(f"[WARN] could not resolve turn provenance: {_prov_exc}")
                _turn_skills = None
                _turn_prov_token = None

            # One live run per thread: a new message SUPERSEDES a run that is
            # still executing for this thread (left running headless after a
            # page refresh, or orphaned by a dropped socket). Two concurrent
            # runs would interleave writes on one checkpoint — the "sent a
            # message, got no reply, but the old run was still going" failure.
            # The superseded run's dangling tool calls are repaired by the
            # start-of-turn scan below.
            prior = _ACTIVE_TURNS.pop(thread_id, None)
            if prior is not None and not prior.task.done():
                prior.supersede()
                # Let its checkpoint writes settle before we read state.
                await asyncio.wait({prior.task}, timeout=10)

            print(f"[CHAT] Session: {session_id} | Thread: {thread_id} | Message: {message[:50]}...")

            # Initialize agent with the engine-selected checkpointer (async).
            # The model is read from the ACTIVE THREAD (falls back to the session's
            # model, then DEFAULT) so each chat can use a different model.
            async with open_checkpointer(DB_PATH) as memory:
                thread_row = session_manager.get_thread(thread_id, user_id=uid)
                thread_model = (thread_row or {}).get("model")
                meta = session_manager.get_session_metadata(session_id, user_id=uid)
                model_name = normalize_model_name(
                    thread_model or (meta.get("model_name") if meta else None) or DEFAULT_MODEL
                )

                # Resolve the request-scoped LLM key (BYOK → container env →
                # capped hosted Gemini). A "no usable key" / "tier exhausted"
                # outcome is a clean, actionable error the UI turns into an
                # "Add an API key" CTA — never a 500.
                try:
                    llm_key = _LLM_KEY_PROVIDER.resolve(uid, model_name)
                except HostedTierExhausted as e:
                    await websocket.send_json({"type": "error", "code": e.code, "error": e.message})
                    continue
                except ValueError as e:
                    await websocket.send_json({"type": "error", "code": "no_key", "error": str(e)})
                    continue

                # The hosted free tier may pin a specific model — honor it so the
                # key and the model agree, and downstream cost accounting matches.
                if llm_key.model:
                    model_name = normalize_model_name(llm_key.model)

                agent_graph = create_architect_agent(
                    checkpointer=memory, model_name=model_name, api_key=llm_key.api_key,
                    skills=_turn_skills,
                )
                # Step budget per turn (E6): config, not hard-code. The
                # default buys ~27 model calls — live FIFO showcase turns hit
                # 50 graph steps in 3 of 4 runs; graceful limit handling below
                # is the real fix, the headroom just makes it rarer. The number
                # counts graph STEPS, so it depends on the agent's node count
                # per round; the derivation lives with the default in
                # src/platform_engines/settings.py.
                config = {
                    "configurable": {"thread_id": thread_id},
                    "recursion_limit": get_settings().chat_recursion_limit,
                }

                # Start-of-turn repair: a previous run interrupted mid-tool
                # leaves dangling tool calls in the checkpoint; close them with
                # explicit interrupted results so the provider accepts the
                # history.
                snapshot = await agent_graph.aget_state(config)
                input_messages = []

                if snapshot.values and snapshot.values.get("messages"):
                    for tool_id in _pending_tool_call_ids(snapshot.values["messages"]):
                        input_messages.append(ToolMessage(
                            content="[Tool execution was interrupted. Please retry the operation.]",
                            tool_call_id=tool_id,
                        ))

                # No system message is written into the thread. The prompt
                # reaches the model as `create_agent(system_prompt=...)`, which
                # is composed fresh every turn, so storing a copy in the
                # checkpoint only pinned the version this thread STARTED on —
                # and the model then received both. The middleware drops any
                # stored one (threads created before this still carry theirs);
                # not writing new ones is the other half of the same fix.
                input_messages.append(("user", message))

                # Stream the agent turn. A background task drains astream() into
                # a bounded queue; a second task reads the socket (so `stop`
                # works mid-run) and forwards control signals onto the SAME
                # queue. This coroutine is the single consumer and the ONLY
                # writer to the websocket — no concurrent-send races.
                #
                # The heartbeat MUST time out on the queue read, never on the
                # generator itself: asyncio.wait_for cancels its awaitable on
                # timeout, and cancelling astream.__anext__ threw CancelledError
                # into the running graph — aborting the very long tool call
                # (e.g. a bounded get_synthesis_status wait) the ping was meant to protect
                # (plans/phase2/REVIEW_FINDINGS.md P0 #2).
                total_input_tokens = 0
                total_output_tokens = 0
                pending_tool_calls: Dict[str, Dict[str, Any]] = {}
                client_gone = False
                stop_requested = False

                async def _send(payload: dict) -> None:
                    # Single writer (this coroutine only). Every frame carries
                    # the turn id so the UI can drop stale frames by id. After
                    # a client drop, keep the agent running to completion (the
                    # checkpoint persists; the UI refetches history on
                    # reconnect) but stop attempting sends.
                    nonlocal client_gone
                    if client_gone:
                        return
                    payload.setdefault("turn_id", turn_id)
                    try:
                        await websocket.send_json(payload)
                    except Exception:
                        client_gone = True

                await _send({"type": "start"})

                # --- server-side timing instrumentation (additive; log-only) ---
                # The native turn had no first-token / LLM-latency signal; these
                # `[CHAT-TIMING]` lines (mirror of `[CODEX-TIMING]`) make the
                # send->first-token split fall out of Cloud Run logs. Monotonic
                # reads only; never awaits on the hot path. first_token / first
                # model response fire exactly once per turn via these flags.
                _chat_turn_start = time.monotonic()
                _first_token_logged = False
                _first_response_logged = False
                _log_chat_timing(thread_id, turn_id, "turn_start")

                # Bounded: a slow client backpressures the drain task instead
                # of building unbounded memory.
                event_queue: asyncio.Queue = asyncio.Queue(maxsize=512)

                async def _drain_stream() -> None:
                    try:
                        async for ev in agent_graph.astream(
                            {"messages": input_messages},
                            config,
                            stream_mode=["updates", "messages"],
                        ):
                            await event_queue.put(("event", ev))
                    except Exception as exc:
                        await event_queue.put(("error", exc))
                    else:
                        await event_queue.put(("end", None))

                drain_task = asyncio.create_task(_drain_stream())
                turn_handle = _ActiveTurn(drain_task, event_queue)
                _ACTIVE_TURNS[thread_id] = turn_handle

                async def _watch_client() -> None:
                    # Reads the socket for the duration of the run. A `stop`
                    # frame cancels the run; any other frame is rejected — the
                    # UI queues follow-up messages and sends them after the
                    # terminal frame. Signals go through the event queue so
                    # sending stays with the single writer.
                    while True:
                        try:
                            frame = await websocket.receive_json()
                        except Exception:
                            await event_queue.put(("disconnect", None))
                            return
                        if isinstance(frame, dict) and frame.get("type") == "stop":
                            await event_queue.put(("stop", None))
                            return
                        await event_queue.put(("busy", None))

                watch_task = asyncio.create_task(_watch_client())

                # `text_delta` frames carry the cumulative text of the CURRENT
                # LLM segment (the UI replaces the active text block), so a
                # replayed or duplicated frame is harmless. A new message id
                # starts a new segment; the authoritative `text` frame closes it.
                segment_text = ""
                segment_id = None

                # Node names come from src.agents.architect, which builds the
                # graph — never spelled as literals here. The framework has
                # already renamed the model node once, and getting it wrong is
                # SILENT: the turn runs and checkpoints while the socket goes
                # completely quiet. One definition, asserted against the real
                # compiled graph in tests/test_ws_golden_frames.py.
                def _handle_updates(update: dict) -> List[dict]:
                    nonlocal total_input_tokens, total_output_tokens, segment_text, segment_id
                    frames: List[dict] = []
                    if MODEL_NODE in update:
                        msg = update[MODEL_NODE]["messages"][-1]
                        text = get_clean_content(msg)
                        if text:
                            frames.append({"type": "text", "content": text})
                            segment_text, segment_id = "", None
                        if hasattr(msg, "usage_metadata") and msg.usage_metadata:
                            total_input_tokens += msg.usage_metadata.get("input_tokens", 0)
                            total_output_tokens += msg.usage_metadata.get("output_tokens", 0)
                        if hasattr(msg, "tool_calls") and msg.tool_calls:
                            for tc in msg.tool_calls:
                                tc_id = tc.get("id", "")
                                tc_name = tc.get("name", "unknown")
                                tc_args = tc.get("args", {}) if isinstance(tc.get("args"), dict) else {}
                                if tc_id:
                                    pending_tool_calls[tc_id] = {"name": tc_name, "args": tc_args}
                                log_tool_call(
                                    workspace=workspace,
                                    session_id=session_id,
                                    source="api_ws",
                                    tool=tc_name,
                                    arguments=tc_args,
                                    tool_call_id=tc_id or None,
                                )
                                frames.append({"type": "tool_call", "tool": format_tool_call_for_api(tc)})
                            # Tool boundary → unsynced scratch writes (at
                            # minimum the attempt-log append above). Mark for
                            # the background incremental flush so a mid-turn
                            # instance drain can't lose the turn's files.
                            get_workspace_flusher().mark_dirty(session_id)
                    elif TOOLS_NODE in update:
                        msg = update[TOOLS_NODE]["messages"][-1]
                        result = format_tool_result_for_api(msg.content)
                        call_meta = pending_tool_calls.pop(msg.tool_call_id, {})
                        log_tool_result(
                            workspace=workspace,
                            session_id=session_id,
                            source="api_ws",
                            tool=call_meta.get("name", "unknown"),
                            result=msg.content,
                            status=classify_result_status(result),
                            tool_call_id=msg.tool_call_id,
                            arguments=call_meta.get("args", {}),
                        )
                        frames.append({"type": "tool_result", "tool_call_id": msg.tool_call_id, **result})
                        # The tool has RUN by the time its ToolMessage streams
                        # — its workspace writes are on scratch now; flush.
                        get_workspace_flusher().mark_dirty(session_id)
                    return frames

                agent_error: Optional[Exception] = None
                superseded = False
                delta_gate = 0.0
                try:
                    while True:
                        try:
                            kind, payload = await asyncio.wait_for(
                                event_queue.get(), timeout=_WS_HEARTBEAT_SEC
                            )
                        except asyncio.TimeoutError:
                            # Silent gap (tool still running). This cancels only
                            # the queue read — never the agent stream.
                            await _send({"type": "ping"})
                            continue

                        if kind == "end":
                            break
                        if kind == "error":
                            agent_error = payload
                            break
                        if kind == "stop":
                            stop_requested = True
                            drain_task.cancel()
                            break
                        if kind == "superseded":
                            # A newer message on this thread took over the run.
                            superseded = True
                            break
                        if kind == "disconnect":
                            # Client dropped mid-run. Finish the run headless so
                            # the result lands in the checkpoint; the UI
                            # reconciles via history refetch.
                            client_gone = True
                            continue
                        if kind == "busy":
                            await _send({
                                "type": "error", "code": "busy",
                                "error": "A response is already in progress.",
                            })
                            continue

                        mode, data = payload
                        # First LLM round-trip: the first astream event of the
                        # turn, before any token is forwarded — isolates model
                        # latency from queue/forward overhead. Fires once.
                        if not _first_response_logged:
                            _first_response_logged = True
                            _log_chat_timing(
                                thread_id, turn_id, "first_model_response",
                                elapsed=f"{time.monotonic() - _chat_turn_start:.3f}",
                            )
                        if mode == "messages":
                            chunk, meta = data
                            if (meta or {}).get("langgraph_node") == MODEL_NODE:
                                piece = get_clean_content(chunk)
                                if piece:
                                    chunk_id = getattr(chunk, "id", None)
                                    if chunk_id != segment_id:
                                        segment_id, segment_text = chunk_id, ""
                                        delta_gate = 0.0  # new segment: emit at once
                                    segment_text += piece
                                    # THE number: send->first streamed model text
                                    # token. Fires once; compare turn 1 vs 2+ to
                                    # see implicit prompt caching working.
                                    if not _first_token_logged:
                                        _first_token_logged = True
                                        _log_chat_timing(
                                            thread_id, turn_id, "first_token",
                                            elapsed_since_start=f"{time.monotonic() - _chat_turn_start:.3f}",
                                        )
                                    now = asyncio.get_running_loop().time()
                                    if now - delta_gate >= _WS_DELTA_INTERVAL_SEC:
                                        delta_gate = now
                                        await _send({"type": "text_delta", "content": segment_text})
                        elif mode == "updates":
                            for frame in _handle_updates(data):
                                await _send(frame)
                finally:
                    watch_task.cancel()
                    if not drain_task.done():
                        drain_task.cancel()
                    try:
                        await drain_task
                    except (asyncio.CancelledError, Exception):
                        pass
                    if _ACTIVE_TURNS.get(thread_id) is turn_handle:
                        _ACTIVE_TURNS.pop(thread_id, None)

                if stop_requested:
                    # Close the turn cleanly NOW: write explicit interrupted
                    # results for any dangling tool calls into the checkpoint,
                    # so the conversation history is immediately consistent
                    # instead of being lazily repaired on the next turn.
                    try:
                        snap = await agent_graph.aget_state(config)
                        repairs = [
                            ToolMessage(
                                content="[Stopped by user before this tool finished.]",
                                tool_call_id=tid,
                            )
                            for tid in _pending_tool_call_ids(
                                (snap.values or {}).get("messages") or []
                            )
                        ]
                        if repairs:
                            await agent_graph.aupdate_state(config, {"messages": repairs})
                    except Exception:
                        pass  # the next turn's start-of-turn repair still covers it

                # Fast, correctness-sensitive bookkeeping stays synchronous and
                # BEFORE the terminal frame: local SQLite writes (sub-ms), and
                # the hosted-tier limiter must reflect this turn's usage before
                # the client can possibly send the next message on this same
                # connection, or a rapid back-to-back turn could slip past a
                # cap it should have hit.
                try:
                    if total_input_tokens > 0 or total_output_tokens > 0:
                        current_meta = session_manager.get_session_metadata(session_id, user_id=uid)
                        if current_meta:
                            new_input = current_meta.get("input_tokens", 0) + total_input_tokens
                            new_output = current_meta.get("output_tokens", 0) + total_output_tokens
                            cached = current_meta.get("cached_tokens", 0)
                            new_cost = calculate_cost(new_input, new_output, model_name)
                            session_manager.update_session_stats(session_id, new_input, new_output, cached, new_cost, user_id=uid)

                    # Cap the shared hosted tier: charge THIS turn's tokens/cost to
                    # the limiter so the per-user daily + global ceilings actually
                    # bite (otherwise a free-tier user is effectively uncapped).
                    if llm_key.source == "hosted":
                        limiter = getattr(_LLM_KEY_PROVIDER, "limiter", None)
                        if limiter is not None:
                            turn_cost = calculate_cost(total_input_tokens, total_output_tokens, model_name)
                            limiter.record(uid or "anonymous", total_input_tokens + total_output_tokens, turn_cost)
                except Exception as exc:
                    print(f"[WARN] token/limiter bookkeeping failed: {exc}")

                # Terminal frame goes out NOW — the moment the assistant's turn
                # is logically complete — not after whatever comes next.
                tokens = {"input": total_input_tokens, "output": total_output_tokens}
                if agent_error is not None and _is_recursion_limit_error(agent_error):
                    # The turn hit its step budget mid-task (E6). The work so
                    # far IS saved (checkpoint + workspace); a follow-up turn
                    # resumes from the dangling-tool-call repair above. Send an
                    # honest continue nudge and a REAL done — never the raw
                    # LangGraph error, which reads as a crash and leaves the
                    # thread without a terminal frame.
                    print(f"[INFO] Turn hit the step budget: {agent_error}")
                    await _send({
                        "type": "text",
                        "content": (
                            "I hit this turn's step budget mid-task. Everything "
                            "so far is saved in the workspace — say \"continue\" "
                            "and I'll pick up exactly where I stopped."
                        ),
                    })
                    await _send({"type": "done", "tokens": tokens})
                elif agent_error is not None:
                    print(f"[ERROR] Agent error: {agent_error}")
                    await _send({
                        "type": "error",
                        "error": _friendly_agent_error(
                            agent_error, key_source=getattr(llm_key, "source", None)
                        ),
                    })
                elif stop_requested:
                    # Explicit terminal marker for a user-initiated stop; the
                    # dangling tool calls were closed with interrupted results
                    # right above.
                    await _send({"type": "stopped", "tokens": tokens})
                elif superseded:
                    # Usually the socket is already gone (this run was
                    # orphaned); if a second tab is still attached, tell it
                    # honestly what happened.
                    await _send({
                        "type": "error", "code": "superseded",
                        "error": "A newer message took over this chat.",
                    })
                else:
                    await _send({"type": "done", "tokens": tokens})

                _log_chat_timing(
                    thread_id, turn_id, "turn_end",
                    elapsed=f"{time.monotonic() - _chat_turn_start:.3f}",
                    input_tokens=total_input_tokens,
                    output_tokens=total_output_tokens,
                )

                # Turn-end flush through the write-behind flusher (no-op in
                # self-host). Still non-blocking — awaiting an upload before
                # the terminal frame once held the UI on "Stop" for up to a
                # minute — but now tracked, so the lifespan shutdown drain can
                # finish it. Mid-turn durability came from the per-tool-
                # boundary marks in _handle_updates; this covers the tail
                # after the last tool call (final assistant text, logs).
                get_workspace_flusher().flush_soon(session_id)

                if client_gone:
                    # The socket is dead; nothing more can be received on it.
                    return

    except WebSocketDisconnect:
        print(f"[CHAT] WebSocket disconnected: {session_id}")
    except Exception as e:
        print(f"[ERROR] WebSocket error: {e}")
        try:
            await websocket.send_json({"type": "error", "error": str(e)})
        except:
            pass
    finally:
        # Bind, and unbind in finally — the discipline the job runner had to
        # learn. This context dies with the connection's task, so nothing can
        # read a leftover stamp; releasing it anyway is what keeps the rule one
        # rule instead of a judgement call about which bindings are pooled.
        if _turn_prov_token is not None:
            try:
                reset_agent_provenance(_turn_prov_token)
            except Exception:
                pass


# =============================================================================
# WORKSPACE/ARTIFACTS ENDPOINTS
# =============================================================================

@app.get("/api/workspace/{session_id:path}/files")
async def list_workspace_files(session_id: str, _acl: Optional[str] = Depends(verify_session_access)) -> List[FileInfo]:
    """List all files in the workspace."""
    # F6: the whole body blocks (workspace hydration download+untar, os.listdir,
    # os.stat, manifest read) — run it off the event loop so a slow hydration on
    # one request can't stall every other in-flight request.
    def work() -> List[FileInfo]:
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        # Manifest roles annotate the design files (rtl/tb/sdc/include),
        # keyed by workspace-relative path (nested design files have roles too).
        ignore: List[str] = []
        try:
            with session_scope(SessionContext(session_id=session_id, workspace=workspace)):
                manifest = manifest_mod.read_manifest(workspace, session_id)
            roles = {f.path: f.role for f in manifest.files}
            ignore = manifest.ignore
        except Exception:
            roles = {}

        # Recursive listing under the manifest's exclusion policy (run dirs,
        # dot-dirs, user ignore globs, depth cap). ``path`` is the
        # workspace-relative POSIX path — the same key the manifest uses.
        files = []
        for rel in manifest_mod.iter_workspace_files(workspace, ignore):
            item_path = os.path.join(workspace, rel)
            try:
                stat = os.stat(item_path)
            except OSError:
                continue
            item = os.path.basename(rel)

            # Determine file type
            ext = os.path.splitext(item)[1].lower()
            file_type = "unknown"
            if ext in [".v", ".sv"]:
                file_type = "verilog"
            elif ext == ".yaml":
                file_type = "spec" if "_spec" in item else "yaml"
            elif ext == ".vcd":
                file_type = "waveform"
            elif ext == ".gds":
                file_type = "layout"
            elif ext == ".svg":
                file_type = "schematic"
            elif ext == ".md":
                file_type = "report"

            files.append(FileInfo(
                name=item,
                path=rel,
                type=file_type,
                size=stat.st_size,
                modified=datetime.fromtimestamp(stat.st_mtime).isoformat(),
                role=roles.get(rel),
            ))

        return sorted(files, key=lambda f: f.modified, reverse=True)

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/spec")
async def get_spec(session_id: str, _acl: Optional[str] = Depends(verify_session_access)) -> SpecResponse:
    """Get the latest spec file."""
    def work() -> SpecResponse:  # F6: hydration + listdir + file read off-thread
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        # Recursive under the manifest exclusion policy (nested specs count too).
        spec_files = sorted(
            [f for f in manifest_mod.iter_workspace_files(workspace) if f.endswith("_spec.yaml")],
            key=lambda x: os.path.getmtime(os.path.join(workspace, x)),
            reverse=True
        )

        if not spec_files:
            raise HTTPException(status_code=404, detail="No spec files found")

        spec_file = spec_files[0]
        spec_path = os.path.join(workspace, spec_file)

        with open(spec_path, "r") as f:
            content = f.read()

        try:
            parsed = yaml.safe_load(content)
        except:
            parsed = None

        return SpecResponse(
            filename=spec_file,
            content=content,
            parsed=parsed
        )

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/code")
async def get_code_files(session_id: str, _acl: Optional[str] = Depends(verify_session_access)) -> List[CodeFile]:
    """Get all Verilog/SystemVerilog files."""
    def work() -> List[CodeFile]:  # F6: hydration + listdir + file reads off-thread
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        # Manifest-driven, recursive: code files = manifest files with code roles
        # (rtl/tb/include) + any .v/.sv the exclusion-aware scan found. ``filename``
        # is the workspace-relative POSIX path (the frontend keys code tabs by it).
        try:
            with session_scope(SessionContext(session_id=session_id, workspace=workspace)):
                manifest = manifest_mod.read_manifest(workspace, session_id)
            rels = {f.path for f in manifest.files if f.role in ("rtl", "tb", "include")}
            ignore = manifest.ignore
        except Exception:
            rels, ignore = set(), []
        rels.update(
            rel for rel in manifest_mod.iter_workspace_files(workspace, ignore)
            if rel.lower().endswith((".v", ".sv"))
        )

        result = []
        for filename in sorted(rels):
            full = os.path.join(workspace, filename)
            if not os.path.isfile(full):
                continue
            with open(full, "r", errors='ignore') as f:
                content = f.read()

            lang = "systemverilog" if filename.endswith((".sv", ".svh")) else "verilog"
            result.append(CodeFile(filename=filename, content=content, language=lang))

        return result

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/code/{filename:path}")
async def get_code_file(session_id: str, filename: str, _acl: Optional[str] = Depends(verify_session_access)) -> CodeFile:
    """Get a specific code file."""
    def work() -> CodeFile:  # F6: hydration + file read off-thread
        workspace = _resolve_workspace(session_id)
        file_path = os.path.join(workspace, filename)

        if not os.path.exists(file_path):
            raise HTTPException(status_code=404, detail="File not found")

        if not is_within(workspace, file_path):
            raise HTTPException(status_code=403, detail="Access denied")

        with open(file_path, "r", errors='ignore') as f:
            content = f.read()

        lang = "systemverilog" if filename.endswith((".sv", ".svh")) else "verilog"
        return CodeFile(filename=filename, content=content, language=lang)

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/waveforms")
async def list_waveform_files(session_id: str, _acl: Optional[str] = Depends(verify_session_access)) -> List[str]:
    """List every VCD file in the workspace, recursively.

    Returns workspace-relative POSIX paths (not bare names) so a nested dump
    under ``sim_runs/<id>/`` is both listed AND fetchable via the sibling
    ``/waveform/{filename:path}`` route. A non-recursive ``os.listdir`` used to
    hide every sim-run VCD. Read-only: a plain walk, no row materialization.
    ``iter_workspace_files`` is deliberately NOT used here — it prunes
    ``sim_runs``/``synth_runs``, which is exactly where these VCDs live.
    """
    def work() -> List[str]:  # F6: hydration + walk off-thread
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        vcds: List[str] = []
        for dirpath, dirnames, filenames in os.walk(workspace):
            dirnames[:] = [
                d for d in dirnames
                if d not in ("__pycache__", "node_modules") and not d.startswith(".")
            ]
            for name in filenames:
                if name.endswith(".vcd"):
                    rel = os.path.relpath(os.path.join(dirpath, name), workspace)
                    vcds.append(rel.replace(os.sep, "/"))
        vcds.sort()
        return vcds

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/waveform/{filename:path}")
async def get_waveform_data(session_id: str, filename: str, _acl: Optional[str] = Depends(verify_session_access)):
    """Get parsed VCD waveform data."""
    # F6: hydration + the VCD parse are both blocking — run them off the loop.
    workspace = await asyncio.to_thread(_resolve_workspace, session_id)
    vcd_path = os.path.join(workspace, filename)

    if not os.path.exists(vcd_path):
        raise HTTPException(status_code=404, detail="File not found")

    if not is_within(workspace, vcd_path):
        raise HTTPException(status_code=403, detail="Access denied")

    parsed = await asyncio.to_thread(_parse_vcd_file, vcd_path, filename)
    # A terminal run's VCD never changes — let the browser cache the (expensive)
    # parsed payload forever; loose/root VCDs stay uncached.
    cache_control = await asyncio.to_thread(workspace_fs.artifact_cache_control, workspace, vcd_path)
    return JSONResponse(parsed, headers={"Cache-Control": cache_control})


# VCDVCD loads the ENTIRE dump into memory and we serialize per-signal
# transitions to JSON, so an oversized VCD stalls the request thread and blows
# up the response. Cap BEFORE parsing and return an honest "too large" signal
# (mirroring workspace_fs.read_smart_file's text cap) — the viewer offers the
# raw download instead. Sim-tool VCDs are KB-MB; the "open any workspace VCD"
# feature is what makes a hundreds-of-MB dump reachable.
VCD_PARSE_CAP = 25_000_000  # 25 MB


def _parse_vcd_file(vcd_path: str, filename: str) -> dict:
    """Parse a VCD into the viewer payload (blocking; run via asyncio.to_thread)."""
    try:
        size = os.path.getsize(vcd_path)
    except OSError:
        size = 0
    if size > VCD_PARSE_CAP:
        # Honest too-large payload: same key shape as the success path so the
        # viewer can branch on ``tooLarge`` without crashing on missing fields.
        return {
            "filename": filename,
            "tooLarge": True,
            "size": size,
            "endtime": None,
            "timescale": None,
            "unitSeconds": None,
            "signalCount": 0,
            "signals": [],
        }
    try:
        from vcdvcd import VCDVCD

        vcd = VCDVCD(vcd_path)
        signals = vcd.get_signals()
        endtime = vcd.endtime
        # Resolve the VCD time unit so the frontend can place a failure cursor
        # (which is given in ns) at the right x — VCDs dump in their own ticks
        # (ps when the TB declares `timescale 1ns/1ps`, otherwise raw).
        timescale = None
        unit_seconds = None
        _UNIT_S = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}
        try:
            ts = getattr(vcd, "timescale", None)
            if isinstance(ts, dict):
                unit = str(ts.get("unit") or "").lower()
                mag = float(ts.get("magnitude") or 1)
                if unit in _UNIT_S:
                    unit_seconds = mag * _UNIT_S[unit]
                    timescale = f"{int(mag) if mag == int(mag) else mag}{unit}"
            elif ts:
                timescale = str(ts)
        except Exception:
            timescale = None
            unit_seconds = None

        # Parse signals, PRESERVING hierarchy (scope path), width, and x/z state
        # so the viewer can build a scope tree and show unknowns — not the old
        # leaf-only/collapsed view that lost the dut.* vs tb.* distinction.
        signal_data = []
        seen = set()
        for sig_name in signals[:128]:
            if sig_name in seen:
                continue
            seen.add(sig_name)
            try:
                sig = vcd[sig_name]
                tv = sig.tv
                width = int(getattr(sig, "size", 1) or 1)

                # full_name like "counter_tb.dut.count[7:0]" → scope/leaf/bus-range
                base = sig_name.rsplit("[", 1)[0]
                parts = base.split(".")
                leaf = parts[-1]
                scope = ".".join(parts[:-1]) if len(parts) > 1 else ""

                times, values, values_str, x_flags = [], [], [], []
                for t, v in tv:
                    times.append(t)
                    s = str(v).lower()
                    has_x = ("x" in s) or ("z" in s)
                    x_flags.append(has_x)
                    values_str.append(str(v))
                    try:
                        cleaned = s.replace("x", "0").replace("z", "0")
                        values.append(int(cleaned, 2) if cleaned else 0)
                    except ValueError:
                        values.append(0)

                signal_data.append({
                    "name": leaf,
                    "full_name": sig_name,
                    "scope": scope,
                    "width": width,
                    "isBus": width > 1,
                    "times": times,
                    "values": values,
                    "valuesStr": values_str,
                    "xFlags": x_flags,
                })
            except Exception:
                continue

        # Stable, hierarchy-aware ordering: by scope depth then name.
        signal_data.sort(key=lambda s: (s["scope"].count("."), s["scope"], s["name"]))

        return {
            "filename": filename,
            "tooLarge": False,
            "size": size,
            "endtime": endtime,
            "timescale": timescale,
            "unitSeconds": unit_seconds,  # seconds per VCD tick (None/1.0 = unknown)
            "signalCount": len(signal_data),
            "signals": signal_data,
        }

    except ImportError:
        raise HTTPException(status_code=500, detail="vcdvcd library not installed")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/workspace/{session_id:path}/synthesis-runs", response_model=List[SynthesisRunResponse])
async def get_synthesis_runs(session_id: str, _acl: Optional[str] = Depends(verify_session_access)):
    """List synthesis runs for a workspace."""
    def work():  # F6: hydration + index read off-thread
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        return [SynthesisRunResponse(**item) for item in list_synthesis_runs(workspace)]

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/report", response_model=ReportResponse)
async def get_report(session_id: str, run_id: Optional[str] = Query(default=None), _acl: Optional[str] = Depends(verify_session_access)) -> ReportResponse:
    """Get the latest available report or a report for a specific synthesis run."""
    def work() -> ReportResponse:  # F6: hydration + report read off-thread
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        report_path, resolved_run_id = resolve_report_path(workspace, run_id=run_id)
        if not report_path:
            raise HTTPException(status_code=404, detail="No report found")

        with open(report_path, "r", encoding="utf-8") as f:
            content = f.read()

        return ReportResponse(filename=os.path.basename(report_path), content=content, run_id=resolved_run_id)

    return await asyncio.to_thread(work)


@app.post("/api/workspace/{session_id:path}/report/generate", response_model=ReportResponse)
async def generate_report(session_id: str, run_id: Optional[str] = Query(default=None), _acl: Optional[str] = Depends(verify_session_access)) -> ReportResponse:
    """Generate a design report for the selected synthesis run or latest available run."""
    # F6: report generation (+ the hosted sync it triggers) is blocking — off the loop.
    def work() -> ReportResponse:
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        try:
            report_path = save_design_report(workspace, run_id=run_id)
            with open(report_path, "r", encoding="utf-8") as f:
                content = f.read()

            # Persist the freshly-written report back to object storage so a later
            # read on a different/cold instance can see it (hosted only; self-host
            # writes are already in-place). Mirrors the action router's sync.
            if get_settings().hosted:
                get_workspace_provider().sync(session_id)

            resolved_run_id = None
            report_dir = os.path.dirname(report_path)
            if os.path.basename(report_path) == "design_report.md" and os.path.realpath(report_dir) != os.path.realpath(workspace):
                resolved_run_id = os.path.basename(report_dir)

            return ReportResponse(filename=os.path.basename(report_path), content=content, run_id=resolved_run_id)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/layouts")
async def list_layout_files(session_id: str, _acl: Optional[str] = Depends(verify_session_access)) -> Dict[str, List[str]]:
    """GDS files on disk, plus any GDS the split manifest lists but that is absent.

    ``missing_binaries`` distinguishes "this run never produced a GDS" (empty
    layouts AND empty missing) from "the split-out GDS was never fetched" (empty
    layouts but a non-empty missing list from ``.sc_binaries.json``), so the
    viewer can say the honest thing (§3D). Paths are workspace-relative.
    """
    def work() -> Dict[str, List[str]]:  # F6: hydration + os.walk off-thread
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        gds_files = []
        for root, dirs, files in os.walk(workspace):
            # Run dirs stay (GDS lives in synth_runs); a git checkout's .git,
            # venvs and node_modules are never walked (self-host attach).
            dirs[:] = [d for d in dirs
                       if d not in ("__pycache__", "node_modules") and not d.startswith(".")]
            for f in files:
                if f.endswith(".gds"):
                    rel_path = os.path.relpath(os.path.join(root, f), workspace)
                    gds_files.append(rel_path)

        # GDS entries recorded in the split manifest but not present on disk.
        missing_binaries: List[str] = []
        manifest_path = os.path.join(workspace, ".sc_binaries.json")
        if os.path.isfile(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as mf:
                    manifest = json.load(mf)
                for entry in (manifest.get("files") or []):
                    rel = entry.get("path") or ""
                    if not rel.lower().endswith(".gds"):
                        continue
                    if not os.path.isfile(os.path.join(workspace, rel.replace("/", os.sep))):
                        missing_binaries.append(rel)
            except (OSError, json.JSONDecodeError, AttributeError):
                pass

        return {"layouts": gds_files, "missing_binaries": missing_binaries}

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/layout/{filename:path}")
async def get_layout_svg(session_id: str, filename: str, _acl: Optional[str] = Depends(verify_session_access)):
    """Best-effort GDS→SVG for the layout viewer.

    Prefers a pre-rendered ``<file>.svg`` next to the GDS; otherwise renders the
    top cell with gdstk (bounded by a polygon cap). Full layout rendering of
    large designs is a Phase-2 concern, so this degrades to a structured error
    the viewer shows gracefully rather than failing the request.
    """
    # F6: hydration + the (potentially heavy) gdstk render run off the loop.
    # A terminal run's GDS never changes — cache the rendered SVG immutably.
    cache_holder = {"cc": workspace_fs.CACHE_NO_STORE}

    def work():
        workspace = _resolve_workspace(session_id)
        gds_path = os.path.join(workspace, filename)
        if not is_within(workspace, gds_path):
            raise HTTPException(status_code=403, detail="Access denied")
        if not os.path.exists(gds_path):
            raise HTTPException(status_code=404, detail="Layout not found")
        cache_holder["cc"] = workspace_fs.artifact_cache_control(workspace, gds_path)

        # 1) pre-rendered SVG sidecar
        sidecar = gds_path + ".svg"
        if os.path.exists(sidecar):
            with open(sidecar, "r", encoding="utf-8", errors="ignore") as f:
                return {"svg": f.read(), "cell_name": os.path.basename(filename), "cached": True}

        # 2) render with gdstk if available
        try:
            import gdstk  # type: ignore
        except Exception:
            return {"error": "unsupported", "message": "Layout rendering needs gdstk (Phase 2). No pre-rendered SVG found.", "cell_name": ""}

        import tempfile

        try:
            lib = gdstk.read_gds(gds_path)
            top = lib.top_level()
            if not top:
                return {"error": "render_failed", "message": "No top cell in GDS.", "cell_name": ""}
            # Render the largest top cell (the real design, not an empty wrapper).
            cell = max(top, key=lambda c: len(c.get_polygons()))
            polygon_count = len(cell.get_polygons())
            if polygon_count > 2_000_000:
                return {"error": "too_large", "message": "Layout too large to render inline.", "cell_name": cell.name}
            # gdstk's Cell only exposes write_svg(outfile, ...) (no in-memory svg()).
            # Render to a temp file, read it back, and return the markup inline.
            with tempfile.TemporaryDirectory() as tmp:
                out = os.path.join(tmp, "layout.svg")
                cell.write_svg(out, scaling=10.0, background="#0b0e14")
                with open(out, "r", encoding="utf-8", errors="ignore") as f:
                    svg = f.read()
            return {"svg": svg, "cell_name": cell.name, "polygon_count": polygon_count}
        except Exception as e:
            return {"error": "render_failed", "message": str(e), "cell_name": ""}

    payload = await asyncio.to_thread(work)
    return JSONResponse(payload, headers={"Cache-Control": cache_holder["cc"]})


@app.get("/api/workspace/{session_id:path}/schematics")
async def list_schematic_files(session_id: str, _acl: Optional[str] = Depends(verify_session_access)) -> List[str]:
    """List SVG schematic files in the workspace."""
    def work() -> List[str]:  # F6: hydration + listdir off-thread
        workspace = _resolve_workspace(session_id)
        if not os.path.exists(workspace):
            raise HTTPException(status_code=404, detail="Session not found")

        return [f for f in os.listdir(workspace) if f.endswith(".svg") and not f.endswith(".gds.svg")]

    return await asyncio.to_thread(work)


@app.get("/api/workspace/{session_id:path}/file/{filename:path}")
async def get_file_content(
    session_id: str,
    filename: str,
    raw: bool = Query(default=False),
    _acl: Optional[str] = Depends(verify_session_access),
):
    """File content with honest binary/size handling.

    Default: JSON ``{filename, content, size, binary, tooLarge}`` — content is
    null (never lossy garbage) for binary or oversized files. ``?raw=1``
    streams the raw bytes as a download (the VCD/GDS/netlist escape hatch).
    Terminal-run artifacts get immutable cache headers (their bytes can never
    change); everything else is no-store.
    """
    def resolve():  # F6: hydration + stat off-thread
        workspace = _resolve_workspace(session_id)
        file_path = os.path.join(workspace, filename)

        if not os.path.exists(file_path) or not os.path.isfile(file_path):
            raise HTTPException(status_code=404, detail="File not found")

        # Security check - ensure file is within workspace
        if not is_within(workspace, file_path):
            raise HTTPException(status_code=403, detail="Access denied")

        return workspace, file_path, workspace_fs.artifact_cache_control(workspace, file_path)

    workspace, file_path, cache_control = await asyncio.to_thread(resolve)

    if raw:
        return FileResponse(
            file_path,
            filename=os.path.basename(filename),
            headers={"Cache-Control": cache_control},
        )

    payload = await asyncio.to_thread(workspace_fs.read_smart_file, workspace, file_path, filename)
    return JSONResponse(payload, headers={"Cache-Control": cache_control})


# =============================================================================
# ACTION LAYER  (manifest + IDE-first buttons + unified runs)
#   Implemented as a standalone router so it has no dependency on the agent
#   stack — see src/api/actions.py. Both the human (these endpoints) and the
#   agent (the @tool wrappers) drive the identical tool functions underneath.
# =============================================================================

# Resolve workspaces through the active WorkspaceProvider — NOT
# session_manager.get_workspace_path. In hosted mode the provider materializes
# the session's object-storage tarball into local scratch and returns THAT path,
# which is exactly the directory `sync_workspace` persists back; using the local
# base_dir here instead would write to one directory and upload another, silently
# dropping every save/upload/sim/synth output. Locally the provider returns the
# same workspace/<sid> directory, so self-host behaviour is unchanged. This
# mirrors the WebSocket agent path (see `_ws_provider.workspace_for` above).
app.include_router(build_actions_router(
    lambda sid: get_workspace_provider().workspace_for(sid),
    get_identity=get_identity,
    require_signed_in=require_signed_in,
    require_owned=_require_owned,
    sync_workspace=(lambda sid: get_workspace_provider().sync(sid)) if get_settings().hosted else None,
))


# =============================================================================
# HEALTH CHECK
# =============================================================================

@app.get("/api/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "version": "1.0.0",
        "workspace": WORKSPACE_DIR,
        "sessions": len(session_manager.get_all_sessions())
    }


# =============================================================================
# MAIN
# =============================================================================

if __name__ == "__main__":
    # `python api.py` is the plain local run. No auto-reload: the reloader
    # watches the working directory, which includes workspace/, so every file
    # the agent writes would restart the server mid-turn. For backend
    # development, run `uvicorn api:app --reload --reload-dir src` instead.
    # Loopback only: self-host has no auth. The Docker entrypoint binds
    # 0.0.0.0 itself.
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
