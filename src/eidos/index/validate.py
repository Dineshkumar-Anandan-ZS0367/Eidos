"""validate stage: coverage + consistency report (JSON in storage + summary in version.stage_status)."""

from __future__ import annotations

import logging
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime

from sqlalchemy import exists, func, select, text
from sqlalchemy.orm import Session

from eidos.db.models import (
    DocumentReference,
    DocumentVersion,
    ExtractedTable,
    InformationObject,
    ObjectEvidence,
    Page,
    PageAsset,
    Region,
    Relationship,
    RelationshipEvidence,
    TableCell,
    TableRow,
    TocNode,
    VectorIndexReference,
)
from eidos.db.session import session_scope
from eidos.geometry import valid
from eidos.graph import NODE_KINDS, edge_types
from eidos.index.config import area_settings, profile_key_for_version
from eidos.index.qdrant_store import count as q_count
from eidos.index.qdrant_store import get_client, make_filter, match, scroll_ids
from eidos.pipeline.stages import StageResult
from eidos.storage import FileStorage, get_storage, keys

log = logging.getLogger(__name__)


def _version_refs(s: Session, version_id) -> dict[str, set[str]]:
    """collection -> point ids of vector refs belonging to this version (text: via object / toc node / entity;
    visual units: via the ledger column document_version_id)."""
    rows = s.execute(text("""
        SELECT r.qdrant_collection, r.qdrant_point_id::text
        FROM vector_index_references r
        LEFT JOIN information_objects io ON io.id = r.information_object_id
        LEFT JOIN toc_nodes t ON t.id = r.toc_node_id
        LEFT JOIN entities e ON e.id = r.entity_id
        WHERE io.document_version_id = :v OR (r.information_object_id IS NULL AND t.document_version_id = :v)
           OR (r.information_object_id IS NULL AND r.toc_node_id IS NULL AND e.document_version_id = :v)
           OR (r.unit_kind IS NOT NULL AND r.document_version_id = :v AND r.indexing_status IN ('indexed', 'stale'))
    """), {"v": version_id}).all()
    out: dict[str, set[str]] = defaultdict(set)
    for col, pid in rows:
        out[col].add(pid)
    return out


def _table_grid_issues(s: Session, version_id) -> tuple[int, int, list[dict]]:
    tables = s.execute(select(ExtractedTable.id, ExtractedTable.n_rows, ExtractedTable.n_cols, Page.page_number)
                       .join(Page, Page.id == ExtractedTable.page_id)
                       .where(Page.document_version_id == version_id)).all()
    bad, examples = 0, []
    for tid, n_rows, n_cols, pno in tables:
        problems = []
        rows = s.execute(select(TableRow.row_index).where(TableRow.table_id == tid)).scalars().all()
        cells = s.execute(select(TableCell.row_index, TableCell.column_index, TableCell.row_span,
                                 TableCell.col_span).where(TableCell.table_id == tid)).all()
        if n_rows and rows and len(set(rows)) != n_rows:
            problems.append(f"{len(set(rows))} rows stored, table says {n_rows}")
        if cells:
            seen = Counter((r, c) for r, c, _, _ in cells)
            dup = [k for k, v in seen.items() if v > 1]
            if dup:
                problems.append(f"{len(dup)} duplicate cell positions")
            out_of = [1 for r, c, rs, cs in cells
                      if (n_cols and (c < 0 or c + max(cs or 1, 1) > n_cols))
                      or (n_rows and (r < 0 or r + max(rs or 1, 1) > n_rows))]
            if out_of:
                problems.append(f"{len(out_of)} cells outside the {n_rows}x{n_cols} grid")
            if n_cols:
                covered = defaultdict(int)
                for r, c, rs, cs in cells:
                    for rr in range(r, r + max(rs or 1, 1)):
                        covered[rr] += max(cs or 1, 1)
                uneven = [r for r, w in covered.items() if w != n_cols]
                if uneven:
                    problems.append(f"{len(uneven)} rows whose cells do not span {n_cols} columns")
        if problems:
            bad += 1
            examples.append({"table_id": str(tid), "page_number": pno, "problems": problems})
    return len(tables), bad, examples


