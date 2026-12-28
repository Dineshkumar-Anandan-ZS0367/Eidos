from __future__ import annotations

import pytest
from sqlalchemy import func, select

from eidos.db.models import (
    ExtractedTable,
    ExtractionRun,
    Formula,
    InformationObject,
    ObjectEvidence,
    Page,
    ProcessingJob,
    Region,
    TableCell,
    TableRow,
)
from eidos.db.session import session_scope
from eidos.extract import docling_stage
from eidos.pipeline.stages import StageContext

from .conftest import TEST_PROFILE, DocBuilder, PageSpec

STAGE = "docling_extract"


def run_stage(built, storage, *, force=True, profile=None, pages=None):
    ctx = StageContext(built.version_id, STAGE, page_numbers=pages, force=force, storage=storage,
                       options={"profile": profile} if profile else {})
    return docling_stage.run(ctx)


def objects(version_id) -> list[InformationObject]:
    with session_scope() as s:
        return list(s.scalars(select(InformationObject).where(InformationObject.document_version_id == version_id)
                              .order_by(InformationObject.created_at)))


def by_text(objs, prefix):
    hits = [o for o in objs if (o.content_text or "").startswith(prefix)]
    assert hits, f"no object starting with {prefix!r}"
    return hits[0]


def spec_doc() -> DocBuilder:
    """Two-page standard spec: numbered clauses, list items, note, abbreviations across the page break,
    a table with a 2-row spanning header + units, a formula, page header/footer and a triage boilerplate line."""
    b = DocBuilder(2)
    b.text("page_header", "STANDARD SPECIFICATION No. 6-52-0014 Rev. 4", 1, (50, 830, 545, 815), layer="furniture")
    b.text("section_header", "1.0 GENERAL", 1, (50, 800, 300, 780), level=1)
    b.text("text", "1.1 The contractor shall supply all materials.", 1, (50, 770, 545, 750))
    b.text("list_item", "Pipes shall be seamless.", 1, (60, 740, 545, 725), marker="a)")
    b.text("list_item", "b) Fittings as per ASME B16.9", 1, (60, 720, 545, 705))
    b.text("text", "NOTE: All dimensions are in mm.", 1, (50, 700, 545, 685))
    b.text("section_header", "2.0 ABBREVIATIONS", 1, (50, 670, 300, 655), level=1)
    b.text("page_footer", "Page 1 of 2", 1, (250, 30, 345, 15), layer="furniture")
    # page 2: abbreviations continue (section opened on page 1)
    b.text("text", "AARH : Arithmetic Average Roughness Height", 2, (50, 800, 545, 785))
    b.text("text", "ASME : American Society of Mechanical Engineers", 2, (50, 780, 545, 765))
    b.text("text", "CONFIDENTIAL - EIL", 2, (50, 760, 545, 750))
    b.text("section_header", "3.0 MATERIAL DATA", 2, (50, 740, 300, 725), level=1)
    b.table(2, [["Item", "Dimensions", None],
                [None, "Thickness (mm)", "Pressure (bar)"],
                ["Pipe", "12.5", "10"],
                ["Flange", "20", "16 bar"]],
            header_rows=2, spans={(0, 0): (2, 1), (0, 1): (1, 2)}, caption="Table 1 - Material data")
    b.text("formula", "Q = A x V", 2, (50, 380, 300, 360))
    b.text("page_footer", "Page 2 of 2", 2, (250, 30, 345, 15), layer="furniture")
    return b


