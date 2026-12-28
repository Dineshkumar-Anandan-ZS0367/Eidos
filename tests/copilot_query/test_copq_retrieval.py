"""Retrieval over a synthetic processed version: doc-number-first routing, location resolution / relaxation,
dedupe across channels, provenance and the retrieval cache (hit, invalidation on corpus change)."""

from __future__ import annotations

from collections import Counter

from eidos.copilot import caches, planner
from eidos.copilot.location import resolve_location
from eidos.copilot.retrieval import retrieve, retrieve_detailed


class CountingService:
    """Proxy that counts calls into the real RetrievalService."""

    def __init__(self, svc):
        self.svc = svc
        self.calls = Counter()

    def __getattr__(self, name):
        fn = getattr(self.svc, name)

        def wrapped(*a, **k):
            self.calls[name] += 1
            return fn(*a, **k)
        return wrapped


def _plan(req, **over):
    p = planner.deterministic_plan(req, planner.DEFAULTS, plan_key=f"test-{req.id}")
    for k, v in over.items():
        setattr(p, k, v)
    return p


def _keys(items):
    return [(i.ref_kind, i.ref_id) for i in items]


def test_doc_number_first_routing(corpus, svc, req_factory):
    req = req_factory(description_raw="SHELL PLATE LAYOUT AND DETAILS (020-T-1001 ~ 1002) shell plates weight",
                      unit_raw="kg", dimension={"kind": "tank", "label": "Crude oil tank"})
    p = _plan(req)
    assert p.identifiers[:2] == ["020-T-1001", "020-T-1002"]
    out = retrieve_detailed(req, p, version_ids=[corpus["version_id"]], service=svc, use_cache=False)
    stages = [s["stage"] for s in out.trace["stages"] if not s.get("skipped")]
    assert stages[0] == "doc_number"
    dn = out.trace["stages"][0]
    assert dn["nodes"] == 2  # 020-T-1001 and 020-T-1002 found by suffix match on 4118-020-T-100x
    items = out.items
    toc = [i for i in items if i.ref_kind == "toc_node"]
    assert {i.doc_number for i in toc} >= {"4118-020-T-1001", "4118-020-T-1002"}
    rows = {i.ref_id: i for i in items if i.ref_kind == "row"}
    shell = rows[str(corpus["rows"]["t1001_1"])]
    assert "doc_number" in shell.retrieval_method
    assert shell.doc_number == "4118-020-T-1001" and shell.revision == "B"
    assert shell.page_id == str(corpus["pages"]["t1001"]) and shell.page_number == 1 and shell.bbox
    assert shell.source_type == "table_row" and "48250" in shell.source_text
    assert shell.extracted["meta"]["row_data"]["WEIGHT (kg)"] == "48250"
    assert shell.graph_node_ids[0] == f"row:{shell.ref_id}"
    # identifier-routed evidence outranks generic text hits
    assert items[0].retrieval_method.startswith("doc_number")
    assert len(items) <= caches.copilot_settings()["max_candidates"]
    # version isolation: nothing from other versions
    assert all(i.document_version_id == str(corpus["version_id"]) for i in items)


def test_dedupe_across_channels(corpus, svc, req_factory):
    req = req_factory(description_raw="SHELL PLATES weight for 020-T-1001", unit_raw="kg")
    out = retrieve_detailed(req, _plan(req), version_ids=[corpus["version_id"]], service=svc, use_cache=False)
    keys = _keys(out.items)
    assert len(keys) == len(set(keys))  # one item per canonical ref
    shell = next(i for i in out.items if i.ref_id == str(corpus["rows"]["t1001_1"]))
    methods = shell.retrieval_method.split("+")
    assert "doc_number" in methods and len(methods) >= 2, shell.retrieval_method  # same fact, channels merged
    assert len(shell.retrieval_method) <= 32


def test_location_resolution_levels(corpus, svc):
    vids = [corpus["version_id"]]
    exact = resolve_location("WARE HOUSE", version_ids=vids)
    assert exact.method == "exact" and str(corpus["nodes"]["ware"]) in exact.toc_node_ids
    # "ADMIN BLDG" is only a view label on the admin page -> exact via region label, scope = that document
    admin = resolve_location("ADMIN BLDG", version_ids=vids)
    assert admin.method == "exact" and str(corpus["nodes"]["admin"]) in admin.toc_node_ids
    alias = resolve_location("ADMIN BLOCK", version_ids=vids, plan_aliases=["ADMINISTRATION BUILDING"])
    assert alias.method == "alias" and str(corpus["nodes"]["admin"]) in alias.toc_node_ids
    policy_alias = resolve_location("ADM-B", version_ids=vids,
                                    cfg={"aliases": {"adm b": ["Administration Building"]}})
    assert policy_alias.method == "alias"
    nothing = resolve_location("JETTY", version_ids=vids)
    assert nothing.method in (None, "semantic") and not nothing.toc_node_ids
    sem = resolve_location("JETTY", version_ids=vids, service=svc)
    assert sem.method in ("semantic", None)