# ------------------------------------------------------------------------------------- graph / coverage checks
def _check(rows: list, max_ex: int, fmt) -> dict:
    return {"count": len(rows), "examples": [fmt(r) for r in rows[:max_ex]]}


def _inside(child: dict | None, parent: dict | None, tol: float) -> bool:
    if not _valid(child) or not _valid(parent):
        return True  # invalid boxes are reported by the bbox checks
    return (child["x0"] >= parent["x0"] - tol and child["y0"] >= parent["y0"] - tol
            and child["x1"] <= parent["x1"] + tol and child["y1"] <= parent["y1"] + tol)


def graph_checks(s: Session, version_id, cfg: dict, max_ex: int = 20) -> dict:
    """Lossless-accounting and graph-consistency checks (each {count, examples}). Thresholds: validate cfg keys,
    else ruleset coverage_params."""
    from eidos.coverage.stage import RESIDUAL, coverage_params

    cp = coverage_params(s, profile_key_for_version(version_id, s), cfg.get("coverage"))
    thr = float(cfg.get("word_coverage_min", cp["word_coverage_min"]))
    tol = float(cfg.get("region_parent_tolerance", cp.get("region_parent_tolerance", 0.01)))
    ok_families = list(cp.get("no_object_ok_families") or [])
    callout_types = list(cp.get("view_ref_callout_types") or ["callout"])
    callout_subtypes = list(cp.get("view_ref_callout_subtypes") or ["view_ref"])
    P = {"v": version_id}

    def q(sql: str, **kw):
        return s.execute(text(sql), {**P, **kw}).all()

    out: dict[str, dict] = {}
    out["pages_without_objects"] = _check(q("""
        SELECT p.page_number, p.page_family FROM pages p
        WHERE p.document_version_id = :v AND NOT (coalesce(p.page_family, '') = ANY(:ok))
          AND NOT EXISTS (SELECT 1 FROM information_objects o WHERE o.page_id = p.id AND o.object_type <> :res)
        ORDER BY p.page_number""", ok=ok_families, res=RESIDUAL), max_ex,
        lambda r: {"page_number": r[0], "page_family": r[1]})
    out["pages_without_coverage"] = _check(q("""
        SELECT p.page_number FROM pages p WHERE p.document_version_id = :v
          AND NOT EXISTS (SELECT 1 FROM page_coverage c WHERE c.page_id = p.id AND c.stage = 'coverage')
        ORDER BY p.page_number"""), max_ex, lambda r: r[0])
    cov = q("""
        SELECT p.page_number, c.state, c.metrics FROM page_coverage c JOIN pages p ON p.id = c.page_id
        WHERE c.document_version_id = :v AND c.stage = 'coverage' ORDER BY p.page_number""")

    def metric(m, k, default=1.0):
        try:
            return float((m or {}).get(k, default))
        except (TypeError, ValueError):
            return default

    low = [r for r in cov if metric(r[2], "words_total", 0) > 0 and metric(r[2], "word_coverage_extracted") < thr]
    out["low_word_coverage"] = {**_check(low, max_ex, lambda r: {
        "page_number": r[0], "word_coverage_extracted": metric(r[2], "word_coverage_extracted"),
        "words_total": int(metric(r[2], "words_total", 0)), "words_residual": int(metric(r[2], "words_residual", 0))}),
        "threshold": thr}
    lost = [r for r in cov if metric(r[2], "word_coverage") < 1.0]
    out["words_not_accounted"] = _check(lost, max_ex, lambda r: {"page_number": r[0],
                                                                  "word_coverage": metric(r[2], "word_coverage")})
    out["coverage_states"] = {"count": sum(1 for r in cov if r[1] != "complete"),
                              "by_state": dict(Counter(r[1] for r in cov)), "examples": []}
    items = q("""
        SELECT p.page_number, c.metrics, c.gaps FROM page_coverage c JOIN pages p ON p.id = c.page_id
        WHERE c.document_version_id = :v AND c.stage = 'docling_extract'
          AND coalesce((c.metrics->>'docling_item_coverage')::float, 1) < 1 ORDER BY p.page_number""")
    out["docling_items_unmapped"] = _check(items, max_ex, lambda r: {
        "page_number": r[0], "docling_item_coverage": metric(r[1], "docling_item_coverage"),
        "gaps": (r[2] or [])[:5]})
    try:
        with s.begin_nested():
            orphans = q("""
                SELECT e.id, e.entity_type, e.canonical_name FROM entities e
                WHERE e.document_version_id = :v
                  AND NOT EXISTS (SELECT 1 FROM object_entities oe WHERE oe.entity_id = e.id)
                  AND NOT EXISTS (SELECT 1 FROM graph_edges_all g WHERE g.src_id = e.id OR g.tgt_id = e.id)
                ORDER BY e.canonical_name""")
    except Exception:  # noqa: BLE001 - view missing (old DB): stored edges + relationships only
        orphans = q("""
            SELECT e.id, e.entity_type, e.canonical_name FROM entities e
            WHERE e.document_version_id = :v
              AND NOT EXISTS (SELECT 1 FROM object_entities oe WHERE oe.entity_id = e.id)
              AND NOT EXISTS (SELECT 1 FROM graph_edges g WHERE g.src_id = e.id OR g.tgt_id = e.id)
              AND NOT EXISTS (SELECT 1 FROM relationships r WHERE r.source_entity_id = e.id
                              OR r.target_entity_id = e.id)
            ORDER BY e.canonical_name""")
    out["orphan_entities"] = _check(orphans, max_ex, lambda r: {"entity_id": str(r[0]), "entity_type": r[1],
                                                                 "name": r[2]})
    outside = [r for r in q("""
        SELECT r.id, r.region_type, p.page_number, r.bbox_normalized, pr.bbox_normalized, pr.region_type
        FROM regions r JOIN regions pr ON pr.id = r.parent_region_id JOIN pages p ON p.id = r.page_id
        WHERE r.document_version_id = :v ORDER BY p.page_number""") if not _inside(r[3], r[4], tol)]
    out["regions_outside_parent"] = {**_check(outside, max_ex, lambda r: {
        "region_id": str(r[0]), "region_type": r[1], "page_number": r[2], "bbox": r[3], "parent_type": r[5],
        "parent_bbox": r[4]}), "tolerance": tol}
    out["vlm_candidates_unprocessed"] = _check(q("""
        SELECT r.id, p.page_number, r.metadata->>'picture_class' FROM regions r JOIN pages p ON p.id = r.page_id
        WHERE r.document_version_id = :v AND r.route = 'vlm_candidate'
          AND NOT EXISTS (SELECT 1 FROM regions d WHERE d.document_version_id = :v
                          AND d.metadata->>'stage' = 'vlm_diagrams'
                          AND (d.parent_region_id = r.id OR d.metadata->>'source_region_id' = r.id::text))
          AND NOT EXISTS (SELECT 1 FROM extraction_runs er WHERE er.stage = 'vlm_diagrams' AND er.region_id = r.id)
        ORDER BY p.page_number"""), max_ex,
        lambda r: {"region_id": str(r[0]), "page_number": r[1], "picture_class": r[2]})
    out["ambiguous_edges_open"] = _check(q("""
        SELECT g.id, g.rel_type, g.src_kind, g.tgt_kind, p.page_number FROM graph_edges g
        LEFT JOIN pages p ON p.id = g.page_id
        WHERE g.document_version_id = :v AND g.tier = 'AMBIGUOUS' AND g.status NOT IN ('rejected', 'confirmed')
        ORDER BY g.rel_type, g.id"""), max_ex,
        lambda r: {"edge_id": str(r[0]), "rel_type": r[1], "src_kind": r[2], "tgt_kind": r[3], "page_number": r[4]})
    out["unresolved_view_callouts"] = _check(q("""
        SELECT o.id, p.page_number, o.content_text FROM information_objects o JOIN pages p ON p.id = o.page_id
        WHERE o.document_version_id = :v AND o.object_type = ANY(:types) AND o.object_subtype = ANY(:subs)
          AND NOT EXISTS (SELECT 1 FROM graph_edges g WHERE g.src_id = o.id AND g.rel_type = 'REFERENCES_VIEW'
                          AND g.status IN ('confirmed', 'candidate'))
        ORDER BY p.page_number""", types=callout_types, subs=callout_subtypes), max_ex,
        lambda r: {"object_id": str(r[0]), "page_number": r[1], "text": (r[2] or "")[:80]})
    out["edges_without_evidence"] = _check(q("""
        SELECT g.id, g.rel_type, g.stage FROM graph_edges g WHERE g.document_version_id = :v
          AND NOT EXISTS (SELECT 1 FROM graph_edge_evidence ev WHERE ev.edge_id = g.id) ORDER BY g.rel_type, g.id"""),
        max_ex, lambda r: {"edge_id": str(r[0]), "rel_type": r[1], "stage": r[2]})
    taxonomy = edge_types(s)
    bad = []
    for rel, sk, tk, n, eid in q("""
            SELECT rel_type, src_kind, tgt_kind, count(*), min(id::text) FROM graph_edges
            WHERE document_version_id = :v GROUP BY rel_type, src_kind, tgt_kind ORDER BY rel_type"""):
        spec = taxonomy.get(rel)
        if spec is None:
            bad.append((rel, sk, tk, n, eid, "unknown edge type"))
            continue
        for kind, allowed, end in ((sk, spec.get("src"), "src"), (tk, spec.get("tgt"), "tgt")):
            if allowed and "*" not in allowed and kind not in allowed:
                bad.append((rel, sk, tk, n, eid, f"{end} kind {kind} not in {allowed}"))
                break
    out["edge_kind_violations"] = {"count": sum(b[3] for b in bad), "examples": [
        {"rel_type": b[0], "src_kind": b[1], "tgt_kind": b[2], "edges": b[3], "edge_id": b[4], "problem": b[5]}
        for b in bad[:max_ex]]}
    dangling, dex = 0, []
    for kind, table in NODE_KINDS.items():
        for end in ("src", "tgt"):
            rows = q(f"""SELECT e.id, e.rel_type FROM graph_edges e WHERE e.document_version_id = :v
                         AND e.{end}_kind = :k AND NOT EXISTS (SELECT 1 FROM {table} t WHERE t.id = e.{end}_id)""",
                     k=kind)
            dangling += len(rows)
            dex += [{"edge_id": str(r[0]), "rel_type": r[1], "missing": f"{end}:{kind}"} for r in rows]
    out["dangling_edges"] = {"count": dangling, "examples": dex[:max_ex]}
    groups = q("""
        SELECT g.id, g.n_fragments, count(t.id) FROM table_groups g
        LEFT JOIN extracted_tables t ON t.table_group_id = g.id
        WHERE g.document_version_id = :v GROUP BY g.id, g.n_fragments
        HAVING count(t.id) <= 1 OR g.n_fragments <= 1 OR g.n_fragments <> count(t.id)""")
    flags = q("""
        SELECT t.id, p.page_number, t.fragment_index, t.repeated_header FROM extracted_tables t
        JOIN pages p ON p.id = t.page_id
        WHERE p.document_version_id = :v AND t.table_group_id IS NULL
          AND (coalesce(t.fragment_index, 0) > 0 OR t.repeated_header IS TRUE
               OR t.metadata ? 'continues_from')""")
    out["table_group_issues"] = {"count": len(groups) + len(flags), "examples": (
        [{"table_group_id": str(r[0]), "n_fragments": r[1], "fragments_found": r[2]} for r in groups]
        + [{"table_id": str(r[0]), "page_number": r[1], "fragment_index": r[2], "repeated_header": r[3],
            "problem": "continuation flags without a table group"} for r in flags])[:max_ex]}
    return out


