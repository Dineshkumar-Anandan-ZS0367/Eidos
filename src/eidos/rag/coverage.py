"""Evidence coverage of one document version (SQL only - Qdrant is never asked):

- text: points of the text / TOC collections (vector_index_references reached through information_objects,
  toc_nodes or entities - text rows have no version column), by collection / representation / status, pages
  with and without a text vector;
- visual: ledger rows (document_version_id + unit_kind page_image | view_crop) by unit kind and status, pages
  with and without an indexed page image;
- crops: view_crop units vs view regions;
- failed / skipped units with their last_error, stale units (status stale, or config_hash different from the
  current one when given);
- page_coverage rows of stage visual_index.
Per-page lists are capped (`max_list`)."""

from __future__ import annotations

import uuid
from collections import defaultdict

from sqlalchemy import text
from sqlalchemy.orm import Session

STATUSES = ("indexed", "failed", "skipped", "not_applicable", "stale")
VIEW_REGION_TYPES = ("view",)


def _uuid(v) -> uuid.UUID:
    return v if isinstance(v, uuid.UUID) else uuid.UUID(str(v))


def _scope_pages(s: Session, version_id: uuid.UUID, scope: dict | None) -> list[tuple[uuid.UUID, int]]:
    scope = scope or {}
    conds, params = ["p.document_version_id = :v"], {"v": version_id}
    if scope.get("page_ids"):
        conds.append("p.id = ANY(:pids)")
        params["pids"] = [_uuid(p) for p in scope["page_ids"]]
    if scope.get("page_range"):
        a, b = scope["page_range"]
        conds.append("p.page_number BETWEEN :pa AND :pb")
        params.update(pa=int(a), pb=int(b))
    if scope.get("toc_node_ids"):
        from eidos.query.retrieval import build_scope

        sc = build_scope(s, list(scope["toc_node_ids"]))
        conds.append("p.id = ANY(:tpids)")
        params["tpids"] = sc.page_ids or [uuid.uuid4()]
    return [(r[0], r[1]) for r in s.execute(text(
        f"SELECT p.id, p.page_number FROM pages p WHERE {' AND '.join(conds)} ORDER BY p.page_number"), params)]


