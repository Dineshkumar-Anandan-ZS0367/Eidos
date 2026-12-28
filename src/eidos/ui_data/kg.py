"""Knowledge-graph explorer read model (click-to-expand canvas). Nothing is loaded up front.

    start_nodes(vid)                          pack root + its top sections (the TOC backbone entry point)
    node_card(vid, kind, id)                  everything the detail panel shows for one node
    relation_summary(vid, id)                 [{rel_type, dir, family, other_kind, total}] - counts only, no rows
    expand(vid, id, groups=None, limit, offsets, families)
                                              one page (limit) of neighbours per relationship group, plus a
                                              "more" stub per group that still has rows left

A *group* is (rel_type, direction) seen from the clicked node, e.g. ("BELONGS_TO_SECTION", "in") = the pages
of a document. Groups are paged with `limit` rows each, ordered by page / TOC order, then confirmed and most
confident first, so an 874-page section shows 12 pages and a "+862 more" stub that loads the next 12.

Cytoscape elements are produced by to_elements(): node data {id, label (display group), name (caption), kind,
...}, edge data {id, source, target, label (tier), name (relation)}.
"""

from __future__ import annotations

import json
from typing import Any

from eidos.ui_data.graph_explorer import edge_families, node_labels
from eidos.ui_data.read import _rows

DEFAULT_LIMIT = 12
MORE = "more"

# display groups (cytoscape label -> colour / icon in the view)
GROUPS = ["Pack", "Section", "Document", "Subsection", "Page", "Sheet", "View", "Region", "Title block",
          "Table", "Item", "Residual", "Entity", "Version", "More"]
_VIEW_REGION = {"view"}
_SHEET_REGION = {"drawing_area", "sheet"}
_TABLE_OBJECTS = {"table", "revision_table", "ref_dwg_table", "legend", "schedule", "computational_table"}
_TITLE_OBJECTS = {"title_block", "document_metadata"}
_VIEW_OBJECTS = {"drawing_view"}

# Double-click expands a node's *primary* groups; these (kind -> "REL|dir") are left to the side panel because
# they fan out to everything inside (all items of a document, all items on a page, all pages of the pack).
DEFAULT_SKIP: dict[str, set[str]] = {
    "toc_node": {"IN_SECTION|in"},
    "page": {"ON_PAGE|in", "PAGE_OF_DOCUMENT|out", "BELONGS_TO_SECTION|out"},
    "document_version": {"PAGE_OF_DOCUMENT|in"},
    "region": {"REGION_OF_PAGE|out"},
    "object": {"ON_PAGE|out", "IN_SECTION|out"},
}


def _rel_family() -> dict[str, str]:
    return {rel: fam for fam, rels in edge_families().items() for rel in rels}


# ---------------------------------------------------------------------------------------------- labels
def _label_rows(nodes: list[tuple[str, str]]) -> dict[str, dict]:
    """(kind, id) -> {name, group, detail, page_number, page_id, bbox} with a display group per node."""
    if not nodes:
        return {}
    base = {str(k): v for k, v in node_labels(nodes).items()}
    extra: dict[str, dict] = {}
    by_kind: dict[str, list[str]] = {}
    for k, i in nodes:
        by_kind.setdefault(k, []).append(str(i))
    if by_kind.get("toc_node"):
        for r in _rows("SELECT id, node_type, doc_number, title, start_page, end_page FROM toc_nodes "
                       "WHERE id = ANY(CAST(:ids AS uuid[]))", ids=by_kind["toc_node"]):
            extra[str(r["id"])] = {"group": {"pack": "Pack", "section": "Section", "document": "Document"}
                                   .get(r["node_type"], "Subsection"),
                                   "span": (r["start_page"], r["end_page"])}
    if by_kind.get("region"):
        for r in _rows("SELECT id, region_type, region_subtype FROM regions WHERE id = ANY(CAST(:ids AS uuid[]))",
                       ids=by_kind["region"]):
            g = "View" if r["region_type"] in _VIEW_REGION else (
                "Sheet" if r["region_type"] in _SHEET_REGION else (
                    "Residual" if (r["region_type"] or "").startswith("residual") else "Region"))
            extra[str(r["id"])] = {"group": g, "subtype": r["region_subtype"]}
    if by_kind.get("object"):
        for r in _rows("SELECT id, object_type FROM information_objects WHERE id = ANY(CAST(:ids AS uuid[]))",
                       ids=by_kind["object"]):
            t = r["object_type"] or ""
            g = ("Title block" if t in _TITLE_OBJECTS else "View" if t in _VIEW_OBJECTS
                 else "Table" if t in _TABLE_OBJECTS
                 else "Residual" if t.startswith("residual") else "Item")
            extra[str(r["id"])] = {"group": g}
    out = {}
    kind_of = {str(i): k for k, i in nodes}
    for i, k in kind_of.items():
        b = base.get(i, {})
        group = (extra.get(i) or {}).get("group") or {
            "page": "Page", "entity": "Entity", "table": "Table", "table_group": "Table", "row": "Table",
            "cell": "Table", "document_version": "Version"}.get(k, "Item")
        name = str(b.get("label") or k)
        out[i] = {"id": i, "kind": k, "group": group, "name": name[:60] + ("…" if len(name) > 60 else ""),
                  "full_name": name, "detail": b.get("detail"), "page_number": b.get("page_number"),
                  "page_id": str(b["page_id"]) if b.get("page_id") else None, "bbox": b.get("bbox"),
                  **{k2: v for k2, v in (extra.get(i) or {}).items() if k2 != "group"}}
    return out