_CHECK_ISSUES = (  # key, severity, message
    ("pages_without_objects", "warning", "{n} pages have no extracted items."),
    ("pages_without_coverage", "info", "{n} pages have no coverage record - run the coverage stage."),
    ("low_word_coverage", "warning", "{n} pages have word coverage below the threshold (words kept as residual text)."),
    ("words_not_accounted", "error", "{n} pages have words that are neither extracted nor kept as residual text."),
    ("docling_items_unmapped", "warning", "{n} pages have Docling items that map to no object or skip reason."),
    ("orphan_entities", "info", "{n} entities are not linked to any item or edge."),
    ("regions_outside_parent", "warning", "{n} regions lie outside their parent region."),
    ("vlm_candidates_unprocessed", "warning", "{n} figures routed to the diagram reader have no diagram output."),
    ("ambiguous_edges_open", "info", "{n} ambiguous links are waiting for review."),
    ("unresolved_view_callouts", "info", "{n} view callouts do not point at a view."),
    ("edges_without_evidence", "warning", "{n} stored links have no evidence."),
    ("edge_kind_violations", "error", "{n} stored links connect node kinds their link type does not allow."),
    ("dangling_edges", "error", "{n} stored links point at items that no longer exist."),
    ("table_group_issues", "warning", "{n} table groups / fragments are inconsistent."),
)


