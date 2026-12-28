"""Page overlay read model for multi-view sheets: the nested view tree (sheet -> views -> details), callout /
section-cut arrows (REFERENCES_VIEW, SECTION_CUT_IN ...) and residual (unclaimed) items."""

from __future__ import annotations

from eidos.ui_data.graph_explorer import ui_settings
from eidos.ui_data.read import _rows


def sheet_tree(page_id: str, cfg: dict | None = None) -> list[dict]:
    """Sheet / view regions of one page as a forest: [{region_id, region_type, region_subtype, label, bbox,
    depth, role (sheet|view|detail), children: [...]}]. A view nested in another view is a 'detail'."""
    cfg = cfg or ui_settings()
    sheet_t, view_t = list(cfg["sheet_region_types"]), list(cfg["view_region_types"])
    rows = _rows("""SELECT id AS region_id, parent_region_id, region_type, region_subtype, label,
                           bbox_normalized AS bbox, confidence, detector
                    FROM regions WHERE page_id = :page_id AND region_type = ANY(:types)
                    ORDER BY reading_order NULLS LAST, (bbox_normalized->>'y0')::float, (bbox_normalized->>'x0')::float,
                             id""", page_id=page_id, types=sheet_t + view_t)
    by_id = {r["region_id"]: {**r, "children": []} for r in rows}
    roots = []
    for r in by_id.values():
        parent = by_id.get(r["parent_region_id"])
        (parent["children"] if parent else roots).append(r)

    def walk(nodes, depth, inside_view):
        for n in nodes:
            n["depth"] = depth
            is_view = n["region_type"] in view_t
            n["role"] = "sheet" if not is_view else ("detail" if inside_view else "view")
            walk(n["children"], depth + 1, inside_view or is_view)

    walk(roots, 0, False)
    return roots


def flatten_tree(roots: list[dict]) -> list[dict]:
    out = []

    def walk(nodes):
        for n in nodes:
            out.append({k: v for k, v in n.items() if k != "children"} | {"n_children": len(n["children"])})
            walk(n["children"])

    walk(roots)
    return out


def view_links(page_id: str, cfg: dict | None = None) -> list[dict]:
    """Arrow edges (callout -> view, section cut -> view ...) touching this page: endpoints' bboxes and pages.
    same_page=False when the target is on another sheet (the arrow then points at the page edge)."""
    cfg = cfg or ui_settings()
    types = list(cfg["arrow_edge_types"])
    rows = _rows("""
        WITH e AS (
          SELECT g.* FROM graph_edges g WHERE g.rel_type = ANY(:types) AND g.status <> 'rejected'
            AND (g.page_id = :page_id
                 OR (g.src_kind = 'object' AND g.src_id IN (SELECT id FROM information_objects WHERE page_id = :page_id))
                 OR (g.src_kind = 'region' AND g.src_id IN (SELECT id FROM regions WHERE page_id = :page_id))
                 OR (g.tgt_kind = 'region' AND g.tgt_id IN (SELECT id FROM regions WHERE page_id = :page_id))
                 OR (g.tgt_kind = 'object' AND g.tgt_id IN (SELECT id FROM information_objects WHERE page_id = :page_id))))
        SELECT e.id AS edge_id, e.rel_type, e.status, e.tier, e.confidence, e.method,
               e.src_kind, e.src_id, coalesce(so.bbox_normalized, sr.bbox_normalized) AS src_bbox,
               coalesce(so.page_id, sr.page_id) AS src_page_id,
               coalesce(so.title, left(so.content_text, 40), sr.label, sr.region_type) AS src_label,
               e.tgt_kind, e.tgt_id, coalesce(tobj.bbox_normalized, tr.bbox_normalized) AS tgt_bbox,
               coalesce(tobj.page_id, tr.page_id) AS tgt_page_id,
               coalesce(tr.label, tobj.title, left(tobj.content_text, 40), tr.region_type) AS tgt_label,
               tp.page_number AS tgt_page_number
        FROM e
        LEFT JOIN information_objects so ON e.src_kind = 'object' AND so.id = e.src_id
        LEFT JOIN regions sr ON e.src_kind = 'region' AND sr.id = e.src_id
        LEFT JOIN information_objects tobj ON e.tgt_kind = 'object' AND tobj.id = e.tgt_id
        LEFT JOIN regions tr ON e.tgt_kind = 'region' AND tr.id = e.tgt_id
        LEFT JOIN pages tp ON tp.id = coalesce(tobj.page_id, tr.page_id)
        ORDER BY e.rel_type, e.id""", page_id=page_id, types=types)
    out = []
    for r in rows:
        if not r["src_bbox"] or not r["tgt_bbox"]:
            continue
        r["same_page"] = r["src_page_id"] == page_id and r["tgt_page_id"] == page_id
        r["uncertain"] = r["status"] in ("candidate", "needs_review") or r["tier"] == "AMBIGUOUS"
        out.append(r)
    return out


def residuals(page_id: str, cfg: dict | None = None) -> list[dict]:
    """Residual (unclaimed) objects and regions on the page - words / ink nothing else accounted for."""
    cfg = cfg or ui_settings()
    return _rows("""
        SELECT 'object' AS kind, o.id, o.object_type AS type, coalesce(o.title, left(o.content_text, 60)) AS label,
               o.bbox_normalized AS bbox, o.confidence
        FROM information_objects o WHERE o.page_id = :page_id AND o.object_type = ANY(:ot)
          AND o.bbox_normalized IS NOT NULL
        UNION ALL
        SELECT 'region', r.id, r.region_type, coalesce(r.label, r.region_type), r.bbox_normalized, r.confidence
        FROM regions r WHERE r.page_id = :page_id AND r.region_type = ANY(:rt)
        ORDER BY 1, 2""", page_id=page_id, ot=list(cfg["residual_object_types"]), rt=list(cfg["residual_region_types"]))
