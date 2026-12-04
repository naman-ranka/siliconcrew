"""Remote-MCP auth core + transport middleware (Phase 2 — WorkOS).

Framework-light: exercises ``src.platform_engines.mcp_auth`` and the hosted-only
Starlette middleware directly (no LangChain / no mcp_server import), so it runs in
every CI lane. The mcp_server-level wiring (local stays authless, per-request
identity reaches ``call_tool``, two-user isolation) lives in
``test_mcp_remote_auth.py`` behind a langgraph import-skip.

Everything here mirrors the deployed wiring: CORS outermost, the WorkOS bearer
middleware inside it, the RFC 9728 metadata route public. The static staging test
bearer is used as the signed-in seam — no live WorkOS needed.
"""
from dataclasses import dataclass, field

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from src.platform_engines import mcp_auth as M
from src.platform_engines.identity import AuthError, Identity, WorkOSVerifier


# --- fakes ------------------------------------------------------------------


@dataclass
class FakeSettings:
    hosted: bool = True
    test_bearer_token: str = ""
    workos_issuer: str = "https://api.workos.com/sso/issuer/client_x"
    workos_jwks_url: str = "https://api.workos.com/sso/jwks/client_x"
    workos_audience: str = "https://mcp.siliconcrew.app/mcp"
    workos_client_id: str = "client_x"
    workos_authkit_domain: str = ""
    workos_api_key: str = ""
    mcp_authorization_server: str = "https://api.workos.com/sso/issuer/client_x"
    mcp_issuer: str = "https://api.workos.com/sso/issuer/client_x"
    mcp_jwks_url: str = "https://api.workos.com/sso/jwks/client_x"
    mcp_resource_url: str = "https://mcp.siliconcrew.app/mcp"
    mcp_scopes_supported: tuple[str, ...] = ("mcp",)

    @property
    def workos_configured(self) -> bool:
        return bool(self.workos_issuer and self.workos_jwks_url)

    @property
    def mcp_auth_configured(self) -> bool:
        return bool(self.mcp_issuer and self.mcp_jwks_url)


def _claims_for(token: str) -> dict:
    """Stand-in for WorkOS JWKS verification: token == sub (e.g. 'alice')."""
    if not token or token == "invalid":
        raise AuthError("invalid_token", "bad token")
    return {"sub": token, "email": f"{token}@example.com"}


def _verifier() -> WorkOSVerifier:
    return WorkOSVerifier(
        issuer="iss", audience="aud", jwks_url="jwks", _verify_fn=_claims_for
    )


# --- WorkOSVerifier: claims -> Identity -------------------------------------


def test_workos_verifier_maps_subject_to_workos_user_id():
    ident = _verifier().verify("alice")
    assert ident.user_id == "workos_alice"
    assert ident.email == "alice@example.com"
    assert ident.provider == "workos" and not ident.anonymous


def test_workos_verifier_rejects_missing_subject():
    v = WorkOSVerifier("i", "a", "j", _verify_fn=lambda t: {"email": "x@y.z"})
    with pytest.raises(AuthError) as ei:
        v.verify("tok")
    assert ei.value.code == "invalid_token"


# --- WorkOSVerifier real-crypto: audience optional (web) vs required (MCP) ---
# AuthKit web tokens carry NO `aud`; MCP tokens are audience-bound to the
# registered resource. The verifier must accept the former (audience unset) and
# require a match on the latter (audience set). Round-trips real RS256 tokens,
# bypassing only the network JWKS fetch.

ISS = "https://api.workos.com/user_management/client_x"


def _rsa_signed(payload: dict):
    from cryptography.hazmat.primitives.asymmetric import rsa
    import jwt

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = jwt.encode(payload, key, algorithm="RS256")
    return token, key.public_key()


def _verifier_with_key(public_key, *, audience=""):
    from types import SimpleNamespace

    v = WorkOSVerifier(issuer=ISS, audience=audience, jwks_url="unused")
    # Bypass only the key transport (file-cached JWKS; identity._signing_key_for).
    v._signing_key_for = lambda _t: SimpleNamespace(key=public_key)
    return v


def test_verifier_accepts_web_token_without_aud_when_audience_unset():
    token, pub = _rsa_signed({"sub": "user_01", "email": "u@x.io", "iss": ISS})
    ident = _verifier_with_key(pub, audience="").verify(token)  # web: no audience
    assert ident.user_id == "workos_user_01" and ident.email == "u@x.io"


