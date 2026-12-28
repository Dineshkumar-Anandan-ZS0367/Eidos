"""Qdrant access helpers: client, collection bootstrap, deterministic point ids, filters."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from functools import lru_cache

from qdrant_client import QdrantClient, models

from eidos.settings import get_settings


@lru_cache
def get_client(url: str | None = None) -> QdrantClient:
    return QdrantClient(url=url or get_settings().qdrant_url, timeout=120)


def point_id(namespace: str, collection: str, representation: str, source_id, model: str) -> str:
    return str(uuid.uuid5(uuid.UUID(namespace), f"{collection}:{representation}:{source_id}:{model}"))


class CollectionMismatch(RuntimeError):
    pass


def ensure_collection(client: QdrantClient, name: str, dim: int, distance: str,
                      keyword_fields: Iterable[str] = (), integer_fields: Iterable[str] = ()) -> bool:
    """Create the collection (if missing) and any missing payload indexes. Returns True when created."""
    created = False
    if not client.collection_exists(name):
        client.create_collection(name, vectors_config=models.VectorParams(size=int(dim),
                                                                          distance=models.Distance(distance)))
        created = True
    info = client.get_collection(name)
    vec = info.config.params.vectors
    size = getattr(vec, "size", None)
    if size is not None and int(size) != int(dim):
        raise CollectionMismatch(
            f"Qdrant collection '{name}' stores {size}-dim vectors but the embedding model produces {dim}-dim "
            f"vectors. Use another collection name in the profile (index.text_collection / toc_collection) "
            f"or drop the collection and re-index.")
    existing = set((info.payload_schema or {}).keys())
    for f in keyword_fields:
        if f not in existing:
            client.create_payload_index(name, f, field_schema=models.PayloadSchemaType.KEYWORD)
    for f in integer_fields:
        if f not in existing:
            client.create_payload_index(name, f, field_schema=models.PayloadSchemaType.INTEGER)
    return created


def match(field: str, value) -> models.FieldCondition:
    if isinstance(value, (list, tuple, set)):
        return models.FieldCondition(key=field, match=models.MatchAny(any=[str(v) for v in value]))
    return models.FieldCondition(key=field, match=models.MatchValue(value=str(value)))


def make_filter(must: list | None = None) -> models.Filter | None:
    must = [m for m in (must or []) if m is not None]
    return models.Filter(must=must) if must else None


def scroll_ids(client: QdrantClient, collection: str, flt: models.Filter | None, limit: int | None = None) -> set[str]:
    ids: set[str] = set()
    offset = None
    while True:
        pts, offset = client.scroll(collection, scroll_filter=flt, limit=1000, offset=offset,
                                    with_payload=False, with_vectors=False)
        ids.update(str(p.id) for p in pts)
        if offset is None or (limit is not None and len(ids) >= limit):
            return ids


def count(client: QdrantClient, collection: str, flt: models.Filter | None) -> int:
    return int(client.count(collection, count_filter=flt, exact=True).count)
