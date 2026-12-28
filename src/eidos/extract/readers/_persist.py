"""DB persistence helpers for the drawing / VLM / graph stages (regions, objects, evidence, tables) plus
page-input loading and routing. Kept local until eidos.extract.common (extract-docling) is available."""

from __future__ import annotations

import threading
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from eidos.db.models import (
    DocumentVersion,
    ExtractedTable,
    InformationObject,
    ObjectEvidence,
    Page,
    ProcessingProfile,
    Region,
    TableCell,
    TableRow,
    TocNode,
)
from eidos.extract.readers._layout import (
    BBox,
    PageInput,
    Segments,
    norm_space,
    segments_from_drawings,
    words_from_json,
)
from eidos.extract.readers.base import Item, Zone
from eidos.geometry import norm_bbox
from eidos.ids import bbox_key, reset_session_scopes, session_scope_ids, stable_id, text_key
from eidos.registry import get_profile
from eidos.registry.rules import evaluate_first
from eidos.storage import FileStorage, keys

COORD = "pt_topleft_displayed"


# ---------------------------------------------------------------------------------------------- context
def profile_for_version(s: Session, v: DocumentVersion) -> dict:
    if v is not None and v.processing_profile_id:
        p = s.get(ProcessingProfile, v.processing_profile_id)
        if p is not None and p.active:
            return {"id": str(p.id), "key": p.profile_key, "version": p.version, **(p.settings or {})}
    return get_profile("generic", s)


def route_data(page: Page, toc: TocNode | None) -> dict:
    tri = page.triage or {}
    return {"page_family": page.page_family, "doc_kind": toc.doc_kind if toc else None,
            "discipline": toc.discipline if toc else None, "text_layer": page.text_layer,
            "is_scanned": page.is_scanned, "width_pt": page.width, "height_pt": page.height,
            "size_class": tri.get("size_class")}


def route_page(page: Page, toc: TocNode | None, routing_rules: list[dict]) -> dict:
    """Evaluate the `extract_routing` ruleset -> {reader, _rule}."""
    return evaluate_first(routing_rules, route_data(page, toc)) or {"reader": None, "_rule": None}


def toc_nodes_by_id(s: Session, version_id) -> dict:
    return {t.id: t for t in s.scalars(select(TocNode).where(TocNode.document_version_id == version_id))}


def page_context(page: Page, toc: TocNode | None, reader: str | None) -> dict:
    return {"doc_kind": toc.doc_kind if toc else None, "doc_number": toc.doc_number if toc else None,
            "toc_title": toc.title if toc else None, "discipline": toc.discipline if toc else None,
            "page_family": page.page_family, "reader": reader}


def boilerplate_lines(page: Page) -> list[str]:
    tri = page.triage or {}
    bp = tri.get("boilerplate_lines") or tri.get("boilerplate") or []
    out = []
    for b in bp:
        if isinstance(b, str):
            out.append(b)
        elif isinstance(b, dict) and b.get("text"):
            out.append(b["text"])
    return out


class PdfCache:
    """One pymupdf Document per thread (pymupdf documents are not thread-safe)."""

    def __init__(self, path: Path | None):
        self.path = path
        self._local = threading.local()

    def doc(self):
        if self.path is None or not self.path.exists():
            return None
        d = getattr(self._local, "doc", None)
        if d is None:
            import pymupdf as fitz

            d = fitz.open(str(self.path))
            self._local.doc = d
        return d


def source_path(storage: FileStorage, v: DocumentVersion) -> Path | None:
    for uri in (keys(v.id)["source"], v.source_uri):
        if not uri:
            continue
        try:
            p = storage.local_path(uri)
        except ValueError:
            p = Path(uri.removeprefix("file://"))
        if p.exists():
            return p
    return None


def vector_inputs(pg, opts: dict, seg: dict | None = None) -> tuple[Segments, dict]:
    """pymupdf page -> (axis-aligned segments, {"rects", "circles"}) from one get_drawings() call."""
    from eidos.extract.segment.signals import vector_shapes

    if not opts.get("enabled", True):
        return Segments(), {"rects": [], "circles": []}
    try:
        paths = pg.get_drawings()
    except Exception:  # noqa: BLE001 - vector layer is optional evidence
        return Segments(), {"rects": [], "circles": []}
    mat = pg.rotation_matrix if pg.rotation else None
    seg = seg or {}
    shapes = vector_shapes(paths, mat, circle_max_pt=float(seg.get("circle_max_pt", 40)),
                           max_paths=int(seg.get("max_vector_paths", 60000)))
    return segments_from_drawings(paths, mat, min_len=opts.get("min_len_pt", 4),
                                  max_segments=int(opts.get("max_segments", 40000))), shapes


