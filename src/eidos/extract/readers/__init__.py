"""Stage-2 readers for drawings and datasheets (pure functions over words + vector shapes + an optional page
raster; no DB access).

`analyze_page(pi, rules, reader)` runs the readers in a fixed order (each claims the phrases it reads so the
next one does not re-read them) and returns zones, items, same-sheet bindings, word / ink accounting and the
per-page metadata summary:
boilerplate -> revision table -> (datasheet) -> title block -> reference tables -> notes/legend ->
drawing area -> sheet segmentation (views, drawing_view, callouts) -> findings -> classification ->
document_metadata -> bindings -> accounting (residual zone + residual_text).
"""

from __future__ import annotations

from eidos.extract.readers._layout import PageInput, build_phrases, norm_space, of_kind, params, rx
from eidos.extract.readers.base import Item, PageAnalysis, PageState, nbox
from eidos.extract.readers.datasheet import read_datasheet
from eidos.extract.readers.findings import read_findings
from eidos.extract.readers.notes import read_headed_columns
from eidos.extract.readers.ref_tables import read_reference_tables, read_revision_table
from eidos.extract.readers.title_block import read_title_block
from eidos.extract.readers.views import boilerplate_zone, drawing_area, read_views
from eidos.registry.rules import evaluate_first

RULESETS = ("drawing_zones", "title_block", "drawing_type", "revision_purpose", "ref_tables", "notes",
            "view_labels", "sheet_segmentation", "callout_patterns", "tag_patterns", "datasheet",
            "reference_patterns")

__all__ = ["RULESETS", "PageInput", "analyze_page"]


class _Safe(dict):
    def __missing__(self, k):
        return ""


def _heading_rx(rules: list[dict]) -> list:
    out = []
    for r in of_kind(rules, "heading"):
        w = r.get("when") or {}
        if w.get("regex"):
            out.append(rx(w["regex"], w.get("flags", "")))
    return out


def classify(st: PageState) -> dict:
    ctx = st.pi.context
    data = {"title": st.fields.get("title") or "", "toc_title": ctx.get("toc_title") or "",
            "doc_kind": ctx.get("doc_kind") or "", "doc_number": ctx.get("doc_number") or "",
            "drawing_number": st.fields.get("drawing_number") or "", "page_family": ctx.get("page_family") or "",
            "discipline": ctx.get("discipline") or "", "reader": ctx.get("reader") or ""}
    res = evaluate_first(st.ruleset("drawing_type"), data) or {}
    return {"source": "title_block", "drawing_type": res.get("drawing_type"),
            "label": res.get("label") or res.get("drawing_type"),
            "discipline": res.get("discipline") or ctx.get("discipline"), "rule": res.get("_rule"),
            "confidence": res.get("confidence", 0.6 if res else None)}


def _revision_purpose(st: PageState) -> tuple[str | None, str | None]:
    text = st.fields.get("revision_purpose") or (st.fields.get("_latest_revision") or {}).get("description")
    if not text:
        return None, None
    res = evaluate_first(st.ruleset("revision_purpose"), {"text": text}) or {}
    return text, res.get("code")


def analyze_page(pi: PageInput, rules: dict[str, list[dict]], reader: str = "drawing") -> PageAnalysis:
    zp = params(rules.get("drawing_zones") or [])
    if not pi.phrases:
        pi.phrases = build_phrases(pi.words, pi.segments, zp.get("phrase_gap_factor", 1.2))
    st = PageState(pi, rules)
    st.stop_heading_rx = _heading_rx(st.ruleset("notes")) + _heading_rx(st.ruleset("ref_tables"))
    boilerplate_zone(st)
    read_revision_table(st)
    if reader == "datasheet":
        read_datasheet(st)
    read_title_block(st)
    read_reference_tables(st)
    read_headed_columns(st)
    sheet = None
    if reader != "datasheet":
        sheet = read_views(st, drawing_area(st), classify(st).get("drawing_type"))
    read_findings(st)
    cls = classify(st)
    purpose, purpose_code = _revision_purpose(st)
    meta = build_metadata(st, cls, purpose, purpose_code, zp)
    # anchor the page summary on its strongest source: title block, else the datasheet form, else all items
    tb = next((i for i in st.items if i.object_type == "title_block"), None)
    anchor = tb or next((i for i in st.items if i.object_type == "datasheet"), None)
    boxed = [i.bbox for i in st.items if i.bbox]
    bbox = anchor.bbox if anchor and anchor.bbox else (
        (min(b[0] for b in boxed), min(b[1] for b in boxed), max(b[2] for b in boxed), max(b[3] for b in boxed))
        if boxed else None)
    evidence = list(anchor.evidence[:8]) if anchor else [e for i in st.items for e in i.evidence][:8]
    st.items.append(Item("document_metadata", subtype=cls.get("drawing_type"),
                         title=meta.get("title") or meta.get("drawingNumber") or f"Page {pi.page_number}",
                         text=meta["summary"], structured=meta, bbox=bbox,
                         confidence=anchor.confidence if anchor else 0.3,
                         zone="title_block" if tb else ("datasheet" if anchor else None),
                         evidence=evidence))
    edges, coverage = [], None
    if sheet is not None:
        from eidos.extract.segment import account_page, seg_params
        from eidos.extract.segment.bind import sheet_bindings

        edges = sheet_bindings(st.zones, st.items, seg_params(st))
        coverage = account_page(st, sheet)
    return PageAnalysis(st.zones, st.items, meta, cls if cls.get("drawing_type") else None, edges, coverage, sheet)


