"""Graph expansion in retrieval: bounded traversal (depth, hub skip, budget, allowlists), citations with section
path / physical page / printed label / view / bbox, uncertain flag for candidate / ambiguous links (also in the
LLM prompt). Synthetic data only (tests/export/graph_synth.py); the remote LLM is faked."""

from __future__ import annotations

import json
import uuid

import pytest

from eidos.db.session import session_scope
from eidos.graph import EdgeEvidence, add_edge
from eidos.ids import stable_id


def _ask(gq, opts, q, **kw):
    from eidos.query import ask

    r = ask(q, gq["version_id"], options=kw.pop("options", opts), use_llm=kw.pop("use_llm", False), **kw)
    json.dumps(r, default=str)
    return r


def _gcfg(**over):
    from eidos.index.config import deep_merge, ruleset_defaults

    with session_scope() as s:
        return deep_merge(ruleset_defaults("query_graph_expansion", s), over)


def _seed_result(oid, text="seed", score=1.0) -> dict:
    return {"object_id": str(oid), "object_type": "note", "score": score, "text": text, "signals": {}}


def _expand(gq, results, **over):
    from eidos.query.retrieval import graph_expand

    with session_scope() as s:
        return graph_expand(s, results, version_id=gq["version_id"], intent="identifier_lookup", gcfg=_gcfg(**over))


def test_answer_cites_view_printed_label_section_and_bbox(gq, opts):
    r = _ask(gq, opts, "P-101A pump suction strainer")
    hit = next(x for x in r["results"] if x["object_id"] == str(gq["objects"]["tag"]))
    assert hit["view"]["label"] == "PLAN" and hit["view"]["via"] == "IN_VIEW"
    assert hit["printed_label"] == "Sheet 1 of 3" and hit["pack_page_number"] == 501 and hit["bbox"]
    assert [n["title"] for n in hit["section_path"]] == ["SYNTH PACK", "DRAWINGS", "GENERAL ARRANGEMENT"]
    assert hit["section"] == "DRAWINGS > DWG-100 GENERAL ARRANGEMENT"
    cit = next(c for c in r["citations"] if c["object_id"] == str(gq["objects"]["tag"]))
    assert cit["view_label"] == "PLAN" and cit["printed_label"] == "Sheet 1 of 3"
    assert cit["bbox"] == {"x0": .1, "y0": .1, "x1": .16, "y1": .13} and cit["page_number"] == 1
    assert "view PLAN" in cit["location"] and 'printed "Sheet 1 of 3"' in cit["location"]
    assert "view PLAN" in r["answer"] and "Sheet 1 of 3" in r["answer"]  # the extractive answer cites them


def test_nested_section_is_the_deepest(gq, opts):
    from eidos.db.models import InformationObject, Page
    from eidos.query.retrieval import section_paths

    with session_scope() as s:
        o = InformationObject(id=stable_id("object", "iq_nested", gq["version_id"]),
                              document_id=gq["document_id"], document_version_id=gq["version_id"],
                              page_id=gq["pages"][2], object_type="note", content_text="sheet two note",
                              extraction_method="rules")
        s.add(o)
        s.flush()
        p = s.get(Page, gq["pages"][2])
        path = section_paths(s, {p.id: p}, {o.id: o})[o.id]
        s.delete(o)
    assert [n["title"] for n in path][-2:] == ["GENERAL ARRANGEMENT", "Sheet 2 details"]


def test_graph_expansion_adds_linked_context(gq, opts):
    r = _ask(gq, opts, "P-101A pump suction strainer")
    g = r["plan"]["graph_expansion"]
    assert g["seeds"] >= 1 and g["added"] >= 1 and "IN_SECTION" not in g["rel_types"]
    linked = [x for x in r["results"] if x.get("graph")]
    assert linked and all(x["graph"]["depth"] <= 2 for x in linked)
    # the PLAN view (via its drawing_view object) is pulled in through IN_VIEW with a decayed score
    plan = next(x for x in linked if x["object_id"] == str(gq["drawing_views"]["plan"]))
    assert plan["graph"]["via"][0]["rel_type"] == "IN_VIEW" and not plan["uncertain"]
    seed_score = max(x["score"] for x in r["results"] if not x.get("graph"))
    assert plan["score"] < seed_score
    assert any(s["step"] == "graph_expansion" for s in r["plan"]["steps"])


