"""Synthetic classified-graph version: tests/export/graph_synth (TOC, 5 pages, sheet/views, tag, callout, notes,
residual, table group on pages 4-5, entity P-101A, edges, coverage, review) plus, on page 1:

    text      page_header region, heading, paragraph, list (+2 items), page number footer, caption (CAPTION_OF)
    tables    pump schedule (header + 7 body rows, 3 cells each, cell bboxes), revision table (+2 revision entries)
    drawing   7 more tags in PLAN (IN_VIEW), 1 tag outside every view, dimension in SECTION A-A, legend (+entry),
              VLM diagram region in PLAN with diagram_summary, pump symbol, line, off-page connector, connection
              (extraction run with model + prompt), second callout REFERENCES_VIEW -> a view on page 2
    metadata  title block (structured fields), document_metadata, reference_entry with a resolved
              document_reference -> SPEC-200, unresolved reference from NOTE 3
    entities  VLM pump + line entities (depicts) with a CONNECTED_TO relationship (page 1)
    review    conflicting-value review on the title block; a verified (accepted) paragraph; a pipeline run
"""

from __future__ import annotations

import uuid

from graph_synth import STAGE, bb, build_graph_version, delete_graph_version

from eidos.db.models import (
    DocumentReference,
    Entity,
    ExtractedTable,
    ExtractionRun,
    InformationObject,
    ObjectEntity,
    ObjectEvidence,
    PipelineRun,
    PromptTemplate,
    Region,
    Relationship,
    RelationshipEvidence,
    TableCell,
    TableRow,
)
from eidos.db.session import session_scope
from eidos.graph import EdgeEvidence, add_edge, add_review_item
from eidos.ids import stable_id

N_BODY_ROWS = 7
N_EXTRA_TAGS = 7