def build_report(version_id: uuid.UUID, overrides: dict | None = None, index_overrides: dict | None = None) -> dict:
    with session_scope() as s:
        cfg = area_settings("validate", s, version_id=version_id, overrides=overrides)
        icfg = area_settings("index", s, version_id=version_id, overrides=index_overrides)
        max_ex = int(cfg.get("max_examples", 20))
        v = s.get(DocumentVersion, version_id)
        if v is None:
            raise ValueError(f"document version {version_id} not found")
        total_pages = v.document.total_pages if v.document else None
        pages_q = select(func.count()).select_from(Page).where(Page.document_version_id == version_id)
        n_pages = s.scalar(pages_q) or 0
        with_image = s.scalar(pages_q.where(Page.image_uri.is_not(None))) or 0
        with_words = s.scalar(select(func.count(func.distinct(PageAsset.page_id))).join(Page, Page.id == PageAsset.page_id)
                              .where(Page.document_version_id == version_id, PageAsset.asset_type == "words")) or 0
        assigned = s.scalar(pages_q.where(Page.toc_node_id.is_not(None))) or 0
        with_text = s.scalar(pages_q.where(func.length(func.coalesce(Page.full_text, "")) > 0)) or 0
        unassigned_examples = list(s.scalars(select(Page.page_number).where(
            Page.document_version_id == version_id, Page.toc_node_id.is_(None)).order_by(Page.page_number).limit(max_ex)))

        toc_rows = s.execute(select(TocNode.node_type, TocNode.verification_status, TocNode.in_file, func.count())
                             .where(TocNode.document_version_id == version_id)
                             .group_by(TocNode.node_type, TocNode.verification_status, TocNode.in_file)).all()
        toc_by_status: Counter = Counter()
        toc_by_type: Counter = Counter()
        not_in_file = 0
        for nt, vs, inf, c in toc_rows:
            toc_by_type[nt] += c
            toc_by_status[vs] += c
            if inf is False:
                not_in_file += c
        nodes_without_pages = s.scalar(select(func.count()).select_from(TocNode).where(
            TocNode.document_version_id == version_id, TocNode.node_type == "document", TocNode.in_file.is_(True),
            ~exists().where(Page.toc_node_id == TocNode.id))) or 0
        enriched = s.scalar(select(func.count()).select_from(TocNode).where(
            TocNode.document_version_id == version_id, TocNode.summary.is_not(None))) or 0

        io_q = select(func.count()).select_from(InformationObject).where(InformationObject.document_version_id == version_id)
        n_objects = s.scalar(io_q) or 0
        no_evidence = s.scalar(io_q.where(~exists().where(ObjectEvidence.information_object_id == InformationObject.id))) or 0
        objects_by_type = dict(s.execute(select(InformationObject.object_type, func.count())
                                         .where(InformationObject.document_version_id == version_id)
                                         .group_by(InformationObject.object_type)).all())
        bad_bbox, bad_bbox_ex = 0, []
        for oid, otype, bbox, pno in s.execute(
                select(InformationObject.id, InformationObject.object_type, InformationObject.bbox_normalized,
                       Page.page_number).join(Page, Page.id == InformationObject.page_id)
                .where(InformationObject.document_version_id == version_id,
                       InformationObject.bbox_normalized.is_not(None))).yield_per(5000):
            if not _valid(bbox):
                bad_bbox += 1
                if len(bad_bbox_ex) < max_ex:
                    bad_bbox_ex.append({"object_id": str(oid), "object_type": otype, "page_number": pno, "bbox": bbox})
        bad_region_bbox = 0
        for (bbox,) in s.execute(select(Region.bbox_normalized).where(Region.document_version_id == version_id)).yield_per(5000):
            if not _valid(bbox):
                bad_region_bbox += 1
        n_tables, bad_tables, bad_table_ex = _table_grid_issues(s, version_id)

        rel_q = select(func.count()).select_from(Relationship).where(Relationship.document_version_id == version_id)
        n_rel = s.scalar(rel_q) or 0
        rel_no_ev = s.scalar(rel_q.where(~exists().where(RelationshipEvidence.relationship_id == Relationship.id))) or 0
        refs_total = s.scalar(select(func.count()).select_from(DocumentReference).join(Page, Page.id == DocumentReference.source_page_id)
                              .where(Page.document_version_id == version_id)) or 0
        refs_resolved = s.scalar(select(func.count()).select_from(DocumentReference).join(Page, Page.id == DocumentReference.source_page_id)
                                 .where(Page.document_version_id == version_id,
                                        DocumentReference.referenced_toc_node_id.is_not(None))) or 0

        pg_refs = _version_refs(s, version_id)
        dangling = s.scalar(select(func.count()).select_from(VectorIndexReference).where(
            VectorIndexReference.information_object_id.is_(None), VectorIndexReference.toc_node_id.is_(None),
            VectorIndexReference.entity_id.is_(None),
            # visual units (Evidence RAG ledger) point at a page / region, not at an object
            ~(VectorIndexReference.unit_kind.is_not(None) & VectorIndexReference.page_id.is_not(None)))) or 0
        visual = _visual_summary(s, version_id)

        # failed jobs: latest job per (stage, page) that is failed
        failed_rows = s.execute(text("""
            SELECT stage, count(*) FROM (
              SELECT DISTINCT ON (stage, coalesce(page_id::text, ''), coalesce(region_id::text, ''))
                     stage, status
              FROM processing_jobs WHERE document_version_id = :v
              ORDER BY stage, coalesce(page_id::text, ''), coalesce(region_id::text, ''), created_at DESC
            ) j WHERE status = 'failed' GROUP BY stage
        """), {"v": version_id}).all()
        failed_jobs = {st: c for st, c in failed_rows}
        stage_status = {k: {"ok": (val or {}).get("ok"), "message": (val or {}).get("message")}
                        for k, val in (v.stage_status or {}).items() if k != "validate"}
        checks = graph_checks(s, version_id, cfg, max_ex)

    # Qdrant vs PostgreSQL
    vector = {}
    try:
        client = get_client()
        visual_cols = [c for c in visual.get("collections", []) if c not in (icfg["text_collection"],
                                                                             icfg["toc_collection"])]
        for col in (icfg["text_collection"], icfg["toc_collection"], *visual_cols):
            refs = pg_refs.get(col, set())
            if not client.collection_exists(col):
                vector[col] = {"exists": False, "postgres_refs": len(refs)}
                continue
            flt = make_filter([match("document_version_id", version_id)])
            n = q_count(client, col, flt)
            entry = {"exists": True, "qdrant_points": n, "postgres_refs": len(refs)}
            if n <= int(cfg.get("max_scroll_points", 200000)):
                ids = scroll_ids(client, col, flt)
                entry["points_without_ref"] = len(ids - refs)
                entry["refs_without_point"] = len(refs - ids)
            vector[col] = entry
    except Exception as e:  # noqa: BLE001 - qdrant down -> report, don't fail validation
        vector["error"] = f"Qdrant not reachable: {e}"

    report = {
        "document_version_id": str(version_id),
        "generated_at": datetime.now(UTC).isoformat(),
        "pages": {"total_in_file": n_pages, "document_total_pages": total_pages, "with_image": with_image,
                  "with_words": with_words, "with_text": with_text, "assigned_to_toc": assigned,
                  "unassigned": n_pages - assigned, "unassigned_examples": unassigned_examples},
        "toc": {"nodes": sum(toc_by_type.values()), "by_type": dict(toc_by_type),
                "by_verification": dict(toc_by_status), "verified": toc_by_status.get("accepted", 0)
                + toc_by_status.get("verified", 0), "needs_review": toc_by_status.get("needs_review", 0),
                "not_in_file": not_in_file, "documents_without_pages": nodes_without_pages, "enriched": enriched},
        "objects": {"total": n_objects, "by_type": objects_by_type, "without_evidence": no_evidence,
                    "invalid_bbox": bad_bbox, "invalid_bbox_examples": bad_bbox_ex,
                    "regions_invalid_bbox": bad_region_bbox},
        "tables": {"total": n_tables, "inconsistent_grid": bad_tables, "examples": bad_table_ex[:max_ex]},
        "relationships": {"total": n_rel, "without_evidence": rel_no_ev},
        "references": {"total": refs_total, "resolved_to_toc": refs_resolved},
        "vectors": {**vector, "refs_without_target": dangling},
        "visual": visual,
        "failed_jobs": failed_jobs,
        "stages": stage_status,
        "checks": checks,
    }
    report["issues"] = _issues(report, cfg)
    return report