def test_candidate_edge_context_is_uncertain(gq, opts):
    """Callout -REFERENCES_VIEW (candidate, VLM)-> SECTION A-A: everything reached through it is uncertain."""
    o = {**opts, "query": {"graph_expansion": {"char_budget": 20000, "max_added": 20}}}
    r = _ask(gq, opts, "SEE SECTION", options={**o, "object_types": ["callout"]})
    linked = {x["object_id"]: x for x in r["results"] if x.get("graph")}
    sect = linked[str(gq["drawing_views"]["section"])]
    assert sect["uncertain"] and sect["graph"]["via"][0]["rel_type"] == "REFERENCES_VIEW"
    assert sect["graph"]["via"][0]["status"] == "candidate"
    nozzle = linked[str(gq["objects"]["nozzle"])]
    assert nozzle["uncertain"] and nozzle["graph"]["depth"] == 2
    assert nozzle["view"]["label"] == "SECTION A-A"
    note3 = linked.get(str(gq["objects"]["note3"]))
    assert note3 is None or note3["uncertain"]  # AMBIGUOUS APPLIES_TO
    assert r["plan"]["graph_expansion"]["uncertain_added"] >= 2
    unc = [c for c in r["citations"] if c["uncertain"]]
    assert unc and set(r["uncertain"]) == {c["n"] for c in unc}
    assert "[uncertain link]" in r["answer"]


def test_uncertain_context_is_marked_in_llm_prompt(gq, opts, monkeypatch):
    from eidos.providers.openai_compat import ChatResult, OpenAICompatClient

    seen: dict = {}

    def fake_chat(self, messages, json_schema=None, **kw):
        seen["messages"] = messages
        d = {"answer": "SEE SECTION A-A points to SECTION A-A [1]; nozzle N1 may be shown there [2].",
             "citations": [1, 2], "uncertain_citations": [2], "insufficient_evidence": False}
        return ChatResult(json.dumps(d), d, {}, "fake-llm", 0.01, 1)

    monkeypatch.setattr(OpenAICompatClient, "chat", fake_chat)
    o = {**opts, "object_types": ["callout"], "query": {"graph_expansion": {"char_budget": 20000}}}
    r = _ask(gq, opts, "SEE SECTION", options=o, use_llm=True)
    assert r["answer_mode"] == "llm" and r["plan"]["llm"]["prompt"]["version"] >= 2  # v3 adds project instructions
    system, user = seen["messages"][0]["content"], seen["messages"][1]["content"]
    assert "UNCERTAIN" in system and "] UNCERTAIN (" in user and "linked via REFERENCES_VIEW" in user
    assert "view SECTION A-A" in user and "printed \"Sheet 1 of 3\"" in user


# ------------------------------------------------------------------------------------- traversal limits
@pytest.fixture(scope="module")
def hubv(db):
    """A second synthetic version with a hub view (many IN_VIEW members) and a CONTINUES_ON chain of 3 hops."""
    from graph_synth import STAGE, build_graph_version, delete_graph_version

    from eidos.db.models import InformationObject, Page

    ids = build_graph_version("hub")
    vid, detail = ids["version_id"], ids["regions"]["detail_1"]
    with session_scope() as s:
        p1 = s.get(Page, ids["pages"][1])

        def obj(key, txt):
            o = InformationObject(id=stable_id("object", p1.id, STAGE, key), document_id=ids["document_id"],
                                  document_version_id=vid, page_id=p1.id, object_type="note", content_text=txt,
                                  bbox_normalized={"x0": .6, "y0": .3, "x1": .7, "y1": .32}, extraction_method="rules")
            s.add(o)
            s.flush()
            return o.id

        seed = ids["objects"]["detail_note"]
        members = [obj(f"member_{i}", f"detail member note {i} " + "x" * 40) for i in range(8)]
        for m in [seed, *members]:
            add_edge(s, version_id=vid, rel_type="IN_VIEW", src=("object", m), tgt=("region", detail), stage=STAGE,
                     page_id=p1.id, evidence=EdgeEvidence(page_id=p1.id, rule="hub"))
        chain = [obj(f"chain_{i}", f"continued text part {i}") for i in range(3)]
        prev = seed
        for c in chain:
            add_edge(s, version_id=vid, rel_type="CONTINUES_ON", src=("object", prev), tgt=("object", c),
                     stage=STAGE, page_id=p1.id)
            prev = c
    ids.update(seed=seed, members=members, chain=chain)
    yield ids
    delete_graph_version(ids)


