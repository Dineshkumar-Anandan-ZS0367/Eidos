"""End-to-end ingest tests on synthetic PDFs: register_document + register_pages / render / triage."""

from __future__ import annotations

import os
import uuid

import pymupdf
import pytest
from sqlalchemy import func, select

from eidos.db.models import Document, DocumentVersion, Page, PageAsset, ProcessingJob
from eidos.db.session import session_scope
from eidos.storage import get_storage, keys

EXPECTED_FAMILIES = ["cover", "toc", "text", "drawing", "text", "scan_text", "scan_text", "blank", "datasheet",
                     "text"]


def _pages(vid) -> list[Page]:
    with session_scope() as s:
        return list(s.scalars(select(Page).where(Page.document_version_id == vid).order_by(Page.page_number)))


@pytest.fixture(scope="module")
def pack(store_root, pdfs, tmp_path_factory):
    """One synthetic 10-page pack processed once (inline workers) and shared by the assertions below."""
    from eidos.ingest import register_document
    from eidos.pipeline.runner import run_pipeline

    path = pdfs.build_pack(tmp_path_factory.mktemp("pack") / "pack.pdf")
    vid = register_document(path, title="synthetic pack")
    res = run_pipeline(vid, ["register_pages", "render", "triage"], None, force=False, workers=1)
    return {"vid": vid, "path": path, "res": res}


# ---------------------------------------------------------------------------------------------- register
def test_register_document_and_duplicate(tmp_path, pdfs):
    from eidos.ingest import register_document

    path = pdfs.build_pack(tmp_path / "dup.pdf")
    vid = register_document(path, page_offset=0)
    assert isinstance(vid, uuid.UUID)
    assert register_document(path) == vid  # same checksum -> same version
    with session_scope() as s:
        v = s.get(DocumentVersion, vid)
        d = s.get(Document, v.document_id)
        assert d.total_pages == len(pdfs.PACK)
        assert v.processing_profile_id is not None
        assert v.source_uri == "file://" + keys(vid)["source"]
        n_versions = s.scalar(select(func.count()).select_from(DocumentVersion)
                              .where(DocumentVersion.checksum == v.checksum))
        assert n_versions == 1
    stored = get_storage().local_path(v.source_uri)
    assert stored.exists()
    assert stored.read_bytes() == path.read_bytes()
    if d.metadata_.get("stored_as") == "hardlink":
        assert os.stat(stored).st_ino == os.stat(path).st_ino


def test_register_rejects_non_pdf(tmp_path):
    from eidos.ingest import register_document

    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"not a pdf at all " + uuid.uuid4().bytes)
    with pytest.raises(ValueError):
        register_document(bad)


# ---------------------------------------------------------------------------------------------- manifest
def test_stage_results(pack):
    res = pack["res"]
    assert set(res) == {"register_pages", "render", "triage"}
    for name, r in res.items():
        assert r.ok, (name, r.message)
        assert r.failed_pages == []
        assert r.counts["pages_ok"] == 10
    assert res["triage"].counts["by_family"]["text"] == 3
    assert res["triage"].counts["scanned"] == 2


def test_manifest_and_stamps(pack, pdfs):
    pages = _pages(pack["vid"])
    assert [p.page_number for p in pages] == list(range(1, 11))
    assert [p.pdf_page_index for p in pages] == list(range(10))
    # every page: pack number = stamp ("Page 20+n of 500"); page 6 has no stamp -> inferred offset
    assert [p.pack_page_number for p in pages] == [pdfs.STAMP_OFFSET + n for n in range(1, 11)]
    assert pages[5].triage["stamp"] is None
    assert pages[5].triage["pack_page_source"] == "inferred_offset"
    p3 = pages[2]
    assert p3.triage["stamp"]["total"] == 500 and p3.triage["stamp"]["n"] == 23
    assert any(c["total"] == 14 for c in p3.triage["other_stamps"])  # per-document stamp kept aside
    assert pages[0].triage["size_class"] == "A4"
    assert pages[3].triage["size_class"] == "A3"
    assert pages[3].triage["orientation"] == "landscape"
    rot = pages[4]
    assert rot.rotation == 90
    assert (rot.width, rot.height) == (842.0, 595.0)
    with session_scope() as s:
        v = s.get(DocumentVersion, pack["vid"])
        assert v.metadata_["stamp"]["pack_total"] == 500
        assert v.metadata_["stamp"]["inferred_offset"] == pdfs.STAMP_OFFSET