# ---------------------------------------------------------------------------------------------- entry points
def start_nodes(version_id: str) -> dict:
    """TOC backbone entry: the pack node and its direct children (sections / front matter)."""
    root = _rows("SELECT id FROM toc_nodes WHERE document_version_id = :version_id AND parent_id IS NULL "
                 "ORDER BY order_index LIMIT 1", version_id=version_id)
    if not root:
        return {"nodes": [], "edges": [], "more": []}
    rid = str(root[0]["id"])
    out = expand(version_id, rid, groups=[("CHILD_SECTION_OF", "in")], limit=40)
    out["nodes"] = [*_label_rows([("toc_node", rid)]).values(), *out["nodes"]]
    return out


def relation_summary(version_id: str, node_id: str) -> list[dict]:
    """Counts per (relation, direction) around one node - cheap, no neighbour rows are loaded."""
    fam = _rel_family()
    rows = _rows("""
        SELECT rel_type, dir, other_kind, count(*) AS total FROM (
          SELECT rel_type, 'out' AS dir, tgt_kind AS other_kind FROM graph_edges_all
          WHERE src_id = CAST(:nid AS uuid) AND document_version_id = :version_id
          UNION ALL
          SELECT rel_type, 'in', src_kind FROM graph_edges_all
          WHERE tgt_id = CAST(:nid AS uuid) AND document_version_id = :version_id) q
        GROUP BY rel_type, dir, other_kind ORDER BY rel_type, dir""", nid=node_id, version_id=version_id)
    return [{**r, "family": fam.get(r["rel_type"], "other")} for r in rows]


def primary_groups(version_id: str, kind: str, node_id: str, families: list[str] | None = None) -> list[tuple]:
    """Groups a double-click loads: every group of the node except the fan-out ones in DEFAULT_SKIP."""
    skip = DEFAULT_SKIP.get(kind, set())
    fam = set(families) if families else None
    return [(r["rel_type"], r["dir"]) for r in relation_summary(version_id, node_id)
            if f"{r['rel_type']}|{r['dir']}" not in skip and (fam is None or r["family"] in fam)]


