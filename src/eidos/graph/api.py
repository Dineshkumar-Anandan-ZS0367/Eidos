"""Graph API: typed, evidence-backed edges between any node kinds + review items + coverage records.

    add_edge(s, version_id=..., rel_type="IN_VIEW", src=("object", oid), tgt=("region", rid), stage="drawing_extract",
             method="deterministic", evidence=EdgeEvidence(page_id=..., bbox=..., rule="sheet_segmentation:contain"))

Policy (ruleset graph_params, seeded from config/seed/graph/edges.yaml):
- id = stable_id("edge", rel_type, src_kind, src_id, tgt_kind, tgt_id, qualifier): re-runs reproduce it.
- tier defaults: deterministic/docling/human_review -> EXTRACTED, vlm/llm -> INFERRED; status defaults:
  EXTRACTED -> confirmed, INFERRED -> candidate, AMBIGUOUS -> needs_review. INFERRED confidences are snapped to
  the discrete scale (0.95/0.85/0.75/0.65/0.55); AMBIGUOUS is capped at 0.3.
- The same edge found again (other stage / page / method) is collapsed: the stronger tier wins, the other
  finding is kept in also_seen (keyed by stage+page+method, so re-runs do not pile up) and its evidence added.
- AMBIGUOUS / needs_review edges create a review item automatically.
- Edges are owned by their producing stage: clear_edges(stage, pages) deletes them before a re-run, but an
  edge that another stage also found (also_seen) is handed over to that stage instead of being deleted.
- A status set by human_review is never downgraded by a machine re-run.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from eidos.db.models import GraphEdge, GraphEdgeEvidence, PageCoverage, ReviewItem
from eidos.ids import bbox_key, stable_id, text_key

NODE_KINDS: dict[str, str] = {
    "document_version": "document_versions", "toc_node": "toc_nodes", "page": "pages", "region": "regions",
    "object": "information_objects", "table": "extracted_tables", "table_group": "table_groups",
    "row": "table_rows", "cell": "table_cells", "formula": "formulas", "entity": "entities",
    "reference": "document_references", "run": "extraction_runs", "coverage": "page_coverage",
    "review": "review_items",
}
_TIER_RANK = {"AMBIGUOUS": 0, "INFERRED": 1, "EXTRACTED": 2}
_DEFAULT_PARAMS: dict[str, Any] = {
    "tiers": {"EXTRACTED": 1.0, "INFERRED": [0.95, 0.85, 0.75, 0.65, 0.55], "AMBIGUOUS_MAX": 0.3},
    "review_on_tiers": ["AMBIGUOUS"], "review_on_status": ["needs_review"], "enforce_kinds": True,
    "unknown_rel_type": "reject", "max_also_seen": 20,
    "traversal": {"max_depth": 2, "hub_percentile": 0.99, "hub_min_degree": 50, "max_nodes": 200},
}


class EdgeError(ValueError):
    pass


@dataclass
class EdgeEvidence:
    page_id: uuid.UUID | None = None
    region_id: uuid.UUID | None = None
    evidence_type: str = "rule"  # text_span | bbox | crop | rule | vlm_claim | table_cell | toc
    bbox: dict | None = None
    text: str | None = None
    crop_uri: str | None = None
    object_evidence_id: uuid.UUID | None = None
    rule: str | None = None
    metadata: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------------------------- config
def edge_types(s: Session) -> dict[str, dict]:
    """edge_type taxonomy as {key: {src: [...], tgt: [...], family, ...}} (cached per session)."""
    cache = s.info.get("eidos_edge_types")
    if cache is None:
        from eidos.registry import get_taxonomy

        cache = {r["key"]: r for r in get_taxonomy("edge_type", s)}
        s.info["eidos_edge_types"] = cache
    return cache


def graph_params(s: Session) -> dict:
    cache = s.info.get("eidos_graph_params")
    if cache is None:
        from eidos.registry import get_ruleset

        p = next((r.get("then") or {} for r in get_ruleset("graph_params", s) if r.get("kind") == "params"), {})
        cache = {**_DEFAULT_PARAMS, **p}
        s.info["eidos_graph_params"] = cache
    return cache


def snap_confidence(tier: str, confidence: float | None, params: dict | None = None) -> float:
    tiers = (params or _DEFAULT_PARAMS)["tiers"]
    if tier == "EXTRACTED":
        return float(tiers.get("EXTRACTED", 1.0))
    if tier == "AMBIGUOUS":
        cap = float(tiers.get("AMBIGUOUS_MAX", 0.3))
        return min(cap, confidence if confidence is not None else cap)
    scale = sorted(tiers.get("INFERRED") or [0.75], reverse=True)
    if confidence is None:
        return scale[len(scale) // 2]
    return min(scale, key=lambda v: abs(v - confidence))


def _default_tier(method: str) -> str:
    return "EXTRACTED" if method in ("deterministic", "docling", "human_review") else "INFERRED"


def _default_status(tier: str, method: str) -> str:
    if method == "human_review":
        return "confirmed"
    return {"EXTRACTED": "confirmed", "INFERRED": "candidate"}.get(tier, "needs_review")


def _check(s: Session, rel_type: str, src_kind: str, tgt_kind: str, params: dict) -> None:
    if src_kind not in NODE_KINDS or tgt_kind not in NODE_KINDS:
        raise EdgeError(f"unknown node kind in {src_kind}->{tgt_kind}")
    spec = edge_types(s).get(rel_type)
    if spec is None:
        if params.get("unknown_rel_type", "reject") == "reject":
            raise EdgeError(f"unknown edge type {rel_type!r} (add it to taxonomy edge_type)")
        return
    if not params.get("enforce_kinds", True):
        return
    for kind, allowed in ((src_kind, spec.get("src")), (tgt_kind, spec.get("tgt"))):
        if allowed and "*" not in allowed and kind not in allowed:
            raise EdgeError(f"{rel_type}: {src_kind}->{tgt_kind} not allowed (src {spec.get('src')}, "
                            f"tgt {spec.get('tgt')})")


# ---------------------------------------------------------------------------------------------- edges
def add_edge(s: Session, *, version_id: uuid.UUID, rel_type: str, src: tuple[str, uuid.UUID],
             tgt: tuple[str, uuid.UUID], stage: str, method: str = "deterministic", tier: str | None = None,
             confidence: float | None = None, status: str | None = None, qualifier: str | None = None,
             page_id: uuid.UUID | None = None, run_id: uuid.UUID | None = None, attributes: dict | None = None,
             evidence: EdgeEvidence | Sequence[EdgeEvidence] | None = None,
             review_summary: str | None = None) -> GraphEdge:
    """Create or collapse an edge (see module docstring). Returns the (possibly pre-existing) GraphEdge."""
    params = graph_params(s)
    (src_kind, src_id), (tgt_kind, tgt_id) = src, tgt
    if src_id is None or tgt_id is None:
        raise EdgeError(f"{rel_type}: missing endpoint id")
    _check(s, rel_type, src_kind, tgt_kind, params)
    tier = tier or _default_tier(method)
    if tier not in _TIER_RANK:
        raise EdgeError(f"bad tier {tier!r}")
    conf = snap_confidence(tier, confidence, params)
    status = status or _default_status(tier, method)
    eid = stable_id("edge", rel_type, src_kind, src_id, tgt_kind, tgt_id, qualifier)
    e = s.get(GraphEdge, eid)
    if e is None:
        e = GraphEdge(id=eid, document_version_id=version_id, rel_type=rel_type, src_kind=src_kind, src_id=src_id,
                      tgt_kind=tgt_kind, tgt_id=tgt_id, qualifier=qualifier, method=method, tier=tier,
                      confidence=conf, status=status, stage=stage, page_id=page_id, run_id=run_id,
                      attributes=attributes or {}, also_seen=[])
        s.add(e)
        s.flush()
    elif e.stage == stage and e.page_id == page_id and e.method == method:
        # same producer again within one run (e.g. two rules found it): keep the stronger reading
        if _TIER_RANK[tier] > _TIER_RANK[e.tier] or (tier == e.tier and conf > (e.confidence or 0)):
            e.tier, e.confidence = tier, conf
            if e.status != "confirmed" or e.method != "human_review":
                e.status = status
        if attributes:
            e.attributes = {**(e.attributes or {}), **attributes}
    else:
        seen = [x for x in (e.also_seen or [])
                if not (x.get("stage") == stage and x.get("page_id") == (str(page_id) if page_id else None)
                        and x.get("method") == method)]
        seen.append({"stage": stage, "method": method, "tier": tier, "confidence": conf, "status": status,
                     "page_id": str(page_id) if page_id else None, "run_id": str(run_id) if run_id else None,
                     "attributes": attributes or {}})
        e.also_seen = seen[-int(params.get("max_also_seen", 20)):]
        human = e.method == "human_review"
        if not human and _TIER_RANK[tier] > _TIER_RANK[e.tier]:
            e.tier, e.confidence, e.status = tier, conf, status
    for ev in ([evidence] if isinstance(evidence, EdgeEvidence) else list(evidence or [])):
        _add_edge_evidence(s, e, ev)
    if e.tier in params.get("review_on_tiers", []) or e.status in params.get("review_on_status", []):
        add_review_item(s, version_id=version_id, issue_type=f"edge_{rel_type.lower()}", target_kind="edge",
                        target_id=e.id, stage=stage, page_id=page_id,
                        summary=review_summary or f"{rel_type} {src_kind}->{tgt_kind} needs confirmation",
                        severity="medium", details={"tier": e.tier, "confidence": e.confidence,
                                                    "attributes": attributes or {}})
    return e


def _add_edge_evidence(s: Session, e: GraphEdge, ev: EdgeEvidence) -> None:
    evid = stable_id("edge_ev", e.id, ev.evidence_type, ev.page_id, bbox_key(ev.bbox), text_key(ev.text), ev.rule,
                     ev.object_evidence_id)
    if s.get(GraphEdgeEvidence, evid) is not None:
        return
    s.add(GraphEdgeEvidence(id=evid, edge_id=e.id, page_id=ev.page_id, region_id=ev.region_id,
                            evidence_type=ev.evidence_type, bbox_normalized=ev.bbox, source_text=ev.text,
                            source_crop_uri=ev.crop_uri, object_evidence_id=ev.object_evidence_id, rule=ev.rule,
                            metadata_=ev.metadata or {}))
    s.flush()


def clear_edges(s: Session, *, version_id: uuid.UUID, stage: str,
                page_ids: Iterable[uuid.UUID] | None = None) -> int:
    """Remove edges owned by `stage` (optionally only those found on `page_ids`) before a re-run. Edges that
    another stage also found are handed to that stage (its also_seen entry becomes the owner)."""
    q = select(GraphEdge).where(GraphEdge.document_version_id == version_id, GraphEdge.stage == stage)
    pids = None
    if page_ids is not None:
        pids = list(page_ids)
        if not pids:
            return 0
        q = q.where(GraphEdge.page_id.in_(pids))
    # entries in also_seen from this stage are dropped everywhere
    _drop_also_seen(s, version_id, stage, pids)
    n = 0
    to_delete: list[GraphEdge] = []
    for e in s.scalars(q):
        others = [x for x in (e.also_seen or []) if x.get("stage") != stage]
        if others:
            o = max(others, key=lambda x: (_TIER_RANK.get(x.get("tier"), 0), x.get("confidence") or 0))
            e.stage, e.method, e.tier = o["stage"], o["method"], o["tier"]
            e.confidence, e.status = o.get("confidence"), o.get("status") or e.status
            e.page_id = uuid.UUID(o["page_id"]) if o.get("page_id") else None
            e.also_seen = [x for x in others if x is not o]
        else:
            to_delete.append(e)
    s.flush()
    if to_delete:
        n = s.execute(delete(GraphEdge).where(GraphEdge.id.in_([e.id for e in to_delete]))
                      .execution_options(synchronize_session=False)).rowcount
        s.execute(delete(ReviewItem).where(ReviewItem.target_kind == "edge", ReviewItem.state == "open",
                                           ReviewItem.target_id.in_([e.id for e in to_delete]))
                  .execution_options(synchronize_session=False))
        for e in to_delete:  # keep the identity map honest after the bulk delete
            s.expunge(e)
    return n


def _drop_also_seen(s: Session, version_id: uuid.UUID, stage: str, page_ids: list | None) -> None:
    params: dict[str, Any] = {"v": version_id, "st": stage}
    page_cond = ""
    if page_ids is not None:
        params["pids"] = [str(p) for p in page_ids]
        page_cond = " AND (x->>'page_id') = ANY(:pids)"
    s.execute(text(
        "UPDATE graph_edges SET also_seen = coalesce((SELECT jsonb_agg(x) FROM jsonb_array_elements(also_seen) x "
        f"WHERE NOT ((x->>'stage') = :st{page_cond})), '[]'::jsonb) "
        "WHERE document_version_id = :v AND jsonb_path_exists(also_seen, '$[*] ? (@.stage == $st)', "
        "jsonb_build_object('st', CAST(:st AS text)))"), params)


def prune_dangling_edges(s: Session, version_id: uuid.UUID) -> int:
    """Delete stored edges whose endpoint row no longer exists (e.g. an object a re-run did not reproduce)."""
    n = 0
    for kind, table in NODE_KINDS.items():
        for end in ("src", "tgt"):
            n += s.execute(text(
                f"DELETE FROM graph_edges e WHERE e.document_version_id = :v AND e.{end}_kind = :k "
                f"AND NOT EXISTS (SELECT 1 FROM {table} t WHERE t.id = e.{end}_id)"), {"v": version_id, "k": kind}
            ).rowcount
    return n


# ---------------------------------------------------------------------------------------------- review
def add_review_item(s: Session, *, version_id: uuid.UUID, issue_type: str, target_kind: str,
                    target_id: uuid.UUID, summary: str, stage: str, page_id: uuid.UUID | None = None,
                    severity: str = "medium", details: dict | None = None) -> ReviewItem:
    """Upsert an open question. Items a human already resolved/dismissed keep their state."""
    rid = stable_id("review", issue_type, target_kind, target_id)
    r = s.get(ReviewItem, rid)
    if r is None:
        r = ReviewItem(id=rid, document_version_id=version_id, page_id=page_id, issue_type=issue_type,
                       severity=severity, target_kind=target_kind, target_id=target_id, summary=summary,
                       details=details or {}, state="open", stage=stage)
        s.add(r)
        s.flush()
    else:
        r.summary, r.severity, r.details = summary, severity, {**(r.details or {}), **(details or {})}
        r.stage = stage
    return r


def clear_review_items(s: Session, *, version_id: uuid.UUID, stage: str,
                       page_ids: Iterable[uuid.UUID] | None = None) -> int:
    """Remove still-open review items raised by `stage` (human-touched items are kept)."""
    q = delete(ReviewItem).where(ReviewItem.document_version_id == version_id, ReviewItem.stage == stage,
                                 ReviewItem.state == "open")
    if page_ids is not None:
        q = q.where(ReviewItem.page_id.in_(list(page_ids)))
    return s.execute(q.execution_options(synchronize_session=False)).rowcount


# ---------------------------------------------------------------------------------------------- coverage
def upsert_coverage(s: Session, *, version_id: uuid.UUID, page_id: uuid.UUID, stage: str, state: str,
                    expected_kinds: Sequence[str] = (), detected_counts: dict | None = None,
                    metrics: dict | None = None, gaps: list | None = None, review_count: int = 0) -> None:
    """One coverage row per (page, stage); a re-run replaces it."""
    t = PageCoverage.__table__
    row = {"id": stable_id("coverage", page_id, stage), "document_version_id": version_id, "page_id": page_id,
           "stage": stage, "state": state, "expected_kinds": list(expected_kinds),
           "detected_counts": detected_counts or {}, "metrics": metrics or {}, "gaps": gaps or [],
           "review_count": review_count}
    stmt = pg_insert(t).values(row)
    s.execute(stmt.on_conflict_do_update(
        index_elements=[t.c.page_id, t.c.stage],
        set_={k: getattr(stmt.excluded, k) for k in ("state", "expected_kinds", "detected_counts", "metrics",
                                                       "gaps", "review_count")} | {"updated_at": text("now()")}))


# ---------------------------------------------------------------------------------------------- traversal
def neighbors(s: Session, seeds: Sequence[tuple[str, uuid.UUID]], *, version_id: uuid.UUID | None = None,
              rel_types: Sequence[str] | None = None, depth: int | None = None, max_nodes: int | None = None,
              statuses: Sequence[str] = ("confirmed", "candidate", "needs_review"),
              hub_max_degree: int | None = None) -> dict:
    """Bounded BFS over graph_edges_all in both directions.

    Seeds are always kept. Nodes (other than seeds) whose degree exceeds hub_max_degree are returned but not
    expanded through (graphify hub-skip), so one "General notes" node does not pull in a whole section.
    Returns {"nodes": {id: {"kind", "depth"}}, "edges": [row dicts], "truncated": bool}."""
    tp = graph_params(s).get("traversal") or {}
    depth = depth if depth is not None else int(tp.get("max_depth", 2))
    max_nodes = max_nodes or int(tp.get("max_nodes", 200))
    hub_max = hub_max_degree or int(tp.get("hub_min_degree", 50))
    nodes: dict[uuid.UUID, dict] = {sid: {"kind": k, "depth": 0} for k, sid in seeds}
    seed_ids = set(nodes)
    edges: dict[uuid.UUID, dict] = {}
    frontier = list(seed_ids)
    truncated = False
    conds = ["status = ANY(:st)"]
    params: dict[str, Any] = {"st": list(statuses)}
    if version_id is not None:
        conds.append("document_version_id = :v")
        params["v"] = version_id
    if rel_types:
        conds.append("rel_type = ANY(:rt)")
        params["rt"] = list(rel_types)
    where = " AND ".join(conds)
    for d in range(1, depth + 1):
        if not frontier:
            break
        rows = s.execute(text(
            f"SELECT * FROM graph_edges_all WHERE src_id = ANY(:ids) AND {where} "
            f"UNION ALL SELECT * FROM graph_edges_all WHERE tgt_id = ANY(:ids) AND {where}"),
            {**params, "ids": frontier}).mappings().all()
        nxt: list[uuid.UUID] = []
        for r in rows:
            if r["id"] in edges:
                continue
            edges[r["id"]] = dict(r)
            for end, kind in (("src_id", "src_kind"), ("tgt_id", "tgt_kind")):
                nid = r[end]
                if nid in nodes:
                    continue
                if len(nodes) >= max_nodes:
                    truncated = True
                    continue
                nodes[nid] = {"kind": r[kind], "depth": d}
                nxt.append(nid)
        if d == depth or not nxt:
            break
        vcond = " AND document_version_id = :v" if version_id is not None else ""
        degree = dict(s.execute(text(
            f"SELECT n, count(*) FROM (SELECT src_id AS n FROM graph_edges_all WHERE src_id = ANY(:ids){vcond} "
            f"UNION ALL SELECT tgt_id FROM graph_edges_all WHERE tgt_id = ANY(:ids){vcond}) q GROUP BY n"),
            {"ids": nxt, **({"v": version_id} if version_id is not None else {})}).all())
        hubs = {n for n in nxt if degree.get(n, 0) > hub_max}
        for n in hubs:
            nodes[n]["hub"] = True
        frontier = [n for n in nxt if n not in hubs]
    return {"nodes": nodes, "edges": list(edges.values()), "truncated": truncated}
