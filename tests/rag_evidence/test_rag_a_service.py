"""Phase 4/5 gates: each channel alone, version isolation, visual -> text grounding (search_visual monkeypatched),
deterministic fusion, graph intents that follow only their edges and report truncation, soft / strict domains."""

from __future__ import annotations

import sys
import types
import uuid

import pytest

from eidos.rag.evidence import EvidenceRef


def _keys(cands):
    return [c.key() for c in cands]


def _vids(cands):
    return {c.document_version_id for c in cands}


def test_needs_versions():
    from eidos.rag.retrieval_service import RetrievalService

    with pytest.raises(ValueError):
        RetrievalService([])


def test_search_text_alone(kb, kb2, svc_for):
    svc = svc_for(kb["version_id"])
    res = svc.search_text("cathodic protection anodes tank pad", top_k=5)
    assert res and res[0].key() == ("object", str(kb["objects"]["tank_p"]))
    assert {"semantic", "fulltext"} <= set(res[0].channels)
    assert res[0].models.get("text_model") == "fake-hash-64"
    assert all(set(c.channels) <= {"semantic", "fulltext", "table_row"} for c in res)
    assert _vids(res) == {str(kb["version_id"])}
    assert all(c.channels[n]["rank"] >= 1 and "raw" in c.channels[n] for c in res for n in c.channels)


def test_search_text_filters(kb, svc_for):
    svc = svc_for(kb["version_id"])
    res = svc.search_text("cathodic protection", filters={"page_range": [12, 13]}, top_k=10)
    assert res and all(12 <= c.page_number <= 13 for c in res)
    res = svc.search_text("cathodic protection", filters={"object_types": ["requirement"]}, top_k=10)
    assert res and all(c.object_type == "requirement" for c in res)
    res = svc.search_text("painting epoxy primer", filters={"toc_node_ids": [str(kb["nodes"]["paint"])]})
    assert res and all(8 <= c.page_number <= 10 for c in res)
    rows = svc.search_text("FOAM SYSTEM HYDRANT", representation_types=["table_row"], top_k=5)
    assert rows and rows[0].ref.kind == "row"


def test_each_channel_alone(kb, svc_for):
    svc = svc_for(kb["version_id"])
    lex, tr = svc.hybrid("cathodic protection anodes", channels=("lexical",))
    assert lex and all(set(c.channels) <= {"fulltext", "table_row"} for c in lex)
    assert set(tr["channels"]) == {"lexical"}
    txt, _ = svc.hybrid("cathodic protection anodes", channels=("text",))
    assert txt and all(set(c.channels) == {"semantic"} for c in txt)
    ident, _ = svc.hybrid("81-XV-1001", channels=("identifier",))
    assert ("object", str(kb["objects"]["valve1"])) in _keys(ident)
    assert all(set(c.channels) <= {"identifier", "entity", "toc_node"} for c in ident)
    vis, tr = svc.hybrid("anything", channels=("visual",))
    assert vis == [] and tr["channels"]["visual"]["hits"] == 0


def test_exact_identifier_doc_number(kb, svc_for):
    svc = svc_for(kb["version_id"])
    res = svc.search_exact_identifier("B224-020-81-41-DS-8210")
    assert ("toc_node", str(kb["nodes"]["fa_ds"])) in _keys(res)
    toc = next(c for c in res if c.ref.kind == "toc_node")
    assert toc.channels["toc_node"]["rank"] == 1 and toc.page_number == 4
    res = svc.search_exact_identifier("81-PT-2001")
    assert res[0].key() == ("object", str(kb["objects"]["pt"]))
    assert {"identifier", "entity"} <= set(res[0].channels)


def test_version_isolation(kb, kb2, svc_for, _env_and_fakes):
    a, b = str(kb["version_id"]), str(kb2["version_id"])
    _env_and_fakes.hits = [
        {"point_id": "p1", "unit_kind": "page_image", "page_id": str(kb2["pages"][11]), "region_id": None,
         "document_version_id": b, "page_number": 11, "score": 0.99, "rank": 1, "payload": {}},
        {"point_id": "p2", "unit_kind": "page_image", "page_id": str(kb["pages"][11]), "region_id": None,
         "document_version_id": a, "page_number": 11, "score": 0.5, "rank": 2, "payload": {}}]
    svc = svc_for(a)
    for q in ("cathodic protection", "81-XV-1001 gate valve", "B224-020-81-41-34213"):
        res, _ = svc.hybrid(q, top_k=30)
        assert res and _vids(res) == {a}
    assert _vids(svc.search_visual("tank", top_k=5)) == {a}
    assert _env_and_fakes.calls[-1]["version_ids"] == [a]
    assert svc.get_page_or_crop(str(kb2["pages"][11]))["objects"] == []
    assert svc.get_graph_neighbors(EvidenceRef("object", kb2["objects"]["valve1"]))["nodes"] == []
    both, _ = svc_for(a, b).hybrid("cathodic protection", top_k=30, channels=("lexical",))
    assert _vids(both) == {a, b}