def get_coverage(version_id, scope: dict | None = None, current_config_hash: str | None = None, *,
                 s: Session | None = None, max_list: int = 200, view_region_types=VIEW_REGION_TYPES) -> dict:
    """scope: {page_ids | page_range: [a, b] | toc_node_ids} (optional). Returns the coverage dict."""
    if s is None:
        from eidos.db.session import session_scope

        with session_scope() as sess:
            return get_coverage(version_id, scope, current_config_hash, s=sess, max_list=max_list,
                                view_region_types=view_region_types)
    v = _uuid(version_id)
    pages = _scope_pages(s, v, scope)
    pids = [p for p, _ in pages]
    pno = dict(pages)
    scoped = bool(scope and any(scope.get(k) for k in ("page_ids", "page_range", "toc_node_ids")))
    P = {"v": v, "pids": pids or [uuid.uuid4()]}

    # ---- text vectors
    by_col: dict = defaultdict(lambda: defaultdict(int))
    by_rep: dict = defaultdict(int)
    by_status: dict = defaultdict(int)
    kinds = {"object": 0, "toc_node": 0, "entity": 0}
    for col, rep, st, kind, n in s.execute(text("""
            SELECT r.qdrant_collection, r.representation, r.indexing_status,
                   CASE WHEN r.information_object_id IS NOT NULL THEN 'object'
                        WHEN r.toc_node_id IS NOT NULL THEN 'toc_node' ELSE 'entity' END, count(*)
            FROM vector_index_references r
            LEFT JOIN information_objects io ON io.id = r.information_object_id
            LEFT JOIN toc_nodes t ON t.id = r.toc_node_id
            LEFT JOIN entities e ON e.id = r.entity_id
            WHERE r.unit_kind IS NULL AND (
                  (io.document_version_id = :v AND (NOT :scoped OR io.page_id = ANY(:pids)))
               OR (NOT :scoped AND r.information_object_id IS NULL AND t.document_version_id = :v)
               OR (NOT :scoped AND r.information_object_id IS NULL AND r.toc_node_id IS NULL
                   AND e.document_version_id = :v))
            GROUP BY 1, 2, 3, 4"""), {**P, "scoped": scoped}):
        by_col[col][st] += n
        by_rep[rep] += n
        by_status[st] += n
        kinds[kind] += n
    text_pages = {r[0] for r in s.execute(text("""
        SELECT DISTINCT io.page_id FROM vector_index_references r
        JOIN information_objects io ON io.id = r.information_object_id
        WHERE r.unit_kind IS NULL AND r.indexing_status = 'indexed' AND io.document_version_id = :v
          AND io.page_id = ANY(:pids)"""), P)}
    obj_pages = {r[0] for r in s.execute(text(
        "SELECT DISTINCT page_id FROM information_objects WHERE document_version_id = :v AND page_id = ANY(:pids)"),
        P)}
    no_text = [pno[p] for p in pids if p not in text_pages]
    text_out = {
        "points": sum(by_status.values()), "by_collection": {k: dict(v) for k, v in by_col.items()},
        "by_representation": dict(by_rep), "by_status": dict(by_status), "by_source": kinds,
        "pages_with_text_vectors": len(text_pages), "pages_with_objects": len(obj_pages),
        "pages_without_text_vectors": no_text[:max_list], "pages_without_text_vectors_count": len(no_text),
    }

    # ---- visual units (ledger columns)
    stale_cond = "r.indexing_status = 'stale'"
    params = dict(P)
    if current_config_hash:
        stale_cond += " OR (r.indexing_status = 'indexed' AND r.config_hash IS DISTINCT FROM :h)"
        params["h"] = current_config_hash
    vis_where = "r.document_version_id = :v AND r.unit_kind IS NOT NULL AND (r.page_id IS NULL OR r.page_id = ANY(:pids))"
    if scoped:
        vis_where = "r.document_version_id = :v AND r.unit_kind IS NOT NULL AND r.page_id = ANY(:pids)"
    by_unit: dict = {}
    for unit, st, n, nvec in s.execute(text(f"""
            SELECT r.unit_kind, r.indexing_status, count(*), coalesce(sum(r.vector_count), 0)
            FROM vector_index_references r WHERE {vis_where} GROUP BY 1, 2"""), params):
        u = by_unit.setdefault(unit, {**{k: 0 for k in STATUSES}, "total": 0, "vectors": 0})
        u[st] = u.get(st, 0) + n
        u["total"] += n
        u["vectors"] += int(nvec)

    def unit_rows(cond: str) -> list[dict]:
        return [{"page_id": str(r[0]) if r[0] else None, "page_number": r[1], "region_id": str(r[2]) if r[2] else None,
                 "unit_kind": r[3], "status": r[4], "attempts": r[5], "last_error": r[6], "config_hash": r[7],
                 "collection": r[8]}
                for r in s.execute(text(f"""
                    SELECT r.page_id, p.page_number, r.region_id, r.unit_kind, r.indexing_status, r.attempts,
                           r.last_error, r.config_hash, r.qdrant_collection
                    FROM vector_index_references r LEFT JOIN pages p ON p.id = r.page_id
                    WHERE {vis_where} AND ({cond})
                    ORDER BY p.page_number NULLS LAST, r.unit_kind, r.region_id NULLS FIRST LIMIT :lim"""),
                    {**params, "lim": int(max_list)})]

    def unit_count(cond: str) -> int:
        return int(s.execute(text(f"SELECT count(*) FROM vector_index_references r WHERE {vis_where} AND ({cond})"),
                             params).scalar() or 0)

    vis_pages = {r[0] for r in s.execute(text(f"""
        SELECT DISTINCT r.page_id FROM vector_index_references r
        WHERE {vis_where} AND r.unit_kind = 'page_image' AND r.indexing_status = 'indexed'"""), params)}
    no_vis = [pno[p] for p in pids if p not in vis_pages]
    visual_out = {
        "units": sum(u["total"] for u in by_unit.values()), "by_unit_kind": by_unit,
        "pages_with_page_image": len(vis_pages), "pages_without_page_image": no_vis[:max_list],
        "pages_without_page_image_count": len(no_vis),
        "collections": sorted({r[0] for r in s.execute(text(
            f"SELECT DISTINCT r.qdrant_collection FROM vector_index_references r WHERE {vis_where}"), params)}),
    }
    view_regions = int(s.execute(text("""
        SELECT count(*) FROM regions r WHERE r.document_version_id = :v AND r.page_id = ANY(:pids)
          AND r.region_type = ANY(:vt)"""), {**P, "vt": list(view_region_types)}).scalar() or 0)
    vc = by_unit.get("view_crop") or {}
    crops = {"view_regions": view_regions, "view_crops_indexed": vc.get("indexed", 0),
             "view_crops_failed": vc.get("failed", 0), "view_crops_skipped": vc.get("skipped", 0),
             "regions_with_stored_crop": int(s.execute(text(
                 "SELECT count(*) FROM regions r WHERE r.document_version_id = :v AND r.page_id = ANY(:pids) "
                 "AND r.crop_uri IS NOT NULL"), P).scalar() or 0)}

    # ---- page_coverage (stage visual_index)
    pc_states: dict = defaultdict(int)
    pc_rows = []
    for pid, page_number, state, metrics, gaps in s.execute(text("""
            SELECT c.page_id, p.page_number, c.state, c.metrics, c.gaps FROM page_coverage c
            JOIN pages p ON p.id = c.page_id
            WHERE c.document_version_id = :v AND c.stage = 'visual_index' AND c.page_id = ANY(:pids)
            ORDER BY p.page_number"""), P):
        pc_states[state] += 1
        if state != "complete" and len(pc_rows) < max_list:
            pc_rows.append({"page_id": str(pid), "page_number": page_number, "state": state, "metrics": metrics,
                            "gaps": (gaps or [])[:5]})

    return {
        "document_version_id": str(v), "scope": scope or None, "pages_total": len(pids),
        "current_config_hash": current_config_hash,
        "text": text_out, "visual": visual_out, "crops": crops,
        "failed": {"count": unit_count("r.indexing_status = 'failed'"),
                   "units": unit_rows("r.indexing_status = 'failed'")},
        "skipped": {"count": unit_count("r.indexing_status = 'skipped'"),
                    "units": unit_rows("r.indexing_status = 'skipped'")},
        "stale": {"count": unit_count(stale_cond), "units": unit_rows(stale_cond)},
        "page_coverage": {"stage": "visual_index", "by_state": dict(pc_states),
                          "pages_recorded": sum(pc_states.values()), "not_complete": pc_rows},
        "max_list": max_list,
    }