def test_families_text_layer_scan(pack):
    pages = _pages(pack["vid"])
    assert [p.page_family for p in pages] == EXPECTED_FAMILIES
    by = {p.page_number: p for p in pages}
    assert by[3].text_layer == "good" and by[3].is_scanned is False
    assert by[6].text_layer == "none" and by[6].is_scanned is True
    assert by[7].text_layer == "ocr_existing" and by[7].is_scanned is True
    assert by[6].triage["scan_like"] and by[6].triage["max_image_coverage"] >= 0.95
    assert by[4].triage["vector_paths"] >= 300
    assert by[9].triage["table_line_score"] >= 0.4
    for p in pages:
        t = p.triage
        for key in ("text_chars", "word_count", "has_text_layer", "text_quality", "garbled_ratio",
                    "script_counts", "image_count", "max_image_coverage", "scan_like", "vector_paths",
                    "table_line_score", "size_class", "orientation", "stamp", "boilerplate_lines"):
            assert key in t, (p.page_number, key)
        assert 0.0 <= t["text_quality"] <= 1.0
        assert p.processing_status == "triaged"
        assert p.stage_status == {"register_pages": "done", "render": "done", "triage": "done"}
        assert p.page_classifications and p.page_classifications[0]["rule"]
    assert by[3].triage["script_counts"]["latin"] > 100
    assert "Table of Contents" in by[2].full_text


def test_boilerplate(pack):
    pages = {p.page_number: p for p in _pages(pack["vid"])}
    # the pack stamp normalises to the same line on every page
    for n in (1, 2, 3, 8, 10):
        assert any(x.startswith("Page ") and x.endswith(" of 500") for x in pages[n].triage["boilerplate_lines"])
    assert "PROJECT ALPHA - SCOPE OF WORK" in pages[3].triage["boilerplate_lines"]
    assert pages[8].triage["content_chars"] == 0  # blank page: only boilerplate
    assert pack["res"]["triage"].counts["boilerplate_keys"] >= 2


def test_words_json_contract(pack):
    store = get_storage()
    pages = _pages(pack["vid"])
    for p in pages:
        uri = "file://" + keys(pack["vid"])["page_words"].format(page=p.page_number)
        wj = store.get_json(uri)
        assert set(wj) == {"page_number", "page_w", "page_h", "rotation", "coord", "words", "lines"}
        assert wj["page_number"] == p.page_number
        assert wj["coord"] == "pt_topleft_displayed"
        assert (wj["page_w"], wj["page_h"], wj["rotation"]) == (p.width, p.height, p.rotation)
        for w in wj["words"]:
            assert len(w) == 8 and isinstance(w[4], str)
            assert all(isinstance(v, (int, float)) for v in w[:4]) and all(isinstance(v, int) for v in w[5:])
            assert -1 <= w[0] <= w[2] <= wj["page_w"] + 1 and -1 <= w[1] <= w[3] <= wj["page_h"] + 1
        for ln in wj["lines"]:
            assert set(ln) == {"text", "bbox", "block", "line", "size", "bold"}
            assert len(ln["bbox"]) == 4
    # top-left origin on an unrotated page: header (inserted at y=40) is near the top
    p3 = store.get_json("file://" + keys(pack["vid"])["page_words"].format(page=3))
    head = next(w for w in p3["words"] if w[4] == "ALPHA")
    assert head[1] < 60
    with session_scope() as s:
        n_words = s.scalar(select(func.count()).select_from(PageAsset).join(Page, Page.id == PageAsset.page_id)
                           .where(Page.document_version_id == pack["vid"], PageAsset.asset_type == "words"))
    assert n_words == 10