def _visual_summary(s: Session, version_id) -> dict:
    """Visual ledger units of the version (unit_kind page_image | view_crop) by kind and status."""
    by: dict = defaultdict(dict)
    cols: set = set()
    for unit, st, col, n in s.execute(text("""
            SELECT unit_kind, indexing_status, qdrant_collection, count(*) FROM vector_index_references
            WHERE document_version_id = :v AND unit_kind IS NOT NULL GROUP BY 1, 2, 3"""), {"v": version_id}):
        by[unit][st] = by[unit].get(st, 0) + n
        cols.add(col)
    pages = s.scalar(text("""SELECT count(DISTINCT page_id) FROM vector_index_references WHERE document_version_id = :v
                             AND unit_kind = 'page_image' AND indexing_status = 'indexed'"""), {"v": version_id}) or 0
    failed = sum(d.get("failed", 0) for d in by.values())
    return {"by_unit_kind": {k: dict(v) for k, v in by.items()}, "pages_with_page_image": pages,
            "failed": failed, "collections": sorted(cols)}


def _valid(b) -> bool:
    try:
        return valid(b)
    except (KeyError, TypeError):
        return False


def _issues(r: dict, cfg: dict) -> list[dict]:
    out = []

    def add(sev, msg):
        out.append({"severity": sev, "message": msg})

    p = r["pages"]
    if p["total_in_file"] and p["unassigned"] / p["total_in_file"] > float(cfg.get("warn_unassigned_page_ratio", 0.05)):
        add("warning", f"{p['unassigned']} of {p['total_in_file']} pages are not assigned to any TOC document.")
    if p["total_in_file"] and p["with_image"] < p["total_in_file"]:
        add("info", f"{p['total_in_file'] - p['with_image']} pages have no rendered image.")
    o = r["objects"]
    if o["total"] and o["without_evidence"] / o["total"] > float(cfg.get("warn_objects_without_evidence_ratio", 0.1)):
        add("warning", f"{o['without_evidence']} of {o['total']} extracted items have no evidence record.")
    if o["invalid_bbox"]:
        add("error", f"{o['invalid_bbox']} extracted items have an invalid bounding box.")
    if r["tables"]["inconsistent_grid"]:
        add("warning", f"{r['tables']['inconsistent_grid']} tables have an inconsistent cell grid.")
    if r["relationships"]["without_evidence"]:
        add("warning", f"{r['relationships']['without_evidence']} relationships have no evidence.")
    if r["toc"]["needs_review"]:
        add("info", f"{r['toc']['needs_review']} TOC entries need review (title/number not confirmed on the page).")
    for col, v in r["vectors"].items():
        if isinstance(v, dict):
            if v.get("exists") is False and v.get("postgres_refs"):
                add("error", f"Search collection '{col}' is missing in Qdrant - re-run the index stage.")
            if v.get("points_without_ref") or v.get("refs_without_point"):
                add("warning", f"Search collection '{col}': {v.get('points_without_ref', 0)} points without a database "
                               f"record and {v.get('refs_without_point', 0)} records without a point - re-run index.")
    vis = r.get("visual") or {}
    if vis.get("failed"):
        add("info", f"{vis['failed']} visual index units failed (see evidence coverage; background stage).")
    if isinstance(r["vectors"].get("error"), str):
        add("warning", r["vectors"]["error"])
    for st, c in r["failed_jobs"].items():
        add("warning", f"Stage '{st}' failed on {c} pages/regions.")
    for key, sev, msg in _CHECK_ISSUES:
        n = (r.get("checks", {}).get(key) or {}).get("count") or 0
        if n:
            add(sev, msg.format(n=n))
    return out


