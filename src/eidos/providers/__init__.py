"""Model provider adapters. `get_chat_client(provider)` picks the adapter by the provider's API style:
OpenAI chat completions (OpenAICompatClient) or Anthropic Messages (AnthropicMessagesClient).
`get_visual_client(provider)` returns the ColQwen pooling client (Admin role `visual_embedding`, style
colqwen_pooling); `get_classifier_client()` the chat client of the optional domain classifier (role `classifier`)
with its descriptive params (model_size_b, ...) removed from the request body."""

from __future__ import annotations


def get_chat_client(provider):
    """provider: a provider key (resolved through eidos.registry.get_provider) or a provider object.
    Raises ValueError when the provider is not configured / not active or is not a chat model."""
    from eidos.providers.resolve import api_style_of
    from eidos.registry import get_provider

    p = get_provider(provider) if isinstance(provider, str) else provider
    if p is None:
        raise ValueError(f"provider not configured/active: {provider}")
    style = api_style_of(p)
    if style == "anthropic_messages":
        from eidos.providers.anthropic_messages import AnthropicMessagesClient

        return AnthropicMessagesClient(p)
    if style not in ("openai_chat",):
        raise ValueError(f"provider {getattr(p, 'provider_key', provider)!r} is not a chat model ({style})")
    from eidos.providers.openai_compat import OpenAICompatClient

    return OpenAICompatClient(p)


def get_visual_client(provider="colqwen"):
    """ColQwen client for a provider key / object. Raises ValueError when it is not configured / active or not a
    colqwen_pooling provider."""
    from eidos.providers.resolve import api_style_of
    from eidos.registry import get_provider

    p = get_provider(provider) if isinstance(provider, str) else provider
    if p is None:
        raise ValueError(f"provider not configured/active: {provider}")
    if api_style_of(p) != "colqwen_pooling":
        raise ValueError(f"provider {getattr(p, 'provider_key', provider)!r} is not a visual embedding model")
    from eidos.providers import colqwen

    return colqwen.client_for(p)


def get_classifier_client(provider="classifier_llm"):
    """Chat client of the domain classifier role; params that only describe the model (model_size_b, ...) are not
    sent. Raises ValueError when the role is not configured / active."""
    from eidos.providers.resolve import META_PARAMS
    from eidos.registry import get_provider

    p = get_provider(provider) if isinstance(provider, str) else provider
    if p is None:
        raise ValueError(f"provider not configured/active: {provider}")
    return get_chat_client(_Override(p, params={k: v for k, v in (p.params or {}).items() if k not in META_PARAMS}))


class _Override:
    """Read-only view of a provider with some attributes replaced (never mutates the provider object)."""

    def __init__(self, p, **attrs):
        self.__dict__["_p"] = p
        self.__dict__.update(attrs)

    def __getattr__(self, k):
        return getattr(self.__dict__["_p"], k)


def classifier_size_b(p) -> float | None:
    """Declared model size (billions of parameters) of a classifier provider, None when not declared."""
    v = (getattr(p, "params", None) or {}).get("model_size_b")
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


__all__ = ["classifier_size_b", "get_chat_client", "get_classifier_client", "get_visual_client"]
