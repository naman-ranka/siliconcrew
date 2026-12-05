"""UI review P0 #3: a new chat must default to a model this request can run.

``GET /api/models`` advertised ``default: gemini-3.1-flash-lite`` even when that
model was ``available: False`` (only an Anthropic key configured), so every new
session — and every forked example — started on a model that cannot send.
"""
import asyncio

import pytest

pytest.importorskip("fastapi")

import api
from src.model_catalog import DEFAULT_MODEL
from src.platform_engines.identity import Identity


def _list(monkeypatch, usable, free=frozenset()):
    monkeypatch.setattr(api, "_usable_providers", lambda identity: set(usable))
    monkeypatch.setattr(api, "_free_tier_models", lambda: set(free))
    return asyncio.run(api.list_models(identity=None))


def _available(body):
    return {m["id"] for m in body["models"] if m["available"]}


def test_only_anthropic_key_defaults_to_an_anthropic_model(monkeypatch):
    body = _list(monkeypatch, {"anthropic"})
    assert DEFAULT_MODEL not in _available(body)
    assert body["default"] in _available(body)
    # The everyday (balanced) model, not the most expensive one.
    assert body["default"] == "claude-sonnet-5-5"


def test_only_openai_key_defaults_to_openai_balanced(monkeypatch):
    body = _list(monkeypatch, {"openai"})
    assert body["default"] == "gpt-5.6-terra"


def test_configured_default_wins_when_runnable(monkeypatch):
    body = _list(monkeypatch, {"gemini", "anthropic"})
    assert body["default"] == DEFAULT_MODEL


def test_hosted_free_tier_keeps_the_free_default(monkeypatch):
    """Hosted keyless users: the platform key serves the free model, which
    stays the default exactly as before."""
    body = _list(monkeypatch, set(), free={DEFAULT_MODEL})
    assert body["default"] == DEFAULT_MODEL
    # ...and a hosted user who added an Anthropic key still keeps the free one.
    body = _list(monkeypatch, {"anthropic"}, free={DEFAULT_MODEL})
    assert body["default"] == DEFAULT_MODEL


def test_no_key_at_all_keeps_the_configured_default(monkeypatch):
    body = _list(monkeypatch, set())
    assert _available(body) == set()
    assert body["default"] == DEFAULT_MODEL


def test_pick_falls_back_to_first_available_without_a_balanced_model():
    models = [
        {"id": DEFAULT_MODEL, "tier": "fast", "available": False},
        {"id": "a-fast", "tier": "fast", "available": True},
        {"id": "a-capable", "tier": "capable", "available": True},
    ]
    assert api._pick_default_model(models) == "a-fast"


def test_fork_starts_on_the_callers_runnable_default(monkeypatch):
    """A forked example's session model is the same default /api/models
    advertises, so its first chat can send."""
    monkeypatch.setattr(api, "_usable_providers", lambda identity: {"anthropic"})
    monkeypatch.setattr(api, "_free_tier_models", lambda: set())
    seen = {}

    def fake_fork(session_manager, template_id, **kwargs):
        seen.update(kwargs)
        return "forked-1"

    monkeypatch.setattr(api.templates_mod, "fork_from_template", fake_fork)
    out = asyncio.run(api.fork_template("uart_core", identity=Identity(user_id="u1")))
    assert out.sessionId == "forked-1"
    assert seen["model_name"] == "claude-sonnet-5-5"


def test_fork_from_template_persists_the_given_model(tmp_path):
    import os

    from src.utils import templates as templates_mod
    from src.utils.session_manager import SessionManager

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    mgr = SessionManager(base_dir=str(tmp_path / "ws"), db_path=str(tmp_path / "meta.db"))
    sid = templates_mod.fork_from_template(
        mgr, "sync_fifo", user_id=None, model_name="claude-sonnet-5-5",
        examples_dir=os.path.join(repo, "examples"),
    )
    assert mgr.get_session_metadata(sid)["model_name"] == "claude-sonnet-5-5"


# ---- the operator's DEFAULT_MODEL env is "the configured default" ----------

def test_env_default_model_wins_when_runnable(monkeypatch):
    """.env.example / README tell users to set DEFAULT_MODEL; /api/models must
    honour it (it used to read the hardcoded catalog constant)."""
    monkeypatch.setenv("DEFAULT_MODEL", "claude-opus-5-5")
    body = _list(monkeypatch, {"gemini", "anthropic"})
    assert body["default"] == "claude-opus-5-5"


def test_env_default_model_unavailable_falls_back_to_balanced(monkeypatch):
    monkeypatch.setenv("DEFAULT_MODEL", "claude-opus-5-5")
    body = _list(monkeypatch, {"openai"})
    assert body["default"] == "gpt-5.6-terra"


def test_env_default_model_hosted_keyless_still_gets_the_free_model(monkeypatch):
    monkeypatch.setenv("DEFAULT_MODEL", "claude-opus-5-5")
    body = _list(monkeypatch, set(), free={DEFAULT_MODEL})
    assert body["default"] == DEFAULT_MODEL


def test_env_default_model_unknown_to_the_catalog_is_ignored(monkeypatch, caplog):
    monkeypatch.setenv("DEFAULT_MODEL", "no-such-model-9")
    with caplog.at_level("WARNING"):
        body = _list(monkeypatch, set())
    # Nothing runnable: the catalog default, never an id the picker can't show.
    assert body["default"] == DEFAULT_MODEL
    assert any("no-such-model-9" in r.getMessage() for r in caplog.records)
    body = _list(monkeypatch, {"gemini"})
    assert body["default"] == DEFAULT_MODEL


def test_create_session_without_a_model_uses_the_env_default(tmp_path, monkeypatch):
    from src.utils.session_manager import SessionManager

    monkeypatch.setenv("DEFAULT_MODEL", "claude-sonnet-5-5")
    mgr = SessionManager(base_dir=str(tmp_path / "ws"), db_path=str(tmp_path / "meta.db"))
    sid = mgr.create_session("envdefault")
    assert mgr.get_session_metadata(sid)["model_name"] == "claude-sonnet-5-5"

    monkeypatch.setenv("DEFAULT_MODEL", "no-such-model-9")
    sid = mgr.create_session("unknowndefault")
    assert mgr.get_session_metadata(sid)["model_name"] == DEFAULT_MODEL


def test_fork_resolves_the_default_model_off_the_event_loop(monkeypatch):
    """Hosted _usable_providers reads the key vault synchronously: the fork must
    resolve its default model inside the worker thread, not on the loop."""
    import threading

    loop_thread = {}
    seen = {}

    def usable(identity):
        seen["thread"] = threading.get_ident()
        return {"anthropic"}

    monkeypatch.setattr(api, "_usable_providers", usable)
    monkeypatch.setattr(api, "_free_tier_models", lambda: set())
    monkeypatch.setattr(api.templates_mod, "fork_from_template", lambda *a, **k: "forked-2")

    async def run():
        loop_thread["id"] = threading.get_ident()
        return await api.fork_template("uart_core", identity=Identity(user_id="u1"))

    assert asyncio.run(run()).sessionId == "forked-2"
    assert seen["thread"] != loop_thread["id"]