def load_segments(pdf: PdfCache | None, page: Page, opts: dict) -> Segments:
    d = pdf.doc() if pdf else None
    if d is None or page.pdf_page_index >= len(d):
        return Segments()
    return vector_inputs(d[page.pdf_page_index], opts)[0]


def load_raster(storage: FileStorage, pdf: PdfCache | None, page: Page, seg: dict):
    """Page raster for the ink signal / accounting: the source PDF page, else the rendered page image."""
    from eidos.extract.segment.raster import raster_from_png, render_pdf_page

    dpi, max_px = float(seg.get("raster_dpi", 100)), int(seg.get("max_raster_px", 7000))
    d = pdf.doc() if pdf else None
    if d is not None and page.pdf_page_index < len(d):
        return render_pdf_page(d[page.pdf_page_index], dpi, max_px)
    if page.image_uri and storage.exists(page.image_uri):
        return raster_from_png(storage.get_bytes(page.image_uri), page.width, page.height, dpi, max_px)
    return None


def load_page_input(storage: FileStorage, version_id, page: Page, toc: TocNode | None, reader: str | None,
                    pdf: PdfCache | None, vec_opts: dict, seg: dict | None = None,
                    raster: bool = False) -> PageInput | None:
    key = keys(version_id)["page_words"].format(page=page.page_number)
    if not storage.exists(key):
        return None
    data = storage.get_json(key)
    words = words_from_json(data)
    pw, ph = float(data.get("page_w") or page.width), float(data.get("page_h") or page.height)
    d = pdf.doc() if pdf else None
    segments, shapes = Segments(), {"rects": [], "circles": []}
    if d is not None and page.pdf_page_index < len(d):
        segments, shapes = vector_inputs(d[page.pdf_page_index], vec_opts, seg)
    pi = PageInput(page.page_number, pw, ph, words, data.get("lines") or [], segments,
                   page_context(page, toc, reader), boilerplate_lines(page),
                   rects=shapes["rects"], circles=shapes["circles"])
    if raster:
        pi.raster = load_raster(storage, pdf, page, seg or {})
    return pi


# ---------------------------------------------------------------------------------------------- writes
def bbox_source(b: BBox | None, page_w: float, page_h: float, coord: str = COORD) -> dict:
    if not b:
        return {}
    return {"x0": round(b[0], 2), "y0": round(b[1], 2), "x1": round(b[2], 2), "y1": round(b[3], 2),
            "coord_system": coord, "page_w": page_w, "page_h": page_h}


def nb(b: BBox | None, page_w: float, page_h: float) -> dict | None:
    return norm_bbox(*b, page_w, page_h) if b else None


def delete_stage_outputs(s: Session, page_id, stage: str) -> None:
    """Idempotency: remove objects (cascades evidence/tables/links), regions, graph edges and open review items
    a stage wrote for a page; reset the page's id scope so the re-run reproduces the same ids."""
    from eidos.graph import clear_edges, clear_review_items

    vid = s.scalar(select(Page.document_version_id).where(Page.id == page_id))
    if vid is not None:
        clear_edges(s, version_id=vid, stage=stage, page_ids=[page_id])
        clear_review_items(s, version_id=vid, stage=stage, page_ids=[page_id])
    reset_session_scopes(s, [page_id], stage)
    s.execute(delete(InformationObject).where(InformationObject.page_id == page_id,
                                              InformationObject.metadata_["stage"].astext == stage)
              .execution_options(synchronize_session=False))
    s.execute(delete(Region).where(Region.page_id == page_id, Region.metadata_["stage"].astext == stage)
              .execution_options(synchronize_session=False))


def add_region(s: Session, page: Page, zone: Zone, *, stage: str, page_w: float, page_h: float, run_id=None,
               parent_id=None, crop_uri: str | None = None, route: str | None = None, order: int | None = None) -> Region:
    scope = session_scope_ids(s, (str(page.id), stage))
    rid = scope.alloc("region", page.id, stage, zone.key) if zone.key else scope.alloc(
        "region", page.id, stage, zone.kind, zone.subtype, bbox_key(zone.bbox), zone.label, parent_id)
    r = Region(id=rid, page_id=page.id, document_version_id=page.document_version_id, toc_node_id=page.toc_node_id,
               parent_region_id=parent_id, region_type=zone.kind, region_subtype=zone.subtype, label=zone.label,
               bbox_source=bbox_source(zone.bbox, page_w, page_h), bbox_normalized=nb(zone.bbox, page_w, page_h),
               coordinate_system="norm_tl", reading_order=order, crop_uri=crop_uri, detector=zone.detector,
               route=route, confidence=zone.confidence, is_boilerplate=zone.boilerplate,
               extraction_run_id=run_id, metadata_={**zone.meta, "stage": stage, "zone_key": zone.key})
    s.add(r)
    return r


