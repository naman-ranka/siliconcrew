import logging
import os


MODEL_ALIASES = {
    # Compat + retired-id aliases, resolved server-side so threads created
    # against an older catalog keep working after a model refresh:
    # - "gemini-3.1-flash" was a docs-compat alias for the Gemini 3 Flash line.
    # - "gemini-3-flash-preview" was our previous default; superseded by the
    #   GA Gemini 3.5 Flash.
    # - "gemini-3.1-flash-lite-preview" was deprecated by Google (2026-05-25)
    #   in favor of the GA id.
    "gemini-3.1-flash": "gemini-3.5-flash",
    "gemini-3-flash-preview": "gemini-3.5-flash",
    "gemini-3.1-flash-lite-preview": "gemini-3.1-flash-lite",
}


# USD per 1M tokens. Superseded-but-still-selectable ids stay listed so cost
# accounting keeps working for existing threads pinned to them.
PRICING = {
    # Google
    "gemini-3.5-flash": {"input": 1.50, "output": 9.00},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50},
    "gemini-3.1-pro-preview": {"input": 2.00, "output": 12.00},
    # OpenAI
    "gpt-5.6-sol": {"input": 5.00, "output": 30.00},
    "gpt-5.6-terra": {"input": 2.50, "output": 15.00},
    "gpt-5.6-luna": {"input": 1.00, "output": 6.00},
    "gpt-5.4-mini": {"input": 0.75, "output": 4.50},
    "gpt-5.5": {"input": 5.00, "output": 30.00},
    "gpt-5.3-codex": {"input": 2.00, "output": 12.00},
    # Anthropic
    "claude-opus-5-5": {"input": 4.00, "output": 20.00},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00},
    "claude-opus-4-8": {"input": 5.00, "output": 25.00},
    "claude-sonnet-5": {"input": 3.00, "output": 15.00},
    "claude-haiku-4-5": {"input": 1.00, "output": 5.00},
    # xAI (per 1M tokens for prompts under 200k; xAI bills larger prompts at 2x)
    "grok-4.7": {"input": 2.00, "output": 6.00},
    "grok-4.3": {"input": 1.25, "output": 2.50},
    # Previous generation (kept for threads that still pin them)
    "gpt-5-mini": {"input": 0.30, "output": 2.50},
    "gpt-5.4": {"input": 2.00, "output": 12.00},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00},
    "claude-opus-4-6": {"input": 5.00, "output": 25.00},
}


# Onboarding wave: the default is the hosted free-tier model, so a keyless
# first run works out of the box (the platform key serves ONLY this model).
DEFAULT_MODEL = "gemini-3.1-flash-lite"


# UI-facing model registry — the top current model of each provider plus a
# light/fast and a deep/capable option (verified against provider docs
# 2026-07). Order within a provider = display order. `tier` is a coarse
# speed/capability bucket the picker groups by hint; `hint` is the one-line
# capability/speed note shown under each row.
CATALOG = [
    # Google — flash-lite first: it is the free-tier default, and the
    # frontend's models[0] fallback follows catalog order.
    {"id": "gemini-3.1-flash-lite", "label": "Gemini 3.1 Flash-Lite", "provider": "gemini",
     "tier": "fast", "hint": "Free tier — quick and capable; the default for new work."},
    {"id": "gemini-3.5-flash", "label": "Gemini 3.5 Flash", "provider": "gemini",
     "tier": "balanced", "hint": "Frontier speed/quality — great for most RTL work."},
    {"id": "gemini-3.1-pro-preview", "label": "Gemini 3.1 Pro", "provider": "gemini",
     "tier": "capable", "hint": "Deeper reasoning for tricky debugging / architecture."},
    # OpenAI
    {"id": "gpt-5.6-sol", "label": "GPT-5.6 Sol", "provider": "openai",
     "tier": "capable", "hint": "OpenAI flagship for complex reasoning and coding."},
    {"id": "gpt-5.6-terra", "label": "GPT-5.6 Terra", "provider": "openai",
     "tier": "balanced", "hint": "Balanced intelligence, speed, and cost."},
    {"id": "gpt-5.6-luna", "label": "GPT-5.6 Luna", "provider": "openai",
     "tier": "fast", "hint": "Fast, economical option for clear repeatable work."},
    # Anthropic
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5", "provider": "anthropic",
     "tier": "capable", "hint": "Most capable; best for hard, multi-step debugging."},
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "provider": "anthropic",
     "tier": "balanced", "hint": "Fast, strong tool use for everyday RTL work."},
    {"id": "claude-opus-4-8", "label": "Claude Opus 4.8", "provider": "anthropic",
     "tier": "capable", "hint": "Previous-generation Opus."},
    {"id": "claude-sonnet-5", "label": "Claude Sonnet 5", "provider": "anthropic",
     "tier": "balanced", "hint": "Previous-generation Sonnet."},
    {"id": "claude-haiku-4-5", "label": "Claude Haiku 4.5", "provider": "anthropic",
     "tier": "fast", "hint": "Fastest Anthropic model for routine tasks."},
    # xAI (verified against docs.grok.com/docs/models 2026-12)
    {"id": "grok-4.7", "label": "Grok 4.7", "provider": "xai",
     "tier": "capable", "hint": "xAI flagship for reasoning and coding."},
    {"id": "grok-4.3", "label": "Grok 4.3", "provider": "xai",
     "tier": "balanced", "hint": "Lower-cost Grok for everyday RTL work."},
]

