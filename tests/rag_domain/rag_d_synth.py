"""Synthetic version for the domain / KB tests (unique module name), built directly through the ORM.

    pack > DRAWINGS (section) > P&ID CRUDE CHARGE   (document, doc_kind pid, discipline process, page 1)
                              > CABLE SCHEDULE UNIT 20 (document, doc_kind list, page 2)
                              > GENERAL REQUIREMENTS (document, discipline general, page 3)
    page 1: title-block classification pid/process; view PLAN with findings LT-101 (instrument) and P-8213A
            (equipment) and an untagged note; legend entries "FT - FLOW TRANSMITTER", "LT - LEVEL TRANSMITTER"
    page 2: no page-level signal; legend table (title LEGEND) rows CBL | CABLE TAG; legend "LT - LIGHTING
            TRANSFORMER" (planted conflict with page 1)
    page 3: title block "GENERAL NOTES SHEET" without a drawing type; view DETAIL A (no tags);
            abbreviation PSV = PRESSURE SAFETY VALVE (twice, same meaning)
    entity CBL-1001 (cable), entity P-8213A (equipment)
`legend_variant` replaces the FT meaning (used for a second version).
"""

from __future__ import annotations

import uuid

from sqlalchemy import delete, select

from eidos.db.models import (
    Document,
    DocumentVersion,
    Entity,
    ExtractedTable,
    InformationObject,
    KbConcept,
    Page,
    Region,
    TableRow,
    TocNode,
)
from eidos.db.session import session_scope


