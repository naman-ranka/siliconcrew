import pytest

from src.llm.factory import infer_provider_from_model, create_llm


@pytest.mark.parametrize(
    "model_name,provider",
    [
        ("gemini-3-flash-preview", "gemini"),
        ("gpt-5-mini", "openai"),
        ("o3-mini", "openai"),
        ("claude-sonnet-4-6", "anthropic"),
        ("grok-4.7", "xai"),
    ],
)
def test_infer_provider_from_model(model_name, provider):
    assert infer_provider_from_model(model_name) == provider


def test_infer_provider_unknown_model():
    with pytest.raises(ValueError, match="Unsupported model"):
        infer_provider_from_model("custom-local-model")


@pytest.mark.parametrize(
    "model_name,key_name",
    [
        ("gpt-5-mini", "OPENAI_API_KEY"),
        ("claude-sonnet-4-6", "ANTHROPIC_API_KEY"),
        ("gemini-3-flash-preview", "GOOGLE_API_KEY"),
        ("grok-4.7", "XAI_API_KEY"),
    ],
)
def test_create_llm_requires_api_key(monkeypatch, model_name, key_name):
    monkeypatch.delenv(key_name, raising=False)
    with pytest.raises(ValueError, match=f"Set environment variable: {key_name}"):
        create_llm(model_name=model_name)


def test_openai_codex_force_fallback(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_FORCE_FALLBACK", "1")
    monkeypatch.setenv("OPENAI_FALLBACK_MODEL", "gpt-5-mini")
    llm = create_llm(model_name="gpt-5.3-codex")
    assert getattr(llm, "model_name", None) == "gpt-5-mini"


def test_openai_gpt5_uses_responses_and_skips_temperature(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    llm = create_llm(model_name="gpt-5-mini", temperature=0.0)
    assert getattr(llm, "use_responses_api", None) is True
    assert getattr(llm, "temperature", None) is None


def test_openai_non_gpt5_keeps_temperature(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    llm = create_llm(model_name="gpt-4o-mini", temperature=0.2)
    assert getattr(llm, "temperature", None) == 0.2


@pytest.mark.parametrize("model_name", ["claude-opus-4-8", "claude-sonnet-5", "claude-opus-5-5", "claude-sonnet-5-5"])
def test_anthropic_new_models_skip_temperature(monkeypatch, model_name):
    """Opus 4.7+/Sonnet 5 reject sampling params — sending temperature 400s
    ('`temperature` is deprecated for this model')."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    with pytest.warns(UserWarning, match="Skipping explicit temperature"):
        llm = create_llm(model_name=model_name, temperature=0.2)
    assert getattr(llm, "temperature", None) is None


def test_anthropic_older_models_keep_temperature(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    llm = create_llm(model_name="claude-haiku-4-5", temperature=0.2)
    assert getattr(llm, "temperature", None) == 0.2


def test_xai_uses_openai_compatible_endpoint(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-test-key")
    llm = create_llm(model_name="grok-4.7", temperature=0.2)
    assert type(llm).__name__ == "ChatOpenAI"
    assert getattr(llm, "model_name", None) == "grok-4.7"
    assert str(getattr(llm, "openai_api_base", "")).rstrip("/") == "https://api.x.ai/v1"
    assert getattr(llm, "temperature", None) == 0.2
    # Chat Completions, not the OpenAI Responses API.
    assert not getattr(llm, "use_responses_api", False)


def test_xai_explicit_key_wins_over_env(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    llm = create_llm(model_name="grok-4.3", api_key="xai-byok")
    assert llm.openai_api_key.get_secret_value() == "xai-byok"