PROVIDER_LABELS = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google", "xai": "xAI"}


# Codex runtime model registry — maintained SEPARATELY from CATALOG (the
# native/LangChain picker). The Codex agent runs on OpenAI models only, and
# not every OpenAI API model is a sensible Codex model, so its picker gets its
# own curated list rather than a provider filter over CATALOG. Ids stay in
# PRICING so cost accounting works for threads pinned to them.
CODEX_DEFAULT_MODEL = "gpt-5.6-sol"

CODEX_CATALOG = [
    {"id": "gpt-5.6-sol", "label": "GPT-5.6 Sol", "provider": "openai",
     "tier": "capable", "hint": "Flagship default for difficult, open-ended RTL work."},
    {"id": "gpt-5.6-terra", "label": "GPT-5.6 Terra", "provider": "openai",
     "tier": "balanced", "hint": "Strong everyday coding and tool use at lower cost."},
    {"id": "gpt-5.6-luna", "label": "GPT-5.6 Luna", "provider": "openai",
     "tier": "fast", "hint": "Fast, cost-efficient work for clear and repeatable tasks."},
    {"id": "gpt-5.4-mini", "label": "GPT-5.4 mini", "provider": "openai",
     "tier": "fast", "hint": "Responsive coding model for light edits and focused tasks."},
]


def _entries_with_pricing(catalog: list[dict]) -> list[dict]:
    out = []
    for e in catalog:
        entry = dict(e)
        price = PRICING.get(e["id"])
        if price:
            entry["pricing"] = price
        out.append(entry)
    return out


def model_catalog_entries() -> list[dict]:
    """Catalog rows with pricing merged in (for the picker)."""
    return _entries_with_pricing(CATALOG)


def codex_catalog_entries() -> list[dict]:
    """Codex catalog rows with pricing merged in (for the Codex picker)."""
    return _entries_with_pricing(CODEX_CATALOG)


def normalize_model_name(model_name: str | None) -> str:
    name = (model_name or "").strip()
    if not name:
        return DEFAULT_MODEL
    return MODEL_ALIASES.get(name, name)


def get_default_model_name() -> str:
    return normalize_model_name(os.environ.get("DEFAULT_MODEL", DEFAULT_MODEL))


_WARNED_UNKNOWN_DEFAULTS: set[str] = set()


def configured_default_model() -> str:
    """The operator's configured default for NEW chats: ``DEFAULT_MODEL`` from
    the environment (what .env.example / the README tell users to set), when it
    names a model in the picker catalog. An id the catalog doesn't know can't
    be shown in the picker or checked for availability, so it falls back to the
    catalog default — with a warning, never silently."""
    name = get_default_model_name()
    if any(e["id"] == name for e in CATALOG):
        return name
    if name not in _WARNED_UNKNOWN_DEFAULTS:
        _WARNED_UNKNOWN_DEFAULTS.add(name)
        logging.getLogger(__name__).warning(
            "DEFAULT_MODEL=%r is not in the model catalog; new chats default to %r instead.",
            name, DEFAULT_MODEL,
        )
    return DEFAULT_MODEL
