"""Visual collection layout + two-stage search on hand-made points (FakeColQwen vectors): planted page first,
version isolation, text-guided prefetch rescuing a page the pooled ANN misses, exhaustive mode, filters, LRU."""

from __future__ import annotations

import uuid

import numpy as np
import pytest
from qdrant_client import models

from eidos.index.qdrant_store import get_client
from eidos.rag import visual_store as vs
from rag_visual.fakes import keyword_vec, unit


def _point(vid, page_no, vecs, unit_kind="page_image", **pl):
    pid = str(uuid.uuid4())
    page_id = pl.pop("page_id", str(uuid.uuid4()))
    vecs = np.asarray(vecs, dtype=np.float32)
    payload = {"document_version_id": str(vid), "page_id": page_id, "page_number": page_no, "unit_kind": unit_kind,
               "region_id": None, **pl}
    pooled = unit(vecs.mean(axis=0))
    return models.PointStruct(id=pid, vector={vs.POOLED: pooled.tolist(), vs.MULTI: vecs.tolist()},
                              payload=payload), page_id


def _bg(n, tag="bg"):
    return [keyword_vec(f"{tag}{i}") for i in range(n)]


def test_collection_layout_and_mismatch(collection):
    c = get_client()
    assert vs.ensure_visual_collection(c, collection) is True
    assert vs.ensure_visual_collection(c, collection) is False  # idempotent
    info = c.get_collection(collection)
    v = info.config.params.vectors
    assert v[vs.POOLED].size == 320 and v[vs.POOLED].multivector_config is None
    m = v[vs.MULTI]
    assert m.size == 320 and m.multivector_config.comparator == models.MultiVectorComparator.MAX_SIM
    assert m.hnsw_config.m == 0 and m.on_disk is True and m.datatype == models.Datatype.FLOAT16
    assert m.quantization_config.scalar.type == models.ScalarType.INT8
    assert m.quantization_config.scalar.quantile == pytest.approx(0.99)
    schema = set(info.payload_schema)
    assert set(vs.KEYWORD_FIELDS) | set(vs.INTEGER_FIELDS) <= schema
    other = collection + "_plain"
    c.create_collection(other, vectors_config=models.VectorParams(size=128, distance=models.Distance.COSINE))
    try:
        with pytest.raises(vs.VisualCollectionMismatch, match="named vectors"):
            vs.ensure_visual_collection(c, other)
    finally:
        c.delete_collection(other)
    with pytest.raises(vs.VisualCollectionMismatch, match="64"):
        vs.ensure_visual_collection(c, collection, dim=64)


@pytest.fixture()
def populated(collection, fake, colqwen_role):
    """v1: page 1 'pump', page 2 'valve', page 3 'cable' (+ a view of page 1 with 'pump'); v2: page 1 'pump'."""
    c = get_client()
    vs.ensure_visual_collection(c, collection)
    v1, v2 = uuid.uuid4(), uuid.uuid4()
    pts = []
    ids = {}
    for vid, no, kw in ((v1, 1, "pump"), (v1, 2, "valve"), (v1, 3, "cable"), (v2, 1, "pump")):
        p, page_id = _point(vid, no, [keyword_vec(kw)] * 2 + _bg(10), toc_node_ids=[f"toc{no}"])
        pts.append(p)
        ids[(vid, no)] = (str(p.id), page_id)
    p, _ = _point(v1, 1, [keyword_vec("pump")] + _bg(3), unit_kind="view_crop", page_id=ids[(v1, 1)][1],
                  region_id=str(uuid.uuid4()))
    pts.append(p)
    ids["view"] = str(p.id)
    c.upsert(collection, points=pts, wait=True)
    return {"col": collection, "v1": v1, "v2": v2, "ids": ids, "opts": {"collection": collection}}


