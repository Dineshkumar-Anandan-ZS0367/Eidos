"""Pages: list (thumbnails), detail (TOC path + regions), PNG image and bbox crop.

Images mirror ui/uikit/cache.py: the rendered page (pages.image_uri, or the thumbnail for small requests) from
storage, else an on-demand render of the source PDF page, downscaled with Pillow; crops use the normalised
top-left bbox plus a small padding (eidos.ui_data.overlay.crop_norm)."""

from __future__ import annotations

import io
from collections import OrderedDict
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, HTTPException, Query, Response
from PIL import Image

from eidos.api.common import image_url, uid
from eidos.ui_data import overlay as ov
from eidos.ui_data.read import _one, _rows, _scalar

router = APIRouter(prefix="/api", tags=["pages"])
CACHE_HEADERS = {"Cache-Control": "private, max-age=300"}
THUMB_SIDE = 360  # profile render.thumb_px default: requests up to this size use the thumbnail
_IMG_CACHE: OrderedDict[tuple, Image.Image] = OrderedDict()
_IMG_LOCK = Lock()
_IMG_MAX = 16


def _cached(key: tuple, load) -> Image.Image | None:
    with _IMG_LOCK:
        if key in _IMG_CACHE:
            _IMG_CACHE.move_to_end(key)
            return _IMG_CACHE[key]
    im = load()
    if im is not None:
        with _IMG_LOCK:
            _IMG_CACHE[key] = im
            while len(_IMG_CACHE) > _IMG_MAX:
                _IMG_CACHE.popitem(last=False)
    return im


def _uri_key(uri: str | None) -> tuple:
    """Cache key: uri + file mtime, so a re-render is picked up at once."""
    from eidos.storage import get_storage

    try:
        return ("uri", uri, get_storage().local_path(uri).stat().st_mtime_ns)
    except Exception:  # noqa: BLE001
        return ("uri", uri, None)


def _load_uri(uri: str | None) -> Image.Image | None:
    if not uri:
        return None
    from eidos.storage import get_storage

    try:
        data = get_storage().get_bytes(uri)
    except Exception:  # noqa: BLE001 - missing file -> fallback
        try:
            data = Path(uri).read_bytes()
        except OSError:
            return None
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
        return im.convert("RGB")
    except Exception:  # noqa: BLE001
        return None


def _render_pdf(source_uri: str | None, index: int, dpi: int = 110) -> Image.Image | None:
    if not source_uri:
        return None
    try:
        import pymupdf

        from eidos.storage import get_storage

        path = get_storage().local_path(source_uri) if source_uri.startswith("file://") else Path(source_uri)
        with pymupdf.open(str(path)) as doc:
            pix = doc[int(index)].get_pixmap(dpi=dpi)
            return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    except Exception:  # noqa: BLE001
        return None


REGION_MAX_DPI = 400  # vector drawings: a region is re-rendered from the PDF up to this resolution


def render_region(p: dict, bbox: dict, *, pad: float = 0.0, max_side: int = 2048) -> Image.Image | None:
    """A page region (normalized bbox, displayed orientation) rendered from the source PDF at the resolution that
    gives ~max_side px on its longer side, so small print in a schedule or note of a large sheet stays legible.
    The clip is in displayed-page coordinates (pymupdf applies the page rotation). None without the PDF."""
    src = p.get("source_uri")
    if not src:
        return None
    idx = p["pdf_page_index"] if p.get("pdf_page_index") is not None else p["page_number"] - 1
    b = {"x0": max(0.0, float(bbox["x0"]) - pad), "y0": max(0.0, float(bbox["y0"]) - pad),
         "x1": min(1.0, float(bbox["x1"]) + pad), "y1": min(1.0, float(bbox["y1"]) + pad)}
    if b["x1"] <= b["x0"] or b["y1"] <= b["y0"]:
        return None
    try:
        import pymupdf

        from eidos.storage import get_storage

        path = get_storage().local_path(src) if src.startswith("file://") else Path(src)
        with pymupdf.open(str(path)) as doc:
            if not 0 <= int(idx) < len(doc):
                return None
            pg = doc[int(idx)]
            r = pg.rect
            clip = pymupdf.Rect(r.x0 + b["x0"] * r.width, r.y0 + b["y0"] * r.height,
                                r.x0 + b["x1"] * r.width, r.y0 + b["y1"] * r.height)
            dpi = max(18, min(REGION_MAX_DPI, int(max_side * 72 / max(clip.width, clip.height, 1.0))))
            pix = pg.get_pixmap(clip=clip, dpi=dpi)
            return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    except Exception:  # noqa: BLE001 - missing / unreadable PDF -> the stored page image
        return None


def region_image(p: dict, bbox: dict, *, pad: float = 0.01, max_side: int = 700) -> Image.Image | None:
    """Crop of a page region: from the stored page image when that has enough pixels for max_side, else
    re-rendered from the source PDF (sharp), else the (smaller) stored-image crop."""
    base = page_image(p, 100_000)
    if base is not None:
        W, H = base.size
        need = max((float(bbox["x1"]) - float(bbox["x0"]) + 2 * pad) * W,
                   (float(bbox["y1"]) - float(bbox["y0"]) + 2 * pad) * H)
        if need >= max_side:
            return ov.downscale(ov.crop_norm(base, {k: float(bbox[k]) for k in ("x0", "y0", "x1", "y1")}, pad),
                                max_side)
    im = render_region(p, bbox, pad=pad, max_side=max_side)
    if im is not None:
        return ov.downscale(im, max_side)
    if base is None:
        return None
    return ov.downscale(ov.crop_norm(base, {k: float(bbox[k]) for k in ("x0", "y0", "x1", "y1")}, pad), max_side)


