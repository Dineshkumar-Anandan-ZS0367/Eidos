"""Graph tab read model: node search (tag / doc number / view label), a bounded neighbourhood of any node through
eidos.graph.neighbors with edge family / tier / status filters, node labels, edge evidence and Graphviz DOT.

Never loads the whole graph: everything starts from one node and is capped by depth and max_nodes."""

from __future__ import annotations

import uuid
from typing import Any

from eidos.ui_data.overlay import color_for, hex_color
from eidos.ui_data.read import _rows

DEFAULT_UI: dict[str, Any] = {
    "sheet_region_types": ["drawing_area", "sheet", "drawing"],
    "view_region_types": ["view", "detail", "inset", "key_plan", "legend", "schedule", "notes", "panel"],
    "residual_object_types": ["residual_text", "residual"],
    "residual_region_types": ["residual_ink", "residual_text", "residual"],
    "arrow_edge_types": ["REFERENCES_VIEW", "SECTION_CUT_IN"],
    "node_search_limit": 40, "neighbourhood_max_nodes": 80, "heatmap_max_columns": 200,
    "heatmap_states": ["complete", "partial", "failed", "skipped", "missing"],
    "low_coverage": 0.8, "coverage_metric": "word_coverage", "coverage_stage": "coverage", "review_page_size": 100,
}
TIERS = ["EXTRACTED", "INFERRED", "AMBIGUOUS"]
STATUSES = ["confirmed", "candidate", "needs_review", "rejected"]


def ui_settings() -> dict:
    """ui_graph_defaults ruleset (config/seed/query/export.yaml) over the code fallbacks."""
    try:
        from eidos.index.config import ruleset_defaults

        return {**DEFAULT_UI, **ruleset_defaults("ui_graph_defaults")}
    except Exception:  # noqa: BLE001 - config not seeded yet: fall back
        return dict(DEFAULT_UI)


def _uid(v) -> uuid.UUID:
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


def edge_families() -> dict[str, list[str]]:
    """family -> edge type codes, from the edge_type taxonomy (hierarchy, content, drawing, semantics, ...)."""
    out: dict[str, list[str]] = {}
    for r in _rows("SELECT key, attributes FROM taxonomy_types WHERE taxonomy = 'edge_type' AND active "
                   "ORDER BY key"):
        fam = (r["attributes"] or {}).get("family") or "other"
        if r["key"] not in out.setdefault(fam, []):
            out[fam].append(r["key"])
    return out


def search_nodes(version_id: str, q: str, limit: int | None = None) -> list[dict]:
    """Nodes whose tag / identifier, document number or view label matches q (case-insensitive substring)."""
    q = (q or "").strip()
    if not q:
        return []
    n = int(limit or ui_settings()["node_search_limit"])
    pat = f"%{q}%"
    rows = _rows("""
        (SELECT 'entity' AS kind, e.id, coalesce(e.canonical_identifier, e.canonical_name) AS label,
                e.entity_type AS detail, NULL::int AS page_number, 0 AS prio
         FROM entities e WHERE e.document_version_id = :version_id
           AND (e.canonical_identifier ILIKE :pat OR e.canonical_name ILIKE :pat) ORDER BY 3 LIMIT :n)
        UNION ALL
        (SELECT 'toc_node', t.id, trim(coalesce(t.doc_number, '') || ' ' || t.title), t.node_type, t.start_page, 1
         FROM toc_nodes t WHERE t.document_version_id = :version_id
           AND (t.doc_number ILIKE :pat OR t.title ILIKE :pat) ORDER BY t.depth, t.order_index LIMIT :n)
        UNION ALL
        (SELECT 'region', r.id, r.label, r.region_type || coalesce(' / ' || r.region_subtype, ''), p.page_number, 2
         FROM regions r JOIN pages p ON p.id = r.page_id WHERE r.document_version_id = :version_id
           AND r.label ILIKE :pat ORDER BY p.page_number, r.label LIMIT :n)
        UNION ALL
        (SELECT 'object', o.id, coalesce(o.title, left(o.content_text, 80)), o.object_type, p.page_number, 3
         FROM information_objects o JOIN pages p ON p.id = o.page_id WHERE o.document_version_id = :version_id
           AND (o.title ILIKE :pat OR (length(o.content_text) < 200 AND o.content_text ILIKE :pat))
         ORDER BY p.page_number, o.id LIMIT :n)
        ORDER BY prio, page_number NULLS FIRST, label LIMIT :n""", version_id=version_id, pat=pat, n=n)
    return [{"kind": r["kind"], "id": r["id"], "label": r["label"] or "(no label)", "detail": r["detail"],
             "page_number": r["page_number"]} for r in rows]


