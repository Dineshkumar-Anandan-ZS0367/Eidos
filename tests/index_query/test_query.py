"""TOC-first query engine on the synthetic knowledge set (fake embedder, mocked LLM)."""

from __future__ import annotations

import json
import uuid

import pytest


def _ask(kb, opts, q, **kw):
    from eidos.query import ask

    r = ask(q, kb["version_id"], options=kw.pop("options", opts), **kw)
    json.dumps(r)  # CLI contract: JSON-serialisable without default=
    return r


def _node_ids(results):
    return [(r.get("toc_node") or {}).get("id") for r in results]


def test_intent_rules(db):
    from eidos.db.session import session_scope
    from eidos.index.config import area_settings
    from eidos.query.intent import classify

    with session_scope() as s:
        cfg = area_settings("query", s)
        cases = {
            "B224-020-81-41-34213": "identifier_lookup",
            "List all valves in the fire water section": "list_all",
            "How many instruments are there?": "aggregate",
            "Compare the pump datasheet with the ITP": "comparison",
            "Open the datasheet for the flame arrestor": "toc_navigation",
            "What is the design life of the cathodic protection?": "semantic_question",
        }
        for q, want in cases.items():
            assert classify(q, s, cfg).intent == want, q
        qi = classify("List all valves in the fire water section", s, cfg)
        assert qi.target == "valves" and qi.scope == "fire water section"
        qi = classify("Which spec covers 6-52-0014 and API 598 for tag 81-XV-1001?", s, cfg)
        kinds = {i["text"]: i["kind"] for i in qi.identifiers}
        assert kinds == {"6-52-0014": "doc_number", "API 598": "standard", "81-XV-1001": "tag"}


def test_doc_number_lookup(kb, opts):
    r = _ask(kb, opts, "B224-020-81-41-34213")
    assert r["intent"] == "identifier_lookup"
    top = r["plan"]["toc_candidates"][0]
    assert top["doc_number"] == "B224-020-81-41-34213" and top["signals"]["doc_number"] == 1.0
    assert len(r["plan"]["toc_candidates"]) == 1        # weaker candidates dropped (relative_min)
    assert not r["plan"]["fallback_used"]
    assert r["results"][0]["object_type"] == "toc_node" and r["results"][0]["pack_page_number"] == 101
    assert set(_node_ids(r["results"])) == {str(kb["nodes"]["pid"])}
    assert r["plan"]["scope"]["pages"] == ["1-3"]
    assert [s["step"] for s in r["plan"]["steps"]][:3] == ["intent", "embed_query", "toc_routing"]


def test_typo_title_routing(kb, opts):
    r = _ask(kb, opts, "What is the set pressure of the flame arrestor?")
    top = r["plan"]["toc_candidates"][0]
    assert top["toc_node_id"] == str(kb["nodes"]["fa_ds"])
    assert "fuzzy_title" in top["signals"] and any("flame~falme" in x for x in top["reasons"])
    assert not r["plan"]["fallback_used"]
    first = r["results"][0]
    assert first["object_id"] == str(kb["objects"]["fa_ds"]) and "50 mbarg" in first["text"]
    assert first["evidence"]["page_number"] == 4 and first["bbox"] and first["toc_node"]["doc_number"]
    assert r["answer_mode"] == "extractive" and "[1]" in r["answer"] and r["citations"][0]["n"] == 1


def test_content_only_question_routes_via_key_terms(kb, opts):
    r = _ask(kb, opts, "What is the design life of the cathodic protection system?")
    top = r["plan"]["toc_candidates"][0]
    assert top["toc_node_id"] == str(kb["nodes"]["tanks"]) and "key_terms" in top["signals"]
    assert not r["plan"]["fallback_used"]
    top3 = r["results"][:3]
    assert str(kb["objects"]["tank_life"]) in [x["object_id"] for x in top3]
    assert all(x["toc_node"]["id"] == str(kb["nodes"]["tanks"]) for x in top3)
    assert "25 years" in r["answer"]