def test_search_ranks_planted_page_and_isolates_versions(populated):
    d = populated
    tr: dict = {}
    hits = vs.search_visual("pump", version_ids=[str(d["v1"])], top_k=5, options=d["opts"], trace=tr)
    assert hits and hits[0]["page_number"] == 1 and hits[0]["document_version_id"] == str(d["v1"])
    assert {h["document_version_id"] for h in hits} == {str(d["v1"])}  # v2's pump page never shows up
    assert hits[0]["rank"] == 1 and hits[0]["score"] >= hits[-1]["score"]
    assert set(hits[0]) >= {"point_id", "unit_kind", "page_id", "region_id", "document_version_id", "page_number",
                            "score", "rank", "payload"}
    assert tr["mode"] == "exhaustive" and tr["scope_units"] == 4
    hits = vs.search_visual("valve", version_ids=[str(d["v1"])], top_k=1, options=d["opts"])
    assert hits[0]["page_number"] == 2
    both = vs.search_visual("pump", version_ids=[str(d["v1"]), str(d["v2"])], top_k=10, options=d["opts"])
    assert {h["document_version_id"] for h in both[:3]} == {str(d["v1"]), str(d["v2"])}
    # filters
    only_views = vs.search_visual("pump", version_ids=[str(d["v1"])], filters={"unit_kinds": ["view_crop"]},
                                  options=d["opts"])
    assert [h["point_id"] for h in only_views] == [d["ids"]["view"]]
    rng = vs.search_visual("pump", version_ids=[str(d["v1"])], filters={"page_range": [2, 3]}, options=d["opts"])
    assert {h["page_number"] for h in rng} == {2, 3}
    toc = vs.search_visual("pump", version_ids=[str(d["v1"])], filters={"toc_node_ids": ["toc3"]},
                           options=d["opts"])
    assert [h["page_number"] for h in toc] == [3]
    # nothing for an unknown version / empty query
    assert vs.search_visual("pump", version_ids=[str(uuid.uuid4())], options=d["opts"]) == []
    assert vs.search_visual("  ", version_ids=[str(d["v1"])], options=d["opts"]) == []


def test_query_vectors_lru(populated, fake):
    d = populated
    vs.clear_query_cache()
    for _ in range(3):
        vs.search_visual("pump suction", version_ids=[str(d["v1"])], options=d["opts"])
    assert fake.calls["query"] == 1
    info = vs.query_cache_info()
    assert info["size"] == 1 and info["hits"] >= 2
    vs.search_visual("pump discharge", version_ids=[str(d["v1"])], options=d["opts"])
    assert fake.calls["query"] == 2


def test_text_guided_prefetch_rescues_page_missed_by_pooled_ann(collection, fake, colqwen_role):
    """Target page: one exact 'pump' patch among many filler patches (pooled vector far from the query);
    30 distractors: patches half-similar to 'pump' (pooled vector close to the query, MAX_SIM lower)."""
    c = get_client()
    vs.ensure_visual_collection(c, collection)
    vid = uuid.uuid4()
    q = keyword_vec("pump")
    rng = np.random.default_rng(7)
    pts = []
    target, target_page = _point(vid, 1, [q] + _bg(60, "fill"))
    pts.append(target)
    for i in range(30):
        vecs = [unit(0.55 * q + 0.835 * unit(rng.standard_normal(320))) for _ in range(5)]
        p, _ = _point(vid, 2 + i, vecs)
        pts.append(p)
    c.upsert(collection, points=pts, wait=True)
    opts = {"collection": collection, "exhaustive_max_units": 5, "prefetch_limit": 5, "text_prefetch_limit": 5}
    tr: dict = {}
    miss = vs.search_visual("pump", version_ids=[str(vid)], top_k=5, options=opts, trace=tr)
    assert tr["mode"] == "prefetch" and str(target.id) not in [h["point_id"] for h in miss]
    hit = vs.search_visual("pump", version_ids=[str(vid)], top_k=5, options=opts, text_page_ids=[target_page])
    assert hit[0]["point_id"] == str(target.id)
    # small scope: exact MAX_SIM over everything finds it without text hints
    exact = vs.search_visual("pump", version_ids=[str(vid)], top_k=5, options={**opts, "exhaustive_max_units": 100},
                             trace=tr)
    assert tr["mode"] == "exhaustive" and exact[0]["point_id"] == str(target.id)


def test_search_without_index_or_role(collection, fake):
    vid = str(uuid.uuid4())
    assert vs.search_visual("pump", version_ids=[vid], options={"collection": collection}) == []  # no collection
    vs.ensure_visual_collection(get_client(), collection)
    # role inactive (seed): no query embedding possible -> []
    assert vs.search_visual("pump", version_ids=[vid], options={"collection": collection}) == []
    assert vs.visual_available([vid], options={"collection": collection}) is False
