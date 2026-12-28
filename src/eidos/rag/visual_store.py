"""Visual (ColQwen) index in Qdrant: collection bootstrap, availability, two-stage visual search.

Collection (profile visual.collection, default `eidos_visual`), two named vectors per point:
    pooled   320-d Cosine, HNSW, in RAM          - mean of the unit's multivector, L2-normalised (first stage)
    colqwen  320-d Cosine multivector, MAX_SIM    - every patch / token vector; hnsw m=0 (never an ANN graph),
             on disk, float16 originals, int8 scalar quantization (quantile 0.99, not forced into RAM)
One point = one visual unit (`page_image` or `view_crop`); its payload carries the graph metadata of that leaf
(ids, TOC chain, section path, drawing type, view label/bbox, object ids, model, config hash) - see visual_stage.

search_visual(): the query is embedded by ColQwen (per-token vectors, cached in an LRU keyed by model, query
config and text), then `query_points(using="colqwen", query=<multivector>)` rescoring the candidates of
  - the pooled ANN (limit prefetch_limit) and
  - a text-guided prefetch over the pages of text / lexical hits (text_page_ids, limit text_prefetch_limit),
both restricted to the requested versions (+ filters). When the filtered scope holds <= exhaustive_max_units
points no prefetch is used: MAX_SIM is then exact over the whole scope. Quantized candidates are rescored with the
originals. Settings: DEFAULTS < ruleset visual_defaults < profile `visual` < options.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections import OrderedDict

import numpy as np
from qdrant_client import QdrantClient, models
from sqlalchemy import select

from eidos.db.models import VectorIndexReference
from eidos.db.session import session_scope
from eidos.index.qdrant_store import CollectionMismatch, get_client, match

log = logging.getLogger(__name__)

POOLED, MULTI = "pooled", "colqwen"
VECTOR_TYPE = "visual"
DEFAULT_DIM = 320
# Same values as config/seed/rag/visual.yaml (a database seeded before that file behaves identically)
DEFAULTS: dict = {
    "enabled": True, "provider_key": "colqwen", "collection": "eidos_visual",
    "point_namespace": "6f1d2a7c-3b9e-5c40-9a8d-1e2f3a4b5c6d", "payload_version": 1,
    "units": ["page_image", "view_crop"], "page_max_side": 1536, "view_max_side": 1280, "view_dpi": 200,
    "max_section_path": 6, "max_title_chars": 160, "max_object_ids": 20, "page_workers": 8, "unit_parallel": 4,
    "prefer_grpc": True, "grpc_port": 6334, "cache_vectors": False, "upsert_max_vectors": 6000,
    "prefetch_limit": 200, "text_prefetch_limit": 100, "exhaustive_max_units": 2000, "query_cache_size": 256,
    "rescore": True,
}
KEYWORD_FIELDS = ("document_id", "document_version_id", "page_id", "region_id", "toc_node_id", "toc_node_ids",
                  "unit_kind", "discipline", "doc_kind", "drawing_type", "region_subtype", "page_family",
                  "model_name")
INTEGER_FIELDS = ("page_number", "pack_page_number")


class VisualCollectionMismatch(CollectionMismatch):
    pass


# ---------------------------------------------------------------------------------------------- settings
def visual_settings(s, version_id=None, overrides: dict | None = None) -> dict:
    """DEFAULTS < ruleset `visual_defaults` < profile `visual` block (of the version's profile) < overrides."""
    from eidos.index.config import area_settings, deep_merge

    return deep_merge(DEFAULTS, area_settings("visual", s, version_id=version_id, overrides=overrides))


# ---------------------------------------------------------------------------------------------- collection
def ensure_visual_collection(client: QdrantClient, name: str, dim: int = DEFAULT_DIM) -> bool:
    """Create the visual collection (if missing) and its payload indexes; validate an existing one.
    Returns True when created. Raises VisualCollectionMismatch when an existing collection has another layout."""
    created = False
    if not client.collection_exists(name):
        try:
            client.create_collection(name, vectors_config={
                POOLED: models.VectorParams(size=int(dim), distance=models.Distance.COSINE),
                MULTI: models.VectorParams(
                    size=int(dim), distance=models.Distance.COSINE,
                    multivector_config=models.MultiVectorConfig(comparator=models.MultiVectorComparator.MAX_SIM),
                    hnsw_config=models.HnswConfigDiff(m=0), on_disk=True, datatype=models.Datatype.FLOAT16,
                    quantization_config=models.ScalarQuantization(scalar=models.ScalarQuantizationConfig(
                        type=models.ScalarType.INT8, quantile=0.99, always_ram=False))),
            })
            created = True
        except Exception:  # another worker created it meanwhile
            if not client.collection_exists(name):
                raise
    info = client.get_collection(name)
    problems = _layout_problems(info.config.params.vectors, int(dim))
    if problems:
        raise VisualCollectionMismatch(
            f"Qdrant collection '{name}' does not have the visual layout ({'; '.join(problems)}). Use another "
            f"collection name in the profile (visual.collection) or drop the collection and re-index "
            f"(eidos visual-reindex).")
    existing = set((info.payload_schema or {}).keys())
    for f in KEYWORD_FIELDS:
        if f not in existing:
            client.create_payload_index(name, f, field_schema=models.PayloadSchemaType.KEYWORD)
    for f in INTEGER_FIELDS:
        if f not in existing:
            client.create_payload_index(name, f, field_schema=models.PayloadSchemaType.INTEGER)
    return created


def _layout_problems(vecs, dim: int) -> list[str]:
    if not isinstance(vecs, dict):
        return ["a single unnamed vector instead of named vectors 'pooled' + 'colqwen'"]
    out = []
    for nm in (POOLED, MULTI):
        if nm not in vecs:
            out.append(f"named vector '{nm}' is missing")
            continue
        v = vecs[nm]
        if int(v.size) != dim:
            out.append(f"'{nm}' has {v.size}-dim vectors, the model produces {dim}")
        if str(getattr(v.distance, "value", v.distance)).lower() != "cosine":
            out.append(f"'{nm}' uses {v.distance} distance instead of Cosine")
    if MULTI in vecs:
        mv = vecs[MULTI].multivector_config
        if mv is None or str(getattr(mv.comparator, "value", mv.comparator)).lower() != "max_sim":
            out.append(f"'{MULTI}' is not a MAX_SIM multivector")
    if POOLED in vecs and vecs[POOLED].multivector_config is not None:
        out.append(f"'{POOLED}' must be a single vector")
    return out


# ---------------------------------------------------------------------------------------------- availability
def visual_available(version_ids: list[str], *, options: dict | None = None) -> bool:
    """The visual collection exists and >= 1 unit of these versions is indexed (ledger)."""
    vids = _uuids(version_ids)
    if not vids:
        return False
    with session_scope() as s:
        cfg = visual_settings(s, version_id=vids[0], overrides=options)
        hit = s.scalar(select(VectorIndexReference.id).where(
            VectorIndexReference.vector_type == VECTOR_TYPE, VectorIndexReference.indexing_status == "indexed",
            VectorIndexReference.qdrant_collection == cfg["collection"],
            VectorIndexReference.document_version_id.in_(vids)).limit(1))
    if hit is None:
        return False
    try:
        return bool(get_client().collection_exists(cfg["collection"]))
    except Exception:  # noqa: BLE001 - Qdrant down: no visual channel
        return False


# ---------------------------------------------------------------------------------------------- search
_QCACHE: OrderedDict = OrderedDict()
_QLOCK = threading.Lock()
_QSTATS = {"hits": 0, "misses": 0}


def clear_query_cache() -> None:
    with _QLOCK:
        _QCACHE.clear()


def query_cache_info() -> dict:
    with _QLOCK:
        return {"size": len(_QCACHE), **_QSTATS}



def query_config_hash(enc) -> str:
    raw = f"{getattr(enc, 'model_name', '')}|{getattr(enc, 'path', '')}|{getattr(enc, 'query_prefix', '')}|" \
          f"{getattr(enc, 'dim', DEFAULT_DIM)}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def query_vectors(enc, text: str, cache_size: int = 256) -> np.ndarray:
    """ColQwen query multivector [n, dim], LRU-cached by (model, query config, text)."""
    key = (getattr(enc, "model_name", ""), query_config_hash(enc), text)
    with _QLOCK:
        if key in _QCACHE:
            _QCACHE.move_to_end(key)
            _QSTATS["hits"] += 1
            return _QCACHE[key]
        _QSTATS["misses"] += 1
    q = np.asarray(enc.embed_query(text), dtype=np.float32)
    with _QLOCK:
        _QCACHE[key] = q
        while len(_QCACHE) > max(1, int(cache_size)):
            _QCACHE.popitem(last=False)
    return q


def visual_filter(version_ids: list[str], filters: dict | None = None) -> models.Filter:
    """Version scope + contract filters {toc_node_ids, page_range: [a, b], unit_kinds} (+ page_ids, disciplines,
    doc_kinds, drawing_types). `domains` / `object_types` are soft signals for the other channels: ignored here."""
    f = filters or {}
    must: list = [match("document_version_id", [str(v) for v in version_ids])]
    for key, field in (("toc_node_ids", "toc_node_ids"), ("unit_kinds", "unit_kind"), ("page_ids", "page_id"),
                       ("disciplines", "discipline"), ("doc_kinds", "doc_kind"), ("drawing_types", "drawing_type")):
        vals = f.get(key)
        if vals:
            must.append(match(field, list(vals) if isinstance(vals, (list, tuple, set)) else [vals]))
    pr = f.get("page_range")
    if pr and len(pr) == 2 and (pr[0] is not None or pr[1] is not None):
        must.append(models.FieldCondition(key="page_number", range=models.Range(
            gte=int(pr[0]) if pr[0] is not None else None, lte=int(pr[1]) if pr[1] is not None else None)))
    return models.Filter(must=must)


def search_visual(query_text: str, *, version_ids: list[str], filters: dict | None = None, top_k: int = 10,
                  text_page_ids: list[str] | None = None, options: dict | None = None,
                  trace: dict | None = None) -> list[dict]:
    """Visual hits for a question: [{point_id, unit_kind, page_id, region_id, document_version_id, page_number,
    score, rank, payload}] (best first). [] when there is no visual index / the role is not configured.
    `trace` (optional dict) receives mode, scope size and timings."""
    import time

    vids = _uuids(version_ids)
    if not (query_text or "").strip() or not vids or top_k <= 0:
        return []
    with session_scope() as s:
        cfg = visual_settings(s, version_id=vids[0], overrides=options)
    col = cfg["collection"]
    client = get_client()
    try:
        if not client.collection_exists(col):
            return []
    except Exception:  # noqa: BLE001 - Qdrant down: no visual channel
        log.warning("visual search: Qdrant not reachable")
        return []
    from eidos.providers import colqwen
    from eidos.providers.resolve import api_style_of
    from eidos.registry import get_provider

    provider = get_provider(cfg["provider_key"])
    if provider is None or api_style_of(provider) != "colqwen_pooling":
        return []
    t0 = time.perf_counter()
    enc = colqwen.client_for(provider)
    q = query_vectors(enc, query_text.strip(), int(cfg.get("query_cache_size", 256)))
    t_embed = time.perf_counter() - t0
    pooled_q = enc.pooled(q).tolist()
    flt = visual_filter([str(v) for v in vids], filters)
    n_scope = int(client.count(col, count_filter=flt, exact=True).count)
    if n_scope == 0:
        return []
    prefetch = None
    mode = "exhaustive"
    if n_scope > int(cfg.get("exhaustive_max_units", 2000)):
        mode = "prefetch"
        prefetch = [models.Prefetch(query=pooled_q, using=POOLED, filter=flt,
                                    limit=max(int(cfg.get("prefetch_limit", 200)), top_k))]
        if text_page_ids:
            tflt = models.Filter(must=[*flt.must, match("page_id", [str(p) for p in text_page_ids])])
            prefetch.append(models.Prefetch(query=pooled_q, using=POOLED, filter=tflt,
                                            limit=max(int(cfg.get("text_prefetch_limit", 100)), top_k)))
    res = client.query_points(
        col, query=q.tolist(), using=MULTI, prefetch=prefetch, query_filter=flt, limit=int(top_k),
        with_payload=True, with_vectors=False,
        search_params=models.SearchParams(quantization=models.QuantizationSearchParams(
            rescore=bool(cfg.get("rescore", True)))))
    hits = []
    for rank, p in enumerate(res.points, 1):
        pl = dict(p.payload or {})
        hits.append({"point_id": str(p.id), "unit_kind": pl.get("unit_kind"), "page_id": pl.get("page_id"),
                     "region_id": pl.get("region_id"), "document_version_id": pl.get("document_version_id"),
                     "page_number": pl.get("page_number"), "score": float(p.score), "rank": rank, "payload": pl})
    if trace is not None:
        trace.update({"mode": mode, "scope_units": n_scope, "query_vectors": int(q.shape[0]),
                      "embed_ms": int(t_embed * 1000), "total_ms": int((time.perf_counter() - t0) * 1000),
                      "model": enc.model_name, "collection": col})
    return hits


def _uuids(ids) -> list:
    import uuid

    out = []
    for v in ids or []:
        try:
            out.append(v if isinstance(v, uuid.UUID) else uuid.UUID(str(v)))
        except ValueError:
            continue
    return out