# ---------------------------------------------------------------------------------------------------------
def test_spec_document_end_to_end(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec(boilerplate_lines=["Confidential - EIL"])])
    fake_docling.docs["1-2"] = spec_doc().build()
    res = run_stage(built, storage)
    assert res.ok and res.failed_pages == []
    assert res.counts["pages"] == 2 and res.counts["tables"] == 1 and res.counts["chunks"] == 1
    assert fake_docling.calls[0]["do_ocr"] is False and fake_docling.calls[0]["n_pages"] == 2

    objs = objects(built.version_id)
    types = {o.object_type for o in objs}
    assert {"heading", "requirement", "note", "abbreviation", "table", "formula"} <= types
    assert not any("Page 1 of 2" in (o.content_text or "") for o in objs)  # footer -> region only
    assert not any("CONFIDENTIAL" in (o.content_text or "") for o in objs)  # triage boilerplate line

    h1 = by_text(objs, "1.0 GENERAL")
    assert h1.object_type == "heading" and h1.structured_content["level"] == 1 and h1.title == "GENERAL"
    c11 = by_text(objs, "1.1 The contractor")
    assert c11.object_type == "requirement" and c11.parent_object_id == h1.id
    assert c11.structured_content["clause_no"] == "1.1"
    assert c11.structured_content["section_path"] == ["1.0 GENERAL"]
    assert c11.structured_content["heading"] == "GENERAL"
    assert c11.discipline == "piping" and c11.toc_node_id == built.toc_ids["spec"]
    a = by_text(objs, "a) Pipes")  # docling list marker re-attached
    assert a.parent_object_id == c11.id and a.structured_content["clause_no"] == "a)"
    assert a.object_type == "requirement"
    b_ = by_text(objs, "b) Fittings")
    assert b_.parent_object_id == c11.id and b_.object_type == "list_item"
    note = by_text(objs, "NOTE:")
    assert note.object_type == "note" and note.parent_object_id == c11.id

    h2 = by_text(objs, "2.0 ABBREVIATIONS")
    assert h2.structured_content["section_kind"] == "abbreviations"
    aarh = by_text(objs, "AARH")
    assert aarh.object_type == "abbreviation"
    assert aarh.structured_content["abbr"] == "AARH"
    assert aarh.structured_content["expansion"] == "Arithmetic Average Roughness Height"
    assert aarh.parent_object_id == h2.id  # section spans the page break
    assert aarh.structured_content["section_path"] == ["2.0 ABBREVIATIONS"]
    with session_scope() as s:
        assert s.get(InformationObject, aarh.id).page_id == built.page_ids[2]

    # table: header detection (column_header + spans), units, row_data, caption, readable text
    tbl_obj = next(o for o in objs if o.object_type == "table")
    h3 = by_text(objs, "3.0 MATERIAL DATA")
    assert tbl_obj.parent_object_id == h3.id and tbl_obj.title == "Table 1 - Material data"
    sc = tbl_obj.structured_content
    assert sc["n_rows"] == 4 and sc["n_cols"] == 3 and sc["header_rows"] == [0, 1]
    assert sc["headers"] == ["Item", "Dimensions / Thickness (mm)", "Dimensions / Pressure (bar)"]
    assert sc["units"] == {"Dimensions / Thickness (mm)": "mm", "Dimensions / Pressure (bar)": "bar"}
    assert "Item: Pipe" in tbl_obj.content_text
    with session_scope() as s:
        t = s.scalar(select(ExtractedTable).where(ExtractedTable.information_object_id == tbl_obj.id))
        assert t.title == "Table 1 - Material data" and t.n_rows == 4
        rows = list(s.scalars(select(TableRow).where(TableRow.table_id == t.id).order_by(TableRow.row_index)))
        assert [r.row_type for r in rows] == ["header", "header", "body", "body"]
        assert rows[2].row_data == {"Item": "Pipe", "Dimensions / Thickness (mm)": "12.5",
                                    "Dimensions / Pressure (bar)": "10"}
        cells = {(c.row_index, c.column_index): c for c in s.scalars(select(TableCell).where(TableCell.table_id == t.id))}
        assert cells[(0, 1)].col_span == 2 and cells[(0, 0)].row_span == 2
        assert cells[(0, 1)].cell_type == "header"
        assert cells[(2, 1)].unit == "mm" and cells[(2, 1)].value_normalized == "12.5"
        assert cells[(2, 1)].header_path == ["Dimensions", "Thickness (mm)"]
        assert cells[(3, 2)].value_raw == "16 bar" and cells[(3, 2)].value_normalized == "16"
        assert cells[(3, 2)].unit == "bar"
        assert cells[(2, 1)].bbox_normalized is not None

        f = s.scalar(select(Formula).join(InformationObject, Formula.information_object_id == InformationObject.id)
                     .where(InformationObject.document_version_id == built.version_id))
        assert f.formula_text == "Q = A x V" and f.normalized_formula == "Q=AxV"

        # every object has evidence with docling method
        n_obj = s.scalar(select(func.count()).select_from(InformationObject)
                         .where(InformationObject.document_version_id == built.version_id))
        n_ev = s.scalar(select(func.count()).select_from(ObjectEvidence)
                        .where(ObjectEvidence.document_version_id == built.version_id,
                               ObjectEvidence.extraction_method == "docling"))
        assert n_ev == n_obj > 0

        # boilerplate regions
        regs = list(s.scalars(select(Region).where(Region.document_version_id == built.version_id)))
        bp = [r for r in regs if r.is_boilerplate]
        assert {r.region_type for r in bp} == {"page_header", "page_footer", "boilerplate"}
        assert all(r.metadata_["stage"] == STAGE and r.detector == "docling" for r in regs)

        # run + page references + classifications
        run = s.scalar(select(ExtractionRun).where(ExtractionRun.document_version_id == built.version_id))
        assert run.provider == "docling" and run.stage == STAGE and run.status == "done"
        assert "9.9.9" in run.model_version and run.configuration_snapshot["do_ocr"] is False
        assert storage.exists(run.raw_output_uri)
        assert storage.get_json(run.raw_output_uri)["name"] == "synthetic"
        p2 = s.get(Page, built.page_ids[2])
        assert p2.docling_reference["page_no_in_slice"] == 2
        assert p2.docling_reference["run_id"] == str(run.id)
        assert p2.stage_status[STAGE] == "done"
        cls = [c for c in p2.page_classifications if c["source"] == "docling"]
        assert cls[0]["labels"]["section_header"] == 1 and cls[0]["labels"]["table"] == 1
        assert "AARH" in p2.full_text