def test_verifier_requires_aud_on_mcp_when_audience_set():
    res = "https://mcp.siliconcrew.app/mcp"
    # MCP audience configured but the token has no aud -> rejected.
    token, pub = _rsa_signed({"sub": "user_01", "iss": ISS})
    with pytest.raises(AuthError):
        _verifier_with_key(pub, audience=res).verify(token)
    # Audience-bound token matching the resource -> accepted.
    token2, pub2 = _rsa_signed({"sub": "user_01", "iss": ISS, "aud": res})
    assert _verifier_with_key(pub2, audience=res).verify(token2).user_id == "workos_user_01"
    # Wrong audience -> rejected.
    token3, pub3 = _rsa_signed({"sub": "user_01", "iss": ISS, "aud": "https://other/mcp"})
    with pytest.raises(AuthError):
        _verifier_with_key(pub3, audience=res).verify(token3)


def test_verifier_rejects_wrong_issuer():
    token, pub = _rsa_signed({"sub": "user_01", "iss": "https://evil.example/"})
    with pytest.raises(AuthError):
        _verifier_with_key(pub, audience="").verify(token)


# --- resolve_bearer_identity: strict, no anonymous-degrade ------------------


def test_resolve_valid_workos_token():
    ident = M.resolve_bearer_identity("bob", settings=FakeSettings(), verifier=_verifier())
    assert ident.user_id == "workos_bob"


def test_resolve_static_test_bearer_is_test_identity():
    s = FakeSettings(test_bearer_token="s3cret")
    ident = M.resolve_bearer_identity("s3cret", settings=s, verifier=_verifier())
    assert ident.user_id == "test-bot" and not ident.anonymous


def test_resolve_missing_token_raises_no_anonymous():
    with pytest.raises(AuthError) as ei:
        M.resolve_bearer_identity(None, settings=FakeSettings(), verifier=_verifier())
    assert ei.value.code == "missing_token"


def test_resolve_invalid_token_raises():
    with pytest.raises(AuthError):
        M.resolve_bearer_identity("invalid", settings=FakeSettings(), verifier=_verifier())


def test_resolve_unconfigured_server_raises():
    # No verifier and no test bearer: fail closed, never anonymous.
    s = FakeSettings(
        workos_issuer="",
        workos_jwks_url="",
        workos_audience="",
        mcp_authorization_server="",
        mcp_issuer="",
        mcp_jwks_url="",
    )
    with pytest.raises(AuthError) as ei:
        M.resolve_bearer_identity("tok", settings=s, verifier=None)
    assert ei.value.code == "auth_unconfigured"


# --- RFC 9728 metadata ------------------------------------------------------


def test_protected_resource_metadata_names_workos_issuer():
    doc = M.protected_resource_metadata(settings=FakeSettings())
    assert doc["authorization_servers"] == ["https://api.workos.com/sso/issuer/client_x"]
    assert doc["resource"] == "https://mcp.siliconcrew.app/mcp"
    assert doc["resource_name"] == "SiliconCrew"
    assert "mcp" in doc["scopes_supported"]
    assert doc["jwks_uri"] == "https://api.workos.com/sso/jwks/client_x"


def test_protected_resource_metadata_can_name_authkit_oauth_server():
    doc = M.protected_resource_metadata(
        settings=FakeSettings(
            mcp_authorization_server="https://tenant.authkit.app",
            mcp_issuer="https://tenant.authkit.app",
            mcp_jwks_url="https://tenant.authkit.app/oauth2/jwks",
            mcp_scopes_supported=("openid", "email", "profile", "offline_access"),
        )
    )
    assert doc["authorization_servers"] == ["https://tenant.authkit.app"]
    assert doc["jwks_uri"] == "https://tenant.authkit.app/oauth2/jwks"
    assert doc["scopes_supported"] == ["openid", "email", "profile", "offline_access"]


def test_mcp_verifier_uses_mcp_issuer_not_web_issuer():
    s = FakeSettings(
        workos_issuer="https://api.workos.com/user_management/client_x",
        workos_jwks_url="https://api.workos.com/sso/jwks/client_x",
        mcp_issuer="https://tenant.authkit.app",
        mcp_jwks_url="https://tenant.authkit.app/oauth2/jwks",
    )
    v = M.build_workos_verifier(s)
    assert v._issuer == "https://tenant.authkit.app"
    assert v._jwks_url == "https://tenant.authkit.app/oauth2/jwks"


@pytest.mark.asyncio
async def test_complete_workos_standalone_connect_posts_signed_in_user():
    seen = {}

    async def fake_post(url, payload, bearer):
        seen.update({"url": url, "payload": payload, "bearer": bearer})
        return {"redirect_uri": "https://tenant.authkit.app/oauth2/resume"}

    result = await M.complete_workos_standalone_connect(
        "ext_123",
        Identity(user_id="workos_user_123", email="u@example.com", provider="workos"),
        settings=FakeSettings(workos_api_key="sk_test"),
        http_post_json=fake_post,
    )
    assert result == {"redirect_uri": "https://tenant.authkit.app/oauth2/resume"}
    assert seen["url"] == "https://api.workos.com/authkit/oauth2/complete"
    assert seen["bearer"] == "sk_test"
    assert seen["payload"]["external_auth_id"] == "ext_123"
    assert seen["payload"]["user"]["id"] == "workos_user_123"
    assert seen["payload"]["user"]["email"] == "u@example.com"


