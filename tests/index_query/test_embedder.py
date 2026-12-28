from __future__ import annotations

import math
import os
import tempfile
from pathlib import Path

import pytest


def _cos(a, b):
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def test_fake_embedder_deterministic_and_similar():
    from eidos.index.embedder import Embedder, FakeEmbedder

    e = FakeEmbedder(dim=64)
    assert isinstance(e, Embedder)
    a, b, c = e.embed(["cathodic protection anodes", "cathodic protection system", "pipe support type"])
    assert a == e.embed(["cathodic protection anodes"])[0] and len(a) == 64
    assert _cos(a, b) > _cos(a, c)
    assert abs(math.sqrt(sum(x * x for x in a)) - 1.0) < 1e-9


def test_get_embedder_factory(db):
    from iq_helpers import FAKE_PROVIDER

    from eidos.index.embedder import FakeEmbedder, FastEmbedder, get_embedder

    f = get_embedder(FAKE_PROVIDER)
    assert isinstance(f, FakeEmbedder) and f.dim == 64 and get_embedder(FAKE_PROVIDER) is f
    d = get_embedder("default_embedding")  # lazy: no model download until embed()
    assert isinstance(d, FastEmbedder) and d.dim == 384 and d.model_name == "BAAI/bge-small-en-v1.5"
    with pytest.raises(ValueError):
        get_embedder("does_not_exist")


def _fastembed_cached(model: str) -> bool:
    roots = [os.environ.get("FASTEMBED_CACHE_PATH"), str(Path(tempfile.gettempdir()) / "fastembed_cache"),
             str(Path.home() / ".cache" / "fastembed"), str(Path.home() / ".cache" / "huggingface" / "hub")]
    key = model.split("/")[-1].lower()
    for r in filter(None, roots):
        p = Path(r)
        if p.exists() and any(key in x.name.lower() for x in p.iterdir()):
            return True
    return False


@pytest.mark.skipif(not _fastembed_cached("BAAI/bge-small-en-v1.5"), reason="fastembed model not cached locally")
def test_real_fastembed_if_cached():
    from eidos.index.embedder import FastEmbedder

    e = FastEmbedder("BAAI/bge-small-en-v1.5", 384)
    v = e.embed(["flame arrestor set pressure", "cathodic protection"])
    assert len(v) == 2 and len(v[0]) == 384
    assert len(e.embed_query("flame arrestor")) == 384
