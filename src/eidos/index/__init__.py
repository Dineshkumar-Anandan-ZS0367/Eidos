"""Index area: TOC enrichment, embeddings + Qdrant indexing, validation (stages 80/90/95)."""

from eidos.index.embedder import Embedder, FakeEmbedder, FastEmbedder, get_embedder

__all__ = ["Embedder", "FakeEmbedder", "FastEmbedder", "get_embedder"]
