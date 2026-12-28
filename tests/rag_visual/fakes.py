"""FakeColQwen: a deterministic stand-in for the ColQwen pooling client (no network).

Images "contain" keywords through planted colour marks: a filled square of KEYWORD_COLORS[k] anywhere in the image
means keyword k is on it (draw one with `plant(page, keyword, x, y)` on a pymupdf page). Each keyword has a fixed
random unit vector (keyword_vec); an image yields 3 slightly perturbed copies of every planted keyword vector plus
`background` filler vectors, a query yields one vector per word. So MAX_SIM(query, image) ~ number of query words
planted on the image, and the pooled (mean) vector of an image is diluted by its filler vectors - which is what the
two-stage search has to cope with.

Copy this file freely (other packages' tests use the same contract as eidos.providers.colqwen.ColQwenClient:
embed_query(text) -> [n, dim], embed_image(png) -> [m, dim], pooled(vecs) -> [dim], model_name, dim, path).
"""

from __future__ import annotations

import hashlib
import io
import re
import threading

import numpy as np

DIM = 320
KEYWORD_COLORS: dict[str, tuple[int, int, int]] = {
    "pump": (230, 20, 20), "valve": (20, 20, 230), "cable": (20, 160, 20), "transformer": (235, 140, 0),
    "pile": (150, 0, 200), "fail": (0, 200, 200),
}


def keyword_vec(word: str, dim: int = DIM) -> np.ndarray:
    seed = int(hashlib.sha256(word.lower().encode()).hexdigest()[:8], 16)
    v = np.random.default_rng(seed).standard_normal(dim)
    return (v / np.linalg.norm(v)).astype(np.float32)


def unit(v: np.ndarray) -> np.ndarray:
    return (v / np.linalg.norm(v)).astype(np.float32)


def plant(page, keyword: str, x: float, y: float, size: float = 60.0) -> None:
    """Draw the colour mark of `keyword` (a filled square, top-left x/y in points) on a pymupdf page."""
    import pymupdf as fitz

    r, g, b = KEYWORD_COLORS[keyword]
    page.draw_rect(fitz.Rect(x, y, x + size, y + size), color=(r / 255, g / 255, b / 255),
                   fill=(r / 255, g / 255, b / 255), width=0)


class FakeColQwen:
    model_name = "fake-colqwen"
    path = "/pooling"
    query_prefix = ""

    def __init__(self, dim: int = DIM, background: int = 12, fail_keyword: str = "fail", copies: int = 3):
        self.dim = dim
        self.background = background
        self.fail_keyword = fail_keyword
        self.copies = copies
        self.calls = {"query": 0, "image": 0}
        self.seen: list[list[str]] = []  # keywords detected per embed_image call
        self.hook = None  # hook(keywords: list[str], call_no: int) -> None; may raise to simulate failures
        self._lock = threading.Lock()

    # ---------------------------------------------------------------------------------------- the contract
    def embed_query(self, text: str) -> np.ndarray:
        with self._lock:
            self.calls["query"] += 1
        words = re.findall(r"[a-z0-9]+", (text or "").lower()) or ["empty"]
        return np.stack([keyword_vec(w, self.dim) for w in words])

    def embed_image(self, png: bytes, mime: str = "image/png") -> np.ndarray:
        kws = self.detect(png)
        with self._lock:
            self.calls["image"] += 1
            n = self.calls["image"]
            self.seen.append(kws)
        if self.hook is not None:
            self.hook(kws, n)
        if self.fail_keyword and self.fail_keyword in kws:
            from eidos.providers.openai_compat import ProviderError

            raise ProviderError("fake ColQwen failure (planted 'fail' mark)", retryable=False)
        rows = []
        for k in kws:
            base = keyword_vec(k, self.dim)
            rng = np.random.default_rng(int(hashlib.sha256(k.encode()).hexdigest()[8:16], 16))
            for _ in range(self.copies):
                rows.append(unit(base + 0.05 * rng.standard_normal(self.dim)))
        rows += [keyword_vec(f"__bg{i}", self.dim) for i in range(self.background)]
        return np.stack(rows).astype(np.float32)

    @staticmethod
    def pooled(vecs: np.ndarray) -> np.ndarray:
        m = np.asarray(vecs, dtype=np.float32).mean(axis=0)
        return unit(m)

    # ---------------------------------------------------------------------------------------- helpers
    @staticmethod
    def detect(png: bytes, min_pixels: int = 4, tol: int = 40) -> list[str]:
        """Keywords whose colour mark appears in the image."""
        from PIL import Image

        img = Image.open(io.BytesIO(png)).convert("RGB")
        if max(img.size) > 512:
            img.thumbnail((512, 512), Image.NEAREST)
        a = np.asarray(img).astype(np.int16)
        out = []
        for k, c in KEYWORD_COLORS.items():
            mask = (np.abs(a - np.array(c, dtype=np.int16)) <= tol).all(axis=-1)
            if int(mask.sum()) >= min_pixels:
                out.append(k)
        return out
