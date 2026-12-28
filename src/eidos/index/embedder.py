"""Pluggable text embedders. The provider row (model_providers, kind=embedding) selects the adapter:

    adapter: fastembed  -> FastEmbedder (fastembed TextEmbedding, lazy model load)
    adapter: fake       -> FakeEmbedder (deterministic hashing embedder; tests / offline dev)
"""

from __future__ import annotations

import hashlib
import math
import threading
from typing import Protocol, runtime_checkable

from eidos.index.text import tokens
from eidos.registry import get_provider


@runtime_checkable
class Embedder(Protocol):
    model_name: str
    dim: int
    distance: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FakeEmbedder:
    """Deterministic feature-hashing embedder (words + character trigrams). Similar texts -> similar vectors."""

    def __init__(self, dim: int = 64, model_name: str = "fake-hash", distance: str = "Cosine",
                 trigram_weight: float = 0.3):
        self.dim, self.model_name, self.distance = int(dim), model_name, distance
        self.trigram_weight = trigram_weight

    def _bucket(self, feat: str) -> tuple[int, float]:
        h = hashlib.md5(feat.encode()).digest()
        return int.from_bytes(h[:4], "little") % self.dim, (1.0 if h[4] & 1 else -1.0)

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for w in tokens(text):
            i, sgn = self._bucket("w:" + w)
            v[i] += sgn
            padded = f"#{w}#"
            for k in range(len(padded) - 2):
                i, sgn = self._bucket("t:" + padded[k:k + 3])
                v[i] += sgn * self.trigram_weight
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


class FastEmbedder:
    def __init__(self, model_name: str, dim: int, distance: str = "Cosine", batch_size: int = 64,
                 cache_dir: str | None = None, threads: int | None = None):
        self.model_name, self.dim, self.distance = model_name, int(dim), distance
        self.batch_size, self.cache_dir, self.threads = int(batch_size), cache_dir, threads
        self._model = None
        self._lock = threading.Lock()

    def _get(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from fastembed import TextEmbedding

                    kw = {}
                    if self.cache_dir:
                        kw["cache_dir"] = self.cache_dir
                    if self.threads:
                        kw["threads"] = self.threads
                    self._model = TextEmbedding(model_name=self.model_name, **kw)
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return [list(map(float, v)) for v in self._get().embed(texts, batch_size=self.batch_size)]

    def embed_query(self, text: str) -> list[float]:
        m = self._get()
        fn = getattr(m, "query_embed", None)
        vecs = list(fn([text])) if fn else list(m.embed([text]))
        return list(map(float, vecs[0]))


_CACHE: dict[tuple, Embedder] = {}
_CACHE_LOCK = threading.Lock()


def get_embedder(provider_key: str = "default_embedding", s=None) -> Embedder:
    """Embedder for an embedding provider row (cached per provider key + model + params)."""
    p = get_provider(provider_key, s)
    if p is None:
        raise ValueError(f"embedding provider not configured/active: {provider_key}")
    params = dict(p.params or {})
    key = (p.provider_key, p.adapter, p.model_name, tuple(sorted((k, str(v)) for k, v in params.items())))
    with _CACHE_LOCK:
        if key in _CACHE:
            return _CACHE[key]
        if p.adapter == "fastembed":
            if "dim" not in params:
                raise ValueError(f"provider {provider_key}: params.dim is required for fastembed")
            emb: Embedder = FastEmbedder(p.model_name, params["dim"], params.get("distance", "Cosine"),
                                         params.get("batch_size", 64), params.get("cache_dir"),
                                         params.get("threads"))
        elif p.adapter == "fake":
            emb = FakeEmbedder(params.get("dim", 64), p.model_name or "fake-hash", params.get("distance", "Cosine"))
        else:
            raise ValueError(f"provider {provider_key}: unsupported embedding adapter {p.adapter!r}")
        _CACHE[key] = emb
        return emb


def embedding_batch_size(provider_key: str, s=None, default: int = 64) -> int:
    p = get_provider(provider_key, s)
    return int((p.params or {}).get("batch_size", default)) if p else default