def test_hub_is_reached_but_not_expanded_through(hubv):
    seed = [_seed_result(hubv["seed"], "DETAIL 1 anchor bolt")]
    added, info = _expand(hubv, seed, hub={"percentile": None, "min_degree": 5}, char_budget=100000, max_added=50)
    got = {x["object_id"] for x in added}
    assert str(hubv["regions"]["detail_1"]) in info["hubs"] and info["hub_max_degree"] == 5
    assert not got & {str(m) for m in hubv["members"]}  # nothing behind the hub view
    added, info = _expand(hubv, seed, hub={"percentile": None, "min_degree": 500}, char_budget=100000, max_added=50)
    assert {str(m) for m in hubv["members"]} <= {x["object_id"] for x in added} and not info["hubs"]


def test_depth_is_capped_at_two(hubv):
    seed = [_seed_result(hubv["seed"], "DETAIL 1 anchor bolt")]
    added, _ = _expand(hubv, seed, max_depth=5, char_budget=100000, max_added=50,
                       hub={"percentile": None, "min_degree": 5})
    got = {x["object_id"]: x for x in added}
    c1, c2, c3 = (str(c) for c in hubv["chain"])
    assert got[c1]["graph"]["depth"] == 1 and got[c2]["graph"]["depth"] == 2 and c3 not in got
    added, _ = _expand(hubv, seed, max_depth=1, char_budget=100000, max_added=50,
                       hub={"percentile": None, "min_degree": 5})
    assert c1 in {x["object_id"] for x in added} and c2 not in {x["object_id"] for x in added}


def test_budget_keeps_seeds_and_limits_linked_context(hubv):
    seeds = [_seed_result(hubv["seed"], "s" * 300)]
    big = {"percentile": None, "min_degree": 500}
    added, info = _expand(hubv, seeds, char_budget=100, hub=big)  # seeds alone exceed the budget
    assert added == [] and info["skipped_budget"] > 0 and info["budget"]["seed_chars"] == 300
    assert seeds[0]["text"] == "s" * 300  # seed hits are never dropped or changed
    added, info = _expand(hubv, seeds, char_budget=300 + 130, max_added=50, hub=big)
    assert 1 <= len(added) <= 3 and sum(len(x["text"]) for x in added) <= 130 and info["skipped_budget"] > 0
    scores = [x["score"] for x in added]
    assert scores == sorted(scores, reverse=True)  # best linked context first
    added, _ = _expand(hubv, seeds, char_budget=100000, max_added=2, hub=big)
    assert len(added) == 2


def test_allowlist_and_never_expand(hubv):
    seed = [_seed_result(hubv["seed"], "DETAIL 1 anchor bolt")]
    added, info = _expand(hubv, seed, intents={"identifier_lookup": ["CONTINUES_ON", "IN_SECTION", "ON_PAGE"]},
                          char_budget=100000, max_added=50)
    assert info["rel_types"] == ["CONTINUES_ON"]  # containment edges are never followed
    assert {x["object_id"] for x in added} == {str(c) for c in hubv["chain"][:2]}
    added, info = _expand(hubv, seed, enabled=False)
    assert added == [] and info["enabled"] is False


def test_rejected_edges_are_not_followed(hubv):
    from eidos.db.models import GraphEdge

    eid = stable_id("edge", "CONTINUES_ON", "object", hubv["seed"], "object", hubv["chain"][0], None)
    with session_scope() as s:
        e = s.get(GraphEdge, eid)
        e.status = "rejected"
    try:
        added, _ = _expand(hubv, [_seed_result(hubv["seed"])], intents={"identifier_lookup": ["CONTINUES_ON"]})
        assert added == []
    finally:
        with session_scope() as s:
            s.get(GraphEdge, eid).status = "confirmed"


def test_seed_kinds_include_rows_and_alias_tables(gq):
    """A table-row hit seeds its table, so the sibling fragment of the table group is reached (FRAGMENT_OF_TABLE)."""
    from sqlalchemy import text

    with session_scope() as s:
        rid = s.execute(text("SELECT id FROM table_rows WHERE table_id = :t AND row_index = 1"),
                        {"t": gq["tables"][0]}).scalar()
    seed = [{"object_id": None, "table_row_id": str(rid), "object_type": "table_row", "score": 1.0, "text": "L-001"}]
    added, info = _expand(gq, seed, char_budget=100000, max_added=50,
                          intents={"identifier_lookup": ["FRAGMENT_OF_TABLE"]})
    assert info["seeds"] == 2  # the row + its table (alias)
    assert str(gq["objects"]["table_1"]) in {x["object_id"] for x in added}


def test_uuid_helpers_are_stable():
    assert stable_id("x", uuid.UUID(int=1)) == stable_id("x", uuid.UUID(int=1))