def test_structured_location_scoping_and_relaxation(corpus, svc, req_factory):
    vids = [corpus["version_id"]]
    req = req_factory(description_raw="PVC DOOR SINGLE LEAF", unit_raw="Nos",
                      dimension={"kind": "location", "label": "ADMIN BLOCK"})
    p = _plan(req)
    p.location_constraints = {**p.location_constraints, "aliases": ["ADMINISTRATION BUILDING"]}
    out = retrieve_detailed(req, p, version_ids=vids, service=svc, use_cache=False)
    st = next(s for s in out.trace["stages"] if s["stage"] == "structured")
    assert st["scoped"] and st["location"]["method"] == "alias"
    admin_row = next(i for i in out.items if i.ref_id == str(corpus["rows"]["admin_1"]))
    assert admin_row.extracted["location"]["match"] is True
    ware_rows = [i for i in out.items if i.ref_id == str(corpus["rows"]["ware_1"])]
    assert not ware_rows or ware_rows[0].extracted["location"]["match"] is None  # other location: not confirmed
    assert out.items.index(admin_row) < (out.items.index(ware_rows[0]) if ware_rows else 999)
    # unknown location -> the filter is relaxed, never "absent": evidence still comes back
    req2 = req_factory(description_raw="PVC DOOR SINGLE LEAF", unit_raw="Nos",
                       dimension={"kind": "location", "label": "PUMP HOUSE"})
    out2 = retrieve_detailed(req2, _plan(req2), version_ids=vids, service=svc, use_cache=False)
    assert any(r["dropped"] in ("location_scope", "location_metadata") for r in out2.trace["relaxed"])
    assert out2.trace["location"]["resolved"] is False
    assert any(i.ref_id == str(corpus["rows"]["admin_1"]) for i in out2.items)
    hyb = next(s for s in out2.trace["stages"] if s["stage"] == "hybrid")
    assert "PUMP HOUSE" in hyb["query"]


def test_retrieval_cache_and_invalidation(corpus, svc, req_factory):
    from sqlalchemy import text

    from eidos.db.session import session_scope

    vids = [corpus["version_id"]]
    req = req_factory(description_raw="STEEL DOOR DOUBLE LEAF copq-rcache", unit_raw="Nos")
    p = _plan(req)
    cs = CountingService(svc)
    a = retrieve_detailed(req, p, version_ids=vids, service=cs)
    assert not a.cached and a.items and cs.calls["hybrid"] >= 1
    n = sum(cs.calls.values())
    b = retrieve_detailed(req, p, version_ids=vids, service=cs)
    assert b.cached and b.key == a.key and sum(cs.calls.values()) == n  # no service calls on a hit
    assert [i.model_dump() for i in b.items] == [i.model_dump(mode="json") for i in a.items] or \
        _keys(b.items) == _keys(a.items)
    assert retrieve(req, p, version_ids=vids, service=cs) == b.items
    # same plan, other corpus version set -> other key
    k_other, _ = __import__("eidos.copilot.retrieval", fromlist=["x"]).retrieval_cache_key(
        p, vids + ["00000000-0000-0000-0000-000000000001"], fresh=True)
    assert k_other != a.key
    # re-processing changes the corpus snapshot -> the cached retrieval is not reused
    with session_scope() as s:
        s.execute(text("UPDATE document_versions SET stage_status = stage_status || '{\"extract\": \"rerun\"}' "
                       "WHERE id = :v"), {"v": corpus["version_id"]})
    caches.clear_snapshot_memo()
    c = retrieve_detailed(req, p, version_ids=vids, service=cs)
    assert not c.cached and c.key != a.key and sum(cs.calls.values()) > n
    # a changed plan (e.g. other location) is another key too
    p2 = p.model_copy(update={"location_constraints": {"label": "WARE HOUSE"}})
    d = retrieve_detailed(req, p2, version_ids=vids, service=cs)
    assert d.key != c.key


def test_graph_and_visual_stages_follow_policy(corpus, svc, req_factory, _env_and_fakes):
    vids = [corpus["version_id"]]
    fake_visual = _env_and_fakes
    fake_visual.hits = [{"point_id": "x", "unit_kind": "view_crop", "page_id": str(corpus["pages"]["admin"]),
                         "region_id": str(corpus["regions"]["admin_plan"]),
                         "document_version_id": str(corpus["version_id"]), "page_number": 4, "score": 0.9,
                         "rank": 1, "payload": {"model": "fake-colqwen"}}]
    req = req_factory(description_raw="PVC doors with powder coated aluminium frames", unit_raw="Nos")
    p = _plan(req)
    out = retrieve_detailed(req, p, version_ids=vids, service=svc, use_cache=False)
    st = {s["stage"]: s for s in out.trace["stages"]}
    assert not st["visual"].get("skipped")  # count intent -> visual stage runs
    view = next(i for i in out.items if i.ref_kind == "region")
    assert view.retrieval_method.startswith("visual") and view.source_type == "drawing_view"
    assert view.region_id == str(corpus["regions"]["admin_plan"])
    # without visual in the strategy the stage is skipped
    p2 = p.model_copy(update={"strategy": [s for s in p.strategy if s != "visual"]})
    out2 = retrieve_detailed(req, p2, version_ids=vids, service=svc, use_cache=False)
    assert next(s for s in out2.trace["stages"] if s["stage"] == "visual").get("skipped")
    assert "graph" in st and not st["graph"].get("skipped")  # runs once fact evidence exists
    assert all("error" not in x and not x.get("errors") for x in out.trace["stages"]), out.trace["stages"]
