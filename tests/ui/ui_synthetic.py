"""Synthetic pack for UI tests: 4 pages (generated PNGs), TOC tree, regions/objects/evidence, a table, entities,
relationships, references, processing jobs (incl. a failed one) and a query log."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

from PIL import Image, ImageDraw
from sqlalchemy import select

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
    ProcessingJob,
    ProcessingProfile,
    QueryLog,
    Region,
    Relationship,
    RelationshipEvidence,
    TableCell,
    TableRow,
    TocNode,
)
from eidos.db.session import session_scope
from eidos.storage import get_storage, keys

PAGE_W, PAGE_H = 600, 848  # px of the generated renders (A4-ish portrait)


def _png(n: int, w: int = PAGE_W, h: int = PAGE_H) -> bytes:
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([10, 10, w - 10, h - 10], outline="black", width=2)
    d.text((40, 40), f"SYNTHETIC PAGE {n}", fill="black")
    d.line([(50, 300), (550, 300)], fill="black", width=3)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def b(x0, y0, x1, y1) -> dict:
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def build() -> dict:
    st = get_storage()
    now = datetime.now(UTC)
    ids: dict = {}
    with session_scope() as s:
        prof = s.scalar(select(ProcessingProfile).where(ProcessingProfile.profile_key == "generic"))
        doc = Document(filename="synthetic_pack.pdf", title="Synthetic Tender Pack", document_type="tender_pack",
                       checksum_sha256="0" * 64, storage_uri="file://none/source.pdf", size_bytes=1234, total_pages=4)
        s.add(doc)
        s.flush()
        ver = DocumentVersion(document_id=doc.id, version_label="v1", checksum="0" * 64,
                              source_uri="file://does-not-exist/source.pdf", page_offset=1000,
                              processing_profile_id=prof.id if prof else None, status="needs_review",
                              stage_status={
                                  "register_pages": {"ok": True, "counts": {"pages": 4, "seconds": 0.1},
                                                     "failed_pages": [], "message": ""},
                                  "render": {"ok": True, "counts": {"rendered": 4}, "failed_pages": []},
                                  "toc": {"ok": True, "counts": {"entries": 4}, "failed_pages": []},
                                  "docling_extract": {"ok": True, "counts": {"objects": 6}, "failed_pages": [3]},
                                  "validate": {"ok": False, "message": "1 page failed",
                                               "counts": {"pages_without_assets": 0, "detail": {"x": 1},
                                                          "issues": [{"severity": "warning", "check": "evidence",
                                                                      "message": "1 object without evidence"}]}},
                              })
        s.add(ver)
        s.flush()
        vid = ver.id
        ids.update(document_id=str(doc.id), version_id=str(vid))

        # ---- TOC tree
        def node(**kw):
            n = TocNode(document_version_id=vid, source=kw.pop("source", "printed_toc"), **kw)
            s.add(n)
            s.flush()
            return n

        pack = node(node_type="pack", title="Synthetic Tender Pack", depth=0, order_index=0, start_page=1, end_page=4)
        sec1 = node(node_type="section", parent_id=pack.id, title="Process", depth=1, order_index=1,
                    section_key="process")
        sec2 = node(node_type="section", parent_id=pack.id, title="Civil", depth=1, order_index=2,
                    section_key="civil")
        doc_a = node(node_type="document", parent_id=sec1.id, depth=2, order_index=1, doc_number="B224-020-81-41-34213",
                     doc_number_normalized="B2240208141 34213".replace(" ", ""), revision="2",
                     title="P&ID FLARE KNOCK OUT DRUM", doc_kind="pid", discipline="process", start_page=1, end_page=2,
                     pack_start_page=1001, pack_end_page=1002, toc_page_number=2, verification_status="auto_verified",
                     key_terms=["V-201", "P-101", "FLARE"], summary="Flare KO drum P&ID with pump P-101.")
        doc_b = node(node_type="document", parent_id=sec1.id, depth=2, order_index=2, doc_number="B224-020-81-41-DS-8210",
                     title="DATASHEET FOR PUMP P-101", doc_kind="datasheet", discipline="mechanical", start_page=3,
                     end_page=4, pack_start_page=1003, pack_end_page=1004, toc_page_number=2,
                     verification_status="needs_review",
                     verification={"reason": "Document number not found on the first page",
                                   "suggested_start_page": 4})
        node(node_type="document", parent_id=sec1.id, depth=2, order_index=3, doc_number="6-52-0014",
             title="STANDARD SPECIFICATION FOR PIPING", doc_kind="spec", discipline="piping", start_page=None,
             end_page=None, pack_start_page=2000, pack_end_page=2014, in_file=False, verification_status="unverified")
        doc_d = node(node_type="document", parent_id=sec2.id, depth=2, order_index=1, doc_number="7-75-0097",
             title="STANDARD DRAWING FOUNDATION", doc_kind="standard_drawing", discipline="civil",
             verification_status="unverified")
        ids.update(doc_a=str(doc_a.id), doc_b=str(doc_b.id), doc_d=str(doc_d.id), section_process=str(sec1.id))

        # ---- pages
        pages = []
        fams = ["drawing", "drawing", "datasheet", "datasheet"]
        for n in range(1, 5):
            k = keys(vid)
            img = st.put_bytes(k["page_render"].format(page=n), _png(n))
            th = st.put_bytes(k["page_thumb"].format(page=n), _png(n, 120, 170))
            p = Page(document_version_id=vid, document_id=doc.id, toc_node_id=(doc_a if n <= 2 else doc_b).id,
                     page_number=n, pdf_page_index=n - 1, pack_page_number=1000 + n, width=595, height=842,
                     image_uri=img, thumb_uri=th, page_family=fams[n - 1], text_layer="good", is_scanned=False,
                     page_classifications=[{"label": "P&ID", "confidence": 0.9}] if n == 1 else [],
                     summary="Synthetic page summary" if n == 1 else None,
                     stage_status={"render": "done", "docling_extract": "failed" if n == 3 else "done"},
                     full_text=f"page {n} text P-101 V-201")
            s.add(p)
            pages.append(p)
        s.flush()
        p1, p2, p3 = pages[0], pages[1], pages[2]
        ids.update(page1=str(p1.id), page2=str(p2.id), page3=str(p3.id))

        # ---- regions + objects + evidence
        def region(page, **kw):
            r = Region(page_id=page.id, document_version_id=vid, toc_node_id=page.toc_node_id,
                       detector=kw.pop("detector", "rules:title_block"), **kw)
            s.add(r)
            s.flush()
            return r

        r_tb = region(p1, region_type="title_block", bbox_normalized=b(0.6, 0.8, 0.98, 0.98), label="Title block")
        r_stamp = region(p1, region_type="page_stamp", bbox_normalized=b(0.8, 0.01, 0.99, 0.04), is_boilerplate=True)
        r_diag = region(p1, region_type="diagram", bbox_normalized=b(0.05, 0.1, 0.6, 0.7), detector="vlm", route="vlm",
                        label="Main process diagram")

        def obj(page, **kw):
            o = InformationObject(document_id=doc.id, document_version_id=vid, page_id=page.id,
                                  toc_node_id=page.toc_node_id, extraction_method=kw.pop("extraction_method", "rules"),
                                  **kw)
            s.add(o)
            s.flush()
            return o

        o_tb = obj(p1, region_id=r_tb.id, object_type="title_block", title="P&ID FLARE KNOCK OUT DRUM",
                   content_text="DRG NO B224-020-81-41-34213 REV 2", bbox_normalized=b(0.6, 0.8, 0.98, 0.98),
                   structured_content={"drawing_number": "B224-020-81-41-34213", "revision": "2"}, confidence=0.95)
        o_pump = obj(p1, region_id=r_diag.id, object_type="equipment", object_subtype="pump", title="P-101",
                     content_text="Centrifugal pump P-101", bbox_normalized=b(0.1, 0.2, 0.2, 0.3),
                     extraction_method="vlm", confidence=0.7)
        o_valve = obj(p1, region_id=r_diag.id, object_type="equipment", object_subtype="valve", title="V-201",
                      content_text="Gate valve V-201", bbox_normalized=b(0.3, 0.2, 0.4, 0.3), extraction_method="vlm",
                      confidence=0.4)
        o_stamp = obj(p1, region_id=r_stamp.id, object_type="page_stamp", content_text="Page 1001 of 10705",
                      bbox_normalized=b(0.8, 0.01, 0.99, 0.04))
        o_tab = obj(p2, object_type="table", title="NOZZLE SCHEDULE", bbox_normalized=b(0.1, 0.1, 0.9, 0.5),
                    extraction_method="docling")
        ids.update(obj_title_block=str(o_tb.id), obj_pump=str(o_pump.id), obj_valve=str(o_valve.id),
                   obj_stamp=str(o_stamp.id), obj_table=str(o_tab.id), region_diagram=str(r_diag.id))
        for o in (o_tb, o_pump, o_valve):
            s.add(ObjectEvidence(information_object_id=o.id, document_id=doc.id, document_version_id=vid,
                                 page_id=p1.id, region_id=o.region_id, evidence_type="bbox",
                                 bbox_normalized=o.bbox_normalized, source_text=o.content_text,
                                 extraction_method=o.extraction_method, confidence=o.confidence))

        # ---- table with header paths + units
        t = ExtractedTable(information_object_id=o_tab.id, page_id=p2.id, title="NOZZLE SCHEDULE", n_rows=2, n_cols=3)
        s.add(t)
        s.flush()
        ids["table"] = str(t.id)
        data = [["N1", "150", "INLET"], ["N2", "100", "OUTLET"]]
        heads = [["Nozzle"], ["Size"], ["Service"]]
        for ri, row in enumerate(data):
            tr = TableRow(table_id=t.id, row_index=ri, row_data=dict(zip(["Nozzle", "Size", "Service"], row, strict=True)))
            s.add(tr)
            s.flush()
            for ci, val in enumerate(row):
                s.add(TableCell(table_row_id=tr.id, table_id=t.id, row_index=ri, column_index=ci, header_path=heads[ci],
                                value_raw=val, unit="mm" if ci == 1 else None))

        # ---- entities + relationships
        def ent(**kw):
            e = Entity(document_version_id=vid, **kw)
            s.add(e)
            s.flush()
            return e

        e_pump = ent(entity_type="equipment", canonical_name="P-101", canonical_identifier="P-101",
                     discipline="mechanical", resolution_status="resolved", occurrence_count=3)
        e_valve = ent(entity_type="valve", canonical_name="V-201", canonical_identifier="V-201", discipline="piping",
                      resolution_status="candidate", occurrence_count=1)
        e_line = ent(entity_type="line", canonical_name='6"-FL-1001', canonical_identifier='6"-FL-1001',
                     discipline="piping", resolution_status="unresolved", occurrence_count=1)
        ids.update(ent_pump=str(e_pump.id), ent_valve=str(e_valve.id), ent_line=str(e_line.id))
        s.add(ObjectEntity(information_object_id=o_pump.id, entity_id=e_pump.id, association_type="mentions"))
        s.add(ObjectEntity(information_object_id=o_valve.id, entity_id=e_valve.id, association_type="mentions"))
        rel1 = Relationship(source_entity_id=e_pump.id, target_entity_id=e_valve.id, relationship_type="CONNECTED_TO",
                            document_id=doc.id, document_version_id=vid, page_id=p1.id,
                            source_information_object_id=o_pump.id, extraction_method="vlm", confidence=0.6)
        rel2 = Relationship(source_entity_id=e_valve.id, target_entity_id=e_line.id, relationship_type="PART_OF",
                            document_id=doc.id, document_version_id=vid, page_id=p1.id, extraction_method="rules",
                            verification_status="accepted", confidence=0.9)
        s.add_all([rel1, rel2])
        s.flush()
        ids.update(rel_connected=str(rel1.id), rel_partof=str(rel2.id))
        s.add(RelationshipEvidence(relationship_id=rel1.id, page_id=p1.id, evidence_type="bbox",
                                   bbox_normalized=b(0.1, 0.2, 0.4, 0.3), source_text="P-101 -> V-201"))

        # ---- references
        s.add(DocumentReference(source_page_id=p1.id, source_toc_node_id=doc_a.id, source_information_object_id=o_tb.id,
                                referenced_identifier="B224-020-81-41-DS-8210", reference_type="drawing",
                                referenced_toc_node_id=doc_b.id, resolution_status="resolved",
                                bbox_normalized=b(0.6, 0.75, 0.9, 0.78)))
        s.add(DocumentReference(source_page_id=p1.id, referenced_identifier="6-52-9999", reference_type="specification",
                                resolution_status="unresolved", resolution_candidates=[{"doc_number": "6-52-0014"}]))

        # ---- processing jobs: page 2 failed then succeeded (should not count as failed); page 3 failed
        def job(page, stage, status, when, err=None):
            s.add(ProcessingJob(document_id=doc.id, document_version_id=vid, page_id=page.id, stage=stage,
                                status=status, attempt_count=1, error_details=err, created_at=when))

        job(p1, "docling_extract", "done", now - timedelta(minutes=10))
        job(p2, "docling_extract", "failed", now - timedelta(minutes=10), {"error": "TimeoutError()"})
        job(p2, "docling_extract", "done", now - timedelta(minutes=5))
        job(p3, "docling_extract", "failed", now - timedelta(minutes=5),
            {"error": "DoclingError('docling HTTP 500')", "trace": "Traceback ...\nDoclingError"})
        job(pages[3], "docling_extract", "done", now - timedelta(minutes=5))

        # ---- query log
        s.add(QueryLog(document_version_id=vid, query_text="What pump is on the flare KO drum P&ID?",
                       plan={"intent": "lookup", "identifiers": ["P-101"],
                             "toc_candidates": [{"toc_node_id": str(doc_a.id), "doc_number": doc_a.doc_number,
                                                 "title": doc_a.title, "score": 0.82,
                                                 "signals": {"doc_number": 0.0, "title_fuzzy": 0.7, "semantic": 0.6},
                                                 "reasons": ["title matches 'flare knock out drum'"], "chosen": True}],
                             "chosen_scope": {"toc_nodes": 1, "pages": "1-2"}, "fallback_used": False},
                       results=[{"page_id": str(p1.id), "toc_node_id": str(doc_a.id), "text": "Centrifugal pump P-101",
                                 "bbox_normalized": b(0.1, 0.2, 0.2, 0.3), "score": 0.9}],
                       answer="Pump **P-101** [1].", latency_ms=420))
    return ids


def build_graph() -> dict:
    """Multi-view sheet version (tests/export/graph_synth.py) with rendered PNGs; ids as str for session_state."""
    import uuid as _uuid

    from graph_synth import build_graph_version

    st = get_storage()
    tmp = _uuid.uuid4()
    uris = {n: st.put_bytes(f"versions/{tmp}/pages/{n:05d}/render.png", _png(n, 842, 595)) for n in range(1, 6)}
    ids = build_graph_version("ui", image_uris=uris)

    def conv(v):
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if isinstance(v, list):
            return [conv(x) for x in v]
        return str(v) if isinstance(v, _uuid.UUID) else v

    return conv(ids)