def expand(version_id: str, node_id: str, *, groups: list[tuple[str, str]] | None = None,
           limit: int = DEFAULT_LIMIT, offsets: dict[str, int] | None = None,
           families: list[str] | None = None) -> dict:
    """Neighbours of one node, one page (`limit`) per relationship group.

    groups   only these (rel_type, dir) groups (None = all groups allowed by `families`)
    offsets  {"REL|dir": n} rows already shown per group (for "more" stubs)
    Returns {"nodes": [...], "edges": [...], "more": [{rel_type, dir, remaining, offset}]}."""
    fam = _rel_family()
    allowed = None
    if families:
        allowed = [r for r, f in fam.items() if f in set(families)]
    rows = _rows("""
        WITH e AS (
          SELECT g.id, g.rel_type, g.tier, g.status, g.confidence, g.origin, 'out' AS dir,
                 g.src_id, g.tgt_id, g.tgt_kind AS okind, g.tgt_id AS oid
          FROM graph_edges_all g WHERE g.src_id = CAST(:nid AS uuid) AND g.document_version_id = :version_id
          UNION ALL
          SELECT g.id, g.rel_type, g.tier, g.status, g.confidence, g.origin, 'in',
                 g.src_id, g.tgt_id, g.src_kind, g.src_id
          FROM graph_edges_all g WHERE g.tgt_id = CAST(:nid AS uuid) AND g.document_version_id = :version_id
        ), f AS (
          SELECT e.* FROM e
          WHERE (CAST(:groups AS jsonb) IS NULL OR (e.rel_type || '|' || e.dir) IN
                  (SELECT jsonb_array_elements_text(CAST(:groups AS jsonb))))
            AND (CAST(:allowed AS jsonb) IS NULL OR e.rel_type IN
                  (SELECT jsonb_array_elements_text(CAST(:allowed AS jsonb))))
        ), r AS (
          SELECT f.*, count(*) OVER (PARTITION BY f.rel_type, f.dir) AS total,
                 row_number() OVER (PARTITION BY f.rel_type, f.dir ORDER BY
                   coalesce(p.page_number, t.start_page, op.page_number, rp.page_number, 0),
                   coalesce(t.order_index, 0),
                   coalesce((o.bbox_normalized->>'y0')::float, (rg.bbox_normalized->>'y0')::float, 0),
                   (f.status = 'confirmed') DESC, f.confidence DESC NULLS LAST, f.oid) AS rn
          FROM f
          LEFT JOIN pages p ON f.okind = 'page' AND p.id = f.oid
          LEFT JOIN toc_nodes t ON f.okind = 'toc_node' AND t.id = f.oid
          LEFT JOIN information_objects o ON f.okind = 'object' AND o.id = f.oid
          LEFT JOIN pages op ON op.id = o.page_id
          LEFT JOIN regions rg ON f.okind = 'region' AND rg.id = f.oid
          LEFT JOIN pages rp ON rp.id = rg.page_id
        )
        SELECT * FROM r
        WHERE rn > coalesce(CAST(CAST(:offsets AS jsonb) ->> (rel_type || '|' || dir) AS int), 0)
          AND rn <= coalesce(CAST(CAST(:offsets AS jsonb) ->> (rel_type || '|' || dir) AS int), 0) + :lim
        ORDER BY rel_type, dir, rn""",
        nid=node_id, version_id=version_id, lim=int(limit),
        groups=json.dumps([f"{r}|{d}" for r, d in groups]) if groups else None,
        allowed=json.dumps(allowed) if allowed is not None else None,
        offsets=json.dumps(offsets or {}))
    labels = _label_rows([(r["okind"], str(r["oid"])) for r in rows])
    nodes = {i: n for i, n in labels.items()}
    edges, more, seen_groups = [], [], {}
    for r in rows:
        edges.append({"id": str(r["id"]), "source": str(r["src_id"]), "target": str(r["tgt_id"]),
                      "rel_type": r["rel_type"], "tier": r["tier"], "status": r["status"],
                      "confidence": r["confidence"], "origin": r["origin"],
                      "family": fam.get(r["rel_type"], "other")})
        key = f"{r['rel_type']}|{r['dir']}"
        seen_groups[key] = (int(r["total"]), int(r["rn"]), r["okind"])
    for key, (total, last_rn, okind) in seen_groups.items():
        if total > last_rn:
            rel, d = key.split("|")
            more.append({"rel_type": rel, "dir": d, "remaining": total - last_rn, "offset": last_rn,
                         "other_kind": okind})
    return {"nodes": list(nodes.values()), "edges": edges, "more": more}