def run_validate(version_id: uuid.UUID, storage: FileStorage | None = None, overrides: dict | None = None,
                 index_overrides: dict | None = None) -> StageResult:
    report = build_report(version_id, overrides, index_overrides)
    storage = storage or get_storage()
    with session_scope() as s:
        cfg = area_settings("validate", s, version_id=version_id, overrides=overrides)
    key = cfg.get("report_key")
    key = key.format(version_id=version_id) if key else keys(version_id)["validate_report"]
    uri = storage.put_json(key, report)
    p, t, o = report["pages"], report["toc"], report["objects"]
    lines = [
        f"{p['assigned_to_toc']}/{p['total_in_file']} pages in TOC documents",
        (f"TOC {t['nodes']} entries ({t['verified']} verified, {t['needs_review']} need review, "
         f"{t['not_in_file']} outside this file)"),
        f"{o['total']} extracted items ({o['without_evidence']} without evidence, {o['invalid_bbox']} bad boxes)",
        f"{report['tables']['inconsistent_grid']}/{report['tables']['total']} tables with grid problems",
    ]
    errors = [i for i in report["issues"] if i["severity"] == "error"]
    warnings = [i for i in report["issues"] if i["severity"] == "warning"]
    msg = "; ".join(lines) + f". {len(errors)} errors, {len(warnings)} warnings."
    counts = {
        "pages": p["total_in_file"], "pages_assigned": p["assigned_to_toc"], "pages_with_image": p["with_image"],
        "pages_with_words": p["with_words"], "toc_nodes": t["nodes"], "toc_verified": t["verified"],
        "toc_needs_review": t["needs_review"], "toc_not_in_file": t["not_in_file"], "objects": o["total"],
        "objects_without_evidence": o["without_evidence"], "invalid_bboxes": o["invalid_bbox"],
        "tables": report["tables"]["total"], "tables_inconsistent": report["tables"]["inconsistent_grid"],
        "relationships_without_evidence": report["relationships"]["without_evidence"],
        "failed_jobs": sum(report["failed_jobs"].values()), "errors": len(errors), "warnings": len(warnings),
        "report_uri": uri,
        "checks": {k: v.get("count", 0) for k, v in report["checks"].items()},
        "vectors": {k: v for k, v in report["vectors"].items() if isinstance(v, dict)},
        "issues": report["issues"][:20],
    }
    return StageResult(ok=True, counts=counts, message=msg)