@pytest.mark.asyncio
async def test_complete_workos_standalone_connect_requires_api_key():
    with pytest.raises(AuthError) as ei:
        await M.complete_workos_standalone_connect(
            "ext_123",
            Identity(user_id="workos_user_123", email="u@example.com", provider="workos"),
            settings=FakeSettings(workos_api_key=""),
            http_post_json=lambda *_: {"redirect_uri": "unused"},
        )
    assert ei.value.code == "auth_unconfigured"


# --- middleware integration (mirrors deployed transport wiring) -------------


def _app(settings: FakeSettings):
    """Starlette app shaped like the hosted MCP transport: CORS → auth → routes.

    The ``/echo`` route stands in for the MCP handler, reading the per-request
    identity off ``request.state`` exactly as ``call_tool`` does via
    the handler ctx's ``request.state``.
    """

    async def echo(request):
        ident = getattr(request.state, M.MCP_IDENTITY_STATE_KEY, None)
        return PlainTextResponse(ident.user_id if ident else "NONE")

    async def metadata(request):
        return JSONResponse(M.protected_resource_metadata(settings=settings))

    return Starlette(
        routes=[
            Route("/echo", echo),
            Route(M.PROTECTED_RESOURCE_PATH, metadata),
        ],
        middleware=[
            Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]),
            Middleware(M.HostedMCPAuthMiddleware, settings=settings, verifier=_verifier()),
        ],
    )


def test_valid_token_passes_and_stashes_identity():
    client = TestClient(_app(FakeSettings()))
    r = client.get("/echo", headers={"Authorization": "Bearer alice"})
    assert r.status_code == 200 and r.text == "workos_alice"


def test_two_users_resolve_to_distinct_identities():
    client = TestClient(_app(FakeSettings()))
    a = client.get("/echo", headers={"Authorization": "Bearer alice"})
    b = client.get("/echo", headers={"Authorization": "Bearer bob"})
    assert a.text == "workos_alice" and b.text == "workos_bob"
    assert a.text != b.text  # strict per-request isolation


def test_missing_token_is_401_with_www_authenticate_pointer():
    client = TestClient(_app(FakeSettings()))
    r = client.get("/echo")
    assert r.status_code == 401
    www = r.headers["www-authenticate"]
    assert www.startswith("Bearer")
    assert "resource_metadata=" in www
    assert M.PROTECTED_RESOURCE_PATH in www


def test_invalid_token_is_401():
    client = TestClient(_app(FakeSettings()))
    r = client.get("/echo", headers={"Authorization": "Bearer invalid"})
    assert r.status_code == 401


def test_metadata_route_is_public_and_names_issuer():
    client = TestClient(_app(FakeSettings()))
    r = client.get(M.PROTECTED_RESOURCE_PATH)  # no auth header
    assert r.status_code == 200
    assert r.json()["authorization_servers"] == ["https://api.workos.com/sso/issuer/client_x"]


def test_options_preflight_not_challenged():
    client = TestClient(_app(FakeSettings()))
    r = client.options(
        "/echo",
        headers={
            "Origin": "https://claude.ai",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert r.status_code < 400  # CORS preflight answered, not 401


def test_static_test_bearer_authenticates_over_transport():
    s = FakeSettings(test_bearer_token="staging-secret")
    client = TestClient(_app(s))
    r = client.get("/echo", headers={"Authorization": "Bearer staging-secret"})
    assert r.status_code == 200 and r.text == "test-bot"


# --- the load-bearing invariant: middleware -> transport handoff ------------


def test_scope_state_is_shared_between_request_objects():
    """The middleware stashes identity on ``scope['state']``; the MCP transport
    builds a *fresh* ``Request`` from the same scope. This asserts both Request
    objects see the same state — the exact mechanism that carries per-request
    identity into ``call_tool`` (the handler ctx's request.state)."""
    from starlette.requests import Request

    scope = {"type": "http", "headers": [], "method": "GET", "path": "/mcp"}

    async def _noop():
        return {"type": "http.request"}

    middleware_request = Request(scope, _noop)
    ident = Identity(user_id="workos_zoe", provider="workos")
    setattr(middleware_request.state, M.MCP_IDENTITY_STATE_KEY, ident)

    # Transport reconstructs its own Request from the same scope.
    transport_request = Request(scope, _noop)
    seen = getattr(transport_request.state, M.MCP_IDENTITY_STATE_KEY, None)
    assert seen is ident and seen.user_id == "workos_zoe"
