"""The one place that knows which LLM QuickServe talks to.

Agents are defined without a model; the model is chosen here, from settings,
and passed to each run. Any provider with an OpenAI-compatible Chat
Completions API works (Gemini, Groq, OpenAI...), so switching provider means
changing AI_BASE_URL, AI_API_KEY and AI_MODEL, nothing else.

Tests swap in a scripted model with `use_model(...)`, so they never call a
real API.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from app.core.config import Settings, get_settings

if TYPE_CHECKING:  # the SDK is imported only when a model is actually needed (see retention.py)
    from agents.models.interface import Model

_override: "Model | None" = None


def configure_sdk(settings: Settings | None = None) -> None:
    """The SDK's tracing exports to OpenAI's dashboard and needs an OpenAI key.
    Off unless AI_SDK_TRACING=true; QuickServe keeps its own records (ai_runs)."""
    from agents import set_tracing_disabled

    settings = settings or get_settings()
    set_tracing_disabled(not settings.ai_sdk_tracing)


@lru_cache
def _model(api_key: str, base_url: str | None, model: str, timeout: float) -> "Model":
    from agents import OpenAIChatCompletionsModel
    from openai import AsyncOpenAI

    # Two retries: the client waits as the provider asks (Retry-After) on a 429 or a
    # 5xx. Groq's free tier counts tokens per minute, so a burst often clears in a second.
    client = AsyncOpenAI(api_key=api_key, base_url=base_url or None, timeout=timeout, max_retries=2)
    return OpenAIChatCompletionsModel(model=model, openai_client=client)


@lru_cache
def _offline() -> "Model":
    from app.modules.ai.offline import OfflineModel

    return OfflineModel()


def get_model(settings: Settings | None = None) -> "Model | None":
    """The model to run agents with, or None when AI isn't set up."""
    if _override is not None:
        return _override
    settings = settings or get_settings()
    if settings.ai_offline:
        return _offline()
    if not settings.ai_configured:
        return None
    return _model(
        settings.ai_api_key.get_secret_value(),
        settings.ai_base_url,
        settings.ai_model,
        settings.ai_request_timeout_seconds,
    )


def is_available(settings: Settings | None = None) -> bool:
    """Without building the client (or importing the SDK)."""
    settings = settings or get_settings()
    return _override is not None or settings.ai_configured or settings.ai_offline


def provider_host(settings: Settings | None = None) -> str | None:
    """Which service answers ("generativelanguage.googleapis.com"), for the status
    endpoint. Only the host name: never the key."""
    settings = settings or get_settings()
    if not settings.ai_configured:
        return None
    return urlsplit(settings.ai_base_url).hostname if settings.ai_base_url else "api.openai.com"


@contextmanager
def use_model(model: "Model") -> "Iterator[Model]":
    """For tests: run agents on this model instead of a real provider."""
    global _override
    previous, _override = _override, model
    try:
        yield model
    finally:
        _override = previous
