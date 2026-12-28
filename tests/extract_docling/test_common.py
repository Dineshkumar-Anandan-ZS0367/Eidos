from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from eidos.db.session import session_scope
from eidos.extract.common import (
    load_words,
    normalize_text,
    page_route,
    parse_unit,
    parse_value_unit,
)
from eidos.extract.docling_stage import DocState, Sec, clause_level, plan_chunks
from eidos.registry import get_ruleset
from eidos.registry.rules import evaluate_first
from eidos.storage import keys

from .conftest import PageSpec


@pytest.fixture()
def unit_rules(db):
    return get_ruleset("units")


@pytest.mark.parametrize("header,unit", [("Thickness (mm)", "mm"), ("Pressure [bar(g)]", "bar"),
                                         ("Length in m", "m"), ("Flow, m3/h", "m3/h"),
                                         ("Temp (°C)", "degC"), ("Remarks (Note 3)", None),
                                         ("Description", None)])
def test_parse_unit(unit_rules, header, unit):
    got = parse_unit(header, unit_rules)
    assert (got or {}).get("unit") == unit


def test_parse_value_unit(unit_rules):
    assert parse_value_unit("12.5 mm", unit_rules) == {"num": 12.5, "unit": "mm", "quantity": "length",
                                                       "raw": "mm"}
    assert parse_value_unit("1,200 kg", unit_rules)["num"] == 1200
    assert parse_value_unit("Sa 2.5", unit_rules) is None


@pytest.mark.parametrize("text,clause,role", [
    ("1.0 GENERAL", "1.0", "heading"), ("2.1.3 Scope of Supply", "2.1.3", "heading"),
    ("3. MATERIALS", "3", "heading"), ("2.1 The vendor shall submit drawings.", "2.1", "item"),
    ("a) Pipes shall be seamless", "a)", "item"), ("(ii) second item", "(ii)", "item"),
    ("ANNEXURE-I", "ANNEXURE-I", "heading"), ("25 Nos of valves", None, None), ("2.5 mm thick plate", None, None),
])
def test_clause_numbering(db, text, clause, role):
    rules = get_ruleset("clause_numbering")
    words = text.split()
    hit = evaluate_first(rules, {"text": text, "label": "text", "n_words": len(words), "n_chars": len(text),
                                 "ends_with_period": text.endswith(".")}) or {}
    assert hit.get("clause_no") == clause and hit.get("role") == role


def test_clause_levels():
    st = DocState()
    assert clause_level({"clause_no": "1.0", "separator": "."}, st, None) == 1
    assert clause_level({"clause_no": "2.1.3", "separator": "."}, st, None) == 3
    assert clause_level({"clause_no": "2.10", "separator": "."}, st, None) == 2
    st.stack.append(Sec(2, "2.1", None, uuid.uuid4()))
    assert clause_level({"clause_no": "a)", "relative_level": 1}, st, None) == 3
    st.stack.append(Sec(3, "a)", None, uuid.uuid4(), relative=True))
    assert clause_level({"clause_no": "(i)", "relative_level": 2}, st, None) == 4
    assert st.body_parent().clause_no == "2.1"


@pytest.mark.parametrize("text,base,kind,expected", [
    ("WARNING: hot surface", "paragraph", None, "warning"),
    ("CAUTION - do not lift", "paragraph", None, "caution"),
    ("Note 2: see drawing", "paragraph", None, "note"),
    ("Valves must be tested", "paragraph", None, "requirement"),
    ("Any line in the notes section", "list_item", "notes", "note"),
    ("NDT = Non Destructive Testing", "paragraph", None, "abbreviation"),
    ("Scope of work ........ 3", "paragraph", "contents", "toc_entry"),
    ("Plain descriptive text.", "paragraph", None, None),
])
def test_text_object_types(db, text, base, kind, expected):
    rules = get_ruleset("text_object_types")
    hit = evaluate_first(rules, {"text": text, "base_type": base, "section_kind": kind, "label": "text",
                                 "n_words": len(text.split()), "n_chars": len(text)}) or {}
    assert hit.get("object_type") == expected


def test_section_kinds(db):
    rules = get_ruleset("docling_section_kinds")
    for text, kind in [("ABBREVIATIONS", "abbreviations"), ("List of Abbreviations", "abbreviations"),
                       ("DEFINITIONS", "definitions"), ("NOTES:", "notes"), ("CONTENTS", "contents"),
                       ("SCOPE", None)]:
        assert (evaluate_first(rules, {"text": text}) or {}).get("section_kind") == kind


def test_page_route(build_version):
    built = build_version([PageSpec(), PageSpec(family="drawing"), PageSpec(family="toc", toc=None),
                           PageSpec(family="scan_text"), PageSpec(family="datasheet")])
    from eidos.db.models import Page

    with session_scope() as s:
        routes = [page_route(s, s.get(Page, built.page_ids[i])) for i in range(1, 6)]
    assert routes == ["docling", "drawing", "skip", "docling", "datasheet"]


def test_load_words(storage):
    vid = uuid.uuid4()
    assert load_words(storage, vid, 1) == []
    storage.put_json(keys(vid)["page_words"].format(page=1),
                     {"words": [[10, 20, 30, 28, "PUMP", 0, 1, 2], [40, 20, 60, 28, "P-101", 0, 1, 3]]})
    w = load_words(storage, vid, 1)
    assert [x.text for x in w] == ["PUMP", "P-101"] and w[1].x0 == 40 and w[1].word == 3


def test_plan_chunks():
    P = lambda n, toc="a", fam="text", tl="good": SimpleNamespace(
        id=n, page_number=n, toc_node_id=toc, page_family=fam, text_layer=tl)
    pages = [P(1), P(2), P(3), P(5), P(6, "b"), P(7, "b", "scan_text", "poor"), P(8, "b", "scan_text", "poor")]
    ch = plan_chunks(pages, 2, ["scan_text"], ["poor"])
    assert [(c.start, c.end, c.do_ocr, c.force_ocr) for c in ch] == [
        (1, 2, False, False), (3, 3, False, False), (5, 5, False, False), (6, 6, False, False),
        (7, 8, True, True)]
    assert ch[0].name == "doc_a_1-2"


def test_normalize_text():
    assert normalize_text("  Confidential\n -  EIL ") == "confidential - eil"


def test_boilerplate_key_matches_ingest_normalisation():
    from eidos.extract.common import boilerplate_key, boilerplate_keys

    assert boilerplate_key("Page 3 of  14") == boilerplate_key("page 4 of 14") == "page # of ##"
    assert boilerplate_keys({"boilerplate_lines": ["EIL  Ownership", {"text": "Rev 2"}]}) == {
        "eil ownership", "rev #"}