def test_reference_expansion(kb, opts):
    r = _ask(kb, opts, "cathodic protection anodes tank bottoms")
    exp = r["plan"]["expansion"]
    assert any(x["identifier"] == "6-52-0014" and x["toc_node"]["id"] == str(kb["nodes"]["paint"])
               for x in exp["references"])
    assert str(kb["nodes"]["paint"]) in exp["referenced_node_ids"]
    ref_hits = [x for x in r["results"] if "reference" in x["signals"]]
    assert ref_hits and all(x["toc_node"]["id"] == str(kb["nodes"]["paint"]) for x in ref_hits)


def test_list_all_and_aggregate(kb, opts):
    r = _ask(kb, opts, "List all valves")
    assert r["intent"] == "list_all" and r["answer_mode"] == "structured"
    assert r["aggregate"]["entities"] == 2 and r["aggregate"]["objects"] == 0
    assert sorted(x["identifier"] for x in r["results"]) == ["81-XV-1001", "81-XV-1002"]
    occ = r["results"][0]["occurrences"][0]
    assert occ["toc_node"]["doc_number"] == "B224-020-81-41-34213" and occ["pack_page_number"] in (102, 103)
    r = _ask(kb, opts, "How many valves are there?")
    assert r["intent"] == "aggregate" and r["aggregate"]["total"] == 2 and "2 valves" in r["answer"]
    r = _ask(kb, opts, "List all datasheets")
    assert r["aggregate"]["documents"] == 2
    assert {x["toc_node"]["doc_number"] for x in r["results"]} == {"B224-020-81-41-DS-8210", "B224-020-81-41-DS-8211"}
    # scoped list: instruments inside the P&ID only
    r = _ask(kb, opts, "List all instruments in the fire water network")
    assert r["aggregate"]["entities"] == 1 and r["plan"]["toc_candidates"]
    assert r["plan"]["toc_candidates"][0]["toc_node_id"] == str(kb["nodes"]["pid"])


def test_list_all_unknown_target_falls_back_to_search(kb, opts):
    r = _ask(kb, opts, "List all foam monitors")
    assert r["answer_mode"] in ("extractive", "llm") and r["intent"] == "semantic_question"
    assert r["plan"]["notes"].get("structured")


def test_global_fallback_when_no_toc_match(kb, opts):
    r = _ask(kb, opts, "Emergency shutdown philosophy")
    assert r["plan"]["fallback_used"] and r["plan"]["fallback_reason"]
    assert r["results"][0]["object_id"] == str(kb["objects"]["esd"])  # page 20 belongs to no TOC document
    assert r["results"][0]["toc_node"] is None


def test_global_fallback_forced_by_threshold(kb, opts):
    o = {**opts, "query": {"global_fallback_min_score": 1.01}}
    r = _ask(kb, opts, "What is the set pressure of the flame arrestor?", options=o)
    assert r["plan"]["fallback_used"] and "below" in r["plan"]["fallback_reason"]
    assert r["results"][0]["object_id"] == str(kb["objects"]["fa_ds"])


def test_table_row_and_identifier_hits(kb, opts):
    r = _ask(kb, opts, "foam system hydrant layout drawing number")
    rows = [x for x in r["results"] if x["object_type"] == "table_row"]
    assert rows and "B224-020-81-41-34999" in rows[0]["text"] and rows[0]["table_row_id"]
    r = _ask(kb, opts, "Where is tag 81-PT-2001 shown?")
    assert any(x["object_id"] == str(kb["objects"]["pt"]) and ("identifier" in x["signals"] or "entity" in x["signals"])
               for x in r["results"][:3])