def build_metadata(st: PageState, cls: dict, purpose, purpose_code, zp: dict) -> dict:
    pi, f = st.pi, st.fields
    items = st.items
    notes = [i for i in items if i.object_type == "note"]
    findings = [i for i in items if i.object_type == "finding"]
    views = [i for i in items if i.object_type == "drawing_view"]
    refs = [c for i in items if i.object_type == "table" and i.subtype != "revision_table" for c in i.children]
    meta = {
        "drawingType": cls.get("drawing_type"), "drawingTypeLabel": cls.get("label"),
        "drawingNumber": f.get("drawing_number") or f.get("datasheet_number"),
        "title": f.get("title"), "revision": f.get("revision") or (f.get("_latest_revision") or {}).get("rev"),
        "revisionPurpose": purpose, "revisionPurposeCode": purpose_code, "discipline": cls.get("discipline"),
        "project": f.get("project"), "client": f.get("client"), "scale": f.get("scale"), "sheet": f.get("sheet"),
        "jobNumber": f.get("job_number"), "date": f.get("date"),
        "itemNumber": f.get("item_no"), "service": f.get("service"),
        "tocDocNumber": pi.context.get("doc_number"), "tocTitle": pi.context.get("toc_title"),
        "zones": [{"bbox": nbox(z.bbox, pi), "kind": z.kind, "label": z.label} for z in st.zones],
        "views": [{"bbox": nbox(v.bbox, pi), "name": v.title, "type": v.subtype,
                   "view_id": v.structured.get("view_id"), "scale": v.structured.get("scale"),
                   "status": v.structured.get("status"), "parent": v.structured.get("parent_view"),
                   "key": v.zone} for v in views],
        "scopeNotes": [{"bbox": nbox(n.bbox, pi), "text": n.text, "subtype": n.subtype} for n in notes
                       if n.structured.get("scope")],
        "notes": [{"bbox": nbox(n.bbox, pi), "number": n.structured.get("number"), "text": n.text,
                   "subtype": n.subtype} for n in notes],
        "references": [{"identifier": r.structured.get("identifier"), "title": r.structured.get("title"),
                        "bbox": nbox(r.bbox, pi)} for r in refs],
        "findings": [{"tag": i.title, "label": i.structured.get("label"), "category": i.subtype,
                      "evidence": i.structured.get("evidence"), "bbox": nbox(i.bbox, pi),
                      "confidence": i.confidence} for i in findings],
    }
    counts = {"n_views": len(views), "n_notes": len(notes), "n_findings": len(findings), "n_refs": len(refs)}
    tpls = zp.get("summary_templates") or {}
    tpl = tpls.get(st.pi.context.get("reader") or "drawing") or tpls.get("drawing") or "{drawing_type_label} {title}"
    vals = _Safe({"drawing_type_label": meta["drawingTypeLabel"] or "Sheet", "drawing_number": meta["drawingNumber"] or "",
                  "title": meta["title"] or "", "revision": meta["revision"] or "-",
                  "revision_purpose": purpose or "", "discipline": meta["discipline"] or "",
                  "client": meta["client"] or "", "project": meta["project"] or "",
                  "item_no": meta["itemNumber"] or "", "service": meta["service"] or "",
                  "n_fields": sum(1 for i in items if i.object_type == "datasheet"
                                  for c in i.children if c.object_type == "datasheet_field"), **counts})
    meta["summary"] = norm_space(tpl.format_map(vals)).replace(" .", ".").replace(" ,", ",")
    meta["counts"] = counts
    return meta
