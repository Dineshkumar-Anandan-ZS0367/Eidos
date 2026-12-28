from __future__ import annotations

from sqlalchemy import func, select

from eidos.db.models import (
    ExtractedTable,
    ExtractionRun,
    InformationObject,
    ObjectEvidence,
    Page,
    PageCoverage,
    ProcessingJob,
    Region,
    TableRow,
)
from eidos.db.session import session_scope
from eidos.extract.drawing_stage import STAGE
from eidos.extract.drawing_stage import run as run_drawing
from eidos.geometry import valid
from eidos.pipeline.stages import StageContext

TOCS = {
    "pid": {"doc_number": "B224-020-81-41-34213", "title": "P&ID CRUDE CHARGE PUMPS", "doc_kind": "pid",
            "discipline": "process", "start_page": 1, "end_page": 1},
    "ds": {"doc_number": "B224-020-81-41-DS-8213", "title": "DATASHEET FOR CRUDE CHARGE PUMPS",
           "doc_kind": "datasheet", "start_page": 2, "end_page": 2},
    "spec": {"doc_number": "6-52-0014", "title": "PAINTING SPECIFICATION", "doc_kind": "specification",
             "start_page": 3, "end_page": 3},
}


def _objs(s, vid, **kw):
    q = select(InformationObject).where(InformationObject.document_version_id == vid)
    for k, v in kw.items():
        q = q.where(getattr(InformationObject, k) == v)
    return list(s.scalars(q))


def _run(vid):
    res = run_drawing(StageContext(vid, STAGE, workers=2))
    if res.failed_pages:
        with session_scope() as s:
            errs = [j.error_details for j in s.scalars(select(ProcessingJob).where(
                ProcessingJob.document_version_id == vid, ProcessingJob.status == "failed"))]
        raise AssertionError(f"failed pages {res.failed_pages}: {errs}")
    return res