def _page_row(page_id: str) -> dict:
    p = _one("""SELECT p.id AS page_id, p.document_version_id AS version_id, p.page_number, p.pdf_page_index,
                       p.printed_label, p.width, p.height, p.page_family AS family, p.image_uri, p.thumb_uri,
                       p.toc_node_id, v.source_uri
                FROM pages p JOIN document_versions v ON v.id = p.document_version_id WHERE p.id = :page_id""",
             page_id=uid(page_id, "page id"))
    if not p:
        raise HTTPException(404, "page not found")
    return p


def page_image(p: dict, max_side: int) -> Image.Image | None:
    if max_side <= THUMB_SIDE and p.get("thumb_uri"):
        im = _cached(_uri_key(p["thumb_uri"]), lambda: _load_uri(p["thumb_uri"]))
        if im is not None:
            return im
    im = _cached(_uri_key(p.get("image_uri")), lambda: _load_uri(p.get("image_uri")))
    if im is None:
        idx = p["pdf_page_index"] if p.get("pdf_page_index") is not None else p["page_number"] - 1
        im = _cached(("pdf", p.get("source_uri"), idx), lambda: _render_pdf(p.get("source_uri"), idx))
    return im


def _png(im: Image.Image) -> Response:
    return Response(ov.to_png(im), media_type="image/png", headers=CACHE_HEADERS)


# ---------------------------------------------------------------------------------------------- endpoints
@router.get("/documents/{vid}/pages")
def list_pages(vid: str, offset: int = Query(0, ge=0), limit: int = Query(60, ge=1, le=500)) -> list[dict]:
    vid = uid(vid, "version id")
    if not _scalar("SELECT 1 FROM document_versions WHERE id = :version_id", version_id=vid):
        raise HTTPException(404, "document not found")
    rows = _rows("""SELECT p.id AS page_id, p.page_number, p.printed_label, p.page_family AS family,
                           trim(coalesce(t.doc_number, '') || ' ' || coalesce(t.title, '')) AS toc_title
                    FROM pages p LEFT JOIN toc_nodes t ON t.id = p.toc_node_id
                    WHERE p.document_version_id = :version_id ORDER BY p.page_number OFFSET :off LIMIT :lim""",
                 version_id=vid, off=offset, lim=limit)
    return [{**r, "toc_title": r["toc_title"] or None, "thumb_url": image_url(r["page_id"], THUMB_SIDE)}
            for r in rows]


@router.get("/pages/{page_id}")
def page_detail(page_id: str) -> dict:
    p = _page_row(page_id)
    path = []
    if p.get("toc_node_id"):
        path = _rows("""WITH RECURSIVE a AS (
                          SELECT id, parent_id, title, doc_number, 0 AS lvl FROM toc_nodes WHERE id = :node_id
                          UNION ALL
                          SELECT t.id, t.parent_id, t.title, t.doc_number, a.lvl + 1
                          FROM toc_nodes t JOIN a ON t.id = a.parent_id WHERE a.lvl < 30)
                        SELECT id, title, doc_number FROM a ORDER BY lvl DESC""", node_id=p["toc_node_id"])
    regions = [{"id": r["region_id"], "region_type": r["region_type"], "region_subtype": r["region_subtype"],
                "label": r["label"], "bbox": r["bbox_normalized"], "parent_id": r["parent_region_id"]}
               for r in _rows("""SELECT id AS region_id, parent_region_id, region_type, region_subtype, label,
                                        bbox_normalized FROM regions WHERE page_id = :page_id
                                 ORDER BY reading_order NULLS LAST, region_type""", page_id=p["page_id"])]
    return {"page_id": p["page_id"], "version_id": p["version_id"], "page_number": p["page_number"],
            "printed_label": p["printed_label"], "width": p["width"], "height": p["height"], "family": p["family"],
            "toc_path": path, "regions": regions, "image_url": image_url(p["page_id"])}


@router.get("/pages/{page_id}/image")
def page_png(page_id: str, max_side: int = Query(1600, ge=32, le=6000)) -> Response:
    p = _page_row(page_id)
    im = page_image(p, max_side)
    if im is None:
        ph = ov.placeholder(p.get("width") or 595, p.get("height") or 842, long_side=min(max_side, 1000))
        return Response(ov.to_png(ph), media_type="image/png", headers={"Cache-Control": "no-store",
                                                                        "X-Eidos-Placeholder": "1"})
    return _png(ov.downscale(im, max_side))


@router.get("/pages/{page_id}/crop")
def page_crop(page_id: str, x0: float = Query(..., ge=0, le=1), y0: float = Query(..., ge=0, le=1),
              x1: float = Query(..., ge=0, le=1), y1: float = Query(..., ge=0, le=1),
              max_side: int = Query(700, ge=16, le=4000), pad: float = Query(0.01, ge=0, le=0.25)) -> Response:
    if x1 <= x0 or y1 <= y0:
        raise HTTPException(422, "bbox must have x1 > x0 and y1 > y0")
    p = _page_row(page_id)
    im = region_image(p, {"x0": x0, "y0": y0, "x1": x1, "y1": y1}, pad=pad, max_side=max_side)
    if im is None:
        raise HTTPException(404, "page image not available yet")
    return _png(im)