def node_labels(nodes: list[tuple[str, str]]) -> dict[str, dict]:
    """(kind, id) -> {label, detail, page_number, page_id, bbox} for display, batched per kind."""
    by_kind: dict[str, list[uuid.UUID]] = {}
    for k, i in nodes:
        by_kind.setdefault(k, []).append(_uid(i))
    out: dict[str, dict] = {}
    q = {
        "object": """SELECT o.id, coalesce(o.title, left(o.content_text, 60), o.object_type) AS label,
                            o.object_type AS detail, p.page_number, p.id AS page_id, o.bbox_normalized AS bbox
                     FROM information_objects o JOIN pages p ON p.id = o.page_id WHERE o.id = ANY(:ids)""",
        "region": """SELECT r.id, coalesce(r.label, r.region_type) AS label,
                            r.region_type || coalesce(' / ' || r.region_subtype, '') AS detail, p.page_number,
                            p.id AS page_id, r.bbox_normalized AS bbox
                     FROM regions r JOIN pages p ON p.id = r.page_id WHERE r.id = ANY(:ids)""",
        "entity": """SELECT id, coalesce(canonical_identifier, canonical_name) AS label, entity_type AS detail,
                            NULL::int AS page_number, NULL::uuid AS page_id, NULL::jsonb AS bbox
                     FROM entities WHERE id = ANY(:ids)""",
        "toc_node": """SELECT id, trim(coalesce(doc_number, '') || ' ' || title) AS label, node_type AS detail,
                              start_page AS page_number, NULL::uuid AS page_id, NULL::jsonb AS bbox
                       FROM toc_nodes WHERE id = ANY(:ids)""",
        "page": """SELECT id, 'Page ' || page_number || coalesce(' (' || printed_label || ')', '') AS label,
                          page_family AS detail, page_number, id AS page_id, NULL::jsonb AS bbox
                   FROM pages WHERE id = ANY(:ids)""",
        "table": """SELECT x.id, coalesce(x.title, 'Table') ||
                           coalesce(' #' || (x.fragment_index + 1), '') AS label, 'table' AS detail, p.page_number,
                           p.id AS page_id, o.bbox_normalized AS bbox
                    FROM extracted_tables x JOIN pages p ON p.id = x.page_id
                    JOIN information_objects o ON o.id = x.information_object_id WHERE x.id = ANY(:ids)""",
        "table_group": """SELECT id, coalesce(title, 'Table group') || ' (' || n_fragments || ' fragments)' AS label,
                                 coalesce(table_kind, 'table_group') AS detail, first_page AS page_number,
                                 NULL::uuid AS page_id, NULL::jsonb AS bbox FROM table_groups WHERE id = ANY(:ids)""",
        "row": """SELECT r.id, left(r.row_data::text, 60) AS label, 'row ' || r.row_index AS detail, p.page_number,
                         p.id AS page_id, r.normalized_bbox AS bbox
                  FROM table_rows r JOIN extracted_tables x ON x.id = r.table_id JOIN pages p ON p.id = x.page_id
                  WHERE r.id = ANY(:ids)""",
        "document_version": """SELECT v.id, coalesce(d.title, d.filename) AS label, v.version_label AS detail,
                                      NULL::int AS page_number, NULL::uuid AS page_id, NULL::jsonb AS bbox
                               FROM document_versions v JOIN documents d ON d.id = v.document_id
                               WHERE v.id = ANY(:ids)""",
    }
    for kind, ids in by_kind.items():
        sql = q.get(kind)
        if sql is None:
            for i in ids:
                out[str(i)] = {"label": f"{kind} {str(i)[:8]}", "detail": kind, "page_number": None,
                               "page_id": None, "bbox": None}
            continue
        for r in _rows(sql, ids=ids):
            out[r["id"]] = {"label": r["label"] or kind, "detail": r["detail"], "page_number": r["page_number"],
                            "page_id": r["page_id"], "bbox": r["bbox"]}
    return out


