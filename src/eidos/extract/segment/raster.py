"""Raster signal for sheet segmentation: ink clusters on a ~100 dpi grayscale render (works on scans too).

    raster = render_pdf_page(pdf_page, dpi) | raster_from_png(png, page_w, page_h)
    ink = binarize(raster, threshold)                       -> uint8 mask, 255 = ink
    body, lines = split_long_lines(ink, raster, frac)       -> long straight rules (sheet border) split off
    clusters = ink_clusters(raster, body, masks, params)    -> blobs (morphological close + connected
                                                               components) grouped by recursive XY-cut
    acc = account_ink(raster, body, lines, zones)           -> every ink blob assigned to one leaf zone

All boxes in and out are PDF points, top-left origin (the page as displayed). Pure functions (numpy / cv2).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

BBox = tuple[float, float, float, float]


@dataclass
class Raster:
    gray: np.ndarray  # uint8 H x W, 0 = black
    scale: float  # pixels per point
    page_w: float
    page_h: float

    def to_px(self, b: BBox) -> tuple[int, int, int, int]:
        h, w = self.gray.shape[:2]
        s = self.scale
        return (max(0, min(w, int(b[0] * s))), max(0, min(h, int(b[1] * s))),
                max(0, min(w, int(np.ceil(b[2] * s)))), max(0, min(h, int(np.ceil(b[3] * s)))))

    def to_pt(self, x0: float, y0: float, x1: float, y1: float) -> BBox:
        s = self.scale
        return (x0 / s, y0 / s, x1 / s, y1 / s)


@dataclass
class Blob:
    bbox: BBox  # points
    ink: int  # ink pixels


@dataclass
class Cluster:
    bbox: BBox
    members: list[BBox] = field(default_factory=list)
    ink: int = 0


def _cv2():
    import cv2

    return cv2


def raster_dpi(page_w: float, page_h: float, dpi: float, max_px: int) -> float:
    return max(18.0, min(float(dpi), max_px * 72.0 / max(page_w, page_h, 1.0)))


def render_pdf_page(pdf_page, dpi: float = 100, max_px: int = 7000) -> Raster:
    """pymupdf page -> grayscale raster of the displayed page."""
    import pymupdf as fitz

    r = pdf_page.rect
    eff = raster_dpi(r.width, r.height, dpi, max_px)
    pix = pdf_page.get_pixmap(dpi=max(18, int(eff)), colorspace=fitz.csGRAY, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, : pix.width].copy()
    return Raster(arr, pix.width / r.width, r.width, r.height)


def raster_from_png(data: bytes, page_w: float, page_h: float, dpi: float = 100, max_px: int = 7000) -> Raster:
    """Rendered page image (any dpi) -> grayscale raster resampled to ~dpi."""
    cv2 = _cv2()
    img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError("page image could not be decoded")
    eff = raster_dpi(page_w, page_h, dpi, max_px)
    tw, th = max(1, round(page_w * eff / 72)), max(1, round(page_h * eff / 72))
    if (img.shape[1], img.shape[0]) != (tw, th):
        img = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
    return Raster(img, tw / page_w, page_w, page_h)


def binarize(r: Raster, threshold: int = 200) -> np.ndarray:
    return np.where(r.gray < threshold, 255, 0).astype(np.uint8)


def split_long_lines(ink: np.ndarray, frac: float = 0.9) -> tuple[np.ndarray, np.ndarray]:
    """Straight horizontal / vertical ink runs longer than `frac` of the page side (sheet border, full-length
    rules) -> (ink without them, line mask)."""
    cv2 = _cv2()
    h, w = ink.shape[:2]
    kh = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(w * frac)), 1))
    kv = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(3, int(h * frac))))
    lines = cv2.bitwise_or(cv2.morphologyEx(ink, cv2.MORPH_OPEN, kh), cv2.morphologyEx(ink, cv2.MORPH_OPEN, kv))
    if lines.any():
        lines = cv2.dilate(lines, np.ones((3, 3), np.uint8))
        lines = cv2.bitwise_and(lines, ink)
    return cv2.bitwise_and(ink, cv2.bitwise_not(lines)), lines


def mask_boxes(ink: np.ndarray, r: Raster, boxes: Sequence[BBox], pad_pt: float = 0.0) -> np.ndarray:
    out = ink.copy()
    for b in boxes:
        x0, y0, x1, y1 = r.to_px((b[0] - pad_pt, b[1] - pad_pt, b[2] + pad_pt, b[3] + pad_pt))
        out[y0:y1, x0:x1] = 0
    return out


def keep_box(ink: np.ndarray, r: Raster, box: BBox) -> np.ndarray:
    out = np.zeros_like(ink)
    x0, y0, x1, y1 = r.to_px(box)
    out[y0:y1, x0:x1] = ink[y0:y1, x0:x1]
    return out


def blobs(ink: np.ndarray, r: Raster, close_px: int = 0) -> list[Blob]:
    """Connected components (after an optional morphological close) -> blobs in points."""
    cv2 = _cv2()
    img = ink
    if close_px > 1:
        img = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (close_px, close_px)))
    n, _lab, stats, _c = cv2.connectedComponentsWithStats(img, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in stats[i])
        out.append(Blob(r.to_pt(x, y, x + w, y + h), a))
    return out


def xy_cut(boxes: Sequence[BBox], gap_x: float, gap_y: float, max_depth: int = 14) -> list[list[int]]:
    """Recursive XY-cut over boxes: split at the widest whitespace gutter (>= gap) in x or y until no gutter
    is left. Returns groups of box indices (deterministic order: top-left first)."""

    def rec(idx: list[int], depth: int) -> list[list[int]]:
        if len(idx) <= 1 or depth >= max_depth:
            return [idx]
        best = None
        for axis, min_gap in ((0, gap_x), (1, gap_y)):
            ivs = sorted((boxes[i][axis], boxes[i][axis + 2]) for i in idx)
            end = ivs[0][1]
            for s, e in ivs[1:]:
                gap = s - end
                if gap >= min_gap and (best is None or gap > best[0]):
                    best = (gap, axis, end + gap / 2)
                end = max(end, e)
        if best is None:
            return [idx]
        _, axis, pos = best
        a = [i for i in idx if boxes[i][axis + 2] <= pos]
        b = [i for i in idx if boxes[i][axis + 2] > pos]
        if not a or not b:
            return [idx]
        return rec(a, depth + 1) + rec(b, depth + 1)

    if not boxes:
        return []
    groups = rec(list(range(len(boxes))), 0)
    groups.sort(key=lambda g: (min(boxes[i][1] for i in g), min(boxes[i][0] for i in g)))
    return groups


def ink_clusters(r: Raster, body: np.ndarray, masks: Sequence[BBox], p: dict,
                 within: BBox | None = None) -> list[Cluster]:
    """Masked ink -> close (kernel ~close_kernel_frac of the page) -> blobs -> XY-cut groups (gutter_frac)."""
    ink = mask_boxes(body, r, masks, float(p.get("mask_pad_pt", 3)))
    if within is not None:
        ink = keep_box(ink, r, within)
    long_side_pt = max(r.page_w, r.page_h)
    close_px = max(2, int(float(p.get("close_kernel_frac", 0.006)) * long_side_pt * r.scale))
    bl = blobs(ink, r, close_px)
    gutter = float(p.get("gutter_frac", 0.012)) * long_side_pt
    groups = xy_cut([b.bbox for b in bl], gutter, gutter, int(p.get("max_xy_depth", 14)))
    out = []
    for g in groups:
        mem = [bl[i].bbox for i in g]
        out.append(Cluster((min(b[0] for b in mem), min(b[1] for b in mem), max(b[2] for b in mem),
                            max(b[3] for b in mem)), sorted(mem, key=lambda b: (b[1], b[0])),
                           sum(bl[i].ink for i in g)))
    return out


def line_counts(ink: np.ndarray, r: Raster, box: BBox, span: float = 0.5) -> tuple[int, int]:
    """Number of distinct horizontal / vertical ink rules spanning >= `span` of the box (grid detection)."""
    cv2 = _cv2()
    x0, y0, x1, y1 = r.to_px(box)
    sub = ink[y0:y1, x0:x1]
    if sub.size == 0:
        return 0, 0
    h, w = sub.shape
    hl = cv2.morphologyEx(sub, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(w * span)), 1)))
    vl = cv2.morphologyEx(sub, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(3, int(h * span)))))

    def runs(profile: np.ndarray) -> int:
        on = profile > 0
        return int(np.count_nonzero(on[1:] & ~on[:-1]) + (1 if on.size and on[0] else 0))

    return runs(hl.max(axis=1)), runs(vl.max(axis=0))


@dataclass
class InkAccount:
    total: int
    by_zone: dict[str, int]  # zone key -> ink pixels
    residual: int
    residual_boxes: list[BBox]
    border: int

    @property
    def ink_coverage(self) -> float:
        return round((self.total - self.residual) / self.total, 4) if self.total else 1.0

    @property
    def residual_share(self) -> float:
        return round(self.residual / self.total, 4) if self.total else 0.0


def account_ink(r: Raster, body: np.ndarray, lines: np.ndarray, zones: Sequence[tuple[str, Sequence[BBox]]],
                border_key: str | None = "border") -> InkAccount:
    """Assign every ink blob (connected component of `body`) to exactly one zone: the smallest zone whose box
    holds the blob centre. Long border rules (`lines`) count as the border zone. The rest is residual.
    `zones`: [(key, [boxes...])], a zone may consist of several boxes (e.g. boilerplate lines)."""
    cv2 = _cv2()
    _n, _lab, stats, cents = cv2.connectedComponentsWithStats(body, connectivity=8)
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.int64)
    cx = cents[1:, 0] / r.scale
    cy = cents[1:, 1] / r.scale
    owner = np.full(len(areas), -1, dtype=np.int64)
    best_area = np.full(len(areas), np.inf)
    keys = [k for k, _ in zones]
    for zi, (_k, boxes) in enumerate(zones):
        for b in boxes:
            a = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
            inside = (cx >= b[0]) & (cx <= b[2]) & (cy >= b[1]) & (cy <= b[3]) & (a < best_area)
            owner[inside] = zi
            best_area[inside] = a
    by_zone: dict[str, int] = {}
    for zi, k in enumerate(keys):
        s = int(areas[owner == zi].sum())
        if s:
            by_zone[k] = by_zone.get(k, 0) + s
    border = int(np.count_nonzero(lines))
    if border and border_key:
        by_zone[border_key] = by_zone.get(border_key, 0) + border
    res_idx = np.nonzero(owner < 0)[0]
    residual = int(areas[res_idx].sum())
    order = res_idx[np.argsort(-areas[res_idx])] if len(res_idx) else res_idx
    res_boxes = []
    for i in order:
        x, y, w, h = (int(v) for v in stats[i + 1][:4])
        res_boxes.append(r.to_pt(x, y, x + w, y + h))
    return InkAccount(int(areas.sum()) + border, by_zone, residual, res_boxes, border)