def test_visual_to_text_grounding(gq, svc_for, _env_and_fakes):
    v = str(gq["version_id"])
    _env_and_fakes.hits = [
        {"point_id": "u1", "unit_kind": "view_crop", "page_id": str(gq["pages"][1]),
         "region_id": str(gq["regions"]["plan"]), "document_version_id": v, "page_number": 1, "score": 0.81,
         "rank": 1, "payload": {"model": "fake-colqwen"}},
        {"point_id": "u2", "unit_kind": "page_image", "page_id": str(gq["pages"][4]), "region_id": None,
         "document_version_id": v, "page_number": 4, "score": 0.62, "rank": 2, "payload": {"model": "fake-colqwen"}}]
    svc = svc_for(v)
    res = svc.search_visual("pump suction strainer", top_k=5)
    vis = [c for c in res if c.origin == "visual"]
    assert _keys(vis) == [("region", str(gq["regions"]["plan"])), ("page", str(gq["pages"][4]))]
    assert vis[0].models["visual_model"] == "fake-colqwen" and vis[0].channels["visual"]["raw"] == pytest.approx(0.81)
    assert vis[0].bbox == {"x0": .05, "y0": .05, "x1": .4, "y1": .5} and vis[1].bbox is None
    grounded = [c for c in res if c.origin == "visual_grounded"]
    tag = ("object", str(gq["objects"]["tag"]))
    assert tag in _keys(grounded)  # the strainer tag is inside the PLAN view
    g = next(c for c in grounded if c.key() == tag)
    assert g.extra["grounded_from"] == f"region:{gq['regions']['plan']}" and g.channels["visual_grounded"]["raw"] >= 1
    assert ("object", str(gq["objects"]["spec_req"])) in _keys(grounded)  # "pump suction" on page 4

    res, trace = svc.hybrid("P-101A pump suction strainer", top_k=20)
    assert trace["text_page_ids"] >= 1
    assert str(gq["pages"][1]) in _env_and_fakes.calls[-1]["text_page_ids"]  # text hits guide the visual search
    top = next(c for c in res if c.key() == tag)
    assert {"visual_grounded"} < set(top.channels) and top.origin == "direct"  # fused, keeps every channel
    assert tag in _keys(res[:3])


def test_no_visual_module_means_no_visual(gq, svc_for, monkeypatch):
    monkeypatch.setitem(sys.modules, "eidos.rag.visual_store", None)  # import fails
    svc = svc_for(gq["version_id"])
    assert svc.search_visual("pump") == []
    res, tr = svc.hybrid("pump suction strainer", top_k=5)
    assert res and "unavailable" in tr["channels"]["visual"]["note"]


def test_fusion_is_deterministic(kb, svc_for):
    from eidos.rag.fusion import DEFAULTS, fuse_refs

    sig = {"a": [(("object", "2"), 1.0), (("object", "1"), 0.5)], "b": [(("object", "1"), 3.0), (("object", "2"), 1.0)]}
    out1 = fuse_refs(sig, {"a": 1.0, "b": 1.0}, 60)
    out2 = fuse_refs(dict(reversed(list(sig.items()))), {"a": 1.0, "b": 1.0}, 60)
    assert [f["key"] for f in out1] == [f["key"] for f in out2] == [("object", "1"), ("object", "2")]  # tie -> key
    assert out1[0]["channels"] == {"a": {"rank": 2, "raw": 0.5}, "b": {"rank": 1, "raw": 3.0}}
    assert DEFAULTS["weights"]["visual"] == 1.0 and DEFAULTS["weights"]["visual_grounded"] == 0.8
    svc = svc_for(kb["version_id"])
    r1, _ = svc.hybrid("fire water gate valves class 150", top_k=15)
    r2, _ = svc.hybrid("fire water gate valves class 150", top_k=15)
    assert _keys(r1) == _keys(r2) and [c.fused_score for c in r1] == [c.fused_score for c in r2]
    assert len(set(_keys(r1))) == len(r1)  # deduplicated by canonical key


