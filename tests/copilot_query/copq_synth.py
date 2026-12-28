"""Synthetic processed corpus for package Q tests (unique module name). Built through the ORM, never from documents.

    pack > TANK DRAWINGS  > 4118-020-T-1001 SHELL PLATE LAYOUT AND DETAILS (p.1, weight table)
                          > 4118-020-T-1002 SHELL PLATE LAYOUT AND DETAILS (p.2, weight table, different value)
                          > 4118-020-T-2001 ROOF STRUCTURE (p.3)
         > BUILDINGS      > ARC-101 ADMINISTRATION BUILDING DOOR SCHEDULE (p.4, door table, title block)
                          > ARC-201 WARE HOUSE DOOR SCHEDULE (p.5, door table)
         > PIPING         > ISO-7001 ISOMETRIC FOR CRUDE LINE (p.6, BOM table: 2" A1A 150#, 3" A1A 150#, 2" B1A 300#)
"""

from __future__ import annotations

import uuid

PREFIX = "cop_q_"


def bb(x0, y0, x1, y1):
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


DOCS = [
    # key, section, doc_number, title, kind, page, revision
    ("t1001", "tanks", "4118-020-T-1001", "SHELL PLATE LAYOUT AND DETAILS - CRUDE OIL TANK", "drawing", 1, "B"),
    ("t1002", "tanks", "4118-020-T-1002", "SHELL PLATE LAYOUT AND DETAILS - CRUDE OIL TANK", "drawing", 2, "A"),
    ("t2001", "tanks", "4118-020-T-2001", "ROOF STRUCTURE - SURGE RELIEF TANK", "drawing", 3, "0"),
    ("admin", "bldg", "ARC-101", "ADMINISTRATION BUILDING DOOR SCHEDULE", "schedule", 4, "1"),
    ("ware", "bldg", "ARC-201", "WARE HOUSE DOOR SCHEDULE", "schedule", 5, "0"),
    ("iso", "piping", "ISO-7001", "ISOMETRIC FOR CRUDE LINE", "isometric", 6, "2"),
]
SECTIONS = [("tanks", "TANK DRAWINGS"), ("bldg", "BUILDINGS"), ("piping", "PIPING")]
TABLES = {
    "t1001": ("WEIGHT SUMMARY", [{"ITEM": "SHELL PLATES", "WEIGHT (kg)": "48250"},
                                 {"ITEM": "BOTTOM PLATES", "WEIGHT (kg)": "21300"}]),
    "t1002": ("WEIGHT SUMMARY", [{"ITEM": "SHELL PLATES", "WEIGHT (kg)": "47900"}]),
    "admin": ("DOOR SCHEDULE", [{"MARK": "D1", "DESCRIPTION": "PVC DOOR SINGLE LEAF", "QTY": "12"},
                                {"MARK": "D2", "DESCRIPTION": "STEEL DOOR DOUBLE LEAF", "QTY": "3"}]),
    "ware": ("DOOR SCHEDULE", [{"MARK": "D1", "DESCRIPTION": "PVC DOOR SINGLE LEAF", "QTY": "4"}]),
    "iso": ("BILL OF MATERIAL", [{"DESCRIPTION": "ELBOW 90 LR BW, CLASS A1A", "SIZE": "2\"", "RATING": "150#",
                                  "QTY": "4"},
                                 {"DESCRIPTION": "ELBOW 90 LR BW, CLASS A1A", "SIZE": "3\"", "RATING": "150#",
                                  "QTY": "6"},
                                 {"DESCRIPTION": "ELBOW 90 LR BW, CLASS B1A", "SIZE": "2\"", "RATING": "300#",
                                  "QTY": "2"}]),
}