def bb(x0, y0, x1, y1) -> dict:
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def build_version(label: str = "d", *, legend_variant: str | None = None, status: str = "ready") -> dict:
    ids: dict = {"nodes": {}, "pages": {}, "regions": {}, "objects": {}, "entities": {}}
    with session_scope() as s:
        doc = Document(filename=f"rag_d_{label}_{uuid.uuid4().hex[:8]}.pdf", title=f"Synthetic {label}",
                       checksum_sha256=uuid.uuid4().hex, storage_uri="file://none", size_bytes=1, total_pages=3)
        s.add(doc)
        s.flush()
        v = DocumentVersion(document_id=doc.id, checksum=doc.checksum_sha256, source_uri="file://none",
                            status=status, revision="B")
        s.add(v)
        s.flush()
        vid = v.id
        ids.update(document_id=doc.id, version_id=vid)

        def node(key, **kw):
            n = TocNode(document_version_id=vid, source="printed_toc", **kw)
            s.add(n)
            s.flush()
            ids["nodes"][key] = n.id
            return n

        pack = node("pack", node_type="pack", title="PACK", start_page=1, end_page=3)
        sec = node("sec", node_type="section", parent_id=pack.id, depth=1, title="DRAWINGS", start_page=1, end_page=3)
        pid = node("pid", node_type="document", parent_id=sec.id, depth=2, title="P&ID CRUDE CHARGE",
                   doc_kind="pid", discipline="process", doc_number="DWG-PID-001", revision="2",
                   start_page=1, end_page=1)
        cab = node("cable", node_type="document", parent_id=sec.id, depth=2, order_index=1,
                   title="CABLE SCHEDULE UNIT 20", doc_kind="list", doc_number="LST-500", start_page=2, end_page=2)
        gen = node("misc", node_type="document", parent_id=sec.id, depth=2, order_index=2,
                   title="GENERAL REQUIREMENTS", doc_kind="other", discipline="general", doc_number="GEN-900",
                   start_page=3, end_page=3)

        def page(n, toc, **kw):
            p = Page(document_version_id=vid, document_id=doc.id, toc_node_id=toc.id, page_number=n,
                     pdf_page_index=n - 1, width=1191.0, height=842.0, **kw)
            s.add(p)
            s.flush()
            ids["pages"][n] = p.id
            return p

        p1 = page(1, pid, page_family="drawing",
                  page_classifications=[{"source": "title_block", "drawing_type": "pid", "discipline": "process",
                                         "stage": "drawing_extract"}])
        p2 = page(2, cab, page_family="table")
        p3 = page(3, gen, page_family="drawing")

        def region(key, p, rtype, label_, bbox, **kw):
            r = Region(page_id=p.id, document_version_id=vid, toc_node_id=p.toc_node_id, region_type=rtype,
                       label=label_, bbox_normalized=bbox, detector="rules:test", **kw)
            s.add(r)
            s.flush()
            ids["regions"][key] = r.id
            return r

        plan = region("plan", p1, "view", "PLAN", bb(0.05, 0.1, 0.6, 0.7), region_subtype="plan")
        det = region("detail", p3, "view", "DETAIL A", bb(0.1, 0.1, 0.5, 0.5))

        def obj(key, p, otype, text, bbox=None, region_=None, sc=None, title=None, parent=None):
            o = InformationObject(document_id=doc.id, document_version_id=vid, page_id=p.id,
                                  region_id=region_.id if region_ else None, toc_node_id=p.toc_node_id,
                                  object_type=otype, content_text=text, title=title, structured_content=sc or {},
                                  bbox_normalized=bbox, extraction_method="rules", parent_object_id=parent)
            s.add(o)
            s.flush()
            ids["objects"][key] = o.id
            return o

        obj("lt101", p1, "finding", "LT-101", bb(0.3, 0.3, 0.34, 0.32), plan,
            {"tag": "LT-101", "category": "instrument", "entity_type": "instrument", "label": "Instrument"})
        obj("pump", p1, "finding", "P-8213A", bb(0.1, 0.3, 0.15, 0.32), plan,
            {"tag": "P-8213A", "category": "equipment", "entity_type": "equipment"})
        obj("note_in_view", p1, "note", "VENT TO SAFE LOCATION", bb(0.2, 0.5, 0.4, 0.52), plan)
        obj("tb1", p1, "title_block", "title: PIPING & INSTRUMENTATION DIAGRAM", bb(0.75, 0.8, 1, 1),
            sc={"title": "PIPING & INSTRUMENTATION DIAGRAM", "drawing_number": "DWG-PID-001"})
        obj("tb3", p3, "title_block", "title: GENERAL NOTES SHEET", bb(0.75, 0.8, 1, 1),
            sc={"title": "GENERAL NOTES SHEET", "drawing_number": "GEN-900"})
        obj("leg_ft", p1, "legend_entry", legend_variant or "FT - FLOW TRANSMITTER", bb(0.7, 0.1, 0.9, 0.12),
            sc={"number": None, "ordinal": 1})
        obj("leg_lt1", p1, "legend_entry", "LT - LEVEL TRANSMITTER", bb(0.7, 0.13, 0.9, 0.15))
        obj("leg_lt2", p2, "legend_entry", "LT - LIGHTING TRANSFORMER", bb(0.7, 0.13, 0.9, 0.15))
        obj("psv1", p3, "abbreviation", "PSV : PRESSURE SAFETY VALVE", bb(0.1, 0.6, 0.4, 0.62),
            sc={"abbr": "PSV", "expansion": "PRESSURE SAFETY VALVE"})
        obj("psv2", p3, "abbreviation", "PSV = Pressure safety valve.", bb(0.1, 0.63, 0.4, 0.65),
            sc={"abbr": "PSV", "expansion": "Pressure safety valve."})
        tab_obj = obj("legend_table", p2, "table", "LEGEND", bb(0.05, 0.05, 0.5, 0.3), title="LEGEND")
        t = ExtractedTable(information_object_id=tab_obj.id, page_id=p2.id, title="LEGEND", n_rows=3, n_cols=2,
                           header_structure={"headers": ["SYMBOL", "DESCRIPTION"]})
        s.add(t)
        s.flush()
        ids["table_id"] = t.id
        s.add(TableRow(table_id=t.id, row_index=0, row_type="header", row_data={"SYMBOL": "SYMBOL",
                                                                                "DESCRIPTION": "DESCRIPTION"}))
        r1 = TableRow(table_id=t.id, row_index=1, row_type="body", row_data={"SYMBOL": "CBL", "DESCRIPTION": "CABLE TAG"},
                      normalized_bbox=bb(0.05, 0.1, 0.5, 0.13))
        s.add(r1)
        s.add(TableRow(table_id=t.id, row_index=2, row_type="body", row_data={"SYMBOL": "JB",
                                                                              "DESCRIPTION": "JUNCTION BOX"},
                       normalized_bbox=bb(0.05, 0.13, 0.5, 0.16)))
        s.flush()
        ids["row_cbl"] = r1.id

        for key, etype, ident in (("cable", "cable", "CBL-1001"), ("pump", "equipment", "P-8213A")):
            e = Entity(document_version_id=vid, entity_type=etype, canonical_name=ident, canonical_identifier=ident)
            s.add(e)
            s.flush()
            ids["entities"][key] = e.id
        assert p2 and det
    return ids


def delete_documents(doc_ids: list) -> None:
    if not doc_ids:
        return
    with session_scope() as s:
        vids = select(DocumentVersion.id).where(DocumentVersion.document_id.in_(doc_ids))
        s.execute(delete(KbConcept).where(KbConcept.scope_id.in_(vids)))  # scope_id is not a foreign key
        s.execute(delete(Document).where(Document.id.in_(doc_ids)))