def build_classified_version() -> dict:
    ids = build_graph_version("classified")
    vid, doc_id = ids["version_id"], ids["document_id"]
    p1, p2 = ids["pages"][1], ids["pages"][2]
    x: dict = {"objects": {}, "regions": {}, "tables": {}, "rows": {}, "cells": {}, "entities": {}, "edges": {},
               "refs": {}}
    with session_scope() as s:
        prompt = PromptTemplate(prompt_key=f"synth_diagram_{uuid.uuid4().hex[:6]}", name="synth diagram",
                                stage="vlm_diagram", version=3, system_prompt="s", user_prompt_template="u")
        s.add(prompt)
        s.flush()
        x["prompt_id"] = prompt.id
        vlm_run = ExtractionRun(document_id=doc_id, document_version_id=vid, page_id=p1, stage="vlm_diagram",
                                provider="vlm:synth", model_name="synth-vlm-1", prompt_version_id=prompt.id,
                                status="done")
        dl_run = ExtractionRun(document_id=doc_id, document_version_id=vid, page_id=p1, stage="docling_extract",
                               provider="docling", model_name="docling-synth", status="done")
        s.add_all([vlm_run, dl_run])
        s.flush()
        x.update(vlm_run=vlm_run.id, docling_run=dl_run.id)
        s.add(PipelineRun(document_version_id=vid, preset="full", stages=["docling_extract"], state="completed",
                          progress={"pct": 100}))

        def region(key, page, rtype, label, bbox, parent=None, detector="rules:segment", run=None, sub=None):
            r = Region(id=stable_id("region", page, "cg", key), page_id=page, document_version_id=vid,
                       parent_region_id=parent, region_type=rtype, region_subtype=sub, label=label,
                       bbox_normalized=bbox, detector=detector, extraction_run_id=run, metadata_={"stage": "cg"})
            s.add(r)
            s.flush()
            x["regions"][key] = r.id
            return r

        def obj(key, otype, content, *, page=p1, region=None, parent=None, bbox=None, title=None, sub=None,
                method="rules", run=None, structured=None, verification="unverified", conf=0.9):
            o = InformationObject(id=stable_id("object", page, "cg", key), document_id=doc_id, document_version_id=vid,
                                  page_id=page, region_id=region, parent_object_id=parent, object_type=otype,
                                  object_subtype=sub, observed_type=otype, normalized_type=otype, title=title,
                                  content_text=content, structured_content=structured or {}, bbox_normalized=bbox,
                                  extraction_method=method, extraction_run_id=run, confidence=conf,
                                  verification_status=verification, metadata_={"stage": "cg"})
            s.add(o)
            s.flush()
            if bbox:
                s.add(ObjectEvidence(id=stable_id("evidence", o.id), information_object_id=o.id, document_id=doc_id,
                                     document_version_id=vid, page_id=page, region_id=region, evidence_type="bbox",
                                     bbox_normalized=bbox, source_text=content, extraction_method=method,
                                     confidence=conf))
            x["objects"][key] = o.id
            return o

        def edge(name, rel, src, tgt, page=p1, **kw):
            e = add_edge(s, version_id=vid, rel_type=rel, src=src, tgt=tgt, stage=STAGE, page_id=page,
                         evidence=EdgeEvidence(page_id=page, rule=f"cg:{name}", evidence_type="rule"), **kw)
            x["edges"][name] = e.id
            return e

        plan, sect = ids["regions"]["plan"], ids["regions"]["section_aa"]
        # ---- text
        region("page_header", p1, "page_header", "SYNTH PROJECT HEADER", bb(.0, .0, 1., .02), detector="docling",
               run=dl_run.id)
        obj("heading", "heading", "1. GENERAL", bbox=bb(.82, .03, .97, .05), method="docling", run=dl_run.id)
        obj("paragraph", "paragraph", "The pump skid shall be installed on a level foundation.",
            bbox=bb(.82, .05, .97, .08), method="docling", run=dl_run.id, verification="accepted")
        lst = obj("list", "list", "a) align b) grout", bbox=bb(.82, .15, .97, .2), method="docling")
        obj("list_a", "list_item", "a) align the coupling", parent=lst.id, bbox=bb(.82, .15, .97, .17),
            method="docling")
        obj("list_b", "list_item", "b) grout the baseplate", parent=lst.id, bbox=bb(.82, .17, .97, .2),
            method="docling")
        obj("page_number", "page_number", "Sheet 1 of 3", bbox=bb(.9, .97, .99, .99), method="docling")
        # ---- tables
        cap = obj("caption", "caption", "Table 1: Pump schedule", bbox=bb(.82, .21, .97, .22), method="docling")
        tobj = obj("pump_table", "table", "Pump schedule", title="PUMP SCHEDULE", bbox=bb(.82, .22, .97, .4),
                   method="docling", run=dl_run.id)
        rev = obj("rev_table", "table", "Revision table", sub="revision_table", title="Revision table",
                  bbox=bb(.82, .85, .97, .9))
        obj("rev_a", "revision", "A ISSUED FOR REVIEW", parent=rev.id, sub="revision_entry", title="REV A",
            bbox=bb(.82, .85, .97, .87))
        obj("rev_b", "revision", "B ISSUED FOR CONSTRUCTION", parent=rev.id, sub="revision_entry", title="REV B",
            bbox=bb(.82, .87, .97, .89))
        for key, o, header, body in (
                ("pump_table", tobj, ["Tag", "Service", "Flow"],
                 [[f"P-{200 + i}", f"Service {i}", f"{10 * (i + 1)}"] for i in range(N_BODY_ROWS)]),
                ("rev_table", rev, ["Rev", "Description", "Date"], [["A", "ISSUED FOR REVIEW", "2026-01-01"]])):
            t = ExtractedTable(id=stable_id("table", o.id), information_object_id=o.id, page_id=p1,
                               title=o.title, n_rows=len(body) + 1, n_cols=3, header_structure={"columns": header})
            s.add(t)
            s.flush()
            x["tables"][key] = t.id
            for ri, vals in enumerate([header, *body]):
                y = .22 + ri * .02
                tr = TableRow(id=stable_id("row", t.id, ri), table_id=t.id, row_index=ri,
                              row_type="header" if ri == 0 else "body", row_data=dict(zip(header, vals, strict=True)),
                              normalized_bbox=bb(.82, y, .97, y + .02))
                s.add(tr)
                s.flush()
                x["rows"][(key, ri)] = tr.id
                for ci, v in enumerate(vals):
                    c = TableCell(id=stable_id("cell", t.id, ri, ci), table_row_id=tr.id, table_id=t.id,
                                  row_index=ri, column_index=ci, value_raw=v, header_path=[header[ci]],
                                  cell_type="header" if ri == 0 else "data",
                                  bbox_normalized=bb(.82 + ci * .05, y, .87 + ci * .05, y + .02))
                    s.add(c)
                    x["cells"][(key, ri, ci)] = c.id
        s.flush()
        edge("caption_of", "CAPTION_OF", ("object", cap.id), ("object", tobj.id))
        # ---- drawing: more tags in PLAN, one outside every view, dimension, legend, VLM diagram
        for i in range(N_EXTRA_TAGS):
            tg = obj(f"tag_{i}", "finding", f"V-{300 + i}", sub="valve", title=f"V-{300 + i}", region=plan,
                     bbox=bb(.06 + i * .04, .3, .09 + i * .04, .32))
            edge(f"tag_{i}_in_plan", "IN_VIEW", ("object", tg.id), ("region", plan))
        obj("tag_loose", "finding", "T-900", sub="equipment", title="T-900", bbox=bb(.85, .5, .9, .52))
        obj("dimension", "dimension", "EL+102.500", region=sect, bbox=bb(.5, .2, .56, .22))
        leg = obj("legend", "legend", "LEGEND", bbox=bb(.82, .6, .97, .7))
        obj("legend_entry", "legend_entry", "GATE VALVE", parent=leg.id, bbox=bb(.82, .62, .97, .64))
        diag = region("diagram", p1, "diagram", "PLAN (diagram crop)", bb(.05, .05, .4, .5), parent=plan,
                      detector="vlm", run=vlm_run.id, sub="view")
        summ = obj("diagram_summary", "diagram_summary", "Pump P-101A feeds line L-001", region=diag.id,
                   bbox=bb(.05, .05, .4, .5), method="vlm", run=vlm_run.id, sub="pid", title="PLAN (pid)", conf=0.8)
        pump = obj("pump", "diagram_component", "P-101A pump", region=diag.id, parent=summ.id, sub="pump",
                   title="P-101A", bbox=bb(.1, .1, .16, .14), method="vlm", run=vlm_run.id, conf=0.85)
        line = obj("line", "diagram_component", "L-001 line", region=diag.id, parent=summ.id, sub="line",
                   title="L-001", bbox=bb(.16, .12, .3, .13), method="vlm", run=vlm_run.id, conf=0.7)
        obj("opc", "diagram_component", "to DWG-200", region=diag.id, parent=summ.id, sub="off_page_connector",
            title="OPC-1", bbox=bb(.3, .12, .33, .14), method="vlm", run=vlm_run.id, conf=0.6)
        obj("connection", "connection", "P-101A connected to L-001", region=diag.id, parent=summ.id,
            sub="CONNECTED_TO", bbox=bb(.1, .1, .3, .14), method="vlm", run=vlm_run.id, conf=0.65)
        call2 = obj("callout2", "callout", "SEE SECTION B-B / SHEET 2", region=plan, bbox=bb(.32, .45, .39, .48))
        view_b = region("section_bb", p2, "view", "SECTION B-B", bb(.1, .1, .5, .5), sub="section")
        edge("callout2_to_p2", "REFERENCES_VIEW", ("object", call2.id), ("region", view_b.id), confidence=0.85,
             method="vlm")
        # ---- metadata
        tb = obj("title_block", "title_block", "drawing_number: DWG-100", title="GENERAL ARRANGEMENT",
                 bbox=bb(.8, .9, .99, .99), structured={
                     "drawing_number": "DWG-100", "project": "SYNTH PLANT",
                     "fields": {
                         "project": {"value": "SYNTH PLANT", "label": "PROJECT", "confidence": 0.9,
                                     "bbox": bb(.8, .9, .9, .92)},
                         "client": {"value": "ACME", "label": "CLIENT", "confidence": 0.9, "bbox": bb(.8, .92, .9, .94)},
                         "drawing_number": {"value": "DWG-100", "label": "DWG NO.", "confidence": 0.95,
                                            "bbox": bb(.9, .9, .99, .92), "rule": "dwg_no"},
                         "revision": {"value": "B", "label": "REV", "confidence": 0.9, "bbox": bb(.9, .92, .99, .94)},
                         "drawn_by": {"value": "JD", "label": "DRAWN", "confidence": 0.8, "bbox": bb(.8, .94, .85, .96)},
                         "checked_by": {"value": "AB", "label": "CHECKED", "confidence": 0.8,
                                        "bbox": bb(.85, .94, .9, .96)},
                         "approved_by": {"value": "CD", "label": "APPROVED", "confidence": 0.8,
                                         "bbox": bb(.9, .94, .95, .96)},
                         "sheet_size": {"value": "A1", "label": "SIZE", "confidence": 0.5}}})
        obj("doc_meta", "document_metadata", "GA drawing DWG-100 rev B", title="GENERAL ARRANGEMENT",
            bbox=bb(.8, .9, .99, .99), sub="ga")
        ref_o = obj("ref_entry", "reference_entry", "SPEC-200 PIPING SPECIFICATION", title="SPEC-200",
                    bbox=bb(.82, .75, .97, .77))
        r1 = DocumentReference(source_information_object_id=ref_o.id, source_page_id=p1,
                               referenced_identifier="SPEC-200", referenced_identifier_normalized="SPEC200",
                               referenced_toc_node_id=ids["nodes"]["spec"], reference_type="specification",
                               resolution_status="resolved", bbox_normalized=bb(.82, .75, .97, .77),
                               metadata_={"stage": "references"})
        r2 = DocumentReference(source_information_object_id=ids["objects"]["note3"], source_page_id=p1,
                               referenced_identifier="DWG-999", reference_type="drawing",
                               resolution_status="unresolved", metadata_={"stage": "references"})
        s.add_all([r1, r2])
        s.flush()
        x["refs"].update(resolved=r1.id, unresolved=r2.id)
        x["review_tb"] = add_review_item(s, version_id=vid, issue_type="conflicting_value", target_kind="object",
                                         target_id=tb.id, summary="Title block revision B vs register A",
                                         stage="cg", page_id=p1, severity="high").id
        # ---- VLM entities + relationship
        e_pump = Entity(id=stable_id("entity", vid, "cg", "pump"), document_version_id=vid, entity_type="pump",
                        canonical_name="P-101A", canonical_identifier="P-101A-VLM", resolution_status="candidate",
                        occurrence_count=1, metadata_={"source": "vlm", "run_id": str(vlm_run.id),
                                                       "stage": "vlm_diagram"})
        e_line = Entity(id=stable_id("entity", vid, "cg", "line"), document_version_id=vid, entity_type="line",
                        canonical_name="L-001", canonical_identifier="L-001", resolution_status="candidate",
                        occurrence_count=1, metadata_={"source": "vlm", "run_id": str(vlm_run.id)})
        s.add_all([e_pump, e_line])
        s.flush()
        x["entities"].update(pump=e_pump.id, line=e_line.id)
        s.add_all([ObjectEntity(information_object_id=pump.id, entity_id=e_pump.id, association_type="depicts",
                                confidence=0.85),
                   ObjectEntity(information_object_id=line.id, entity_id=e_line.id, association_type="depicts",
                                confidence=0.7)])
        rel = Relationship(source_entity_id=e_pump.id, target_entity_id=e_line.id, relationship_type="CONNECTED_TO",
                           document_id=doc_id, document_version_id=vid, page_id=p1, extraction_method="vlm",
                           extraction_run_id=vlm_run.id, confidence=0.65)
        s.add(rel)
        s.flush()
        s.add(RelationshipEvidence(relationship_id=rel.id, page_id=p1, evidence_type="vlm_claim",
                                   bbox_normalized=bb(.1, .1, .3, .14), source_text="P-101A -> L-001"))
        x["relationship"] = rel.id
    ids["cg"] = x
    return ids


def delete_classified_version(ids: dict) -> None:
    from sqlalchemy import text

    delete_graph_version(ids)
    with session_scope() as s:
        s.execute(text("DELETE FROM prompt_templates WHERE id = :p"), {"p": ids["cg"]["prompt_id"]})
