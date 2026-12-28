"""Phase 1 gate: text, table row, legend entry, view region, page, entity and TOC references resolve to the exact
page and bbox; a missing bbox is reported, never invented. Synthetic data only."""

from __future__ import annotations

import json
import uuid

import pytest

from eidos.db.session import session_scope
from eidos.ids import stable_id
from eidos.rag.evidence import Candidate, EvidenceRef, resolve


def _one(ref) -> Candidate:
    with session_scope() as s:
        out = resolve(s, [ref])
    assert len(out) == 1
    json.dumps(out[0].to_dict(), default=str)
    return out[0]


def test_ref_parsing_and_kinds():
    u = uuid.uuid4()
    assert EvidenceRef.parse(f"object:{u}") == EvidenceRef("object", u) == EvidenceRef("obj", str(u))
    assert EvidenceRef.parse(("row", str(u))).key() == ("row", str(u))
    assert EvidenceRef.parse({"kind": "toc_node", "id": str(u)}).kind == "toc_node"
    with pytest.raises(ValueError):
        EvidenceRef("cell", u)


def test_text_object_resolves_to_page_bbox_section_view(gq):
    c = _one(EvidenceRef("object", gq["objects"]["tag"]))
    assert c.page_id == str(gq["pages"][1]) and c.page_number == 1 and c.pack_page_number == 501
    assert c.printed_label == "Sheet 1 of 3" and c.coordinate_system == "norm_tl"
    assert c.bbox == {"x0": .1, "y0": .1, "x1": .16, "y1": .13}
    assert c.region_id == str(gq["regions"]["plan"]) and c.extra["view"]["label"] == "PLAN"
    assert c.section_path == ["SYNTH PACK", "DRAWINGS", "DWG-100 GENERAL ARRANGEMENT"]
    assert c.doc_number == "DWG-100" and c.document_title == "GENERAL ARRANGEMENT"
    assert c.document_version_id == str(gq["version_id"]) and c.document_id == str(gq["document_id"])
    assert c.evidence_ref == str(stable_id("evidence", gq["objects"]["tag"]))
    assert c.image_url.startswith(f"/api/pages/{gq['pages'][1]}/crop?") and "x0=0.1" in c.image_url
    assert c.missing == [] and c.status == "observed" and not c.uncertain and c.title == "P-101A"
    assert c.key() == ("object", str(gq["objects"]["tag"]))


def test_table_row_resolves_to_row_bbox(gq):
    row = stable_id("row", gq["tables"][0], 1)
    c = _one(EvidenceRef("row", row))
    assert c.page_number == 4 and c.object_type == "table_row"
    assert c.bbox == {"x0": .1, "y0": .25, "x1": .9, "y1": .3}  # the row's own box, not the table's
    assert c.extra["table_row_id"] == str(row) and "L-001" in c.text
    assert c.section_path[-1] == "SPEC-200 PIPING SPECIFICATION" and c.missing == []


def test_table_ref_resolves_to_its_object(gq):
    c = _one(EvidenceRef("table", gq["tables"][1]))
    assert c.page_number == 5 and c.object_type == "table" and c.bbox == {"x0": .1, "y0": .2, "x1": .9, "y1": .6}


def test_legend_entry_resolves_in_legend_region(gq):
    c = _one(EvidenceRef("object", gq["objects"]["legend_entry"]))
    assert c.object_type == "legend_entry" and c.page_number == 1
    assert c.bbox == {"x0": .83, "y0": .55, "x1": .97, "y1": .6}
    assert c.region_id == str(gq["regions"]["legend"])


def test_view_region_resolves_to_region_bbox(gq):
    c = _one(EvidenceRef("region", gq["regions"]["plan"]))
    assert c.object_type == "region" and c.title == "PLAN" and c.page_number == 1
    assert c.bbox == {"x0": .05, "y0": .05, "x1": .4, "y1": .5}
    assert c.region_id == str(gq["regions"]["plan"])
    assert c.section_path[-1] == "DWG-100 GENERAL ARRANGEMENT" and "crop?" in c.image_url


def test_page_resolves_without_inventing_a_bbox(gq):
    c = _one(EvidenceRef("page", gq["pages"][2]))
    assert c.page_number == 2 and c.bbox is None and c.missing == []
    assert c.image_url == f"/api/pages/{gq['pages'][2]}/image"
    assert c.section_path[-1] == "Sheet 2 details" and c.printed_label == "Sheet 2 of 3"


def test_entity_resolves_to_an_occurrence(gq):
    c = _one(EvidenceRef("entity", gq["entity"]))
    occ = uuid.UUID(c.extra["occurrence_object_id"])
    assert occ in (gq["objects"]["tag"], gq["objects"]["spec_req"])
    o = _one(EvidenceRef("object", occ))
    assert (c.page_id, c.bbox) == (o.page_id, o.bbox) and c.bbox is not None
    assert c.object_type == "entity" and c.title == "P-101A" and c.status == "normalized"


def test_toc_node_resolves_to_first_page(gq):
    c = _one(EvidenceRef("toc_node", gq["nodes"]["dwg"]))
    assert c.page_number == 1 and c.bbox is None and c.doc_number == "DWG-100"
    assert c.title == "GENERAL ARRANGEMENT" and c.missing == []


def test_missing_bbox_reported_not_invented(gq):
    c = _one(EvidenceRef("object", gq["objects"]["no_bbox"]))
    assert c.bbox is None and "bbox" in c.missing and "object_evidence" in c.missing
    assert c.page_number == 2 and c.image_url == f"/api/pages/{gq['pages'][2]}/image"  # whole page, no crop


def test_unknown_refs_dropped_order_kept(gq):
    refs = [EvidenceRef("object", uuid.uuid4()), EvidenceRef("page", gq["pages"][3]),
            EvidenceRef("object", gq["objects"]["nozzle"]), EvidenceRef("page", gq["pages"][3])]
    with session_scope() as s:
        out = resolve(s, refs)
    assert [c.key() for c in out] == [("page", str(gq["pages"][3])), ("object", str(gq["objects"]["nozzle"]))]


def test_to_result_feeds_answer_citations(gq):
    from eidos.query import answer

    c = _one(EvidenceRef("object", gq["objects"]["nozzle"]))
    c.channels = {"fulltext": {"rank": 1, "raw": 0.5}}
    c.fused_score = 0.9
    ev = answer.evidence_block([c.to_result()], 8, 900)
    cit = answer._citation(ev[0])
    assert cit["object_id"] == str(gq["objects"]["nozzle"]) and cit["page_id"] == str(gq["pages"][1])
    assert cit["bbox"] == c.bbox and cit["view_label"] == "SECTION A-A" and ev[0]["loc"]