def test_bbox_bottomleft_to_normalized_topleft(build_version, storage, fake_docling):
    built = build_version([PageSpec()])
    b = DocBuilder(1)
    b.text("text", "Plain paragraph text.", 1, (59.5, 800.0, 297.5, 758.0))
    fake_docling.docs["1-1"] = b.build()
    run_stage(built, storage)
    o = objects(built.version_id)[0]
    bb = o.bbox_normalized
    assert bb["x0"] == pytest.approx(0.1, abs=1e-4) and bb["x1"] == pytest.approx(0.5, abs=1e-4)
    assert bb["y0"] == pytest.approx((842 - 800) / 842, abs=1e-4)
    assert bb["y1"] == pytest.approx((842 - 758) / 842, abs=1e-4)
    assert o.bbox_source["coord_origin"] == "BOTTOMLEFT" and o.bbox_source["page_h"] == 842
    with session_scope() as s:
        ev = s.scalar(select(ObjectEvidence).where(ObjectEvidence.information_object_id == o.id))
        assert ev.bbox_normalized == bb and ev.source_text == "Plain paragraph text."


def test_routing_page_offset_and_chunks(build_version, storage, fake_docling):
    """pages 1-2 toc (skip), 3-7 spec text (standard pipeline, chunks of 2), 8 drawing: its rule reader runs AND
    Docling reads it too, through the VLM pipeline (granite_docling_v2_500m) in its own chunk.
    Docling page_no k of chunk 5-6 -> original page 4 + k."""
    specs = [PageSpec(family="toc", toc=None)] * 2 + [PageSpec() for _ in range(5)] + \
        [PageSpec(family="drawing", size_class="A1")]
    built = build_version(specs)
    b = DocBuilder(2)
    b.text("section_header", "4.0 TESTING", 1, (50, 800, 300, 780), level=1)
    b.text("text", "4.1 Hydrotest shall be done at 1.5 times design pressure.", 2, (50, 800, 545, 780))
    fake_docling.docs["5-6"] = b.build()
    res = run_stage(built, storage, profile=TEST_PROFILE)
    assert res.counts["routed_elsewhere"] == 2 and res.counts["chunks"] == 4
    assert sorted(c["range"] for c in fake_docling.calls) == ["3-4", "5-6", "7-7", "8-8"]
    by_range = {c["range"]: c for c in fake_docling.calls}
    vlm = by_range["8-8"].get("extra") or by_range["8-8"]
    assert vlm.get("pipeline") == "vlm" and vlm.get("vlm_pipeline_preset") == "granite_docling_v2_500m"
    std = by_range["3-4"].get("extra") or by_range["3-4"]
    assert "pipeline" not in std  # text pages keep the standard pipeline
    assert all(c["n_pages"] == int(c["range"].split("-")[1]) - int(c["range"].split("-")[0]) + 1
               for c in fake_docling.calls)
    objs = objects(built.version_id)
    head = by_text(objs, "4.0 TESTING")
    c41 = by_text(objs, "4.1 Hydrotest")
    assert head.page_id == built.page_ids[5] and c41.page_id == built.page_ids[6]
    assert c41.parent_object_id == head.id
    with session_scope() as s:
        assert s.get(Page, built.page_ids[6]).docling_reference["page_no_in_slice"] == 2
        assert (s.get(Page, built.page_ids[8]).stage_status or {}).get(STAGE) == "done"  # Docling read it too
        assert STAGE not in (s.get(Page, built.page_ids[1]).stage_status or {})


