"""Bounding-box overlays on page images (PIL). Boxes use the canonical bbox_normalized (top-left, 0..1)."""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont

from eidos.geometry import to_pixels, valid

# Saturated colours that read well on white engineering sheets (and are distinguishable from each other).
PALETTE: list[tuple[int, int, int]] = [
    (0, 114, 178), (213, 94, 0), (0, 158, 115), (204, 121, 167), (86, 70, 200), (230, 159, 0),
    (0, 150, 170), (180, 40, 60), (110, 140, 20), (140, 80, 30), (60, 60, 60), (200, 60, 200),
]
SELECTED = (255, 196, 0)


def color_for(key: str | None) -> tuple[int, int, int]:
    """Stable colour per type key (same type -> same colour on every page)."""
    h = int(hashlib.md5((key or "").encode()).hexdigest()[:8], 16)
    return PALETTE[h % len(PALETTE)]


def hex_color(rgb: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


STYLE_COLORS = {"sheet": (90, 100, 115), "residual": (220, 40, 40), "highlight": SELECTED}
ARROW_OK, ARROW_UNCERTAIN = (0, 140, 200), (230, 120, 0)


@dataclass
class Box:
    id: str
    bbox: dict
    kind: str  # type key used for colour + filter
    label: str | None = None
    dashed: bool = False
    style: str | None = None  # None | sheet | view | detail | residual | highlight  (view-tree overlay)


@dataclass
class Arrow:
    """src -> tgt (normalized bboxes). Off-page targets: tgt=None and the arrow points at the right page edge
    with `label` naming the target sheet."""
    src: dict
    tgt: dict | None
    label: str | None = None
    uncertain: bool = False


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def _dashed_rect(d: ImageDraw.ImageDraw, xy, fill, width: int, dash: int) -> None:
    x0, y0, x1, y1 = xy
    for a, b, horiz, fixed in ((x0, x1, True, y0), (x0, x1, True, y1), (y0, y1, False, x0), (y0, y1, False, x1)):
        p = a
        while p < b:
            q = min(p + dash, b)
            d.line([(p, fixed), (q, fixed)] if horiz else [(fixed, p), (fixed, q)], fill=fill, width=width)
            p += dash * 2


def _hatch(d: ImageDraw.ImageDraw, xy, fill, width: int, step: int) -> None:
    x0, y0, x1, y1 = xy
    for k in range(int(x0 - (y1 - y0)), int(x1), max(4, step)):
        a = (max(k, x0), y0 + (max(k, x0) - k))
        b = (min(k + (y1 - y0), x1), y0 + (min(k + (y1 - y0), x1) - k))
        if a[0] < b[0]:
            d.line([a, b], fill=fill, width=width)


def _center(b: dict, W: int, H: int) -> tuple[float, float]:
    x0, y0, x1, y1 = to_pixels(b, W, H)
    return (x0 + x1) / 2, (y0 + y1) / 2


def _edge_point(b: dict, toward: tuple[float, float], W: int, H: int) -> tuple[float, float]:
    """Point where the segment from the box centre to `toward` leaves the box."""
    x0, y0, x1, y1 = to_pixels(b, W, H)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    if dx == 0 and dy == 0:
        return cx, cy
    tx = (x1 - cx) / abs(dx) if dx else float("inf")
    ty = (y1 - cy) / abs(dy) if dy else float("inf")
    t = min(tx, ty, 1.0)
    return cx + dx * t, cy + dy * t


def _draw_arrow(d: ImageDraw.ImageDraw, a, b, rgb, lw: int, dashed: bool) -> None:
    import math

    if dashed:
        n = max(1, int(math.dist(a, b) // (lw * 6)))
        for i in range(0, n, 2):
            p = (a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n)
            q = (a[0] + (b[0] - a[0]) * min(n, i + 1) / n, a[1] + (b[1] - a[1]) * min(n, i + 1) / n)
            d.line([p, q], fill=(*rgb, 240), width=lw)
    else:
        d.line([a, b], fill=(*rgb, 240), width=lw)
    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    size = lw * 5
    pts = [b, (b[0] - size * math.cos(ang - 0.4), b[1] - size * math.sin(ang - 0.4)),
           (b[0] - size * math.cos(ang + 0.4), b[1] - size * math.sin(ang + 0.4))]
    d.polygon(pts, fill=(*rgb, 250))


def render_overlay(img: Image.Image, boxes: list[Box], selected_id: str | None = None,
                   show_labels: bool = True, fill_alpha: int = 28, arrows: list[Arrow] | None = None) -> Image.Image:
    """Draw boxes on a copy of the page image. Selected box: thick highlight + translucent fill, drawn last.
    View-tree styles: sheet = thick slate frame, view = solid frame + light fill, detail = dashed frame,
    residual = red hatching, highlight = selection colour. Arrows (callout -> view) are drawn on top."""
    base = img.convert("RGBA")
    W, H = base.size
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    lw = max(2, round(max(W, H) / 900))
    font = _font(max(11, round(max(W, H) / 110)))
    ordered = sorted(boxes, key=lambda b: b.id == selected_id)
    for b in ordered:
        if not valid(b.bbox):
            continue
        x0, y0, x1, y1 = to_pixels(b.bbox, W, H)
        sel = b.id == selected_id or b.style == "highlight"
        rgb = SELECTED if sel else STYLE_COLORS.get(b.style or "", color_for(b.kind))
        if b.style == "residual" and not sel:
            d.rectangle([x0, y0, x1, y1], fill=(*rgb, 40))
            _hatch(d, (x0, y0, x1, y1), (*rgb, 150), max(1, lw // 2), lw * 5)
            _dashed_rect(d, (x0, y0, x1, y1), (*rgb, 255), lw, lw * 3)
        elif b.style == "sheet" and not sel:
            d.rectangle([x0, y0, x1, y1], outline=(*rgb, 255), width=lw * 3)
        elif b.style == "detail" and not sel:
            d.rectangle([x0, y0, x1, y1], fill=(*rgb, 18))
            _dashed_rect(d, (x0, y0, x1, y1), (*rgb, 255), lw * 2, lw * 3)
        elif b.style == "view" and not sel:
            d.rectangle([x0, y0, x1, y1], fill=(*rgb, 22), outline=(*rgb, 255), width=lw * 2)
        else:
            d.rectangle([x0, y0, x1, y1], fill=(*rgb, 70 if sel else fill_alpha))
            if b.dashed and not sel:
                _dashed_rect(d, (x0, y0, x1, y1), (*rgb, 230), lw, lw * 4)
            else:
                d.rectangle([x0, y0, x1, y1], outline=(*rgb, 255), width=lw * (3 if sel else 1))
        if show_labels and (b.label or b.kind):
            txt = (b.label or b.kind)[:60]
            tb = d.textbbox((0, 0), txt, font=font)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            ty = y0 - th - 2 * lw if y0 - th - 2 * lw > 0 else y0
            d.rectangle([x0, ty, x0 + tw + 2 * lw, ty + th + 2 * lw], fill=(*rgb, 220))
            d.text((x0 + lw, ty + lw - tb[1]), txt, fill=(255, 255, 255, 255), font=font)
    for a in arrows or []:
        if not valid(a.src) or (a.tgt is not None and not valid(a.tgt)):
            continue
        rgb = ARROW_UNCERTAIN if a.uncertain else ARROW_OK
        sc = _center(a.src, W, H)
        if a.tgt is None:  # off-page target: point at the right page edge
            end = (W - lw * 2, sc[1])
        else:
            tc = _center(a.tgt, W, H)
            end = _edge_point(a.tgt, sc, W, H)
            sc = _edge_point(a.src, tc, W, H)
        _draw_arrow(d, sc, end, rgb, lw * 2, a.uncertain)
        if show_labels and a.label:
            tb = d.textbbox((0, 0), a.label[:40], font=font)
            mx, my = (sc[0] + end[0]) / 2, (sc[1] + end[1]) / 2
            d.rectangle([mx, my, mx + tb[2] - tb[0] + 2 * lw, my + tb[3] - tb[1] + 2 * lw], fill=(*rgb, 220))
            d.text((mx + lw, my + lw - tb[1]), a.label[:40], fill=(255, 255, 255, 255), font=font)
    return Image.alpha_composite(base, layer).convert("RGB")


def zoom_window(zoom: float, cx: float = 0.5, cy: float = 0.5) -> dict:
    """Normalized crop window of size 1/zoom centred on (cx, cy), clamped inside the page."""
    zoom = max(1.0, float(zoom))
    w = h = 1.0 / zoom
    x0 = min(max(0.0, cx - w / 2), 1.0 - w)
    y0 = min(max(0.0, cy - h / 2), 1.0 - h)
    return {"x0": x0, "y0": y0, "x1": x0 + w, "y1": y0 + h}


def crop_norm(img: Image.Image, bbox: dict, pad: float = 0.0) -> Image.Image:
    """Crop a normalized bbox (+ padding as a fraction of the page) from an image."""
    W, H = img.size
    b = {"x0": max(0.0, bbox["x0"] - pad), "y0": max(0.0, bbox["y0"] - pad),
         "x1": min(1.0, bbox["x1"] + pad), "y1": min(1.0, bbox["y1"] + pad)}
    x0, y0, x1, y1 = to_pixels(b, W, H)
    if x1 <= x0 or y1 <= y0:
        return img.copy()
    return img.crop((x0, y0, max(x1, x0 + 1), max(y1, y0 + 1)))


def center_of(bbox: dict | None) -> tuple[float, float]:
    if not bbox:
        return 0.5, 0.5
    return (bbox["x0"] + bbox["x1"]) / 2, (bbox["y0"] + bbox["y1"]) / 2


def placeholder(width_pt: float = 595, height_pt: float = 842, message: str = "Page image not available yet",
                long_side: int = 1000) -> Image.Image:
    s = long_side / max(width_pt or 595, height_pt or 842)
    W, H = max(50, int((width_pt or 595) * s)), max(50, int((height_pt or 842) * s))
    im = Image.new("RGB", (W, H), (236, 238, 240))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W - 1, H - 1], outline=(170, 175, 180), width=2)
    f = _font(max(14, W // 30))
    tb = d.textbbox((0, 0), message, font=f)
    d.text(((W - (tb[2] - tb[0])) / 2, (H - (tb[3] - tb[1])) / 2), message, fill=(90, 95, 100), font=f)
    return im


def to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def downscale(img: Image.Image, max_side: int) -> Image.Image:
    if max(img.size) <= max_side:
        return img
    im = img.copy()
    im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return im
