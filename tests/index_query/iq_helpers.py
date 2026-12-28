"""Synthetic knowledge set for index/query tests (imported by conftest + tests; unique module name)."""

from __future__ import annotations

import uuid

PREFIX = "test_iq_"
FAKE_PROVIDER = "test_iq_fake_embedding"


# --------------------------------------------------------------------------------------------- knowledge set
def bb(x0, y0, x1, y1):
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


DOCS = [
    # key, section, doc_number, title (with TOC typos), doc_kind, pages
    ("pid", "process", "B224-020-81-41-34213", "PIPING & INSTRUMENT DIAGRAM FOR FIRE WATER NETWORK", "pid", (1, 3)),
    ("fa_ds", "process", "B224-020-81-41-DS-8210", "DATA SHEET FOR FALME ARRESTOR", "datasheet", (4, 5)),
    ("pump_ds", "process", "B224-020-81-41-DS-8211", "DATASHEET FOR CENTRIFUGAL PUMPS", "datasheet", (6, 7)),
    ("paint", "spec", "6-52-0014", "STANDARD SPECIFICATION FOR PAINTING", "spec", (8, 10)),
    ("tanks", "spec", "B224-020-16-50-SP-9902", "JOB SPECIFICATION FOR STORAGE TANKS", "spec", (11, 13)),
    ("itp", "spec", "6-81-0133", "INSPECTION AND TEST PLAN FOR VALVES", "itp", (14, 15)),
    ("dwg_list", "lists", "B224-020-83-41-LL-0001", "LIST OF DRAWINGS", "list", (16, 17)),
    ("supports", "lists", "7-75-0097", "STANDARD DRAWING FOR PIPE SUPPORTS", "standard_drawing", (18, 19)),
]
SECTIONS = [("process", "PROCESS DOCUMENTS"), ("spec", "SPECIFICATIONS"), ("lists", "LISTS AND STANDARD DRAWINGS")]