def test_scan_text_requests_ocr_only_for_scans(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec(family="scan_text", text_layer="poor", is_scanned=True),
                           PageSpec(family="scan_text", text_layer="ocr_existing", is_scanned=True)])
    res = run_stage(built, storage, profile=TEST_PROFILE)
    assert res.ok
    calls = {c["range"]: c for c in fake_docling.calls}
    assert calls["1-1"]["do_ocr"] is False and calls["1-1"]["force_ocr"] is False
    assert calls["2-2"]["do_ocr"] is True and calls["2-2"]["force_ocr"] is True  # poor text layer
    assert calls["3-3"]["do_ocr"] is True and calls["3-3"]["force_ocr"] is False  # usable OCR layer kept


def test_generic_profile_scan_page_do_ocr(build_version, storage, fake_docling):
    built = build_version([PageSpec(family="scan_text", text_layer="none", is_scanned=True)])
    run_stage(built, storage)
    assert fake_docling.calls[0]["do_ocr"] is True


def test_failed_chunk_is_isolated_and_sections_carry(build_version, storage, fake_docling):
    built = build_version([PageSpec() for _ in range(5)])
    b1 = DocBuilder(2)
    b1.text("section_header", "5.0 PAINTING", 1, (50, 800, 300, 780), level=1)
    fake_docling.docs["1-2"] = b1.build()
    fake_docling.fail.add("3-4")
    b3 = DocBuilder(1)
    b3.text("text", "Surface preparation shall be Sa 2.5.", 1, (50, 800, 545, 780))
    fake_docling.docs["5-5"] = b3.build()
    res = run_stage(built, storage, profile=TEST_PROFILE)
    assert res.ok and res.failed_pages == [3, 4]
    assert res.counts["failed_chunks"] == 1 and res.counts["pages"] == 3
    objs = objects(built.version_id)
    para = by_text(objs, "Surface preparation")
    head = by_text(objs, "5.0 PAINTING")
    assert para.parent_object_id == head.id and para.structured_content["section_path"] == ["5.0 PAINTING"]
    with session_scope() as s:
        p3 = s.get(Page, built.page_ids[3])
        assert p3.stage_status[STAGE] == "failed"
        job = s.scalar(select(ProcessingJob).where(ProcessingJob.page_id == p3.id, ProcessingJob.stage == STAGE))
        assert job.status == "failed" and "synthetic failure" in job.error_details["error"]
        assert s.get(Page, built.page_ids[5]).stage_status[STAGE] == "done"
        runs = list(s.scalars(select(ExtractionRun).where(ExtractionRun.document_version_id == built.version_id)))
        assert sorted(r.status for r in runs) == ["done", "done", "failed"]


def _version_counts(version_id) -> dict:
    with session_scope() as s:
        def n(model, col):
            return s.scalar(select(func.count()).select_from(model).where(col == version_id))
        return {"objects": n(InformationObject, InformationObject.document_version_id),
                "regions": n(Region, Region.document_version_id),
                "evidence": n(ObjectEvidence, ObjectEvidence.document_version_id),
                "runs": n(ExtractionRun, ExtractionRun.document_version_id),
                "tables": s.scalar(select(func.count()).select_from(ExtractedTable).join(
                    InformationObject, ExtractedTable.information_object_id == InformationObject.id)
                    .where(InformationObject.document_version_id == version_id)),
                "classifications": sum(len(p.page_classifications) for p in s.scalars(
                    select(Page).where(Page.document_version_id == version_id)))}


def test_rerun_is_idempotent(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec()])
    fake_docling.docs["1-2"] = spec_doc().build()
    run_stage(built, storage)
    first = _version_counts(built.version_id)
    assert first["objects"] > 0 and first["runs"] == 1 and first["tables"] == 1
    run_stage(built, storage, force=True)
    assert _version_counts(built.version_id) == first
    # without force, done pages are skipped (resume)
    res = run_stage(built, storage, force=False)
    assert res.counts["skipped_done"] == 2 and res.counts["pages"] == 0
    assert _version_counts(built.version_id) == first
    # re-running a single page keeps the other page's objects (detached parent, not cascaded)
    run_stage(built, storage, force=True, pages=[1])
    objs = objects(built.version_id)
    assert any((o.content_text or "").startswith("AARH") for o in objs)


