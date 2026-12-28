"""Deterministic same-sheet bindings between zones / items (pure: no DB). The drawing stage maps the
("zone", key) / ("item", Item) endpoints to region / object ids and writes them with eidos.graph.add_edge.

| Edge            | From -> to                                             | Tier                         |
|-----------------|--------------------------------------------------------|------------------------------|
| HAS_VIEW        | drawing area -> top-level view                         | EXTRACTED                    |
| CHILD_VIEW_OF   | nested view -> parent view                             | EXTRACTED                    |
| IN_VIEW         | finding / note / callout / legend entry -> leaf view   | EXTRACTED (+overlap)         |
| APPLIES_TO      | title block, revision table, sheet notes, legend -> view | EXTRACTED {scope: sheet}   |
| REFERENCES_NOTE | "NOTE 3" callout -> note 3 (same view first, else sheet notes) | EXTRACTED / AMBIGUOUS |
| SECTION_CUT_IN  | section view -> view holding its cut-marker pair       | INFERRED 0.85 / AMBIGUOUS    |
| LOCATES         | key plan view -> drawing area                          | INFERRED, candidate          |
View references and continuations need every sheet: see drawing_stage.resolve_cross_references.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from eidos.extract.readers._layout import BBox, contains_point
from eidos.extract.readers.base import Item, Zone
from eidos.extract.segment.callouts import norm_view_id
from eidos.extract.segment.signals import overlap_frac


@dataclass
class EdgeSpec:
    rel_type: str
    src: tuple[str, Any]  # ("zone", zone key) | ("item", Item)
    tgt: tuple[str, Any]
    tier: str = "EXTRACTED"
    confidence: float | None = None
    status: str | None = None
    qualifier: str | None = None
    attributes: dict = field(default_factory=dict)
    evidence: list[tuple[BBox | None, str | None, str]] = field(default_factory=list)  # (bbox pt, text, rule)


def flatten(items: Sequence[Item]) -> list[Item]:
    out: list[Item] = []
    for it in items:
        out.append(it)
        out.extend(flatten(it.children))
    return out


def leaf_view(views: Sequence[Zone], x: float, y: float) -> Zone | None:
    hits = [v for v in views if contains_point(v.bbox, x, y, tol=0.5)]
    return min(hits, key=lambda v: (v.bbox[2] - v.bbox[0]) * (v.bbox[3] - v.bbox[1])) if hits else None


def _boxes(it: Item) -> list[BBox]:
    bs = it.meta.get("boxes") or [b for b, _ in it.evidence if b] or ([it.bbox] if it.bbox else [])
    return [tuple(b) for b in bs]  # type: ignore[misc]


def sheet_bindings(zones: Sequence[Zone], items: Sequence[Item], p: dict) -> list[EdgeSpec]:
    views = [z for z in zones if z.kind == "view"]
    if not views:
        return []
    rule = "sheet_segmentation"
    out: list[EdgeSpec] = []
    da = next((z for z in zones if z.kind == "drawing_area"), None)
    by_key = {z.key: z for z in zones}

    # ---- containment tree
    for v in views:
        ev = [(v.bbox, v.label, f"{rule}:containment")]
        parent = by_key.get(v.meta.get("parent_view") or "")
        if parent is not None:
            out.append(EdgeSpec("CHILD_VIEW_OF", ("zone", v.key), ("zone", parent.key), evidence=ev,
                                attributes={"depth": v.meta.get("depth")}))
        elif da is not None:
            out.append(EdgeSpec("HAS_VIEW", ("zone", da.key), ("zone", v.key), evidence=ev,
                                attributes={"view_id": v.meta.get("view_id"), "subtype": v.subtype}))

    # ---- objects inside views
    flat = flatten(items)
    in_types = set(p.get("in_view_object_types") or ["finding", "note", "callout", "legend_entry", "dimension"])
    for it in flat:
        if it.object_type not in in_types:
            continue
        hits: dict[str, list[tuple[BBox, float]]] = {}
        for b in _boxes(it):
            v = leaf_view(views, (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
            if v is not None:
                hits.setdefault(v.key, []).append((b, overlap_frac(b, v.bbox)))
        for vkey, occ in hits.items():
            ov = round(min(o for _, o in occ), 3)
            attrs: dict = {"occurrences": len(occ)}
            if ov < 0.999:
                attrs["overlap"] = ov
            out.append(EdgeSpec("IN_VIEW", ("item", it), ("zone", vkey), attributes=attrs,
                                evidence=[(occ[0][0], it.title or it.text, f"{rule}:centre_in_view")]))

    # ---- sheet-level zones apply to every view
    sheet_sources: list[tuple[tuple[str, Any], BBox | None, str | None]] = []
    for it in items:
        if it.object_type in (p.get("applies_to_object_types") or ["title_block"]) or (
                it.object_type == "table" and it.subtype in (p.get("applies_to_table_subtypes") or ["revision_table"])):
            sheet_sources.append((("item", it), it.bbox, it.title))
    for z in zones:
        if z.kind in (p.get("applies_to_zone_kinds") or ["notes", "legend"]):
            cx, cy = (z.bbox[0] + z.bbox[2]) / 2, (z.bbox[1] + z.bbox[3]) / 2
            if leaf_view(views, cx, cy) is None:
                sheet_sources.append((("zone", z.key), z.bbox, z.label))
    for src, b, text in sheet_sources:
        for v in views:
            out.append(EdgeSpec("APPLIES_TO", src, ("zone", v.key), attributes={"scope": "sheet"},
                                evidence=[(b, text, f"{rule}:sheet_zone")]))

    callouts = [it for it in flat if it.object_type == "callout"]
    notes = [it for it in flat if it.object_type == "note"]

    def note_view(n: Item) -> str | None:
        if not n.bbox:
            return None
        v = leaf_view(views, (n.bbox[0] + n.bbox[2]) / 2, (n.bbox[1] + n.bbox[3]) / 2)
        return v.key if v else None

    # ---- NOTE n -> note n (same view first, else the sheet notes)
    for c in callouts:
        sc = c.structured
        if sc.get("kind") != "note_ref" or not sc.get("note_number"):
            continue
        num = str(sc["note_number"]).lstrip("0") or "0"
        cand = [n for n in notes if str(n.structured.get("number") or n.structured.get("ordinal") or "").lstrip("0")
                == num]
        local = [n for n in cand if note_view(n) and note_view(n) == sc.get("view_key")]
        sheet = [n for n in cand if note_view(n) is None]
        targets = local or sheet
        tier = "EXTRACTED" if len(targets) == 1 else "AMBIGUOUS"
        for n in targets:
            out.append(EdgeSpec("REFERENCES_NOTE", ("item", c), ("item", n), tier=tier,
                                attributes={"note_number": num, "candidates": len(targets)},
                                evidence=[(c.bbox, c.text, f"callout_patterns:{sc.get('rule')}")]))

    # ---- section cuts: SECTION A-A -> the view where the "A" ... "A" markers are
    sections = [v for v in views if v.subtype == "section" and v.meta.get("cut_id")]
    for c in callouts:
        sc = c.structured
        if sc.get("kind") != "section_cut":
            continue
        t = norm_view_id(sc.get("target_view_id"))
        hosts = [s for s in sections if norm_view_id(s.meta.get("cut_id")) == t and s.key != sc.get("view_key")]
        if not hosts or not sc.get("view_key"):
            continue
        tier = "INFERRED" if len(hosts) == 1 else "AMBIGUOUS"
        for s in hosts:
            out.append(EdgeSpec("SECTION_CUT_IN", ("zone", s.key), ("zone", sc["view_key"]), tier=tier,
                                confidence=float(p.get("section_cut_confidence", 0.85)),
                                attributes={"cut_id": t, "markers": sc.get("markers"), "callout": c.text},
                                evidence=[(b, t, "callout_patterns:cut_marker_pair")
                                          for b in (c.meta.get("boxes") or [c.bbox])]))

    # ---- key plan locates the host drawing
    if da is not None:
        for v in views:
            if v.subtype == "key_plan":
                out.append(EdgeSpec("LOCATES", ("zone", v.key), ("zone", da.key), tier="INFERRED",
                                    confidence=float(p.get("locates_confidence", 0.65)), status="candidate",
                                    evidence=[(v.bbox, v.label, f"{rule}:key_plan")]))
    return out