# ---------------------------------------------------------------------------------------------- detail
def node_card(version_id: str, kind: str, node_id: str) -> dict:
    """Detail panel data: label/group, the row's main fields, where it is (page, bbox, image), section path,
    relationship counts."""
    lab = _label_rows([(kind, node_id)]).get(str(node_id), {"id": node_id, "kind": kind, "name": kind,
                                                            "group": "Item"})
    fields: dict[str, Any] = {}
    text = None
    if kind == "toc_node":
        r = _rows("""SELECT node_type, doc_number, revision, title, doc_kind, discipline, start_page, end_page,
                            pack_start_page, pack_end_page, source, verification_status, confidence, summary,
                            key_terms FROM toc_nodes WHERE id = :node_id""", node_id=node_id)
        if r:
            r = r[0]
            text = r.pop("summary")
            fields = {**r, "pages": (f"{r['start_page']}–{r['end_page']}" if r["start_page"] else None)}
            fields["page_count"] = _rows("SELECT count(*) AS n FROM page_sections WHERE toc_node_id = :node_id",
                                         node_id=node_id)[0]["n"]
    elif kind == "page":
        r = _rows("""SELECT page_number, pack_page_number, printed_label, page_family, text_layer, width, height,
                            image_uri FROM pages WHERE id = :node_id""", node_id=node_id)
        if r:
            fields = r[0]
            cov = _rows("SELECT stage, state, metrics FROM page_coverage WHERE page_id = :node_id "
                        "AND stage = 'coverage'", node_id=node_id)
            if cov:
                m = cov[0]["metrics"] or {}
                fields["coverage"] = cov[0]["state"]
                fields["word_coverage"] = m.get("word_coverage_extracted", m.get("word_coverage"))
    elif kind == "region":
        r = _rows("""SELECT region_type, region_subtype, label, detector, confidence, metadata FROM regions
                     WHERE id = :node_id""", node_id=node_id)
        if r:
            md = r[0].pop("metadata") or {}
            fields = {**r[0], **{k: md[k] for k in ("view_id", "scale", "status", "signals", "score") if k in md}}
    elif kind == "object":
        r = _rows("""SELECT object_type, observed_type, object_subtype, title, content_text, structured_content,
                            extraction_method, confidence, status, source_ref FROM information_objects
                     WHERE id = :node_id""", node_id=node_id)
        if r:
            r = r[0]
            text = r.pop("content_text")
            fields = r
    elif kind == "entity":
        r = _rows("""SELECT entity_type, canonical_identifier, canonical_name, description, resolution_status,
                            occurrence_count, attributes FROM entities WHERE id = :node_id""", node_id=node_id)
        if r:
            fields = r[0]
    elif kind in ("table", "table_group"):
        r = (_rows("SELECT title, n_rows, n_cols, fragment_index, repeated_header, table_summary "
                   "FROM extracted_tables WHERE id = :node_id", node_id=node_id) if kind == "table" else
             _rows("SELECT title, table_kind, n_fragments, first_page, last_page, method, confidence "
                   "FROM table_groups WHERE id = :node_id", node_id=node_id))
        if r:
            fields = r[0]
            text = fields.pop("table_summary", None)
    image_uri = None
    if lab.get("page_id"):
        im = _rows("SELECT image_uri FROM pages WHERE id = :page_id", page_id=lab["page_id"])
        image_uri = im[0]["image_uri"] if im else None
    elif kind == "page":
        image_uri = fields.get("image_uri")
    return {**lab, "fields": {k: v for k, v in fields.items() if v not in (None, "", [], {})},
            "text": text, "image_uri": image_uri, "relations": relation_summary(version_id, node_id)}


# ---------------------------------------------------------------------------------------------- canvas
def more_stub(parent_id: str, m: dict) -> dict:
    """A clickable placeholder node for the rest of one relationship group."""
    sid = f"{MORE}|{parent_id}|{m['rel_type']}|{m['dir']}|{m['offset']}"
    noun = {"page": "pages", "object": "items", "region": "regions", "toc_node": "sections",
            "entity": "entities"}.get(m.get("other_kind"), "more")
    return {"node": {"id": sid, "kind": MORE, "group": "More", "name": f"+{m['remaining']} {noun}",
                     "full_name": f"{m['remaining']} more via {m['rel_type']} ({m['dir']})", "parent": parent_id,
                     "rel_type": m["rel_type"], "dir": m["dir"], "offset": m["offset"]},
            "edge": {"id": f"e|{sid}", "source": parent_id if m["dir"] == "out" else sid,
                     "target": sid if m["dir"] == "out" else parent_id, "rel_type": m["rel_type"],
                     "tier": "MORE", "status": "confirmed", "confidence": None, "origin": "stub",
                     "family": "more"}}