def build_corpus(label: str = "main") -> dict:
    from eidos.db.models import (
        Document,
        DocumentVersion,
        ExtractedTable,
        InformationObject,
        ObjectEvidence,
        Page,
        Region,
        TableCell,
        TableRow,
        TocNode,
    )
    from eidos.db.session import session_scope

    ids: dict = {"nodes": {}, "pages": {}, "objects": {}, "rows": {}, "tables": {}, "regions": {}}
    with session_scope() as s:
        doc = Document(filename=f"{PREFIX}{label}_{uuid.uuid4().hex[:6]}.pdf", title="Synthetic project pack",
                       checksum_sha256=uuid.uuid4().hex, storage_uri="file://none", size_bytes=1, total_pages=6)
        s.add(doc)
        s.flush()
        v = DocumentVersion(document_id=doc.id, checksum=uuid.uuid4().hex, source_uri="file://none", status="ready",
                            stage_status={"extract": "done"})
        s.add(v)
        s.flush()
        ids.update(document_id=doc.id, version_id=v.id)
        pack = TocNode(document_version_id=v.id, node_type="pack", depth=0, title="PROJECT PACK", source="printed_toc",
                       start_page=1, end_page=6)
        s.add(pack)
        s.flush()
        secs = {}
        for i, (k, title) in enumerate(SECTIONS):
            n = TocNode(document_version_id=v.id, parent_id=pack.id, node_type="section", depth=1, order_index=i,
                        title=title, title_normalized=title.lower(), section_key=k, source="printed_toc")
            s.add(n)
            s.flush()
            secs[k] = n
        for i, (key, sec, dno, title, kind, page, rev) in enumerate(DOCS):
            n = TocNode(document_version_id=v.id, parent_id=secs[sec].id, node_type="document", depth=2,
                        order_index=i, doc_number=dno, doc_number_normalized=dno.replace("-", "").upper(),
                        revision=rev, title=title, title_normalized=title.lower(), doc_kind=kind, section_key=sec,
                        start_page=page, end_page=page, source="printed_toc", verification_status="accepted")
            s.add(n)
            s.flush()
            ids["nodes"][key] = n.id
        for key, _sec, dno, title, _kind, pno, _rev in DOCS:
            p = Page(document_version_id=v.id, document_id=doc.id, toc_node_id=ids["nodes"][key], page_number=pno,
                     pdf_page_index=pno - 1, width=1190, height=842, page_family="drawing",
                     image_uri=f"file://versions/{v.id}/pages/{pno:05d}/render.png", full_text=f"{dno} {title}")
            s.add(p)
            s.flush()
            ids["pages"][key] = p.id

        def obj(name, key, otype, content, title=None, structured=None, bbox=None, region=None):
            o = InformationObject(document_id=doc.id, document_version_id=v.id, page_id=ids["pages"][key],
                                  toc_node_id=ids["nodes"][key], object_type=otype, title=title,
                                  content_text=content, normalized_text=content.lower(),
                                  structured_content=structured or {}, bbox_normalized=bbox or bb(.1, .1, .6, .3),
                                  extraction_method="rules", confidence=0.9, region_id=region)
            s.add(o)
            s.flush()
            s.add(ObjectEvidence(information_object_id=o.id, document_id=doc.id, document_version_id=v.id,
                                 page_id=ids["pages"][key], evidence_type="bbox", bbox_normalized=o.bbox_normalized,
                                 source_text=content, extraction_method="rules"))
            ids["objects"][name] = o.id
            return o

        for key, _sec, dno, title, _kind, _pno, rev in DOCS:
            obj(f"{key}_tb", key, "title_block", f"{title} DRG NO {dno} REV {rev}",
                structured={"drawing_number": dno, "title": title, "rev": rev}, bbox=bb(.7, .85, 1, 1))
        reg = Region(page_id=ids["pages"]["admin"], document_version_id=v.id, region_type="view",
                     label="GROUND FLOOR PLAN - ADMIN BLDG", bbox_normalized=bb(.05, .05, .65, .8),
                     detector="rules:segment")
        s.add(reg)
        s.flush()
        ids["regions"]["admin_plan"] = reg.id
        obj("admin_note", "admin", "note", "All PVC doors shall have powder coated aluminium frames.",
            region=reg.id, bbox=bb(.1, .6, .5, .7))
        obj("t1001_note", "t1001", "note", "Shell plates for tank 020-T-1001 to be rolled to the tank radius.",
            bbox=bb(.1, .7, .5, .75))
        for key, (ttitle, rows) in TABLES.items():
            to = obj(f"{key}_table", key, "table", f"{ttitle} table", title=ttitle, bbox=bb(.6, .1, .95, .5))
            cols = list(rows[0])
            t = ExtractedTable(information_object_id=to.id, page_id=ids["pages"][key], title=ttitle,
                               n_rows=len(rows) + 1, n_cols=len(cols), header_structure={"columns": cols})
            s.add(t)
            s.flush()
            ids["tables"][key] = t.id
            hdr = TableRow(table_id=t.id, row_index=0, row_type="header", row_data={"cells": cols},
                           normalized_bbox=bb(.6, .1, .95, .13))
            s.add(hdr)
            for ri, r in enumerate(rows, start=1):
                tr = TableRow(table_id=t.id, row_index=ri, row_type="body", row_data=r,
                              normalized_bbox=bb(.6, .1 + ri * .04, .95, .14 + ri * .04))
                s.add(tr)
                s.flush()
                ids["rows"][f"{key}_{ri}"] = tr.id
                for ci, c in enumerate(cols):
                    s.add(TableCell(table_row_id=tr.id, table_id=t.id, row_index=ri, column_index=ci,
                                    header_path=[c], value_raw=r[c], cell_type="data"))
    return ids


def delete_corpus(ids: dict) -> None:
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("DELETE FROM documents WHERE id = :d"), {"d": ids["document_id"]})
