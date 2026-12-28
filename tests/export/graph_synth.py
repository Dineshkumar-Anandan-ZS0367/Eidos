"""Synthetic graph version for export / retrieval / UI tests (unique module name; imported by tests/export,
tests/index_query and tests/ui). Built directly through the ORM plus eidos.graph.add_edge - never from documents.

    pack > DRAWINGS (section) > DWG-100 GENERAL ARRANGEMENT (document, pages 1-3) > Sheet 2 details (nested, p.2)
                              > SPEC-200 PIPING SPECIFICATION (document, pages 4-5)
    page 1 (printed "Sheet 1 of 3"): sheet region > PLAN view, SECTION A-A view (> DETAIL 1)
        objects: tag P-101A (IN_VIEW PLAN), callout "SEE SECTION A-A" (REFERENCES_VIEW -> SECTION A-A, candidate),
                 section marker "A" (SECTION_CUT_IN -> SECTION A-A), nozzle note (IN_VIEW SECTION A-A),
                 NOTE 3 (APPLIES_TO SECTION A-A, AMBIGUOUS -> review item), drawing_view objects, a residual_text
    pages 4-5: one table group with two fragments (CONTINUES_ON), spec requirement
    entity P-101A: mentions (tag object), DEPICTED_IN the PLAN view, SPECIFIED_BY the spec requirement
    page_coverage rows (coverage roll-up + drawing_extract), review items, page_sections.
"""

from __future__ import annotations

import uuid

from eidos.db.models import (
    Document,
    DocumentVersion,
    Entity,
    ExtractedTable,
    InformationObject,
    ObjectEntity,
    ObjectEvidence,
    Page,
    PageSection,
    Region,
    TableCell,
    TableGroup,
    TableRow,
    TocNode,
)
from eidos.db.session import session_scope
from eidos.graph import EdgeEvidence, add_edge, add_review_item, upsert_coverage
from eidos.ids import stable_id

STAGE = "synth_stage"


