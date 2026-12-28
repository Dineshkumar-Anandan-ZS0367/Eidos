"""The one resolver for model / service endpoints: a value saved in Admin > `.env` > seed.

`effective_provider(row)` returns a detached copy of a `model_providers` row with the effective values, plus:
    api_style        openai_chat | anthropic_messages | docling_serve | fastembed | colqwen_pooling
    api_key          the effective key (never stored on the row)
    api_key_source   admin | env | none
    sources          {field: admin | env | seed}
`eidos.registry.get_provider` returns it, so every client (chat adapters, Docling, embedder) sees the same values.

Where the three layers live:
- seed:  the provider row as loaded from config/seed/providers.yaml;
- Admin: PUT /api/admin/models/{role} writes the row's columns and lists the fields it set in
         params["_admin_fields"] (keys starting with "_" never reach a request body); the API key is encrypted in
         `app_secrets` and the row's secret_ref names it;
- env:   EIDOS_<ROLE>_API_STYLE / _BASE_URL / _MODEL / _API_KEY (ROLE = LLM | VLM | VERIFIER | CLASSIFIER),
         EIDOS_COLQWEN_BASE_URL / _MODEL / _API_KEY (visual embedding), EIDOS_DOCLING_URL and EIDOS_DOCLING_API_KEY.
         An env value wins over the seed but never over a field saved in Admin.
"""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from eidos.db.models import ModelProvider

ADMIN_MARK = "_admin_fields"  # params key: names of the fields saved in Admin
PREV_SECRET_REF = "_seed_secret_ref"  # params key: secret_ref before Admin stored a key

# Admin role -> provider row
ROLES: dict[str, str] = {"reasoning": "default_llm", "vision": "default_vlm", "verifier": "verifier_llm",
                         "docling": "docling", "embedding": "default_embedding",
                         # Evidence RAG: ColQwen late-interaction page/view embeddings; optional small (<= 9B)
                         # domain classifier (used only for units the rules leave unresolved)
                         "visual_embedding": "colqwen", "classifier": "classifier_llm"}
ROLE_KIND = {"reasoning": "llm", "vision": "vlm", "verifier": "llm", "docling": "docling", "embedding": "embedding",
             "visual_embedding": "visual_embedding", "classifier": "llm"}
# provider key -> env names
ENV_NAMES: dict[str, dict[str, str]] = {
    **{key: {"api_style": f"{pfx}_API_STYLE", "base_url": f"{pfx}_BASE_URL", "model": f"{pfx}_MODEL",
             "api_key": f"{pfx}_API_KEY"}
       for key, pfx in (("default_llm", "EIDOS_LLM"), ("default_vlm", "EIDOS_VLM"),
                        ("verifier_llm", "EIDOS_VERIFIER"), ("classifier_llm", "EIDOS_CLASSIFIER"))},
    "docling": {"base_url": "EIDOS_DOCLING_URL", "api_key": "EIDOS_DOCLING_API_KEY"},
    "colqwen": {"base_url": "EIDOS_COLQWEN_BASE_URL", "model": "EIDOS_COLQWEN_MODEL",
                "api_key": "EIDOS_COLQWEN_API_KEY"},
}
ADAPTER_STYLE = {"openai_compatible": "openai_chat", "openai_chat": "openai_chat",
                 "anthropic_messages": "anthropic_messages", "anthropic": "anthropic_messages",
                 "docling_serve": "docling_serve", "fastembed": "fastembed",
                 "vllm_pooling": "colqwen_pooling", "colqwen_pooling": "colqwen_pooling"}
STYLE_ADAPTER = {"openai_chat": "openai_compatible", "anthropic_messages": "anthropic_messages",
                 "docling_serve": "docling_serve", "fastembed": "fastembed", "colqwen_pooling": "vllm_pooling"}
CHAT_STYLES = ("openai_chat", "anthropic_messages")
# API styles each Admin role accepts (a role never takes another role's style)
ROLE_STYLES: dict[str, tuple[str, ...]] = {
    "reasoning": CHAT_STYLES, "vision": CHAT_STYLES, "verifier": CHAT_STYLES, "classifier": ("openai_chat",),
    "docling": ("docling_serve",), "embedding": ("fastembed",), "visual_embedding": ("colqwen_pooling",)}
