"""Synthetic PDFs / images for the API tests (unique module name; imported by tests/api)."""

from __future__ import annotations

import io
import uuid

import pymupdf
from PIL import Image


def make_pdf(pages: int = 2, size=(595.0, 842.0)) -> bytes:
    doc = pymupdf.open()
    doc.set_metadata({"subject": f"eidos-api-test-{uuid.uuid4()}"})  # unique checksum per call
    for i in range(pages):
        p = doc.new_page(width=size[0], height=size[1])
        p.insert_text((60, 80), f"SYNTHETIC API TEST PAGE {i + 1}", fontsize=14)
        p.draw_rect(pymupdf.Rect(100, 200, 400, 500), color=(0, 0, 1), width=2)
        p.insert_text((size[0] - 140, size[1] - 20), f"Page {i + 1} of {pages}", fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def make_image(fmt: str = "PNG", color=(200, 30, 30), size=(320, 200)) -> bytes:
    buf = io.BytesIO()
    im = Image.new("RGB", size, color)
    im.putpixel((uuid.uuid4().int % size[0], 0), (1, 2, 3))  # unique content
    im.save(buf, format=fmt)
    return buf.getvalue()


def make_tiff(frames: int = 3) -> bytes:
    ims = [Image.new("RGB", (240, 160), c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255), (9, 9, 9)][:frames]]
    ims[0].putpixel((uuid.uuid4().int % 240, 0), (1, 2, 3))
    buf = io.BytesIO()
    ims[0].save(buf, format="TIFF", save_all=True, append_images=ims[1:])
    return buf.getvalue()