def test_words_rotated_page_coordinates(pack):
    """Rotated page: word boxes must be in the displayed (rotated) page frame - check against the render."""
    store = get_storage()
    p5 = next(p for p in _pages(pack["vid"]) if p.page_number == 5)
    wj = store.get_json("file://" + keys(pack["vid"])["page_words"].format(page=5))
    assert (wj["page_w"], wj["page_h"], wj["rotation"]) == (842.0, 595.0, 90)
    w = next(x for x in wj["words"] if x[4] == "MARKER")
    x0, y0, x1, y1 = w[:4]
    assert (y1 - y0) > (x1 - x0)  # rotated text runs vertically on the displayed page
    pix = pymupdf.Pixmap(store.get_bytes(p5.image_uri))
    sx, sy = pix.width / wj["page_w"], pix.height / wj["page_h"]

    def dark_in(bx0, by0, bx1, by1) -> int:
        n = 0
        for yy in range(int(by0 * sy), int(by1 * sy)):
            for xx in range(int(bx0 * sx), int(bx1 * sx), 2):
                if pix.pixel(xx, yy)[0] < 100:
                    n += 1
        return n

    assert dark_in(x0, y0, x1, y1) > 20
    # the mirrored (wrong-orientation) location must be empty
    assert dark_in(wj["page_w"] - x1, wj["page_h"] - y1, wj["page_w"] - x0, wj["page_h"] - y0) == 0


def test_render_outputs(pack):
    store = get_storage()
    pages = {p.page_number: p for p in _pages(pack["vid"])}
    p1, p4 = pages[1], pages[4]
    assert p1.dpi == 150 and p4.dpi == 110  # dpi_by_long_side tiers (A4 / A3)
    img = pymupdf.Pixmap(store.get_bytes(p1.image_uri))
    assert abs(img.width - 595 * 150 / 72) <= 1 and abs(img.height - 842 * 150 / 72) <= 1
    th = pymupdf.Pixmap(store.get_bytes(p4.thumb_uri))
    assert max(th.width, th.height) in (359, 360, 361)
    with session_scope() as s:
        assets = list(s.scalars(select(PageAsset).where(PageAsset.page_id == p4.id)))
    by = {a.asset_type: a for a in assets}
    assert set(by) == {"render", "thumb", "words"}
    tm = by["render"].transformation_metadata
    assert tm["page_w_pt"] == 1191.0 and tm["rotation"] == 0
    assert abs(tm["scale_x"] - 110 / 72) < 0.01
    rot = pages[5]
    rimg = pymupdf.Pixmap(store.get_bytes(rot.image_uri))
    assert rimg.width > rimg.height  # displayed (rotated) orientation


def test_jobs_recorded(pack):
    with session_scope() as s:
        rows = s.execute(select(ProcessingJob.stage, ProcessingJob.status, func.count())
                         .where(ProcessingJob.document_version_id == pack["vid"])
                         .group_by(ProcessingJob.stage, ProcessingJob.status)).all()
    got = {(st, status): n for st, status, n in rows}
    for st in ("register_pages", "render", "triage"):
        assert got.get((st, "done"), 0) >= 10
        assert (st, "failed") not in got