def build_kb(label: str = "main") -> dict:
    """Create a fresh Document/Version with TOC, pages, objects, tables, entities, references. Returns ids."""
    from eidos.db.models import (
        Document,
        DocumentReference,
        DocumentVersion,
        Entity,
        ExtractedTable,
        InformationObject,
        ObjectEntity,
        ObjectEvidence,
        Page,
        PageAsset,
        Region,
        Relationship,
        TableCell,
        TableRow,
        TocNode,
    )
    from eidos.db.session import session_scope

    ids: dict = {"nodes": {}, "objects": {}, "entities": {}, "pages": {}}
    with session_scope() as s:
        doc = Document(filename=f"{PREFIX}{label}.pdf", title="test pack", checksum_sha256=uuid.uuid4().hex,
                       storage_uri="file://none", size_bytes=1, total_pages=20)
        s.add(doc)
        s.flush()
        v = DocumentVersion(document_id=doc.id, checksum=uuid.uuid4().hex, source_uri="file://none", page_offset=100)
        s.add(v)
        s.flush()
        ids.update(document_id=doc.id, version_id=v.id)
        pack = TocNode(document_version_id=v.id, node_type="pack", depth=0, title="TENDER PACK", source="printed_toc",
                       start_page=1, end_page=20)
        s.add(pack)
        s.flush()
        sec_nodes = {}
        for i, (key, title) in enumerate(SECTIONS):
            n = TocNode(document_version_id=v.id, parent_id=pack.id, node_type="section", depth=1, order_index=i,
                        title=title, title_normalized=title.lower(), section_key=key, source="printed_toc")
            s.add(n)
            s.flush()
            sec_nodes[key] = n
            ids["nodes"][f"section:{key}"] = n.id
        for i, (key, sec, dno, title, kind, (a, b)) in enumerate(DOCS):
            n = TocNode(document_version_id=v.id, parent_id=sec_nodes[sec].id, node_type="document", depth=2,
                        order_index=i, doc_number=dno, doc_number_normalized=dno.replace("-", ""), title=title,
                        title_normalized=title.lower(), doc_kind=kind, section_key=sec, start_page=a, end_page=b,
                        pack_start_page=100 + a, pack_end_page=100 + b, source="printed_toc",
                        verification_status="needs_review" if key == "supports" else "accepted")
            s.add(n)
            s.flush()
            ids["nodes"][key] = n.id
        for sec, n in sec_nodes.items():  # section ranges
            pages = [d[5] for d in DOCS if d[1] == sec]
            n.start_page, n.end_page = min(p[0] for p in pages), max(p[1] for p in pages)
        node_of_page = {}
        for key, sec, dno, title, kind, (a, b) in DOCS:
            for p in range(a, b + 1):
                node_of_page[p] = ids["nodes"][key]
        for pno in range(1, 21):
            p = Page(document_version_id=v.id, document_id=doc.id, toc_node_id=node_of_page.get(pno), page_number=pno,
                     pdf_page_index=pno - 1, pack_page_number=100 + pno, width=842, height=595,
                     image_uri=f"file://versions/{v.id}/pages/{pno:05d}/render.png" if pno != 19 else None,
                     page_family="text", full_text=f"page {pno} text")
            s.add(p)
            s.flush()
            ids["pages"][pno] = p.id
            s.add(PageAsset(page_id=p.id, asset_type="words", storage_uri=f"file://w/{pno}.json"))

        def obj(name, pno, otype, content, title=None, structured=None, bbox=None, subtype=None, evidence=True,
                region=None):
            o = InformationObject(document_id=doc.id, document_version_id=v.id, page_id=ids["pages"][pno],
                                  toc_node_id=node_of_page.get(pno), object_type=otype, object_subtype=subtype,
                                  title=title, content_text=content, normalized_text=(content or "").lower(),
                                  structured_content=structured or {}, bbox_normalized=bbox or bb(0.1, 0.1, 0.5, 0.2),
                                  extraction_method="rules", confidence=0.9, region_id=region)
            s.add(o)
            s.flush()
            ids["objects"][name] = o.id
            if evidence:
                s.add(ObjectEvidence(information_object_id=o.id, document_id=doc.id, document_version_id=v.id,
                                     page_id=ids["pages"][pno], evidence_type="bbox", bbox_normalized=o.bbox_normalized,
                                     source_text=content, extraction_method="rules"))
            return o

        tb_region = Region(page_id=ids["pages"][1], document_version_id=v.id, region_type="title_block",
                           bbox_normalized=bb(0.7, 0.8, 1.0, 1.0), detector="rules:title_block",
                           crop_uri=f"file://versions/{v.id}/pages/00001/regions/tb.png")
        s.add(tb_region)
        s.flush()
        # P&ID
        obj("pid_tb", 1, "title_block", "P&ID FIRE WATER NETWORK B224-020-81-41-34213 REV 0",
            structured={"drawing_number": "B224-020-81-41-34213", "title": "P&ID FIRE WATER NETWORK", "rev": "0"},
            region=tb_region.id, bbox=bb(0.7, 0.8, 1.0, 1.0))
        obj("pid_note", 2, "note", "All fire water isolation valves shall be gate valves of class 150 rating.")
        v1 = obj("valve1", 2, "diagram_component", "Gate valve 81-XV-1001 on fire water header", subtype="valve",
                 title="81-XV-1001")
        v2 = obj("valve2", 3, "diagram_component", "Gate valve 81-XV-1002 on fire water ring main", subtype="valve",
                 title="81-XV-1002")
        pt = obj("pt", 3, "diagram_component", "Pressure transmitter 81-PT-2001 on fire water header",
                 subtype="instrument", title="81-PT-2001")
        # flame arrestor datasheet - content never says "flame"
        obj("fa_tb", 4, "title_block", "DATA SHEET B224-020-81-41-DS-8210",
            structured={"doc_number": "B224-020-81-41-DS-8210", "item_no": "FA-101"})
        obj("fa_ds", 4, "datasheet", "Item FA-101 for tank vent. Housing material SS316, element crimped ribbon, "
            "set pressure 50 mbarg, design temperature 65 degC.", title="Arrestor data",
            structured={"fields": [{"key": "Item No", "value": "FA-101"}, {"key": "Set pressure", "value": "50 mbarg"},
                                   {"key": "Housing material", "value": "SS316"}]}, subtype="datasheet_field")
        # pump datasheet
        obj("pump_ds", 6, "datasheet", "Pump P-101A capacity 120 m3/h, differential head 45 m, motor 37 kW.",
            title="Pump data", structured={"item_no": "P-101A", "capacity": "120 m3/h"})
        # painting spec
        obj("paint_h", 8, "heading", "1.0 SCOPE")
        obj("paint_p", 8, "paragraph", "This specification covers surface preparation and painting of carbon steel "
            "with epoxy primer and polyurethane finish coats.")
        obj("paint_req", 9, "requirement", "Surface preparation shall be Sa 2.5 as per ISO 8501-1 before primer.")
        # storage tanks - content-only topic: cathodic protection (not in the TOC title)
        obj("tank_h", 11, "heading", "7.0 CATHODIC PROTECTION")
        tank_p = obj("tank_p", 11, "paragraph", "Tank bottoms shall be provided with impressed current cathodic "
                     "protection. Cathodic protection anodes shall be installed below the tank pad.")
        obj("tank_life", 12, "requirement", "The cathodic protection system design life shall be 25 years.")
        obj("tank_paint", 12, "requirement", "External painting of tanks shall follow specification 6-52-0014.")
        obj("tank_bad_bbox", 13, "paragraph", "Tank shell plates shall be rolled to the correct radius.",
            bbox=bb(0.5, 0.5, 0.4, 0.6), evidence=False)
        # ITP valves
        obj("itp_p", 14, "paragraph", "Hydrostatic shell test for valves as per API 598 witnessed by inspector.")
        # list of drawings: table + rows/cells; revision table with an inconsistent grid
        t_obj = obj("dwg_table", 16, "table", "List of drawings for fire water and tank farm", title="LIST OF DRAWINGS")
        t = ExtractedTable(information_object_id=t_obj.id, page_id=ids["pages"][16], title="LIST OF DRAWINGS",
                           n_rows=3, n_cols=3, header_structure={"columns": ["Drawing No", "Title", "Rev"]},
                           table_summary="3 drawings listed with number, title and revision")
        s.add(t)
        s.flush()
        rows = [["Drawing No", "Title", "Rev"], ["B224-020-81-41-34213", "P&ID FIRE WATER NETWORK", "0"],
                ["B224-020-81-41-34999", "FOAM SYSTEM HYDRANT LAYOUT", "1"]]
        for ri, r in enumerate(rows):
            tr = TableRow(table_id=t.id, row_index=ri, row_type="header" if ri == 0 else "body",
                          row_data={"cells": r} if ri == 0 else dict(zip(rows[0], r)),
                          normalized_bbox=bb(0.1, 0.2 + ri * 0.05, 0.9, 0.25 + ri * 0.05))
            s.add(tr)
            s.flush()
            for ci, val in enumerate(r):
                s.add(TableCell(table_row_id=tr.id, table_id=t.id, row_index=ri, column_index=ci, value_raw=val,
                                cell_type="header" if ri == 0 else "data"))
        ids["table_id"] = t.id
        bad_obj = obj("rev_table", 17, "table", "Revision table", title="REVISIONS")
        bt = ExtractedTable(information_object_id=bad_obj.id, page_id=ids["pages"][17], title="REVISIONS",
                            n_rows=1, n_cols=3)
        s.add(bt)
        s.flush()
        btr = TableRow(table_id=bt.id, row_index=0, row_data={"Rev": "0", "Date": "2024-01-01"})
        s.add(btr)
        s.flush()
        for ci, val in enumerate(["0", "2024-01-01"]):
            s.add(TableCell(table_row_id=btr.id, table_id=bt.id, row_index=0, column_index=ci, value_raw=val))
        # standard drawing
        obj("ps_note", 18, "note", "Pipe support type PS-12 is used for lines up to 2 inch.")
        # page 20 is not in any TOC document (fallback target)
        obj("esd", 20, "paragraph", "Emergency shutdown philosophy: shutdown valves close on loss of instrument air.")

        # entities + occurrences
        for name, etype, ident, occ in (("valve1", "valve", "81-XV-1001", v1), ("valve2", "valve", "81-XV-1002", v2),
                                        ("pt", "instrument", "81-PT-2001", pt)):
            e = Entity(document_version_id=v.id, entity_type=etype, canonical_name=f"{etype} {ident}",
                       canonical_identifier=ident, occurrence_count=1)
            s.add(e)
            s.flush()
            ids["entities"][name] = e.id
            s.add(ObjectEntity(information_object_id=occ.id, entity_id=e.id))
        s.add(Relationship(source_entity_id=ids["entities"]["pt"], target_entity_id=ids["entities"]["valve1"],
                           relationship_type="CONNECTED_TO", document_id=doc.id, document_version_id=v.id,
                           page_id=ids["pages"][3], extraction_method="rules", confidence=0.6))
        # references: tanks spec -> painting spec (resolved)
        s.add(DocumentReference(source_information_object_id=ids["objects"]["tank_paint"], source_page_id=ids["pages"][12],
                                source_toc_node_id=ids["nodes"]["tanks"], referenced_identifier="6-52-0014",
                                referenced_identifier_normalized="6520014", referenced_toc_node_id=ids["nodes"]["paint"],
                                reference_type="specification", resolution_status="resolved"))
        s.add(DocumentReference(source_information_object_id=tank_p.id, source_page_id=ids["pages"][11],
                                source_toc_node_id=ids["nodes"]["tanks"], referenced_identifier="6-52-0014",
                                referenced_identifier_normalized="6520014", referenced_toc_node_id=ids["nodes"]["paint"],
                                reference_type="specification", resolution_status="resolved"))
    return ids


def delete_kb(ids: dict) -> None:
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("DELETE FROM documents WHERE id = :d"), {"d": ids["document_id"]})
