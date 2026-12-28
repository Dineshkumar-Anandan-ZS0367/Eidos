"""Candidate panel signals for sheet segmentation (pure functions; boxes in PDF points, top-left origin).

    shapes = vector_shapes(page.get_drawings(), matrix)   -> {"rects": [...], "circles": [...]}
    frames = vector_frames(shapes["rects"], page, claimed, p) -> closed rectangles minus border / zone frames
    clusters -> raster.ink_clusters(...)                   (ink signal, see raster.py)
    label_box(label, labels, area, p)                      -> heuristic box of a label without a panel
    docling / vlm boxes are passed in as candidates directly; parse_vlm_layout() reads the
    `sheet_panel_layout` prompt answer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from eidos.extract.readers._layout import BBox, area, contains, x_overlap


@dataclass
class Candidate:
    bbox: BBox
    signals: dict[str, float] = field(default_factory=dict)  # signal -> strength (0..1)
    members: list[BBox] = field(default_factory=list)  # ink blobs (raster) inside the panel
    framed: bool = False
    label_text: str | None = None  # label proposed by the signal itself (VLM / Docling caption)
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------------------------- geometry
def iou(a: BBox, b: BBox) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = area(a) + area(b) - inter
    return inter / u if u > 0 else 0.0


def inter_area(a: BBox, b: BBox) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def overlap_frac(inner: BBox, outer: BBox) -> float:
    """Share of `inner` that lies inside `outer`."""
    a = area(inner)
    return inter_area(inner, outer) / a if a > 0 else 0.0


# ---------------------------------------------------------------------------------------------- vectors
def vector_shapes(paths: list[dict], matrix=None, *, circle_max_pt: float = 40.0, axis_tol: float = 0.8,
                  max_paths: int = 60000) -> dict[str, list[BBox]]:
    """pymupdf get_drawings() -> stroked closed rectangles (re / qu items and closed 4-line polylines) and
    small closed curved paths (callout bubbles)."""
    rects: list[BBox] = []
    circles: list[BBox] = []

    def tr(r):
        if matrix is not None:
            r = r * matrix
        return (min(r.x0, r.x1), min(r.y0, r.y1), max(r.x0, r.x1), max(r.y0, r.y1))

    for p in paths[:max_paths]:
        items = p.get("items") or []
        if not items or p.get("type") == "f":  # fill-only shapes (hatches, solid symbols) are not frames
            continue
        ops = {it[0] for it in items}
        if "re" in ops or "qu" in ops:
            for it in items:
                if it[0] == "re":
                    rects.append(tr(it[1]))
                elif it[0] == "qu":
                    q = it[1]
                    if abs(q.ul.y - q.ur.y) <= axis_tol and abs(q.ul.x - q.ll.x) <= axis_tol:
                        rects.append(tr(q.rect))
            continue
        r = p.get("rect")
        if r is None:
            continue
        if ops == {"l"} and 4 <= len(items) <= 8:
            per = 2 * ((r.x1 - r.x0) + (r.y1 - r.y0))
            length, axis = 0.0, True
            for it in items:
                a, b = it[1], it[2]
                dx, dy = abs(b.x - a.x), abs(b.y - a.y)
                axis &= dx <= axis_tol or dy <= axis_tol
                length += dx + dy
            if axis and per > 0 and abs(length - per) <= 0.05 * per:
                rects.append(tr(r))
            continue
        if "c" in ops:
            b = tr(r)
            w, h = b[2] - b[0], b[3] - b[1]
            if 0 < w <= circle_max_pt and 0 < h <= circle_max_pt and 0.7 <= w / h <= 1.4:
                circles.append(b)
    return {"rects": rects, "circles": circles}


def vector_frames(rects: Sequence[BBox], page_w: float, page_h: float, claimed: Sequence, p: dict
                  ) -> tuple[list[Candidate], list[BBox], dict[str, BBox]]:
    """Closed rectangles -> frame candidates. Returns (candidates, border boxes, {zone key: frame box} for
    frames that enclose a claimed zone (title block grid, revision table ...)).
    `claimed`: zones with .key / .bbox."""
    page_area = page_w * page_h
    min_area = float(p.get("min_panel_area_frac", 0.002)) * page_area
    min_side = float(p.get("min_panel_side_frac", 0.02)) * min(page_w, page_h)
    bf = float(p.get("border_frac", 0.93))
    share = float(p.get("zone_frame_share", 0.3))
    borders: list[BBox] = []
    zone_frames: dict[str, BBox] = {}
    out: list[Candidate] = []
    seen: list[BBox] = []
    for r in sorted(set(rects), key=lambda b: (-area(b), b)):
        w, h = r[2] - r[0], r[3] - r[1]
        if w >= bf * page_w and h >= bf * page_h:
            borders.append(r)
            continue
        if area(r) < min_area or w < min_side or h < min_side:
            continue
        if any(iou(r, s) > 0.95 for s in seen):  # double-stroked frame
            continue
        seen.append(r)
        owner = None
        for z in claimed:
            if contains(z.bbox, r, tol=2.0):
                owner = z
                break
            if contains(r, z.bbox, tol=2.0) and area(z.bbox) >= share * area(r):
                owner = z
                zone_frames.setdefault(z.key, r)
                break
        if owner is not None:
            continue
        out.append(Candidate(r, {"frame": 1.0}, framed=True))
    return out, borders, zone_frames


# ---------------------------------------------------------------------------------------------- labels
def label_box(lab, labels: Sequence, area_box: BBox, p: dict) -> BBox:
    """Heuristic panel of a label nobody else claimed: from the label up (or down) to the next label in the
    same column, sideways half-way to the neighbouring labels of the same band."""
    b = lab.bbox
    others = [o for o in labels if o is not lab]
    band = float(p.get("band_lines", 6)) * lab.h
    same_band = [o for o in others if abs(o.cy - lab.cy) <= band]
    left = max([(o.cx + lab.cx) / 2 for o in same_band if o.cx < lab.cx] + [area_box[0]])
    right = min([(o.cx + lab.cx) / 2 for o in same_band if o.cx > lab.cx] + [area_box[2]])
    if lab.position == "above":
        below = [o.bbox[1] for o in others if o.bbox[1] >= b[3] and x_overlap(o.bbox, b) > 0]
        return (left, b[1], right, min(below + [area_box[3]]))
    above = [o.bbox[3] for o in others if o.bbox[3] <= b[1] and x_overlap(o.bbox, b) > 0]
    fb = lab.full_bbox
    return (left, max(above + [area_box[1]]), right, max(b[3], fb[3]))


# ---------------------------------------------------------------------------------------------- vlm layout
def parse_vlm_layout(data: dict | None, page_w: float, page_h: float, scale: float = 1000.0) -> list[Candidate]:
    """{"panels": [{"bbox": [x0,y0,x1,y1] in 0..scale of the page, "label": str|null}]} -> candidates."""
    out: list[Candidate] = []
    for i, pnl in enumerate((data or {}).get("panels") or []):
        b = pnl.get("bbox") if isinstance(pnl, dict) else None
        if not isinstance(b, (list, tuple)) or len(b) != 4:
            continue
        try:
            x0, y0, x1, y1 = (max(0.0, min(1.0, float(v) / scale)) for v in b)
        except (TypeError, ValueError):
            continue
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            continue
        lab = pnl.get("label")
        out.append(Candidate((x0 * page_w, y0 * page_h, x1 * page_w, y1 * page_h), {"vlm": 1.0},
                             label_text=str(lab).strip() if lab else None, meta={"vlm_index": i}))
    return out


def needs_vlm_layout(n_frames: int, n_ink: int, panel_ink_coverage: float, p: dict) -> bool:
    """Run the optional VLM layout pass when the deterministic signals disagree or cover too little ink."""
    cfg = p.get("vlm_layout") or {}
    if not cfg.get("enabled"):
        return False
    if panel_ink_coverage < float(cfg.get("min_ink_coverage", 0.85)):
        return True
    if n_frames and n_ink:
        return abs(n_frames - n_ink) / max(n_frames, n_ink) > float(cfg.get("disagreement", 0.5))
    return False