# provider params that describe the model and are never part of a request body
META_PARAMS = frozenset({"model_size_b", "dim", "pooling_path", "query_prefix", "distance"})
CLASSIFIER_MAX_B = 9.0
# Admin fields (contract names) -> row columns
FIELD_COLUMNS = {"api_style": "adapter", "base_url": "base_url", "model": "model_name", "params": "params",
                 "timeout_s": "timeout_s", "max_concurrency": "max_concurrency", "enabled": "active",
                 "supports_vision": "supports_vision"}
_COLUMNS = ("id", "provider_key", "kind", "adapter", "base_url", "model_name", "secret_ref", "params", "timeout_s",
            "max_concurrency", "retry_policy", "supports_vision", "supports_json_schema", "active", "created_at",
            "updated_at")


def normalize_style(value: str | None) -> str | None:
    v = (value or "").strip().lower().replace("-", "_")
    return ADAPTER_STYLE.get(v, v or None)


def api_style_of(p) -> str:
    """API style of a provider (effective copy, snapshot object or plain row)."""
    return getattr(p, "api_style", None) or normalize_style(getattr(p, "adapter", None)) or "openai_chat"


def admin_fields(row) -> set[str]:
    return set((getattr(row, "params", None) or {}).get(ADMIN_MARK) or [])


def secret_name(provider_key: str) -> str:
    """app_secrets name of the API key saved in Admin for a provider."""
    return f"admin_{provider_key}_api_key"


_KEY_LINE = re.compile(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=\s*")


def clean_key(v: str | None) -> str | None:
    """Normalise a pasted API key: a whole .env line ("DOCLING_API_KEY=abc", "export X=abc"), surrounding quotes
    and whitespace are removed, so the server receives only the value."""
    if not v:
        return v
    k = _KEY_LINE.sub("", v.strip(), count=1).strip()
    if len(k) >= 2 and k[0] == k[-1] and k[0] in "\"'":
        k = k[1:-1].strip()
    return k or None


def _env(name: str | None) -> str | None:
    from eidos.secrets import env_value

    return env_value(name) if name else None


def _resolve_key(provider_key: str, secret_ref: str | None, s: Session | None) -> tuple[str | None, str]:
    """admin (app_secrets) > env EIDOS_<ROLE>_API_KEY > env EIDOS_SECRET_<REF> (the seed's reference)."""
    from eidos.secrets import get_secret

    names = ENV_NAMES.get(provider_key, {})
    if secret_ref:
        try:
            v = get_secret(secret_ref, s)
        except Exception:  # noqa: BLE001 - no database
            v = None
        if v:
            return clean_key(v), "admin"
    v = _env(names.get("api_key")) or (_env(f"EIDOS_SECRET_{secret_ref.upper()}") if secret_ref else None)
    v = clean_key(v)
    return (v, "env") if v else (None, "none")


def effective_provider(row: ModelProvider, s: Session | None = None) -> ModelProvider:
    """A detached ModelProvider with Admin > env > seed applied (see module docstring)."""
    p = ModelProvider(**{c: getattr(row, c, None) for c in _COLUMNS})
    marks = admin_fields(row)
    p.params = {k: v for k, v in (row.params or {}).items() if not str(k).startswith("_")}
    names = ENV_NAMES.get(row.provider_key, {})
    sources: dict[str, str] = {}
    for field, col in FIELD_COLUMNS.items():
        if field in marks:
            sources[field] = "admin"
            continue
        env = _env(names.get(field))
        if env:
            setattr(p, col, STYLE_ADAPTER.get(normalize_style(env), env) if field == "api_style" else env)
            sources[field] = "env"
        else:
            sources[field] = "seed"
    key, key_src = _resolve_key(row.provider_key, row.secret_ref, s)
    sources["api_key"] = {"admin": "admin", "env": "env"}.get(key_src, "seed")
    p.api_style = normalize_style(p.adapter) or "openai_chat"
    p.api_key = key
    p.api_key_source = key_src
    p.sources = sources
    return p


def api_key_for(p) -> str | None:
    """The key to send for a provider object: its resolved api_key, else resolved from its secret_ref (a run
    snapshot carries no secrets)."""
    if getattr(p, "api_key", None):
        return p.api_key
    # resolved live and no key configured -> none. A run snapshot keeps api_key_source ("admin"/"env") but never the
    # key itself, so in a run worker the key is looked up again here (keys are read live, never snapshotted).
    if getattr(p, "api_key_source", None) == "none" and not getattr(p, "has_key", False):
        return None
    key, _ = _resolve_key(getattr(p, "provider_key", "") or "", getattr(p, "secret_ref", None), None)
    return key