def test_idempotent_rerun(pack, run_stages):
    before = {p.page_number: p.id for p in _pages(pack["vid"])}
    res = run_stages(pack["vid"], force=True)
    assert all(r.ok for r in res.values())
    res2 = run_stages(pack["vid"], stages=("render",))
    assert res2["render"].counts["skipped"] == 10  # already rendered, not forced
    pages = _pages(pack["vid"])
    assert {p.page_number: p.id for p in pages} == before
    assert [p.page_family for p in pages] == EXPECTED_FAMILIES
    with session_scope() as s:
        n_assets = s.scalar(select(func.count()).select_from(PageAsset).join(Page, Page.id == PageAsset.page_id)
                            .where(Page.document_version_id == pack["vid"]))
    assert n_assets == 30
    # register_pages re-run keeps triage fields written by the triage stage (jsonb merge)
    run_stages(pack["vid"], stages=("register_pages",))
    p = next(p for p in _pages(pack["vid"]) if p.page_number == 3)
    assert "text_quality" in p.triage and p.triage["stamp"]["n"] == 23


# ---------------------------------------------------------------------------------------------- pool / scale
def test_process_pool_and_stamps(tmp_path, pdfs, run_stages):
    from eidos.ingest import register_document

    path = pdfs.build_many(tmp_path / "many.pdf", 40, total=10705, start=1001)
    vid = register_document(path, page_offset=0)
    res = run_stages(vid, workers=3)  # 40 pages > inline_max -> spawned process pool
    for r in res.values():
        assert r.ok and not r.failed_pages, r
    pages = _pages(vid)
    assert [p.pack_page_number for p in pages] == list(range(1001, 1041))
    assert all(p.triage["stamp"]["total"] == 10705 for p in pages)
    assert all("REPEATED HEADER LINE" in p.triage["boilerplate_lines"] for p in pages)
    assert {p.page_family for p in pages} == {"text"}
    assert all(p.image_uri and p.thumb_uri for p in pages)


def test_page_offset_without_stamps(tmp_path, pdfs, run_stages):
    import pymupdf as fz

    from eidos.ingest import register_document

    doc = fz.open()
    for _ in range(3):
        pdfs.text_page(doc, header=None, body_lines=3)
    pdfs.unique(doc)
    path = tmp_path / "slice.pdf"
    doc.save(path)
    vid = register_document(path, page_offset=1000)
    run_stages(vid, stages=("register_pages",))
    assert [p.pack_page_number for p in _pages(vid)] == [1001, 1002, 1003]
    assert all(p.triage["pack_page_source"] == "page_offset" for p in _pages(vid))


def test_pages_filter(tmp_path, pdfs, run_stages):
    from eidos.ingest import register_document

    path = pdfs.build_many(tmp_path / "filter.pdf", 6)
    vid = register_document(path)
    res = run_stages(vid, pages=[2, 3])
    assert res["register_pages"].counts["pages"] == 2
    assert [p.page_number for p in _pages(vid)] == [2, 3]
    run_stages(vid)
    pages = _pages(vid)
    assert [p.page_number for p in pages] == [1, 2, 3, 4, 5, 6]
    assert all(p.processing_status == "triaged" for p in pages)


def test_broken_page_isolated(tmp_path, pdfs, run_stages):
    from eidos.ingest import register_document

    path = pdfs.build_broken(tmp_path / "broken.pdf")
    vid = register_document(path)
    res = run_stages(vid)
    for name in ("register_pages", "render", "triage"):
        assert res[name].ok, name
        assert res[name].failed_pages == [3], (name, res[name])
    pages = {p.page_number: p for p in _pages(vid)}
    assert set(pages) == {1, 2, 3}
    assert pages[3].processing_status == "triage_failed"
    assert pages[3].stage_status["register_pages"] == "failed"
    assert "load_error" in pages[3].triage
    assert pages[1].processing_status == pages[2].processing_status == "triaged"
    with session_scope() as s:
        failed = s.scalars(select(ProcessingJob).where(ProcessingJob.document_version_id == vid,
                                                       ProcessingJob.status == "failed")).all()
    assert {j.stage for j in failed} == {"register_pages", "render", "triage"}
    assert all(j.error_details and j.error_details.get("error") for j in failed)