def node_neighbourhood(version_id: str, kind: str, node_id: str, depth: int = 1, families: list[str] | None = None,
                       tiers: list[str] | None = None, statuses: list[str] | None = None,
                       max_nodes: int | None = None) -> dict:
    """Bounded neighbourhood of one node (eidos.graph.neighbors). families -> edge type allowlist; tiers are
    filtered afterwards (nodes that lose all their edges are dropped, the centre always stays)."""
    from eidos.db.session import session_scope
    from eidos.graph import neighbors

    rel_types = None
    if families:
        fam = edge_families()
        rel_types = sorted({t for f in families for t in fam.get(f, [])}) or ["__none__"]
    st = tuple(statuses or ("confirmed", "candidate", "needs_review"))
    with session_scope() as s:
        nb = neighbors(s, [(kind, _uid(node_id))], version_id=_uid(version_id), rel_types=rel_types,
                       depth=max(1, min(2, int(depth))), max_nodes=int(max_nodes or ui_settings()[
                           "neighbourhood_max_nodes"]), statuses=st)
    fam_of = {t: f for f, ts in edge_families().items() for t in ts}
    edges = [e for e in nb["edges"] if not tiers or e["tier"] in tiers]
    keep = {_uid(node_id)} | {e["src_id"] for e in edges} | {e["tgt_id"] for e in edges}
    nodes = {nid: d for nid, d in nb["nodes"].items() if nid in keep}
    labels = node_labels([(d["kind"], str(nid)) for nid, d in nodes.items()])
    out_nodes = []
    for nid, d in sorted(nodes.items(), key=lambda t: (t[1]["depth"], t[1]["kind"], str(t[0]))):
        lab = labels.get(str(nid), {})
        out_nodes.append({"id": str(nid), "kind": d["kind"], "depth": d["depth"], "hub": bool(d.get("hub")),
                          "label": lab.get("label") or d["kind"], "detail": lab.get("detail"),
                          "page_number": lab.get("page_number"), "page_id": lab.get("page_id"),
                          "bbox": lab.get("bbox")})
    out_edges = [{"id": str(e["id"]), "rel_type": e["rel_type"], "family": fam_of.get(e["rel_type"], "other"),
                  "src_id": str(e["src_id"]), "src_kind": e["src_kind"], "tgt_id": str(e["tgt_id"]),
                  "tgt_kind": e["tgt_kind"], "tier": e["tier"], "status": e["status"], "method": e["method"],
                  "confidence": e["confidence"], "origin": e["origin"]}
                 for e in sorted(edges, key=lambda e: (e["rel_type"], str(e["id"])))]
    return {"center": str(node_id), "center_kind": kind, "nodes": out_nodes, "edges": out_edges,
            "truncated": nb["truncated"]}


