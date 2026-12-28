"""ColQwen (late-interaction visual embedding) client: vLLM `/pooling` endpoint, Admin role `visual_embedding`.

Verified server behaviour (Col-Qwen3.5-4.5B on vLLM):
- text:   POST {base}/pooling {"model", "input": "<text>"}                       -> data[0].data = [[320 floats], ...]
- images: POST {base}/pooling {"model", "messages": [{"role": "user", "content": [image_url part]}]}
          (the `input: [{text}, {image}]` form returns HTTP 400). Up to ~1750 vectors per image (server cap).
- the `dimensions` option is unsupported (HTTP 400): it is never sent. Vectors are unit-norm (Cosine == dot).

Provider row (`colqwen`): base_url, model_name, timeout_s, max_concurrency, retry_policy, optional API key (Admin >
EIDOS_COLQWEN_API_KEY), params {dim: 320, pooling_path: /pooling, query_prefix: "", extra_body: {}}. Calls share
`openai_compat._SEMAPHORES` (key "<provider_key>:<max_concurrency>"), so every user of the provider in a process
respects the Admin "max concurrent requests" limit. Retries: retry_policy (429/5xx + transport errors with
exponential backoff); any other 4xx and a wrong vector shape fail fast (ProviderError retryable=False).
"""

from __future__ import annotations

import threading
import time

import httpx
import numpy as np

from eidos import usage
from eidos.providers.openai_compat import _SEMAPHORES, ProviderError, image_part

DEFAULT_DIM = 320
DEFAULT_PATH = "/pooling"
_NEVER_SEND = {"dimensions", "dim", "pooling_path", "query_prefix", "extra_body", "model_size_b"}


def client_for(provider, transport: httpx.BaseTransport | None = None) -> ColQwenClient:
    """The client the visual stage / store use (tests replace this function with a fake factory)."""
    return ColQwenClient(provider, transport=transport)


class ColQwenClient:
    def __init__(self, provider, transport: httpx.BaseTransport | None = None):
        from eidos.registry import get_provider

        p = get_provider(provider) if isinstance(provider, str) else provider
        if p is None:
            raise ValueError(f"provider not configured/active: {provider}")
        from eidos.providers.resolve import api_key_for

        self.p = p
        self.key = api_key_for(p)
        params = {k: v for k, v in (p.params or {}).items() if not str(k).startswith("_")}
        self.dim = int(params.get("dim") or DEFAULT_DIM)
        self.path = "/" + str(params.get("pooling_path") or DEFAULT_PATH).lstrip("/")
        self.query_prefix = str(params.get("query_prefix") or "")
        self.extra = {k: v for k, v in (params.get("extra_body") or {}).items() if k not in _NEVER_SEND}
        self.model_name = p.model_name
        self.url = (p.base_url or "").rstrip("/") + self.path
        n = max(1, int(p.max_concurrency or 1))
        self._sem = _SEMAPHORES.setdefault(f"{p.provider_key}:{n}", threading.BoundedSemaphore(n))
        self._transport = transport
        self._http: httpx.Client | None = None
        self._lock = threading.Lock()
        self.stats = {"requests": 0, "retries": 0, "seconds": 0.0}

    # ------------------------------------------------------------------------------------------- API
    def embed_query(self, text: str) -> np.ndarray:
        """Per-token query vectors [n, dim] (float32)."""
        return self._embed({"input": self.query_prefix + (text or "")})

    def embed_image(self, png: bytes, mime: str = "image/png") -> np.ndarray:
        """Per-patch image vectors [m, dim] (float32)."""
        return self._embed({"messages": [{"role": "user", "content": [image_part(png, mime)]}]})

    @staticmethod
    def pooled(vecs: np.ndarray) -> np.ndarray:
        """Mean of the vectors, L2-normalised -> [dim] (the first-stage ANN vector)."""
        v = np.asarray(vecs, dtype=np.float32)
        m = v.mean(axis=0) if v.ndim == 2 else v
        n = float(np.linalg.norm(m))
        return (m / n).astype(np.float32) if n > 0 else m.astype(np.float32)

    def close(self) -> None:
        with self._lock:
            if self._http is not None:
                self._http.close()
                self._http = None

    # ------------------------------------------------------------------------------------------- internals
    def _client(self) -> httpx.Client:
        with self._lock:
            if self._http is None:
                kw = {"timeout": float(self.p.timeout_s or 120)}
                if self._transport is not None:
                    kw["transport"] = self._transport
                self._http = httpx.Client(**kw)
            return self._http

    def _embed(self, part: dict) -> np.ndarray:
        if not self.p.base_url or not self.model_name:
            raise ProviderError("visual embedding provider has no base URL / model", retryable=False)
        body = {"model": self.model_name, **self.extra, **part}
        t = time.time()
        what = "image" if "messages" in part else "text"
        try:
            data = self._post(body)
            arr = self._parse(data)
        except Exception as e:
            usage.record_llm(self.p, kind="embedding", latency_s=time.time() - t, ok=False, error=str(e),
                             input=what, api="colqwen_pooling")
            raise
        usage.record_llm(self.p, kind="embedding", data=data, latency_s=time.time() - t, count=int(arr.shape[0]),
                         input=what, api="colqwen_pooling")
        return arr

    def _parse(self, data) -> np.ndarray:
        try:
            item = data["data"][0]
            raw = item.get("data", item.get("embedding")) if isinstance(item, dict) else item
            arr = np.asarray(raw, dtype=np.float32)
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise ProviderError(f"unexpected pooling response: {type(e).__name__}: {str(data)[:200]}",
                                retryable=False) from e
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        if arr.ndim != 2 or arr.shape[0] == 0 or arr.shape[1] != self.dim:
            raise ProviderError(f"vector shape {tuple(arr.shape)} does not match the configured dim {self.dim}",
                                retryable=False)
        if not np.isfinite(arr).all():
            raise ProviderError("pooling response contains non-finite values", retryable=False)
        return arr

    def _post(self, body: dict) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        pol = self.p.retry_policy or {}
        max_attempts = max(1, int(pol.get("max_attempts", 3)))
        retry_status = set(pol.get("retry_on_status", [429, 500, 502, 503, 504]))
        delay = float(pol.get("backoff_s", 2.0))
        last: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            t = time.time()
            try:
                with self._sem:
                    r = self._client().post(self.url, json=body, headers=headers)
                self.stats["requests"] += 1
                self.stats["seconds"] += time.time() - t
                if r.status_code >= 400:
                    raise ProviderError(f"HTTP {r.status_code}: {r.text[:300]}",
                                        retryable=r.status_code in retry_status)
                return r.json()
            except (httpx.TransportError, httpx.TimeoutException) as e:
                last = ProviderError(repr(e), retryable=True)
            except ProviderError as e:
                last = e
                if not e.retryable:
                    raise
            except ValueError as e:  # body is not JSON
                raise ProviderError(f"pooling response is not JSON: {e}", retryable=False) from e
            if attempt < max_attempts:
                self.stats["retries"] += 1
                time.sleep(min(delay, float(pol.get("backoff_max_s", 30))))
                delay *= 2
        raise last or ProviderError("unknown provider failure", retryable=False)