def test_weights_come_from_the_ruleset(kb, svc_for):
    from eidos.db.session import session_scope
    from eidos.index.config import ruleset_defaults
    from eidos.rag.fusion import DEFAULTS

    with session_scope() as s:
        seeded = ruleset_defaults("rag_retrieval", s)
    assert seeded["weights"] == DEFAULTS["weights"] and seeded["channels"] == DEFAULTS["channels"]
    svc = svc_for(kb["version_id"], rag={"weights": {"fulltext": 0.0}})
    assert svc.cfg["weights"]["fulltext"] == 0.0 and svc.cfg["weights"]["semantic"] == 1.0


# ------------------------------------------------------------------------------------------------ graph
def _rels(res):
    return {e["rel_type"] for e in res["edges"]}


def test_graph_table_continuation_follows_only_its_edges(gq, svc_for):
    svc = svc_for(gq["version_id"])
    res = svc.get_graph_neighbors(EvidenceRef("object", gq["objects"]["table_0"]), "table_continuation", depth=2)
    allowed = {"CONTINUES_ON", "FRAGMENT_OF_TABLE", "CAPTION_OF", "FOOTNOTE_OF"}
    assert res["rel_types"] == ["CONTINUES_ON", "FRAGMENT_OF_TABLE", "CAPTION_OF", "FOOTNOTE_OF"]
    assert res["edges"] and _rels(res) <= allowed
    assert ("table", str(gq["tables"][1])) in _keys(res["nodes"])
    n = next(c for c in res["nodes"] if c.key() == ("table", str(gq["tables"][1])))
    assert n.origin == "graph_expanded" and n.page_number == 5 and n.via[0]["rel_type"] in allowed
    assert {"edge_id", "rel_type", "tier", "status", "method"} <= set(n.via[0])
    assert all({"id", "rel_type", "tier", "status", "method", "confidence"} <= set(e) for e in res["edges"])
    assert res["truncated"] is None


def test_graph_legend_symbol(gq, svc_for):
    svc = svc_for(gq["version_id"])
    res = svc.get_graph_neighbors(EvidenceRef("object", gq["objects"]["legend_entry"]), "legend_symbol", depth=2)
    assert _rels(res) == {"EXPLAINS_SYMBOL_TYPE"}  # the tag's IN_VIEW edge is not followed
    assert _keys(res["nodes"]) == [("object", str(gq["objects"]["tag"]))]
    assert res["nodes"][0].bbox == {"x0": .1, "y0": .1, "x1": .16, "y1": .13}


def test_graph_cross_page_trace(gq, svc_for):
    svc = svc_for(gq["version_id"])
    res = svc.get_graph_neighbors(EvidenceRef("object", gq["objects"]["match_line"]), "cross_page_trace", depth=1)
    assert _rels(res) == {"CONTINUES_TO"}
    plan = next(c for c in res["nodes"] if c.ref.kind == "region")
    assert plan.ref.id == gq["regions"]["plan"] and plan.page_number == 1 and plan.uncertain  # candidate edge
    res2 = svc.get_graph_neighbors(EvidenceRef("region", gq["regions"]["section_aa"]), "cross_page_trace", depth=1)
    assert ("object", str(gq["objects"]["callout"])) in _keys(res2["nodes"])  # REFERENCES_VIEW into the view


def test_graph_connectivity_always_uncertain(kb, svc_for):
    svc = svc_for(kb["version_id"])
    res = svc.get_graph_neighbors(EvidenceRef("entity", kb["entities"]["pt"]), "connectivity")
    assert ("entity", str(kb["entities"]["valve1"])) in _keys(res["nodes"])
    assert _rels(res) <= {"CONNECTED_TO", "CONTINUES_TO", "SAME_ENTITY_AS", "IDENTIFIES_ENTITY"}
    assert res["nodes"] and all(c.uncertain for c in res["nodes"])


def test_graph_connectivity_intent_in_graph_expand(kb):
    from eidos.db.session import session_scope
    from eidos.index.config import ruleset_defaults
    from eidos.query.retrieval import graph_expand

    with session_scope() as s:
        g = ruleset_defaults("query_graph_expansion", s)
        seed = [{"object_id": str(kb["objects"]["pt"]), "object_type": "diagram_component", "score": 1.0,
                 "text": "pt", "entity_id": None}]
        added, info = graph_expand(s, seed, version_id=kb["version_id"], intent="connectivity", gcfg=g)
    assert info["rel_types"] == ["CONNECTED_TO", "CONTINUES_TO", "SAME_ENTITY_AS", "IDENTIFIES_ENTITY"]
    assert all(r["uncertain"] for r in added)


