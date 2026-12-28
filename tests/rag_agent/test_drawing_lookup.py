"""Explicit drawing requests (eidos.rag.drawing_lookup): detection, entity-focused visual search over the whole
index, verification from stored data, cache rules, provenance mapping and the "could not be verified" outcome.
Synthetic data only: the channels, page facts and printed words are scripted; no database, no model endpoint.

Regression cases (task spec): A Gate House retrieval, B vision not blocked by text, C cached text result does not
suppress vision, D image index != page number, E drawing missing -> not verified, H active document switching,
I several similar drawing candidates."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from eidos.rag import drawing_lookup as D

V1, V2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
QUESTION = 'Can you please go to the schematics engineering drawing image for "GATE HOUSE"?'


@dataclass
class Cand:
    page_id: str
    region_id: str | None = None
    bbox: dict | None = None
    channels: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)
    fused_score: float = 0.5


class FakeService:
    """Scripted RetrievalService: visual hits per query (exact text), text hits for any query."""

    def __init__(self, visual: dict[str, list[str]] | None = None, text: list[str] | None = None):
        self.visual = visual or {}
        self.text = text or []
        self.visual_queries: list[str] = []
        self.text_queries: list[str] = []

    def search_visual(self, query, filters=None, top_k=10, text_page_ids=None, grounded=True):
        self.visual_queries.append(query)
        assert text_page_ids is None, "the visual channel must search the whole index"
        return [Cand(p, channels={"visual": {"rank": i + 1, "raw": 0.9 - i / 100}})
                for i, p in enumerate(self.visual.get(query, []))]

    def search_text(self, query, filters=None, top_k=10, representation_types=None):
        self.text_queries.append(query)
        return [Cand(p) for p in self.text]

    def search_exact_identifier(self, identifier, filters=None, top_k=10):
        return []


# page id -> (facts, sheet title, printed lines)
def _page(pid, number, *, version=V1, family="drawing", title="", lines=(), toc=None, views=(), pdf_index=None,
          pack=None):
    facts = {"page_id": pid, "version_id": version, "document_id": "d1", "page_number": number,
                 "pack_page_number": pack if pack is not None else number,
                 "pdf_page_index": pdf_index if pdf_index is not None else number - 1, "printed_label": None,
                 "page_family": family, "image_uri": f"file://p{number}.png", "thumb_uri": None, "width": 3370,
                 "height": 2384, "filename": "Pack.pdf", "document_title": "Pack", "toc_node_id": "t" + pid,
                 "toc_title": toc, "doc_number": "B224-020-81-41-02161", "revision": "C",
                 "region_labels": list(views), "n_view_regions": len(views), "view_titles": list(views)}
    return pid, (facts, (title, list(lines)))


PAGES = dict([
    # the requested sheet: its title block names it; the text layer elsewhere does not (TOC says "Elev. & Sec.")
    _page("p-gate", 3259, title="HPCL REFINERY · GATE HOUSE · PLANS, ELEVATIONS & SECTION",
          lines=["GROUND FLOOR PLAN", "GATE HOUSE"], toc="Elev. & Sec.", views=("GROUND FLOOR PLAN", "KEY PLAN")),
    # an unrelated single line diagram (CCTV / PIDS) that text search likes
    _page("p-sld", 7911, title="SINGLE LINE DIAGRAM · CCTV & PIDS", lines=["NVR SERVER", "CCTV & PIDS"],
          toc="B224-020-16-51-MD- A 0001 drawings", views=("Single Line Diagram",)),
    # a look-alike sheet of another building whose key plan labels the gate house
    _page("p-fire", 3256, title="HPCL REFINERY · FIRE STATION · PLANS, ELEVATIONS & SECTION",
          lines=["KEY PLAN", "GATE HOUSE", "FIRE STATION"], toc="Elev. & Sec.", views=("KEY PLAN",)),
    # a specification page that mentions the gate house in its text (not a drawing)
    _page("p-spec", 2262, family="text", lines=["6. Gate House"], toc="6 Gate House"),
])


@pytest.fixture(autouse=True)
def stored(monkeypatch):
    D.clear_cache()
    monkeypatch.setattr(D, "page_facts", lambda ids: {i: PAGES[i][0] for i in ids if i in PAGES})
    monkeypatch.setattr(D, "page_text", lambda v, n: next((t for f, t in PAGES.values()
                                                           if f["page_number"] == n and f["version_id"] == v),
                                                          ("", [])))
    monkeypatch.setattr(D, "short_title", lambda v, n: "")
    monkeypatch.setattr(D, "image_available", lambda pid: True)
    monkeypatch.setattr(D, "toc_pages", lambda vids, terms: [])
    monkeypatch.setattr(D, "label_pages", lambda vids, terms: [])
    monkeypatch.setattr(D, "corpus_fingerprint", lambda vids: "fp-" + "-".join(sorted(vids)))
    monkeypatch.setattr(D, "_visual_available", lambda vids: True)
    monkeypatch.setattr(D, "_query_log", lambda out, vids: None)
    from eidos.rag import tools as T

    titles = {f["page_id"]: t[0] for f, t in PAGES.values()}
    monkeypatch.setattr(T, "match_sheet_titles", lambda vids, q, k=3: [
        {"version_id": PAGES[p][0]["version_id"], "page_id": p, "page_number": PAGES[p][0]["page_number"],
         "score": 9.0} for p, t in titles.items() if t and "GATE HOUSE" in t.upper() and "gate" in q.lower()
        and PAGES[p][0]["version_id"] in vids][:k])
    monkeypatch.setattr(T, "title_index", lambda v: {"term_df": {"gate": 3, "house": 3, "fire": 1, "station": 1}})
    yield
    D.clear_cache()


def _cfg(**kw):
    return {**D.DEFAULTS, "parallel": False, **kw}


def _answer(question=QUESTION, vids=(V1,), service=None, **kw):
    service = service or FakeService(visual={"GATE HOUSE": ["p-gate", "p-fire"], "GATEHOUSE": ["p-gate"]},
                                     text=["p-sld", "p-spec"])
    out = D.answer(question, list(vids), service=service, options={"drawing_lookup": {"parallel": False}}, **kw)
    return out, service


# ---------------------------------------------------------------------------------------------- detection
@pytest.mark.parametrize("q, entity, kind", [
    (QUESTION, "GATE HOUSE", "schematic"),
    ("Can you please go to the schamatics engineering drawing image for GATE HOUSE", "GATE HOUSE", "drawing"),
    ("Can you please find the engineering drawing schematic image for 'GATE HOUSE'", "GATE HOUSE", "schematic"),
    ("Find the Gate House drawing in this document and give its page.", "Gate House", "drawing"),
    ("Which drawings show pump P-101A?", "pump P-101A", "drawing"),
    ("Where is the single line diagram of the 33 kV substation?", "33 kV substation", "diagram"),
    # a pasted question with quotes around ALL of it (straight or curly): the quotes are not a quoted title
    ('"Can you please go to the schematics engineering drawing image for GATE HOUSE?"', "GATE HOUSE", "schematic"),
    ("“Show me the Gate House drawing.”", "Gate House", "drawing"),
])
def test_detects_explicit_drawing_requests(q, entity, kind):
    r = D.detect(q)
    assert r is not None and r.entity == entity and r.evidence_type == kind and r.intent == D.INTENT


@pytest.mark.parametrize("q", [
    "What is the wall and ceiling finish of the Security / Manager Room in the Gate House?",
    "What does Note 1 on the Gate House drawing say about the building area?",
    "What is the latest revision of the Gate House plans, elevations and section drawing?",
    "Find the wall finish on the Gate House drawing",  # the drawing is where to look, not what is asked for
    "Which rooms are listed in the Gate House architectural finishes schedule?",
    "On which page is the ultrasonic flowmeter data sheet for unit 020?",
    "show me the drawing",  # nothing named: the engines answer
    "What is the weight of the roof plate on drawing 020-T-2001?",
])
def test_content_questions_are_left_to_the_engines(q):
    assert D.detect(q) is None


def test_expansion_is_conservative():
    r = D.detect("show me the gatehouse drawing")
    assert D.expand(r, {"gate", "house"}) == ["gatehouse", "gate house", "gatehouse drawing"]
    r = D.detect(QUESTION)
    assert D.expand(r, set()) == ["GATE HOUSE", "GATEHOUSE", "GATE HOUSE schematic"]


# ---------------------------------------------------------------------------------------------- A, B
def test_a_gate_house_is_found_verified_and_shown():
    out, _svc = _answer()
    assert out["answer_mode"] == "drawing_lookup" and out["intent"] == D.INTENT
    assert [c["page_number"] for c in out["citations"]] == [3259]
    c = out["citations"][0]
    assert c["image_url"] == "/api/pages/p-gate/image" and c["status"] == "verified"
    assert c["verification"]["level"] == "title_block" and c["evidence_kind"] == "page_image"
    assert "7911" not in out["answer"] and "CCTV" not in out["answer"]  # never the unrelated diagram
    assert "schematic" in out["answer"] and "interpretation" in out["answer"].lower()
    ui = out["plan"]["drawing_ui"]
    assert ui["status"] == "verified" and ui["pages"][0]["page_id"] == "p-gate"
    rec = out["plan"]["drawing"]
    assert rec["selected_pages"] == [3259] and rec["status"] == "verified"
    related = {x["page_number"] for x in rec["related"]}
    assert 3256 in related  # the fire station's key plan labels the gate house: related, not the drawing
    assert out["insufficient_evidence"] is False


def test_b_vision_runs_with_the_entity_even_when_text_has_results():
    out, svc = _answer()
    assert svc.text_queries == ["GATE HOUSE"]  # text is support only
    assert svc.visual_queries[:2] == ["GATE HOUSE", "GATEHOUSE"]  # entity, not the conversational sentence
    assert all("please" not in q.lower() for q in svc.visual_queries)
    assert out["plan"]["drawing"]["verified"][0]["channels"].get("visual") == 1


def test_b_visual_only_hit_without_text_still_wins():
    svc = FakeService(visual={"GATE HOUSE": ["p-gate"]}, text=[])
    from eidos.rag import tools as T

    T_match = T.match_sheet_titles
    try:
        T.match_sheet_titles = lambda vids, q, k=3: []  # the title channel finds nothing either
        out, _ = _answer(service=svc)
    finally:
        T.match_sheet_titles = T_match
    assert [c["page_number"] for c in out["citations"]] == [3259]


# ---------------------------------------------------------------------------------------------- C
def test_c_cached_text_only_result_does_not_suppress_vision(monkeypatch):
    req = D.detect(QUESTION)
    cfg = _cfg()
    req.variants = D.expand(req, set())
    key = D.cache_key(req, [V1], cfg, D.corpus_fingerprint([V1]))
    D._cache_put(key, {"status": "not_verified", "channels_run": ["text", "toc"], "selected": []}, 8)
    assert D._cache_get(key, 900, need_visual=True) is None  # a text-only entry never answers a visual request
    assert D._cache_get(key, 900, need_visual=False) is not None
    svc = FakeService(visual={"GATE HOUSE": ["p-gate"]})
    res = D.lookup(req, [V1], cfg=cfg, service=svc)
    assert svc.visual_queries and res["status"] == "verified" and res["cache"] == "miss"


def test_c_cache_key_covers_scope_entity_and_processing_state():
    req = D.detect(QUESTION)
    req.variants = ["GATE HOUSE"]
    cfg = _cfg()
    k = D.cache_key(req, [V1], cfg, "fp1")
    assert k != D.cache_key(req, [V2], cfg, "fp1")  # another document
    assert k != D.cache_key(req, [V1], cfg, "fp2")  # re-processed version
    assert k != D.cache_key(D.detect("show me the fire station drawing"), [V1], cfg, "fp1")  # another entity
    assert k != D.cache_key(req, [V1], {**cfg, "weights": {"visual": 2}}, "fp1")  # retrieval config


def test_c_second_request_is_a_cache_hit_with_the_same_answer():
    first, _svc1 = _answer()
    second, svc2 = _answer()
    assert second["plan"]["drawing"]["cache"] == "hit" and not svc2.visual_queries
    assert [c["page_id"] for c in second["citations"]] == [c["page_id"] for c in first["citations"]]
    assert second["plan"]["drawing"]["request_id"] != first["plan"]["drawing"]["request_id"]


# ---------------------------------------------------------------------------------------------- D
def test_d_image_index_is_not_the_page_number(monkeypatch):
    """The visual point carries page_id; page number / pack page / pdf index come from the page row, never from
    the hit's rank or from an image counter (the user's "3259th image" is a clue, not an id)."""
    pid, (facts, txt) = _page("p-x", 120, title="GATE HOUSE · PLANS", pdf_index=4, pack=3259)
    monkeypatch.setitem(PAGES, pid, (facts, txt))
    svc = FakeService(visual={"GATE HOUSE": ["p-sld", "p-x"]})
    out, _ = _answer(service=svc)
    c = next(c for c in out["citations"] if c["page_id"] == "p-x")
    assert (c["page_number"], c["pack_page_number"], c["pdf_page_index"]) == (120, 3259, 4)
    assert c["image_url"] == "/api/pages/p-x/image"


# ---------------------------------------------------------------------------------------------- E
def test_e_missing_drawing_is_reported_as_not_verified(monkeypatch):
    out, _ = _answer("show me the drawing of the helipad",
                     service=FakeService(visual={"helipad": ["p-sld", "p-fire"]}, text=["p-spec"]))
    assert out["citations"] == [] and out["insufficient_evidence"] is True
    assert "could not verify" in out["answer"] and "not presented as the drawing" in out["answer"]
    assert "does not prove the drawing is absent" in out["answer"]
    assert out["plan"]["drawing_ui"]["status"] == "not_verified" and out["plan"]["drawing_ui"]["pages"] == []


def test_e_unreadable_image_is_not_verified(monkeypatch):
    monkeypatch.setattr(D, "image_available", lambda pid: pid != "p-gate")
    out, _ = _answer()
    assert all(c["page_id"] != "p-gate" for c in out["citations"])
    assert out["plan"]["drawing"]["status"] == "not_verified"


# ---------------------------------------------------------------------------------------------- H
def test_h_switching_the_active_document_changes_scope_and_cache(monkeypatch):
    pid, (facts, txt) = _page("p-gate2", 12, version=V2, title="GATE HOUSE · LAYOUT")
    monkeypatch.setitem(PAGES, pid, (facts, txt))
    svc = FakeService(visual={"GATE HOUSE": ["p-gate", "p-gate2"]})
    out1, _ = _answer(vids=(V1,), service=svc)
    out2, _ = _answer(vids=(V2,), service=svc)
    assert [c["page_id"] for c in out1["citations"]] == ["p-gate"]
    assert [c["page_id"] for c in out2["citations"]] == ["p-gate2"]  # the V1 sheet is outside the active document
    assert out2["plan"]["drawing"]["cache"] == "miss"
    reasons = {x["page_id"]: x["reason"] for x in out2["plan"]["drawing"]["unverified"]}
    assert reasons.get("p-gate") == "outside the active documents"


# ---------------------------------------------------------------------------------------------- I
def test_i_several_different_subjects_ask_which_one(monkeypatch):
    for pid, n, title in (("p-main", 3300, "MAIN GATE HOUSE · PLANS"), ("p-south", 3301, "SOUTH GATE HOUSE · PLANS")):
        p, (facts, txt) = _page(pid, n, title=title)
        monkeypatch.setitem(PAGES, p, (facts, txt))
    monkeypatch.delitem(PAGES, "p-gate")
    out, _ = _answer(service=FakeService(visual={"GATE HOUSE": ["p-main", "p-south"]}))
    assert out["plan"]["drawing"]["status"] == "ambiguous"
    assert {c["page_number"] for c in out["citations"]} == {3300, 3301}
    assert "which one do you mean" in out["answer"]


def test_i_several_sheets_of_one_drawing_are_all_shown(monkeypatch):
    p, (facts, txt) = _page("p-gate-2", 3260, title="HPCL REFINERY · GATE HOUSE · SHEET 2")
    monkeypatch.setitem(PAGES, p, (facts, txt))
    out, _ = _answer(service=FakeService(visual={"GATE HOUSE": ["p-gate", "p-gate-2"]}))
    assert out["plan"]["drawing"]["status"] == "verified"
    assert [c["page_number"] for c in out["citations"]] == [3259, 3260]


def test_not_a_request_returns_none():
    assert D.answer("What is the capacity of each crude oil storage tank?", [V1]) is None


def test_vision_title_check_only_for_sheets_without_text(monkeypatch):
    p, (facts, _txt) = _page("p-scan", 5000)
    monkeypatch.setitem(PAGES, p, (facts, ("", [])))
    monkeypatch.delitem(PAGES, "p-gate")
    seen = []

    def check(req, f, client):
        seen.append(f["page_id"])
        return {"title_read": "GATE HOUSE - PLANS", "ok": True, "confidence": 0.9, "model": "fake"}

    monkeypatch.setattr(D, "vision_title_check", check)
    out, _ = _answer(service=FakeService(visual={"GATE HOUSE": ["p-sld", "p-scan"]}), vision_client=object())
    assert seen == ["p-scan"]  # the SLD has a readable title: never sent to the vision model
    assert [c["page_number"] for c in out["citations"]] == [5000]
    assert out["citations"][0]["verification"]["level"] == "vision_title"


def test_a_drawing_misclassified_as_a_table_page_is_still_a_drawing(monkeypatch):
    """A drawing reduced to A4 can be classified "table" with no view regions: its title block (plan / section ...)
    makes it a drawing; a text page whose heading names the entity never does."""
    p, (facts, txt) = _page("p-admin", 2827, family="table", title="KEY PLAN · LAB & ADMIN. BUILDING · GROUND FLOOR "
                            "PLAN, TERRACE PLAN & SECTIONS")
    facts.update(n_view_regions=0, view_titles=[], region_labels=[])
    monkeypatch.setitem(PAGES, p, (facts, txt))
    out, _ = _answer("Can you please find the Admin building schematics from this document",
                     service=FakeService(visual={"Admin building": ["p-spec", "p-admin"]}, text=["p-spec"]))
    assert [c["page_number"] for c in out["citations"]] == [2827]
    reasons = {x["page_id"]: x["reason"] for x in out["plan"]["drawing"]["unverified"]}
    assert reasons["p-spec"].startswith("not a drawing sheet")