def edge_detail(edge_id: str) -> dict | None:
    """Stored edge (graph_edges) or entity relationship with its evidence (page, bbox, text); structural edges
    have no evidence rows - the endpoints' own locations are returned instead."""
    e = _rows("""SELECT g.id, g.rel_type, g.src_kind, g.src_id, g.tgt_kind, g.tgt_id, g.method, g.tier, g.confidence,
                        g.status, g.stage, g.qualifier, g.attributes, g.also_seen, g.page_id, 'stored' AS origin
                 FROM graph_edges g WHERE g.id = :edge_id""", edge_id=edge_id)
    if e:
        d = e[0]
        d["evidence"] = _rows("""
            SELECT x.id AS evidence_id, x.evidence_type, x.bbox_normalized, x.source_text, x.source_crop_uri, x.rule,
                   x.page_id, p.page_number, p.image_uri
            FROM graph_edge_evidence x LEFT JOIN pages p ON p.id = x.page_id WHERE x.edge_id = :edge_id
            ORDER BY p.page_number NULLS LAST, x.id""", edge_id=edge_id)
    else:
        r = _rows("""SELECT a.* FROM graph_edges_all a WHERE a.id = :edge_id LIMIT 1""", edge_id=edge_id)
        if not r:
            return None
        d = {**r[0], "stage": None, "qualifier": None, "attributes": {}, "also_seen": [], "page_id": None}
        d["evidence"] = _rows("""
            SELECT x.id AS evidence_id, x.evidence_type, x.bbox_normalized, x.source_text, x.source_crop_uri,
                   NULL AS rule, x.page_id, p.page_number, p.image_uri
            FROM relationship_evidence x LEFT JOIN pages p ON p.id = x.page_id WHERE x.relationship_id = :edge_id
            ORDER BY p.page_number NULLS LAST, x.id""", edge_id=edge_id)
    ends = node_labels([(d["src_kind"], d["src_id"]), (d["tgt_kind"], d["tgt_id"])])
    d["src"] = {"kind": d["src_kind"], "id": d["src_id"], **ends.get(d["src_id"], {})}
    d["tgt"] = {"kind": d["tgt_kind"], "id": d["tgt_id"], **ends.get(d["tgt_id"], {})}
    if not d["evidence"]:  # fall back to the endpoints' own locations (structural edges)
        d["evidence"] = [{"evidence_id": None, "evidence_type": "endpoint", "bbox_normalized": end.get("bbox"),
                          "source_text": end.get("label"), "source_crop_uri": None, "rule": None,
                          "page_id": end.get("page_id"), "page_number": end.get("page_number"), "image_uri": None}
                         for end in (d["src"], d["tgt"]) if end.get("page_number") is not None]
    return d


# ------------------------------------------------------------------------------------------------ DOT
def _esc(s) -> str:
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def to_dot(nb: dict, dark: bool = True) -> str:
    """Neighbourhood -> Graphviz DOT. Node colour by kind; AMBIGUOUS edges dotted red, candidate / needs_review
    dashed, rejected grey; hubs get a double border; the centre a thick teal one."""
    fg, bg, edge = ("#e6e9ec", "transparent", "#8b949e") if dark else ("#1f2328", "white", "#57606a")
    lines = ["digraph G {",
             f'  graph [rankdir=LR, bgcolor="{bg}", fontcolor="{fg}", fontname="Helvetica", pad=0.3, nodesep=0.3];',
             (f'  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=10, fontcolor="{fg}", '
             f'fillcolor="#1c2228", color="{edge}"];'),
             f'  edge [fontname="Helvetica", fontsize=8, color="{edge}", fontcolor="{fg}", arrowsize=0.6];']
    for n in nb["nodes"]:
        col = hex_color(color_for(n["kind"]))
        lab = _esc(str(n["label"])[:40]) + "\\n(" + _esc(n["kind"] + (f" · p.{n['page_number']}"
                                                                       if n.get("page_number") else "")) + ")"
        extra = ', penwidth=2.5, color="#3cc9b5"' if n["id"] == nb.get("center") else f', color="{col}"'
        if n.get("hub"):
            extra += ", peripheries=2"
        lines.append(f'  "{n["id"]}" [label="{lab}"{extra}];')
    for e in nb["edges"]:
        style = ""
        if e["tier"] == "AMBIGUOUS":
            style = ', style=dotted, color="#d0603a"'
        elif e["status"] in ("candidate", "needs_review"):
            style = ", style=dashed"
        elif e["status"] == "rejected":
            style = ', style=dotted, color="#6e7681"'
        lines.append(f'  "{e["src_id"]}" -> "{e["tgt_id"]}" [label="{_esc(e["rel_type"])}"{style}];')
    lines.append("}")
    return "\n".join(lines)