def test_drawing_and_datasheet_pages(make_version):
    ids = make_version([{"kind": "drawing", "toc": "pid"}, {"kind": "datasheet", "toc": "ds"},
                        {"kind": "text", "toc": "spec", "text": "1.0 SCOPE\nThis spec covers painting."}], TOCS)
    vid = ids["version_id"]
    res = _run(vid)
    assert res.ok and res.counts["pages"] == 2 and res.counts["skipped_route"] == 1, res.counts
    assert res.failed_pages == []
    with session_scope() as s:
        # ---- title block
        tb = _objs(s, vid, object_type="title_block", page_id=ids["page_ids"][0])
        assert len(tb) == 1
        sc = tb[0].structured_content
        assert sc["drawing_number"] == "B224-020-81-41-34213"
        assert sc["title"] == "PIPING & INSTRUMENTATION DIAGRAM CRUDE CHARGE PUMPS"
        assert sc["revision"] == "0"
        assert sc["client"] == "HPCL RAJASTHAN REFINERY LTD"
        assert sc["project"] == "RAJASTHAN REFINERY PROJECT"
        assert sc["scale"] == "NTS" and sc["sheet"] == "1 OF 1" and sc["job_number"] == "B224"
        f = sc["fields"]["drawing_number"]
        assert valid(f["bbox"]) and f["bbox"]["x0"] > 0.7 and f["bbox"]["y0"] > 0.85 and f["confidence"] >= 0.8
        assert s.scalar(select(func.count()).select_from(ObjectEvidence)
                        .where(ObjectEvidence.information_object_id == tb[0].id)) >= 5

        # ---- page metadata summary (user-facing per-page detail)
        md = _objs(s, vid, object_type="document_metadata", page_id=ids["page_ids"][0])[0].structured_content
        assert md["drawingType"] == "pid" and md["discipline"] == "process"
        assert md["revisionPurpose"] == "ISSUED FOR CONSTRUCTION" and md["revisionPurposeCode"] == "IFC"
        assert {v["name"] for v in md["views"]} == {"PLAN", "SECTION A-A", "DETAIL-1"}
        assert any("NOT IN SCOPE" in n["text"] for n in md["scopeNotes"])
        kinds = {z["kind"] for z in md["zones"]}
        assert {"title_block", "notes", "ref_table", "revision_table", "drawing_area", "view", "boilerplate"} <= kinds
        tags = {f["tag"] for f in md["findings"]}
        assert {"P-8213A", "P-8213B", "LT-101", "P-8213A/B", '6"-P-1001-A1A', "020-P-8210 A/B", '48"'} <= tags
        assert not any(t.startswith("B224") or t == "6-52-0014" for t in tags)  # doc numbers are not tags
        assert all(valid(f["bbox"]) and 0 < f["confidence"] <= 1 for f in md["findings"])

        page = s.get(Page, ids["page_ids"][0])
        cls = [c for c in page.page_classifications if c.get("source") == "title_block"]
        assert len(cls) == 1 and cls[0]["drawing_type"] == "pid"
        assert page.summary and "B224-020-81-41-34213" in page.summary

        # ---- notes
        notes = sorted(_objs(s, vid, object_type="note"), key=lambda o: o.structured_content["ordinal"])
        assert [n.structured_content["number"] for n in notes] == ["1", "2", "3", "4"]
        assert notes[1].content_text.endswith("MECHANICAL SEAL AS PER 6-52-0014.")  # continuation line merged
        assert notes[2].object_subtype == "caution"
        assert notes[3].object_subtype == "scope_note"
        assert all(n.region_id is not None and valid(n.bbox_normalized) for n in notes)

        # ---- reference table + revision table (also as extracted tables)
        refs = _objs(s, vid, object_type="reference_entry")
        by_id = {r.structured_content["identifier"]: r for r in refs}
        assert set(by_id) == {"B224-020-81-41-34210", "7-75-0097", "6-52-0014"}
        assert by_id["7-75-0097"].structured_content["title"] == "STANDARD DRAWING FOR PIPE SUPPORTS"
        assert by_id["7-75-0097"].object_subtype == "standard_drawing"
        revs = _objs(s, vid, object_type="revision")
        assert {r.structured_content["rev"] for r in revs} == {"A", "0"}
        latest = [r for r in revs if r.structured_content["is_latest"]]
        assert latest[0].structured_content["description"] == "ISSUED FOR CONSTRUCTION"
        tables = list(s.scalars(select(ExtractedTable).join(InformationObject)
                                .where(InformationObject.document_version_id == vid)))
        assert len(tables) == 2
        rev_t = next(t for t in tables if t.title == "Revision table")
        rows = list(s.scalars(select(TableRow).where(TableRow.table_id == rev_t.id).order_by(TableRow.row_index)))
        assert rows[0].row_type == "header" and rows[-1].row_data["description"] == "ISSUED FOR CONSTRUCTION"

        # ---- regions
        regs = list(s.scalars(select(Region).where(Region.page_id == ids["page_ids"][0])))
        assert {r.region_type for r in regs} >= {"title_block", "notes", "view", "drawing_area"}
        assert all(r.metadata_["stage"] == STAGE and valid(r.bbox_normalized) for r in regs)
        assert any(r.is_boilerplate for r in regs)
        area = next(r for r in regs if r.region_type == "drawing_area")
        assert all(r.parent_region_id == area.id for r in regs if r.region_type == "view")  # views are parented
        cov = s.scalar(select(PageCoverage).where(PageCoverage.page_id == ids["page_ids"][0],
                                                  PageCoverage.stage == STAGE))
        assert cov.metrics["word_coverage"] == 1.0 and cov.metrics["n_views"] == 3
        assert 0 <= cov.metrics["residual_ink_share"] < 0.08 and cov.metrics["ink_coverage"] > 0.9

        # ---- datasheet
        ds = _objs(s, vid, object_type="datasheet")[0]
        assert ds.structured_content["header"]["item_no"] == "P-8213A/B"
        assert ds.structured_content["header"]["service"] == "CRUDE CHARGE PUMP"
        flds = ds.structured_content["fields"]
        assert flds["design_pressure"]["value"] == "10.5" and flds["design_pressure"]["unit"] == "kg/cm2 g"
        assert flds["capacity"]["section"] == "OPERATING CONDITIONS"
        assert flds["casing_material"]["value"] == "ASTM A216 GR WCB"
        assert "manufacturer" not in flds  # blank ("-") values are not invented
        dsf = _objs(s, vid, object_type="datasheet_field", parent_object_id=ds.id)
        assert len(dsf) >= 9 and all(valid(o.bbox_normalized) for o in dsf)
        md2 = _objs(s, vid, object_type="document_metadata", page_id=ids["page_ids"][1])[0]
        assert md2.structured_content["drawingType"] == "datasheet"

        runs = list(s.scalars(select(ExtractionRun).where(ExtractionRun.document_version_id == vid,
                                                          ExtractionRun.stage == STAGE)))
        assert len(runs) == 2 and all(r.status == "done" and r.provider == "rules" for r in runs)
        assert runs[0].configuration_snapshot["rulesets"]["title_block"] == 1
        n_objects = len(_objs(s, vid))
        n_regions = s.scalar(select(func.count()).select_from(Region).where(Region.document_version_id == vid))

    # ---- idempotent re-run
    res2 = _run(vid)
    assert res2.ok
    with session_scope() as s:
        assert len(_objs(s, vid)) == n_objects
        assert s.scalar(select(func.count()).select_from(Region).where(Region.document_version_id == vid)) == n_regions
        page = s.get(Page, ids["page_ids"][0])
        assert len([c for c in page.page_classifications if c.get("source") == "title_block"]) == 1


def test_missing_words_is_not_a_failure(make_version):
    from eidos.storage import get_storage, keys

    ids = make_version([{"kind": "drawing", "toc": "pid"}], {"pid": TOCS["pid"]})
    get_storage().local_path(keys(ids["version_id"])["page_words"].format(page=1)).unlink()
    res = _run(ids["version_id"])
    assert res.ok and res.counts["no_words"] == 1 and not res.failed_pages
