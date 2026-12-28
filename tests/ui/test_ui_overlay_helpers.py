from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from PIL import Image

from eidos.ui_data import answer, jobs, labels
from eidos.ui_data import overlay as ov


def test_overlay_draws_box_edges_at_bbox_pixels():
    img = Image.new("RGB", (1000, 500), "white")
    box = ov.Box(id="a", bbox={"x0": 0.1, "y0": 0.2, "x1": 0.5, "y1": 0.6}, kind="note")
    out = ov.render_overlay(img, [box], show_labels=False, fill_alpha=0)
    assert out.size == (1000, 500)
    rgb = ov.color_for("note")
    assert out.getpixel((100, 300)) == rgb  # left edge at x0*W
    assert out.getpixel((300, 100)) == rgb  # top edge at y0*H
    assert out.getpixel((499, 300)) == rgb or out.getpixel((500, 300)) == rgb  # right edge
    assert out.getpixel((50, 50)) == (255, 255, 255)  # outside untouched
    assert img.getpixel((100, 300)) == (255, 255, 255)  # original not modified


def test_overlay_selected_highlight_and_invalid_boxes():
    img = Image.new("RGB", (400, 400), "white")
    boxes = [ov.Box(id="sel", bbox={"x0": 0.25, "y0": 0.25, "x1": 0.75, "y1": 0.75}, kind="x"),
             ov.Box(id="bad", bbox={"x0": 0.9, "y0": 0.9, "x1": 0.1, "y1": 0.1}, kind="x"),
             ov.Box(id="dash", bbox={"x0": 0.0, "y0": 0.0, "x1": 0.2, "y1": 0.2}, kind="region", dashed=True)]
    out = ov.render_overlay(img, boxes, selected_id="sel", show_labels=True)
    assert out.getpixel((100, 200)) == ov.SELECTED  # selected outline colour
    inside = out.getpixel((200, 200))
    assert inside != (255, 255, 255) and inside[2] < 255  # translucent yellow fill


def test_crop_zoom_placeholder():
    img = Image.new("RGB", (1000, 800), "white")
    c = ov.crop_norm(img, {"x0": 0.1, "y0": 0.1, "x1": 0.3, "y1": 0.6})
    assert c.size == (200, 400)
    c2 = ov.crop_norm(img, {"x0": 0.0, "y0": 0.0, "x1": 0.1, "y1": 0.1}, pad=0.05)
    assert c2.size == (150, 120)
    w = ov.zoom_window(2, 0.95, 0.05)
    assert w == {"x0": 0.5, "y0": 0.0, "x1": 1.0, "y1": 0.5}
    assert ov.zoom_window(1) == {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
    assert ov.center_of({"x0": 0.2, "y0": 0.2, "x1": 0.4, "y1": 0.6}) == pytest.approx((0.3, 0.4))
    ph = ov.placeholder(842, 595)
    assert ph.size[0] > ph.size[1]
    assert ov.color_for("pump") == ov.color_for("pump")
    assert ov.to_png(ph)[:4] == b"\x89PNG"
    assert max(ov.downscale(img, 100).size) == 100


def test_labels():
    assert labels.version_status_label("registered") == "Queued"
    assert labels.version_status_label("ready") == "Ready to explore"
    assert labels.version_status_label("toc") == "Reading document structure"
    assert labels.version_status_label("toc", {"toc": "Reading the TOC"}) == "Reading the TOC"
    assert labels.version_status_label("vlm_diagrams") == "Analyzing diagrams"
    assert labels.verification_badge("auto_verified")[0].startswith("✓")
    assert labels.verification_badge("accepted")[0] == "✓ verified"
    assert "different page" in labels.verification_reason({"reason": "start_page_offset",
                                                           "suggested_start_page": 5})[0]
    assert "neighbouring" in labels.verification_reason({"doc_number_found": False, "suggested_start_page": 5})[0]
    assert labels.verification_badge("needs_review")[0].startswith("⚠")
    assert labels.verification_badge("accepted", in_file=False)[0].startswith("–")
    assert labels.confidence_label(0.9) == "high" and labels.confidence_label(None) == "–"
    assert "Admin" in labels.failure_hint("ConnectError: connection refused")
    assert labels.verification_reason({"reason": "x", "suggested_start_page": 4}) == ("x", "Start page: 4")
    assert labels.verification_reason({"issues": ["a", {"message": "b"}]})[0] == "a; b"
    assert labels.page_size_label(595, 842).startswith("A4 portrait")
    assert labels.page_size_label(3370, 2384).startswith("A0 landscape")
    assert labels.method_label("vlm:default_vlm") == "Diagram reader (AI)"


@dataclass
class _Hit:
    page_id: str
    text: str
    score: float


def test_answer_normalize_shapes():
    res = {"answer": "A [1]", "citations": [{"n": 1, "doc_number": "X", "page_number": 3}],
           "trace": {"intent": "lookup", "identifiers": ["P-101"],
                     "candidates": [{"node_id": "n1", "score": 0.8, "signals": {"title": 0.7}, "reasons": "title"}],
                     "scope": ["n1"], "fallback": True, "custom": 1},
           "hits": [_Hit("p1", "hello", 0.5), {"payload": {"page_number": 4, "doc_number": "D"}, "bbox": [0, 0, 1, 1]}]}
    n = answer.normalize(res)
    assert n["answer"] == "A [1]" and n["trace"]["intent"] == "lookup" and n["trace"]["fallback"] is True
    assert n["trace"]["candidates"][0]["reasons"] == ["title"] and n["trace"]["extra"] == {"custom": 1}
    assert n["evidence"][0]["page_id"] == "p1" and n["evidence"][1]["page_number"] == 4
    assert n["evidence"][1]["bbox"] == {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
    assert answer.normalize("plain")["answer"] == "plain"
    log = answer.from_query_log({"plan": {"intent": "x"}, "results": [], "answer": None})
    assert log["trace"]["intent"] == "x" and log["evidence"] == []


def test_job_args():
    assert jobs.process_args("v", ["toc"], " 1-20, 25 ", True, 2) == [
        "process", "v", "--stages", "toc", "--pages", "1-20,25", "--force", "--workers", "2"]
    assert jobs.process_args("v") == ["process", "v"]
    with pytest.raises(ValueError):
        jobs.process_args("v", pages="1-2; rm -rf /")
    assert jobs.register_args("/x/a b.pdf", 5, "generic", "T")[:4] == ["register", "/x/a b.pdf", "--page-offset", "5"]
    assert jobs.display_command(["register", "/x/a b.pdf"]) == "uv run eidos register '/x/a b.pdf'"


def test_background_job_lifecycle(env_setup, tmp_path):
    """Runs a harmless command (CLI --help) in the background and follows it to completion."""
    meta = jobs.launch(["--help"], label="ui_test_help", python=sys.executable)
    for _ in range(100):
        if jobs.job_state(json.loads(Path(meta["meta"]).read_text())) != "running":
            break
        time.sleep(0.1)
    listed = [j for j in jobs.list_jobs() if j["meta"] == meta["meta"]]
    assert listed and listed[0]["state"] == "finished" and listed[0]["exit_code"] == 0
    assert "Usage" in jobs.tail(meta["log"]) and "[finished with exit code 0]" in jobs.tail(meta["log"])
    assert not jobs.stop(listed[0])