def bb(x0, y0, x1, y1) -> dict:
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def build_graph_version(label: str = "graph", image_uris: dict | None = None) -> dict:
    """Create the version; returns a dict of ids (as uuid.UUID). image_uris: {page_number: uri} (optional)."""
    tag = uuid.uuid4().hex[:8]
    ids: dict = {"pages": {}, "objects": {}, "regions": {}, "nodes": {}, "edges": {}}
    with session_scope() as s:
        doc = Document(filename=f"synth_{label}_{tag}.pdf", title=f"Synthetic graph pack {label}",
                       document_type="tender_pack", checksum_sha256=uuid.uuid4().hex, storage_uri="file://none",
                       size_bytes=10, total_pages=5)
        s.add(doc)
        s.flush()
        v = DocumentVersion(document_id=doc.id, checksum=doc.checksum_sha256, source_uri="file://none",
                            page_offset=500, status="processed")
        s.add(v)
        s.flush()
        vid = v.id
        ids.update(document_id=doc.id, version_id=vid)

        def node(key, **kw):
            n = TocNode(id=stable_id("toc", vid, key), document_version_id=vid, source=kw.pop("source", "printed_toc"),
                        **kw)
            s.add(n)
            s.flush()
            ids["nodes"][key] = n.id
            return n

        pack = node("pack", node_type="pack", depth=0, title="SYNTH PACK", start_page=1, end_page=5)
        sec = node("sec", node_type="section", parent_id=pack.id, depth=1, order_index=0, title="DRAWINGS",
                   start_page=1, end_page=5)
        dwg = node("dwg", node_type="document", parent_id=sec.id, depth=2, order_index=0, doc_number="DWG-100",
                   doc_number_normalized="DWG100", title="GENERAL ARRANGEMENT", title_normalized="general arrangement",
                   doc_kind="ga", start_page=1, end_page=3, pack_start_page=501, pack_end_page=503, confidence=0.95,
                   verification_status="accepted")
        sub = node("sub", node_type="subsection", parent_id=dwg.id, depth=3, order_index=0, title="Sheet 2 details",
                   start_page=2, end_page=2, source="nested_toc", confidence=0.85)
        spec = node("spec", node_type="document", parent_id=sec.id, depth=2, order_index=1, doc_number="SPEC-200",
                    doc_number_normalized="SPEC200", title="PIPING SPECIFICATION", doc_kind="spec", start_page=4,
                    end_page=5, pack_start_page=504, pack_end_page=505, verification_status="needs_review")

        pages = {}
        for n in range(1, 6):
            owner = dwg if n <= 3 else spec
            p = Page(id=stable_id("page", vid, n), document_version_id=vid, document_id=doc.id,
                     toc_node_id=owner.id, page_number=n, pdf_page_index=n - 1, pack_page_number=500 + n,
                     printed_label=f"Sheet {n} of 3" if n <= 3 else f"Page {n - 3} of 2", width=1190, height=842,
                     rotation=0, page_family="drawing" if n <= 3 else "text", text_layer="good",
                     image_uri=(image_uris or {}).get(n), processing_status="processed",
                     stage_status={"drawing_extract": "done"} if n <= 3 else {"docling_extract": "done"},
                     full_text=f"synthetic page {n}")
            s.add(p)
            pages[n] = p
            ids["pages"][n] = p.id
        s.flush()
        for n, p in pages.items():
            owner = dwg if n <= 3 else spec
            rows = [(owner.id, "primary", "printed_toc"), (sec.id, "ancestor", "printed_toc")]
            if n == 2:
                rows.append((sub.id, "nested", "nested_toc"))
            for tid, role, method in rows:
                s.add(PageSection(id=stable_id("page_section", p.id, tid), document_version_id=vid, page_id=p.id,
                                  toc_node_id=tid, role=role, method=method, confidence=1.0, stage="toc_assign"))
        s.flush()

        p1 = pages[1]

        def region(key, page, **kw):
            r = Region(id=stable_id("region", page.id, STAGE, key), page_id=page.id, document_version_id=vid,
                       toc_node_id=page.toc_node_id, detector=kw.pop("detector", "rules:segment"),
                       metadata_={"stage": STAGE}, **kw)
            s.add(r)
            s.flush()
            ids["regions"][key] = r.id
            return r

        sheet = region("sheet", p1, region_type="drawing_area", label="DRAWING AREA", bbox_normalized=bb(.02, .02, .8, .95))
        plan = region("plan", p1, region_type="view", region_subtype="plan", label="PLAN",
                      parent_region_id=sheet.id, bbox_normalized=bb(.05, .05, .4, .5))
        sect = region("section_aa", p1, region_type="view", region_subtype="section", label="SECTION A-A",
                      parent_region_id=sheet.id, bbox_normalized=bb(.45, .05, .78, .5))
        detail = region("detail_1", p1, region_type="view", region_subtype="detail", label="DETAIL 1",
                        parent_region_id=sect.id, bbox_normalized=bb(.6, .3, .75, .48))
        resid = region("residual", p1, region_type="residual_ink", label="unclaimed ink",
                       bbox_normalized=bb(.05, .6, .2, .7), detector="coverage")

        def obj(key, page, otype, content, *, region=None, bbox=None, title=None, structured=None, status="observed",
                observed=None, method="rules", conf=0.9):
            o = InformationObject(id=stable_id("object", page.id, STAGE, key), document_id=doc.id,
                                  document_version_id=vid, page_id=page.id, region_id=region.id if region else None,
                                  toc_node_id=page.toc_node_id, object_type=otype, normalized_type=otype,
                                  observed_type=observed or otype, status=status, title=title, content_text=content,
                                  normalized_text=(content or "").lower(), structured_content=structured or {},
                                  bbox_normalized=bbox, source_ref=f"#/synth/{key}", extraction_method=method,
                                  confidence=conf, metadata_={"stage": STAGE})
            s.add(o)
            s.flush()
            ids["objects"][key] = o.id
            if bbox:
                s.add(ObjectEvidence(id=stable_id("evidence", o.id), information_object_id=o.id, document_id=doc.id,
                                     document_version_id=vid, page_id=page.id, region_id=o.region_id,
                                     evidence_type="bbox", bbox_normalized=bbox, source_text=content,
                                     extraction_method=method, confidence=conf))
            return o

        tag_o = obj("tag", p1, "tag", "P-101A pump suction strainer", region=plan, bbox=bb(.1, .1, .16, .13),
                    title="P-101A")
        callout = obj("callout", p1, "callout", "SEE SECTION A-A", region=plan, bbox=bb(.3, .4, .38, .43),
                      method="vlm", conf=0.75)
        marker = obj("cut_marker", p1, "section_marker", "A", region=plan, bbox=bb(.2, .2, .22, .23))
        nozzle = obj("nozzle", p1, "note", "Nozzle N1 centreline elevation EL+102.500 flanged 150#", region=sect,
                     bbox=bb(.5, .1, .7, .14))
        note3 = obj("note3", p1, "note", "NOTE 3: grout all baseplates after alignment", bbox=bb(.82, .1, .97, .14))
        dv_plan = obj("dv_plan", p1, "drawing_view", "PLAN", region=plan, bbox=plan.bbox_normalized,
                      structured={"view_id": "PLAN", "label": "PLAN", "scale": "1:50"})
        dv_sect = obj("dv_section", p1, "drawing_view", "SECTION A-A", region=sect, bbox=sect.bbox_normalized,
                      structured={"view_id": "A-A", "label": "SECTION A-A", "scale": "1:25"})
        obj("residual", p1, "residual_text", "illegible stamp text", region=resid, bbox=bb(.06, .61, .19, .69),
            status="needs_review", conf=0.2)
        obj("detail_note", p1, "note", "DETAIL 1 anchor bolt M24 grade 8.8", region=detail, bbox=bb(.61, .31, .74, .35))

        # ---- table group: two fragments on pages 4 and 5
        p4, p5 = pages[4], pages[5]
        grp = TableGroup(id=stable_id("table_group", vid, "line_list"), document_version_id=vid,
                         toc_node_id=spec.id, title="LINE LIST", table_kind="line_list", n_fragments=2,
                         first_page=4, last_page=5, header_structure={"columns": ["Line", "Size", "Class"]})
        s.add(grp)
        s.flush()
        ids["table_group"] = grp.id
        frags = []
        for i, (page, data) in enumerate(((p4, [["L-001", "6", "A1"], ["L-002", "4", "A1"]]),
                                          (p5, [["L-003", "2", "B2"]]))):
            to = obj(f"table_{i}", page, "table", f"Line list fragment {i + 1}", title="LINE LIST",
                     bbox=bb(.1, .2, .9, .6), method="docling")
            t = ExtractedTable(id=stable_id("table", to.id), information_object_id=to.id, page_id=page.id,
                               title="LINE LIST", n_rows=len(data) + 1, n_cols=3, table_group_id=grp.id,
                               fragment_index=i, repeated_header=i > 0,
                               header_structure={"columns": ["Line", "Size", "Class"]})
            s.add(t)
            s.flush()
            frags.append(t)
            for ri, row in enumerate([["Line", "Size", "Class"], *data]):
                tr = TableRow(id=stable_id("row", t.id, ri), table_id=t.id, row_index=ri,
                              row_type="header" if ri == 0 else "body",
                              row_data=dict(zip(["Line", "Size", "Class"], row, strict=True)),
                              normalized_bbox=bb(.1, .2 + ri * .05, .9, .25 + ri * .05))
                s.add(tr)
                s.flush()
                for ci, val in enumerate(row):
                    s.add(TableCell(id=stable_id("cell", t.id, ri, ci), table_row_id=tr.id, table_id=t.id,
                                    row_index=ri, column_index=ci, value_raw=val,
                                    cell_type="header" if ri == 0 else "data"))
        ids["tables"] = [t.id for t in frags]
        req = obj("spec_req", p4, "requirement", "Pump P-101A suction lines shall be class A1 carbon steel",
                  bbox=bb(.1, .65, .9, .7), method="docling")

        # ---- entity
        ent = Entity(id=stable_id("entity", vid, "equipment", "P-101A"), document_version_id=vid,
                     entity_type="equipment", canonical_name="P-101A", canonical_identifier="P-101A",
                     resolution_status="resolved", occurrence_count=2)
        s.add(ent)
        s.flush()
        ids["entity"] = ent.id
        s.add(ObjectEntity(id=stable_id("oe", tag_o.id, ent.id), information_object_id=tag_o.id, entity_id=ent.id,
                           association_type="mentions", confidence=1.0))
        s.add(ObjectEntity(id=stable_id("oe", req.id, ent.id), information_object_id=req.id, entity_id=ent.id,
                           association_type="mentions", confidence=1.0))
        s.flush()

        # ---- stored edges (through the foundation API only)
        def edge(name, rel, src, tgt, page=p1, ev_bbox=None, ev_text=None, **kw):
            ev = EdgeEvidence(page_id=page.id, bbox=ev_bbox, rule=f"synth:{name}", text=ev_text,
                              evidence_type="bbox" if ev_bbox else "rule")
            e = add_edge(s, version_id=vid, rel_type=rel, src=src, tgt=tgt, stage=STAGE, page_id=page.id,
                         evidence=ev, **kw)
            ids["edges"][name] = e.id
            return e

        edge("tag_in_plan", "IN_VIEW", ("object", tag_o.id), ("region", plan.id), ev_bbox=tag_o.bbox_normalized)
        edge("nozzle_in_section", "IN_VIEW", ("object", nozzle.id), ("region", sect.id), ev_bbox=nozzle.bbox_normalized)
        edge("callout_to_section", "REFERENCES_VIEW", ("object", callout.id), ("region", sect.id), method="vlm",
             confidence=0.8, ev_bbox=callout.bbox_normalized, ev_text="SEE SECTION A-A")
        edge("cut_in_section", "SECTION_CUT_IN", ("object", marker.id), ("region", sect.id),
             ev_bbox=marker.bbox_normalized, ev_text="A")
        edge("note3_applies", "APPLIES_TO", ("object", note3.id), ("region", sect.id), tier="AMBIGUOUS",
             confidence=0.25, ev_bbox=note3.bbox_normalized, ev_text="NOTE 3")
        edge("entity_depicted", "DEPICTED_IN", ("entity", ent.id), ("region", plan.id), ev_bbox=tag_o.bbox_normalized)
        edge("entity_spec", "SPECIFIED_BY", ("entity", ent.id), ("object", req.id), page=p4,
             ev_bbox=req.bbox_normalized)
        edge("table_continues", "CONTINUES_ON", ("table", frags[0].id), ("table", frags[1].id), page=p4,
             method="docling")
        edge("plan_has_view", "HAS_VIEW", ("region", sheet.id), ("region", plan.id))
        ids["drawing_views"] = {"plan": dv_plan.id, "section": dv_sect.id}

        # ---- coverage + review
        states = {1: ("partial", 0.72), 2: ("complete", 1.0), 3: ("complete", 0.97), 4: ("failed", 0.3),
                  5: ("complete", 0.99)}
        for n, (state, wc) in states.items():
            upsert_coverage(s, version_id=vid, page_id=pages[n].id, stage="coverage", state=state,
                            expected_kinds=["text"], detected_counts={"objects": 3},
                            metrics={"word_coverage": wc, "docling_item_coverage": min(1.0, wc + 0.05)},
                            gaps=[{"kind": "residual_text", "detail": "1 residual"}] if state != "complete" else [],
                            review_count=1 if state != "complete" else 0)
        upsert_coverage(s, version_id=vid, page_id=p1.id, stage="drawing_extract", state="partial",
                        metrics={"ink_coverage": 0.9, "residual_ink_share": 0.1, "word_coverage": 0.72})
        r = add_review_item(s, version_id=vid, issue_type="low_coverage", target_kind="page", target_id=p4.id,
                            summary="Page 4 word coverage 30%", stage="coverage", page_id=p4.id, severity="high")
        ids["review_low_cov"] = r.id
        ids["review_edge"] = stable_id("review", "edge_applies_to", "edge", ids["edges"]["note3_applies"])
    return ids


def delete_graph_version(ids: dict) -> None:
    """Everything hangs off the document (ON DELETE CASCADE); review_actions have no FK."""
    from sqlalchemy import text

    with session_scope() as s:
        s.execute(text("DELETE FROM review_actions WHERE target_id = ANY(:t)"),
                  {"t": [ids["review_low_cov"], ids["review_edge"], *ids["edges"].values()]})
        s.execute(text("DELETE FROM documents WHERE id = :d"), {"d": ids["document_id"]})
