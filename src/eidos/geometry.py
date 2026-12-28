"""Coordinate helpers. Canonical: normalized top-left origin {x0,y0,x1,y1} in 0..1 of the displayed page."""

from __future__ import annotations


def norm_bbox(x0: float, y0: float, x1: float, y1: float, page_w: float, page_h: float,
              origin: str = "top-left") -> dict:
    """Points -> normalized. origin='bottom-left' flips y (PDF / Docling BOTTOMLEFT coords)."""
    if origin == "bottom-left":
        y0, y1 = page_h - y1, page_h - y0
    nx0, nx1 = sorted((x0 / page_w, x1 / page_w))
    ny0, ny1 = sorted((y0 / page_h, y1 / page_h))
    c = lambda v: max(0.0, min(1.0, round(v, 5)))
    return {"x0": c(nx0), "y0": c(ny0), "x1": c(nx1), "y1": c(ny1)}


def to_pixels(b: dict, img_w: int, img_h: int) -> tuple[int, int, int, int]:
    return int(b["x0"] * img_w), int(b["y0"] * img_h), int(b["x1"] * img_w), int(b["y1"] * img_h)


def union(boxes: list[dict]) -> dict | None:
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return {"x0": min(b["x0"] for b in boxes), "y0": min(b["y0"] for b in boxes),
            "x1": max(b["x1"] for b in boxes), "y1": max(b["y1"] for b in boxes)}


def valid(b: dict | None) -> bool:
    return bool(b) and 0 <= b["x0"] < b["x1"] <= 1 and 0 <= b["y0"] < b["y1"] <= 1


def crop_to_page(crop_box_norm: dict, inner: dict) -> dict:
    """Map a bbox normalized inside a crop back to page-normalized coordinates."""
    w, h = crop_box_norm["x1"] - crop_box_norm["x0"], crop_box_norm["y1"] - crop_box_norm["y0"]
    return {"x0": crop_box_norm["x0"] + inner["x0"] * w, "y0": crop_box_norm["y0"] + inner["y0"] * h,
            "x1": crop_box_norm["x0"] + inner["x1"] * w, "y1": crop_box_norm["y0"] + inner["y1"] * h}