def test_graph_truncation_reported(gq, svc_for):
    svc = svc_for(gq["version_id"])
    ref = EvidenceRef("region", gq["regions"]["section_aa"])
    res = svc.get_graph_neighbors(ref, depth=2, limits={"max_nodes": 3})
    assert res["truncated"] and "max_nodes" in res["truncated"]
    res = svc.get_graph_neighbors(ref, depth=1, limits={"max_results": 1})
    assert len(res["nodes"]) == 1 and "max_results" in res["truncated"]
    res = svc.get_graph_neighbors(ref, ["ON_PAGE", "IN_VIEW"], depth=1)
    assert res["ignored_rel_types"] == ["ON_PAGE"] and _rels(res) <= {"IN_VIEW"}
    assert svc.get_graph_neighbors(ref, depth=5)["depth"] == 2


# ------------------------------------------------------------------------------------------------ lookups
def test_object_evidence_page_and_section(gq, svc_for):
    svc = svc_for(gq["version_id"])
    ev = svc.get_object_evidence(EvidenceRef("object", gq["objects"]["nozzle"]))
    assert ev["candidate"].page_number == 1 and ev["evidence"][0]["bbox"] == ev["candidate"].bbox
    ent = svc.get_object_evidence(EvidenceRef("entity", gq["entity"]))
    assert {o["page_number"] for o in ent["occurrences"]} == {1, 4}
    pc = svc.get_page_or_crop(str(gq["pages"][1]), region_id=str(gq["regions"]["section_aa"]), query="nozzle")
    assert pc["page"]["page_number"] == 1 and pc["crop_url"] and pc["image_url"].endswith("/image")
    oids = [c.ref.id for c in pc["objects"]]
    assert oids[0] == gq["objects"]["nozzle"] and gq["objects"]["tag"] not in oids  # only inside SECTION A-A
    assert gq["objects"]["detail_note"] in oids  # sub-region DETAIL 1
    sec = svc.get_section_pages(str(gq["nodes"]["dwg"]), page_window=2)
    assert [p.page_number for p in sec["pages"]] == [1, 2] and sec["total_pages"] == 3 and sec["truncated"]
    sec = svc.get_section_pages(str(gq["nodes"]["dwg"]), page_window=[2, 3])
    assert [p.page_number for p in sec["pages"]] == [2, 3]


def test_domains_soft_and_strict(kb, svc_for, monkeypatch):
    tank_p, life = str(kb["objects"]["tank_p"]), str(kb["objects"]["tank_life"])
    fake = types.ModuleType("eidos.domain.lookup")

    def effective_domains(s, version_ids, refs):
        out = {}
        for r in refs:
            if r.key()[1] == tank_p:
                out[r.key()] = [{"domain": "civil", "status": "assigned", "method": "rules"}]
            elif r.key()[1] == life:
                out[r.key()] = [{"domain": "electrical", "status": "assigned", "method": "rules"}]
            else:
                out[r.key()] = []
        return out

    fake.effective_domains = effective_domains
    monkeypatch.setitem(sys.modules, "eidos.domain.lookup", fake)
    svc = svc_for(kb["version_id"])
    q = "cathodic protection"
    soft, tr = svc.hybrid(q, filters={"domains": ["civil"]}, top_k=10, channels=("lexical",))
    assert tr["domains"]["boosted"] == 1 and life in {c.ref.id.__str__() for c in soft}
    assert soft[0].key() == ("object", tank_p) and soft[0].extra["domains"] == ["civil"]
    strict, tr = svc.hybrid(q, filters={"domains": ["civil"], "strict_domains": True}, top_k=10, channels=("lexical",))
    ids = {str(c.ref.id) for c in strict}
    assert life not in ids and tank_p in ids and tr["domains"]["removed"] == 1
    assert len(strict) == len(soft) - 1  # unclassified evidence stays


def test_unknown_ref_graph_and_page(kb, svc_for):
    svc = svc_for(kb["version_id"])
    assert svc.get_graph_neighbors(EvidenceRef("object", uuid.uuid4()))["error"]
    assert svc.get_page_or_crop(str(uuid.uuid4()))["error"]