def parse_stub(stub_id: str) -> dict | None:
    parts = stub_id.split("|")
    if len(parts) != 5 or parts[0] != MORE:
        return None
    return {"parent": parts[1], "rel_type": parts[2], "dir": parts[3], "offset": int(parts[4])}


def short_rel(rel: str) -> str:
    return rel.replace("_", " ").lower()


# containment links: child -> parent (src is the child) and parent -> child (src is the parent)
CHILD_TO_PARENT = {"REGION_OF_PAGE", "CHILD_REGION_OF", "ON_PAGE", "IN_REGION", "PART_OF_OBJECT", "IN_SECTION",
                   "BELONGS_TO_SECTION", "CHILD_SECTION_OF", "CHILD_VIEW_OF", "ROW_OF_TABLE", "CELL_OF_ROW",
                   "TABLE_OF_OBJECT", "FRAGMENT_OF_TABLE", "PAGE_OF_DOCUMENT"}
PARENT_TO_CHILD = {"HAS_VIEW", "HAS_LIST_ITEM"}


def tidy_edges(edges: list[dict]) -> list[dict]:
    """Readable canvas: (1) one link per node pair - a stored (evidence-backed) link wins over a structural one,
    so HAS_VIEW hides the mirror CHILD_REGION_OF; (2) a containment shortcut is hidden when the canvas already
    shows the two-step path (view -> sheet -> page hides view -> page). Nothing is deleted, only not drawn."""
    by_pair: dict[frozenset, dict] = {}
    for e in edges:
        k = frozenset((e["source"], e["target"]))
        cur = by_pair.get(k)
        rank = (e.get("origin") == "stored", e.get("rel_type") not in CHILD_TO_PARENT)
        if cur is None or rank > (cur.get("origin") == "stored", cur.get("rel_type") not in CHILD_TO_PARENT):
            by_pair[k] = e
    kept = list(by_pair.values())
    parent: set[tuple[str, str]] = set()
    for e in kept:
        if e["rel_type"] in CHILD_TO_PARENT:
            parent.add((e["source"], e["target"]))
        elif e["rel_type"] in PARENT_TO_CHILD:
            parent.add((e["target"], e["source"]))
    children_of: dict[str, set[str]] = {}
    for c, p in parent:
        children_of.setdefault(c, set()).add(p)

    def shortcut(c: str, p: str) -> bool:
        return any(p in children_of.get(w, ()) for w in children_of.get(c, ()) if w not in (c, p))

    out = []
    for e in kept:
        if e["rel_type"] in CHILD_TO_PARENT and shortcut(e["source"], e["target"]):
            continue
        if e["rel_type"] in PARENT_TO_CHILD and shortcut(e["target"], e["source"]):
            continue
        out.append(e)
    return out


def to_elements(nodes: dict[str, dict], edges: dict[str, dict], tidy: bool = True) -> dict:
    """Canvas state -> cytoscape elements (kg_canvas component). Edges whose endpoints are not on the canvas are
    dropped; with tidy, duplicate and shortcut links are not drawn (tidy_edges). Node data: id, group, name,
    full, detail, page, kind. Edge data: id, source, target, name, tier."""
    ns = [{"data": {"id": n["id"], "group": n["group"], "name": n["name"], "kind": n["kind"],
                    "full": n.get("full_name") or n["name"], "detail": n.get("detail"),
                    "page": n.get("page_number")}} for n in nodes.values()]
    live = [e for e in edges.values() if e["source"] in nodes and e["target"] in nodes]
    if tidy:
        live = tidy_edges(live)
    es = []
    for e in live:
        tier = e.get("tier") or "EXTRACTED"
        es.append({"data": {"id": e["id"], "source": e["source"], "target": e["target"],
                            "tier": tier if tier in ("EXTRACTED", "INFERRED", "AMBIGUOUS", "MORE") else "EXTRACTED",
                            "name": short_rel(e["rel_type"]), "rel_type": e["rel_type"],
                            "status": e.get("status")}})
    return {"nodes": ns, "edges": es}