def add_object(s: Session, page: Page, item: Item, *, stage: str, page_w: float, page_h: float, method: str,
               run_id=None, region_id=None, parent_id=None, discipline: str | None = None,
               crop_uri: str | None = None, evidence_type: str | None = None,
               bbox_norm_override: dict | None = None) -> InformationObject:
    text = item.text
    bn = bbox_norm_override or nb(item.bbox, page_w, page_h)
    oid = session_scope_ids(s, (str(page.id), stage)).alloc(
        "object", page.id, stage, item.object_type, item.subtype, bbox_key(item.bbox), text_key(text or item.title),
        parent_id)
    o = InformationObject(
        id=oid, document_id=page.document_id, document_version_id=page.document_version_id,
        page_id=page.id, region_id=region_id, toc_node_id=page.toc_node_id, parent_object_id=parent_id,
        object_type=item.object_type, object_subtype=item.subtype, discipline=discipline, title=item.title,
        content_text=text, normalized_text=norm_space(text or "").lower() or None,
        structured_content=item.structured, bbox_source=bbox_source(item.bbox, page_w, page_h),
        bbox_normalized=bn, extraction_method=method, extraction_run_id=run_id,
        confidence=item.confidence, evidence_completeness="complete" if (item.evidence and bn) else "partial",
        metadata_={**{k: v for k, v in item.meta.items() if k != "boxes"}, "stage": stage,
                   **({"boilerplate": True} if item.boilerplate else {})},
        observed_type=item.meta.get("observed_type") or item.object_type, normalized_type=item.object_type,
        status=item.meta.get("status") or "observed")
    s.add(o)
    s.flush()  # no ORM relationships: flush so dependent rows (evidence, tables, children) insert after it
    for k, (b, txt) in enumerate(item.evidence):
        s.add(ObjectEvidence(
            id=stable_id("evidence", o.id, k, bbox_key(b), text_key(txt)), information_object_id=o.id, document_id=page.document_id, document_version_id=page.document_version_id,
            page_id=page.id, region_id=region_id,
            evidence_type=evidence_type or ("text_span" if txt else "bbox"),
            bbox_source=bbox_source(b, page_w, page_h), bbox_normalized=nb(b, page_w, page_h),
            source_text=txt or None, source_crop_uri=crop_uri, source_asset_uri=page.image_uri,
            extraction_method=method, confidence=item.confidence, metadata_={"stage": stage}))
    return o


def add_table(s: Session, obj: InformationObject, page: Page, table: dict, *, region_id, page_w: float,
              page_h: float) -> ExtractedTable:
    cols = table.get("columns") or []
    rows = table.get("rows") or []
    t = ExtractedTable(id=stable_id("table", obj.id), information_object_id=obj.id, page_id=page.id, region_id=region_id,
                       title=table.get("title"), n_rows=len(rows),
                       n_cols=max([len(cols)] + [len(r.get("cells", [])) for r in rows]),
                       header_structure={"columns": cols}, metadata_={"stage": obj.metadata_.get("stage")})
    s.add(t)
    s.flush()
    trs = []
    for i, r in enumerate(rows):
        cells = r.get("cells", [])
        row_data = {(cols[j] if j < len(cols) else f"col_{j}"): c.get("text") for j, c in enumerate(cells)}
        tr = TableRow(id=stable_id("row", t.id, i), table_id=t.id, row_index=i, row_type=r.get("type", "body"), row_data=row_data,
                      source_bbox=bbox_source(r.get("bbox"), page_w, page_h) or None,
                      normalized_bbox=nb(r.get("bbox"), page_w, page_h))
        s.add(tr)
        trs.append((tr, i, r, cells))
    s.flush()
    for tr, i, r, cells in trs:
        for j, c in enumerate(cells):
            s.add(TableCell(id=stable_id("cell", t.id, i, j), table_row_id=tr.id, table_id=t.id, row_index=i, column_index=j,
                            header_path=[cols[j]] if j < len(cols) else [],
                            value_raw=c.get("text"), value_normalized=norm_space(c.get("text") or "") or None,
                            cell_type="header" if r.get("type") == "header" else ("data" if c.get("text") else "empty"),
                            bbox_source=bbox_source(c.get("bbox"), page_w, page_h) or None,
                            bbox_normalized=nb(c.get("bbox"), page_w, page_h)))
    return t