def test_llm_answer_with_citations(kb, opts, monkeypatch):
    from eidos.providers.openai_compat import ChatResult, OpenAICompatClient

    seen = {}

    def fake_chat(self, messages, json_schema=None, **kw):
        seen["messages"] = messages
        d = {"answer": "The set pressure is 50 mbarg [1]. See also [9].", "citations": [1, 9],
             "insufficient_evidence": False}
        return ChatResult(json.dumps(d), d, {}, "fake-llm", 0.01, 1)

    monkeypatch.setattr(OpenAICompatClient, "chat", fake_chat)
    r = _ask(kb, opts, "What is the set pressure of the flame arrestor?", use_llm=True)
    assert r["answer_mode"] == "llm"
    assert "[9]" not in r["answer"] and "50 mbarg [1]" in r["answer"]
    assert [c["n"] for c in r["citations"]] == [1] and r["citations"][0]["object_id"] == str(kb["objects"]["fa_ds"])
    assert r["plan"]["llm"]["invalid_citations"] == [9]
    user = seen["messages"][1]["content"]
    assert "[1]" in user and "50 mbarg" in user and "flame arrestor" in user


def test_llm_unreachable_falls_back_to_extractive(kb, opts):
    r = _ask(kb, opts, "What is the set pressure of the flame arrestor?", use_llm=True)  # chat blocked by fixture
    assert r["answer_mode"] == "extractive" and "answer synthesis failed" in r["plan"]["notes"]["llm"]


def test_llm_planning_mocked(kb, opts, monkeypatch):
    from eidos.providers.openai_compat import ChatResult, OpenAICompatClient

    def fake_chat(self, messages, json_schema=None, schema_name="", **kw):
        if schema_name == "query_intent":
            d = {"intent": "semantic_question", "keywords": ["pump"]}
        elif schema_name == "query_decomposition":
            d = {"subqueries": ["pump differential head", "pump motor rating"]}
        else:
            d = {"answer": "Head is 45 m [1].", "citations": [1], "insufficient_evidence": False}
        return ChatResult(json.dumps(d), d, {}, "fake", 0.0, 1)

    monkeypatch.setattr(OpenAICompatClient, "chat", fake_chat)
    o = {**opts, "query": {"use_llm_planning": True}}
    r = _ask(kb, opts, "What head does the centrifugal pump develop?", options=o)
    assert r["plan"]["subqueries"] == ["pump differential head", "pump motor rating"]
    assert r["plan"]["intent_source"] == "llm" and r["answer_mode"] == "llm"
    assert r["results"][0]["object_id"] == str(kb["objects"]["pump_ds"])


def test_search_scoped_and_filtered(kb, opts):
    from eidos.query import search

    r = search("pressure", kb["version_id"], toc_node_ids=[kb["nodes"]["fa_ds"]], options=opts)
    json.dumps(r)
    assert r["results"] and set(_node_ids(r["results"])) == {str(kb["nodes"]["fa_ds"])}
    r = search("pressure", kb["version_id"], toc_node_ids=[str(kb["nodes"]["section:process"])], options=opts)
    assert set(_node_ids(r["results"])) <= {str(kb["nodes"][k]) for k in ("pid", "fa_ds", "pump_ds")}
    r = search("valve", kb["version_id"], object_types=["diagram_component"], limit=5, options=opts)
    assert r["results"] and all(x["object_type"] == "diagram_component" for x in r["results"])
    assert len(r["results"]) <= 5


def test_query_log_written(kb, opts):
    from eidos.db.models import QueryLog
    from eidos.db.session import session_scope

    r = _ask(kb, opts, "cathodic protection")
    with session_scope() as s:
        row = s.get(QueryLog, uuid.UUID(r["query_log_id"]))
        assert row.query_text == "cathodic protection" and row.plan["intent"] == r["intent"]
        assert row.results and row.answer == r["answer"] and row.document_version_id == kb["version_id"]


@pytest.mark.parametrize("q", ["", "???"])
def test_degenerate_questions_do_not_crash(kb, opts, q):
    r = _ask(kb, opts, q)
    assert "answer" in r and isinstance(r["results"], list)