def test_table_continuation_and_key_values(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec()])
    b = DocBuilder(2)
    b.text("section_header", "LIST OF DRAWINGS", 1, (50, 800, 300, 780), level=1)
    b.table(1, [["S.No", "Drawing No", "Title"], ["1", "7-75-0097", "Pipe support"]], header_rows=1)
    b.text("page_footer", "Page 1", 1, (250, 30, 345, 15), layer="furniture")
    b.table(2, [["2", "7-75-0098", "Shoe"], ["3", "7-75-0099", "Guide"]], header_rows=0,
            bbox=(50, 800, 545, 700))
    b.key_values(2, [("PROJECT", "Refinery expansion"), ("CLIENT", "ACME")])
    fake_docling.docs["1-2"] = b.build()
    res = run_stage(built, storage)
    assert res.counts["tables"] == 2
    objs = objects(built.version_id)
    t1, t2 = [o for o in objs if o.object_type == "table"]
    assert t2.structured_content["continues_from"] == str(t1.id)
    assert t2.metadata_["continues_from"] == str(t1.id)
    with session_scope() as s:
        t = s.scalar(select(ExtractedTable).where(ExtractedTable.information_object_id == t2.id))
        row = s.scalar(select(TableRow).where(TableRow.table_id == t.id, TableRow.row_index == 0))
        assert row.row_data == {"S.No": "2", "Drawing No": "7-75-0098", "Title": "Shoe"}
    kv = [o for o in objs if o.object_type == "key_value"]
    assert {(o.structured_content["key"], o.structured_content["value"]) for o in kv} == {
        ("PROJECT", "Refinery expansion"), ("CLIENT", "ACME")}
    assert all(o.bbox_normalized for o in kv)


def test_abbreviation_table_rows(build_version, storage, fake_docling):
    built = build_version([PageSpec()])
    b = DocBuilder(1)
    b.text("section_header", "ABBREVIATIONS", 1, (50, 800, 300, 780), level=1)
    b.table(1, [["AARH", "Arithmetic Average Roughness Height"], ["NDT", "Non Destructive Testing"]],
            header_rows=0)
    fake_docling.docs["1-1"] = b.build()
    run_stage(built, storage)
    objs = objects(built.version_id)
    ab = sorted((o.structured_content["abbr"], o.structured_content["expansion"])
                for o in objs if o.object_type == "abbreviation")
    assert ab == [("AARH", "Arithmetic Average Roughness Height"), ("NDT", "Non Destructive Testing")]
    tbl = next(o for o in objs if o.object_type == "table")
    assert all(o.parent_object_id == tbl.id for o in objs if o.object_type == "abbreviation")


def test_docling_unavailable_marks_pages_failed(build_version, storage, fake_docling):
    built = build_version([PageSpec(), PageSpec()])
    fake_docling.healthy = False
    res = run_stage(built, storage)
    assert res.ok and res.failed_pages == [1, 2] and not fake_docling.calls
    assert "unavailable" in res.message


def test_failed_vlm_chunk_falls_back_to_standard(build_version, storage, fake_docling, monkeypatch):
    """A VLM chunk that fails (preset missing on the server, model error) is retried with the standard pipeline,
    so the drawing page is still converted; auth errors are not retried."""
    built = build_version([PageSpec(family="drawing", size_class="A1")])
    real = fake_docling.convert
    seen = []

    def flaky(client, pdf, filename="document.pdf", **kw):
        seen.append(kw.get("pipeline") or (kw.get("extra") or {}).get("pipeline"))
        if (kw.get("pipeline") or (kw.get("extra") or {}).get("pipeline")) == "vlm":
            raise RuntimeError("preset granite_docling_v2_500m not allowed")
        return real(client, pdf, filename, **kw)

    monkeypatch.setattr(fake_docling, "convert", flaky)
    res = run_stage(built, storage, profile=TEST_PROFILE)
    assert res.ok and res.counts["failed_chunks"] == 0 and res.counts["pages"] == 1
    assert seen == ["vlm", None]


def test_vlm_scope_all_sends_every_page_through_the_vlm_pipeline(build_version, storage, fake_docling, monkeypatch):
    """Admin "All pages": text pages use the VLM preset too (default: drawing / datasheet pages only)."""
    built = build_version([PageSpec(family="text"), PageSpec(family="text"), PageSpec(family="drawing", size_class="A1")])
    real = fake_docling.convert
    seen = []

    def spy(client, pdf, filename="document.pdf", **kw):
        seen.append(kw.get("pipeline") or (kw.get("extra") or {}).get("pipeline") or "standard")
        return real(client, pdf, filename, **kw)

    monkeypatch.setattr(fake_docling, "convert", spy)
    assert run_stage(built, storage, profile=TEST_PROFILE).ok
    assert "standard" in seen and "vlm" in seen  # default scope: drawings only
    seen.clear()
    monkeypatch.setitem(docling_stage.DEFAULT_VLM_PIPELINE, "scope", "all")
    assert run_stage(built, storage, profile=TEST_PROFILE).ok
    assert seen and set(seen) == {"vlm"}
