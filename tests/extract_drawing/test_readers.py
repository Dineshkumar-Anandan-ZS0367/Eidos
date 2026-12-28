"""Pure reader tests (no DB): rules are read straight from the seed YAML files."""

from __future__ import annotations

import pymupdf as fitz
import yaml

from eidos.extract.readers import analyze_page
from eidos.extract.readers._layout import PageInput, Segments, segments_from_drawings, words_from_json
from eidos.registry import SEED_DIR


def _rules() -> dict:
    out = {}
    for f in ("extract/drawing.yaml", "extract/graph.yaml"):
        for rs in yaml.safe_load((SEED_DIR / f).read_text())["rulesets"]:
            out[rs["ruleset_key"]] = rs["rules"]
    return out


def _words(page) -> dict:
    return {"page_w": page.rect.width, "page_h": page.rect.height,
            "words": [list(w[:8]) for w in page.get_text("words")]}


def _t(page, x, y, text, size=7):
    page.insert_text((x, y), text, fontsize=size, fontname="helv")


def test_title_block_without_vector_lines_and_legend():
    doc = fitz.open()
    pg = doc.new_page(width=1191, height=842)
    # text-only title block: label + value on the same line, and label above value
    _t(pg, 900, 700, "DWG. NO. : B224-020-81-41-34999")
    _t(pg, 900, 720, "TITLE")
    _t(pg, 900, 731, "PLOT PLAN FOR CRUDE UNIT")
    _t(pg, 900, 760, "REV")
    _t(pg, 930, 760, "1")
    _t(pg, 1000, 760, "SCALE : 1:500")
    # legend column + boilerplate stamp
    _t(pg, 900, 100, "LEGEND")
    _t(pg, 900, 112, "FG FINISHED GRADE")
    _t(pg, 900, 122, "TOS TOP OF STEEL")
    _t(pg, 40, 830, "Page 12 of 10705", 6)
    wj = _words(pg)
    pi = PageInput(1, wj["page_w"], wj["page_h"], words_from_json(wj), [], Segments(),
                   {"doc_kind": "plot_plan", "reader": "drawing"}, boilerplate=["Page 3 of 10705"])
    a = analyze_page(pi, _rules(), "drawing")
    tb = next(i for i in a.items if i.object_type == "title_block").structured
    assert tb["drawing_number"] == "B224-020-81-41-34999"
    assert tb["fields"]["drawing_number"]["method"] == "inline"
    assert tb["title"] == "PLOT PLAN FOR CRUDE UNIT" and tb["fields"]["title"]["method"] == "below"
    assert tb["revision"] == "1" and tb["fields"]["revision"]["method"] == "right"
    assert tb["scale"] == "1:500"
    assert a.metadata["drawingType"] == "plot_plan"
    legend = [i for i in a.items if i.object_type == "legend_entry"]
    assert [i.text for i in legend] == ["FG FINISHED GRADE", "TOS TOP OF STEEL"]
    # the page stamp matches the triage boilerplate line ("Page 3 of ..." == "Page 12 of ..." after digit folding)
    assert any(z.kind == "boilerplate" for z in a.zones)
    assert not any("10705" in (f.get("tag") or "") for f in a.metadata["findings"])


def test_notes_warning_and_stop_at_next_heading():
    doc = fitz.open()
    pg = doc.new_page(width=1191, height=842)
    _t(pg, 900, 100, "GENERAL NOTES")
    _t(pg, 900, 112, "1. WARNING: HOT SURFACE NEAR E-1101.")
    _t(pg, 900, 122, "2) HOLD FOR VENDOR DATA.")
    _t(pg, 900, 134, "REFERENCE DRAWINGS")
    _t(pg, 900, 146, "B224-020-81-41-34210 P&ID CRUDE UNIT")
    pg.draw_line((100, 100), (300, 100))
    wj = _words(pg)
    pi = PageInput(1, wj["page_w"], wj["page_h"], words_from_json(wj), [],
                   segments_from_drawings(pg.get_drawings()), {"reader": "drawing"})
    a = analyze_page(pi, _rules(), "drawing")
    notes = [i for i in a.items if i.object_type == "note"]
    assert [(n.structured["number"], n.subtype) for n in notes] == [("1", "warning"), ("2", "hold")]
    refs = [c for i in a.items if i.object_type == "table" for c in i.children]
    assert [r.structured["identifier"] for r in refs] == ["B224-020-81-41-34210"]
    assert {f["tag"] for f in a.metadata["findings"]} == {"E-1101"}
