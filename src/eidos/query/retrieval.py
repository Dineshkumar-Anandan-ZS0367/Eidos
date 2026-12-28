"""Stage B - hybrid retrieval inside a TOC scope (or globally), reciprocal-rank fusion, evidence hydration
(section path, physical page, printed label, drawing view, bbox), bounded graph expansion over graph_edges_all
(graph_expand: depth <= 2, per-intent edge allowlist, hub skip, character budget that always keeps the seed hits,
uncertain flag for candidate / ambiguous links) and the document-reference hop (expand_references)."""

from __future__ import annotations

import logging
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field

from qdrant_client import models
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from eidos import usage
from eidos.db.models import (
    DocumentVersion,
    Entity,
    InformationObject,
    ObjectEvidence,
    Page,
    Region,
    TableRow,
    TocNode,
)
from eidos.index.qdrant_store import make_filter, match
from eidos.index.text import truncate
from eidos.query.vscope import is_multi, vsql

log = logging.getLogger(__name__)


@dataclass
class Scope:
    toc_node_ids: list[uuid.UUID] = field(default_factory=list)  # as selected
    all_node_ids: list[uuid.UUID] = field(default_factory=list)  # + descendants
    page_ids: list[uuid.UUID] = field(default_factory=list)
    pages: list[int] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.toc_node_ids)

    def to_dict(self, max_pages: int = 500) -> dict:
        return {"toc_node_ids": [str(x) for x in self.toc_node_ids],
                "descendant_node_count": len(self.all_node_ids), "page_count": len(self.pages),
                "pages": _ranges(self.pages)[:max_pages]}


def _ranges(nums: list[int]) -> list[str]:
    out, nums = [], sorted({n for n in nums if n is not None})
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(f"{nums[i]}" if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return out


def build_scope(s: Session, node_ids: list) -> Scope:
    ids = [uuid.UUID(str(x)) for x in node_ids]
    if not ids:
        return Scope()
    all_ids = [r[0] for r in s.execute(text("""
        WITH RECURSIVE d AS (SELECT id FROM toc_nodes WHERE id = ANY(:ids)
                             UNION SELECT t.id FROM toc_nodes t JOIN d ON t.parent_id = d.id)
        SELECT id FROM d"""), {"ids": ids})]
    rows = s.execute(text("""
        SELECT p.id, p.page_number FROM pages p WHERE p.toc_node_id = ANY(:all)
        UNION
        SELECT p.id, p.page_number FROM pages p JOIN toc_nodes t ON t.id = ANY(:all)
          AND p.document_version_id = t.document_version_id AND t.in_file
          AND t.start_page IS NOT NULL AND t.end_page IS NOT NULL
          AND p.page_number BETWEEN t.start_page AND t.end_page"""), {"all": all_ids}).all()
    return Scope(ids, all_ids, [r[0] for r in rows], sorted(r[1] for r in rows))


@dataclass
class Hit:
    key: tuple
    object_id: uuid.UUID | None = None
    entity_id: uuid.UUID | None = None
    table_row_id: uuid.UUID | None = None
    text: str | None = None
    raw: float = 0.0


def _tsquery(keywords: list[str]) -> str:
    parts = []
    for k in keywords:
        k = re.sub(r"[^a-z0-9]", "", k.lower())
        if k:
            parts.append(f"{k}:*" if len(k) >= 4 else k)
    return " | ".join(dict.fromkeys(parts))


def _sql_scope(version_id, scope: Scope | None, object_types, alias: str = "io",
               page_ids=None) -> tuple[str, dict]:
    conds, params = [], {}
    if version_id is not None:
        conds.append(vsql(f"{alias}.document_version_id", version_id, params))
    if scope is not None and scope.active:
        conds.append(f"({alias}.toc_node_id = ANY(:scope_nodes) OR {alias}.page_id = ANY(:scope_pages))")
        params["scope_nodes"], params["scope_pages"] = scope.all_node_ids, scope.page_ids or [uuid.uuid4()]
    if object_types:
        conds.append(f"{alias}.object_type = ANY(:otypes)")
        params["otypes"] = list(object_types)
    if page_ids is not None:  # page filter (Evidence RAG page_range); an empty list matches nothing
        conds.append(f"{alias}.page_id = ANY(:pf_pages)")
        params["pf_pages"] = [uuid.UUID(str(p)) for p in page_ids] or [uuid.uuid4()]
    return (" AND " + " AND ".join(conds)) if conds else "", params


def signal_semantic(client, collection: str, qvec, version_id, scope: Scope | None, object_types, limit: int,
                    page_ids=None, representations=None):
    if client is None or qvec is None:
        return [], "no embedder"
    if not client.collection_exists(collection):
        return [], "text collection missing - run the index stage"
    must = []
    if version_id is not None:
        must.append(match("document_version_id", version_id))
    if scope is not None and scope.active:
        must.append(match("toc_node_ids", scope.toc_node_ids))
    if object_types:
        must.append(models.FieldCondition(key="object_type", match=models.MatchAny(any=list(object_types))))
    if page_ids is not None:
        must.append(match("page_id", [str(p) for p in page_ids] or [str(uuid.uuid4())]))
    if representations:
        must.append(match("representation", list(representations)))
    pts = client.query_points(collection, query=qvec, query_filter=make_filter(must), limit=limit,
                              with_payload=True).points
    hits = []
    for p in pts:
        pl = p.payload or {}
        oid, eid, rid = pl.get("information_object_id"), pl.get("entity_id"), pl.get("table_row_id")
        if rid:
            key = ("row", rid)
        elif oid:
            key = ("obj", oid)
        elif eid:
            key = ("ent", eid)
        else:
            continue
        hits.append(Hit(key, uuid.UUID(oid) if oid else (uuid.UUID(pl["occurrence_object_id"])
                                                          if pl.get("occurrence_object_id") else None),
                        uuid.UUID(eid) if eid else None, uuid.UUID(rid) if rid else None,
                        pl.get("content_text"), float(p.score)))
    return hits, None


def signal_fulltext(s: Session, keywords, version_id, scope, object_types, limit: int, page_ids=None):
    tsq = _tsquery(keywords)
    if not tsq:
        return []
    where, params = _sql_scope(version_id, scope, object_types, page_ids=page_ids)
    params.update({"tsq": tsq, "n": limit})
    doc = "to_tsvector('simple', coalesce(io.title,'') || ' ' || coalesce(io.content_text,''))"
    rows = s.execute(text(f"""
        SELECT io.id, ts_rank_cd({doc}, q) AS r FROM information_objects io, to_tsquery('simple', :tsq) q
        WHERE {doc} @@ q {where} ORDER BY r DESC, io.id LIMIT :n"""), params).all()
    return [Hit(("obj", str(i)), i, raw=float(r)) for i, r in rows]


def _ident_pattern(ident: str) -> str:
    parts = re.findall(r"[A-Za-z0-9]+", ident)
    return "%" + "%".join(parts) + "%" if parts else ""


def signal_identifier(s: Session, identifiers, version_id, scope, object_types, limit: int, page_ids=None):
    hits: list[Hit] = []
    where, params = _sql_scope(version_id, scope, object_types, page_ids=page_ids)
    for ident in identifiers:
        pat = _ident_pattern(ident["text"])
        if not pat:
            continue
        rows = s.execute(text(f"""
            SELECT io.id FROM information_objects io
            WHERE (io.content_text ILIKE :pat OR io.title ILIKE :pat OR io.normalized_text ILIKE :pat) {where}
            ORDER BY length(coalesce(io.content_text, '')), io.id LIMIT :n"""),
            {**params, "pat": pat, "n": limit}).all()
        hits.extend(Hit(("obj", str(r[0])), r[0], raw=1.0) for r in rows)
    return hits


def signal_entity(s: Session, identifiers, version_id, scope, object_types, limit: int, page_ids=None):
    hits: list[Hit] = []
    where, params = _sql_scope(version_id, scope, object_types, page_ids=page_ids)
    for ident in identifiers:
        rows = s.execute(text(f"""
            SELECT e.id, io.id FROM entities e
            JOIN object_entities oe ON oe.entity_id = e.id
            JOIN information_objects io ON io.id = oe.information_object_id
            WHERE upper(regexp_replace(coalesce(e.canonical_identifier, e.canonical_name), '[^A-Za-z0-9]', '', 'g')) = :norm
            {where} ORDER BY io.id LIMIT :n"""), {**params, "norm": ident["normalized"], "n": limit}).all()
        hits.extend(Hit(("obj", str(oid)), oid, eid, raw=1.0) for eid, oid in rows)
    return hits


def signal_table_rows(s: Session, keywords, identifiers, version_id, scope, object_types, limit: int,
                      page_ids=None):
    tsq = _tsquery(keywords)
    pats = [p for p in (_ident_pattern(i["text"]) for i in identifiers) if p]
    if not tsq and not pats:
        return []
    where, params = _sql_scope(version_id, scope, object_types, page_ids=page_ids)
    conds = []
    if tsq:
        conds.append("to_tsvector('simple', r.row_data::text) @@ to_tsquery('simple', :tsq)")
        params["tsq"] = tsq
    if pats:
        conds.append("r.row_data::text ILIKE ANY(:pats)")
        params["pats"] = pats
    rank = "ts_rank_cd(to_tsvector('simple', r.row_data::text), to_tsquery('simple', :tsq))" if tsq else "1.0"
    rows = s.execute(text(f"""
        SELECT r.id, t.information_object_id, {rank} AS rk FROM table_rows r
        JOIN extracted_tables t ON t.id = r.table_id
        JOIN information_objects io ON io.id = t.information_object_id
        WHERE ({' OR '.join(conds)}) {where} ORDER BY rk DESC, r.id LIMIT :n"""), {**params, "n": limit}).all()
    return [Hit(("row", str(rid)), oid, table_row_id=rid, raw=float(rk)) for rid, oid, rk in rows]


def fuse(signal_hits: dict[str, list[Hit]], weights: dict, k: int) -> list[dict]:
    fused: dict[tuple, dict] = {}
    active = [n for n, h in signal_hits.items() if h]
    denom = sum(float(weights.get(n, 1.0)) / (k + 1) for n in active) or 1.0
    for name, hits in signal_hits.items():
        w = float(weights.get(name, 1.0))
        seen: set = set()
        rank = 0
        for h in hits:
            if h.key in seen:
                continue
            seen.add(h.key)
            rank += 1
            f = fused.setdefault(h.key, {"hit": h, "rrf": 0.0, "signals": {}})
            f["rrf"] += w / (k + rank)
            f["signals"][name] = {"rank": rank, "score": round(h.raw, 4)}
            if f["hit"].object_id is None and h.object_id is not None:
                f["hit"].object_id = h.object_id
            if f["hit"].entity_id is None and h.entity_id is not None:
                f["hit"].entity_id = h.entity_id
            if not f["hit"].text and h.text:
                f["hit"].text = h.text
    out = sorted(fused.values(), key=lambda f: -f["rrf"])
    for f in out:
        f["score"] = round(min(1.0, f["rrf"] / denom), 4)
    return out


def retrieve(s: Session, *, keywords, identifiers, query_text, version_id, scope: Scope | None, object_types,
             cfg: dict, icfg: dict, client=None, qvec=None, limit: int | None = None,
             extra_vectors: list | None = None) -> tuple[list[dict], dict]:
    rc = cfg.get("retrieval") or {}
    per = int(rc.get("per_signal_limit", 50))
    info: dict = {}
    sh: dict[str, list[Hit]] = {}
    try:
        sh["semantic"], note = signal_semantic(client, icfg["text_collection"], qvec, version_id, scope,
                                               object_types, per)
        if note:
            info["semantic"] = note
    except Exception as e:  # noqa: BLE001
        sh["semantic"] = []
        info["semantic"] = f"error: {e}"
    for i, vec in enumerate(extra_vectors or []):
        try:
            hits, _ = signal_semantic(client, icfg["text_collection"], vec, version_id, scope, object_types, per)
            sh.setdefault("subquery", []).extend(hits)
        except Exception as e:  # noqa: BLE001
            info[f"subquery_{i}"] = f"error: {e}"
    sh["fulltext"] = signal_fulltext(s, keywords, version_id, scope, object_types, per)
    sh["identifier"] = signal_identifier(s, identifiers, version_id, scope, object_types, per)
    sh["entity"] = signal_entity(s, identifiers, version_id, scope, object_types, per)
    sh["table_row"] = signal_table_rows(s, keywords, identifiers, version_id, scope, object_types, per)
    info["hits"] = {k: len(v) for k, v in sh.items()}
    usage.record_retrieval(info["hits"], engine="standard", notes=info)
    fused = fuse(sh, rc.get("weights") or {}, int(rc.get("rrf_k", 60)))
    return fused[: limit or int(cfg.get("scoped_top_k", 20))], info


# ------------------------------------------------------------------------------------------------ hydration
DEFAULT_VIEW_TYPES = ("view",)


def section_paths(s: Session, pages: dict, objs: dict) -> dict[uuid.UUID, list[dict]]:
    """Object id -> section path (root first) of the deepest TOC node of the hit: the deepest page_sections
    membership of its page (nested TOCs, heading subsections), or the object's own section when deeper."""
    pids = list(pages)
    leaf_of_page: dict = {}
    if pids:
        for pid, nid in s.execute(text("""
                SELECT DISTINCT ON (ps.page_id) ps.page_id, t.id FROM page_sections ps
                JOIN toc_nodes t ON t.id = ps.toc_node_id
                WHERE ps.page_id = ANY(:pids) AND coalesce(ps.status, 'confirmed') <> 'rejected'
                ORDER BY ps.page_id, t.depth DESC, (ps.role = 'primary') DESC, t.start_page DESC NULLS LAST, t.id"""),
                {"pids": pids}):
            leaf_of_page[pid] = nid
    for pid, p in pages.items():
        if pid not in leaf_of_page and p.toc_node_id:
            leaf_of_page[pid] = p.toc_node_id
    cands = set(leaf_of_page.values()) | {o.toc_node_id for o in objs.values() if o.toc_node_id}
    if not cands:
        return {}
    chains: dict = defaultdict(list)
    for leaf, nid, title, docno, ntype, depth in s.execute(text("""
            WITH RECURSIVE a AS (
              SELECT id AS leaf, id, parent_id, title, doc_number, node_type, depth, 0 AS lvl
              FROM toc_nodes WHERE id = ANY(:ids)
              UNION ALL
              SELECT a.leaf, t.id, t.parent_id, t.title, t.doc_number, t.node_type, t.depth, a.lvl + 1
              FROM toc_nodes t JOIN a ON t.id = a.parent_id WHERE a.lvl < 30)
            SELECT leaf, id, title, doc_number, node_type, depth FROM a ORDER BY leaf, lvl DESC"""),
            {"ids": list(cands)}):
        chains[leaf].append({"id": str(nid), "title": title, "doc_number": docno, "node_type": ntype,
                             "depth": depth})
    out = {}
    for oid, o in objs.items():
        page_leaf = leaf_of_page.get(o.page_id)
        best = page_leaf
        if o.toc_node_id and (best is None or len(chains.get(o.toc_node_id, [])) > len(chains.get(best, []))):
            best = o.toc_node_id
        if best is not None:
            out[oid] = chains.get(best, [])
    return out


def object_views(s: Session, objs: dict, view_types) -> dict[uuid.UUID, dict]:
    """Object id -> the drawing view it belongs to: IN_VIEW edge (not rejected), else its own region or the
    nearest ancestor region whose type is a view type; a drawing_view object maps to its own view."""
    if not objs:
        return {}
    oids = list(objs)
    start: dict = {}
    for oid, rid, status in s.execute(text("""
            SELECT src_id, tgt_id, status FROM graph_edges WHERE rel_type = 'IN_VIEW' AND src_kind = 'object'
              AND tgt_kind = 'region' AND src_id = ANY(:oids) AND status <> 'rejected'
            ORDER BY src_id, (status = 'confirmed') DESC, confidence DESC NULLS LAST, tgt_id"""), {"oids": oids}):
        start.setdefault(oid, (rid, status, "IN_VIEW"))
    for oid, o in objs.items():
        if oid in start:
            continue
        if o.region_id:
            start[oid] = (o.region_id, "confirmed", "region")
    rids = list({x[0] for x in start.values()})
    if not rids:
        return {}
    found = {}
    for st, rid, rtype, rsub, label, bbox, pid in s.execute(text("""
            WITH RECURSIVE r AS (
              SELECT id AS start, id, parent_region_id, 0 AS lvl FROM regions WHERE id = ANY(:rids)
              UNION ALL
              SELECT r.start, x.id, x.parent_region_id, r.lvl + 1 FROM regions x JOIN r ON x.id = r.parent_region_id
              WHERE r.lvl < 8)
            SELECT DISTINCT ON (r.start) r.start, g.id, g.region_type, g.region_subtype, g.label, g.bbox_normalized,
                   g.page_id
            FROM r JOIN regions g ON g.id = r.id WHERE g.region_type = ANY(:vt) ORDER BY r.start, r.lvl"""),
            {"rids": rids, "vt": list(view_types or DEFAULT_VIEW_TYPES)}):
        found[st] = {"id": str(rid), "label": label, "region_type": rtype, "subtype": rsub, "bbox_normalized": bbox,
                     "page_id": str(pid)}
    out = {}
    for oid, (rid, status, via) in start.items():
        v = found.get(rid)
        if v:
            out[oid] = {**v, "via": via, "status": status}
    return out


def section_label(path: list[dict] | None) -> str:
    """'B224-... P&ID FIRE WATER > Sheet 2 details' (pack root left out)."""
    parts = []
    for n in path or []:
        if n.get("node_type") == "pack":
            continue
        parts.append(f"{n.get('doc_number') or ''} {n.get('title') or ''}".strip())
    return " > ".join(p for p in parts if p)


def hydrate(s: Session, fused: list[dict], snippet_chars: int = 500, view_types=None) -> list[dict]:
    oids = {f["hit"].object_id for f in fused if f["hit"].object_id}
    rids = {f["hit"].table_row_id for f in fused if f["hit"].table_row_id}
    eids = {f["hit"].entity_id for f in fused if f["hit"].entity_id}
    objs = {o.id: o for o in s.scalars(select(InformationObject).where(InformationObject.id.in_(oids)))} if oids else {}
    rows = {r.id: r for r in s.scalars(select(TableRow).where(TableRow.id.in_(rids)))} if rids else {}
    ents = {e.id: e for e in s.scalars(select(Entity).where(Entity.id.in_(eids)))} if eids else {}
    pids = {o.page_id for o in objs.values()}
    pages = {p.id: p for p in s.scalars(select(Page).where(Page.id.in_(pids)))} if pids else {}
    vids = {p.document_version_id for p in pages.values()}
    offsets = {v.id: v.page_offset or 0 for v in s.scalars(select(DocumentVersion).where(DocumentVersion.id.in_(vids)))} if vids else {}
    reg_ids = {o.region_id for o in objs.values() if o.region_id}
    regions = {r.id: r for r in s.scalars(select(Region).where(Region.id.in_(reg_ids)))} if reg_ids else {}
    node_ids = {o.toc_node_id or (pages[o.page_id].toc_node_id if o.page_id in pages else None) for o in objs.values()}
    node_ids.discard(None)
    nodes = {n.id: n for n in s.scalars(select(TocNode).where(TocNode.id.in_(node_ids)))} if node_ids else {}
    ev: dict = {}
    if oids:
        for e in s.scalars(select(ObjectEvidence).where(ObjectEvidence.information_object_id.in_(oids))
                           .order_by(ObjectEvidence.created_at)):
            ev.setdefault(e.information_object_id, e)
    paths = section_paths(s, pages, objs)
    views = object_views(s, objs, view_types)

    out = []
    for f in fused:
        h: Hit = f["hit"]
        o = objs.get(h.object_id) if h.object_id else None
        row = rows.get(h.table_row_id) if h.table_row_id else None
        ent = ents.get(h.entity_id) if h.entity_id else None
        if o is None and ent is None:
            continue  # stale index entry (object deleted since indexing)
        page = pages.get(o.page_id) if o else None
        node = nodes.get(o.toc_node_id or (page.toc_node_id if page else None)) if o else None
        reg = regions.get(o.region_id) if o and o.region_id else None
        e = ev.get(o.id) if o else None
        is_entity = h.key[0] == "ent"
        if is_entity and ent is None:
            continue
        if is_entity and ent is not None:
            txt = (f"{ent.entity_type} {ent.canonical_identifier or ''}: {ent.canonical_name}. "
                   f"{ent.description or ''}").strip()
            bbox = o.bbox_normalized if o else None
        elif row is not None:
            body = "; ".join(f"{k}: {v}" for k, v in row.row_data.items() if v not in (None, "")) \
                if isinstance(row.row_data, dict) else str(row.row_data)
            txt = (f"{o.title} - " if o and o.title else "") + body
            bbox = row.normalized_bbox or (o.bbox_normalized if o else None)
        elif o is not None:
            txt = " ".join(x for x in (o.title, o.content_text) if x) or (h.text or "")
            bbox = o.bbox_normalized
        else:
            txt = h.text or f"{ent.entity_type} {ent.canonical_identifier or ''} {ent.canonical_name}"
            bbox = None
        pack = (page.pack_page_number or (offsets.get(page.document_version_id, 0) + page.page_number)) if page else None
        path = paths.get(o.id) if o else None
        view = views.get(o.id) if o else None
        out.append({
            "text": truncate(" ".join(txt.split()), snippet_chars),
            "score": f["score"],
            "signals": f["signals"],
            "object_id": str(o.id) if o else None,
            "object_type": "entity" if is_entity else ("table_row" if row is not None else o.object_type),
            "object_subtype": (ent.entity_type if is_entity and ent else (o.object_subtype if o else None)),
            "entity_id": str(ent.id) if ent else None,
            "table_row_id": str(row.id) if row else None,
            "document_version_id": str(page.document_version_id) if page else None,
            "page_number": page.page_number if page else None,
            "pack_page_number": pack,
            "bbox": bbox,
            "toc_node": ({"id": str(node.id), "title": node.title, "doc_number": node.doc_number,
                          "doc_kind": node.doc_kind} if node else None),
            "section_path": path or [],
            "section": section_label(path) or None,
            "printed_label": page.printed_label if page else None,
            "view": view,
            "uncertain": False,
            "evidence": {
                "page_id": str(page.id) if page else None,
                "page_number": page.page_number if page else None,
                "pack_page_number": pack,
                "printed_label": page.printed_label if page else None,
                "section": section_label(path) or None,
                "view": view,
                "bbox_normalized": bbox,
                "region": ({"id": str(reg.id), "type": reg.region_type, "label": reg.label,
                            "bbox_normalized": reg.bbox_normalized} if reg else None),
                "crop_uri": (reg.crop_uri if reg else None) or (e.source_crop_uri if e else None),
                "image_uri": page.image_uri if page else None,
                "thumb_uri": page.thumb_uri if page else None,
                "source_text": truncate(e.source_text, snippet_chars) if e and e.source_text else None,
                "evidence_type": e.evidence_type if e else None,
                "extraction_method": o.extraction_method if o else None,
                "confidence": o.confidence if o else None,
                "verification_status": o.verification_status if o else None,
            },
        })
    return out


def toc_node_results(s: Session, node_ids: list[str], cands: dict[str, dict]) -> list[dict]:
    """The routed TOC documents themselves as results (navigation / identifier lookups)."""
    out = []
    ids = [uuid.UUID(x) for x in node_ids]
    nodes = {n.id: n for n in s.scalars(select(TocNode).where(TocNode.id.in_(ids)))} if ids else {}
    first_pages = {}
    if ids:
        for nid, pid, pno, pack, img, thumb, plabel in s.execute(text("""
                SELECT DISTINCT ON (t.id) t.id, p.id, p.page_number, p.pack_page_number, p.image_uri, p.thumb_uri,
                       p.printed_label
                FROM toc_nodes t JOIN pages p ON p.document_version_id = t.document_version_id
                 AND (p.toc_node_id = t.id OR (t.start_page IS NOT NULL AND p.page_number = t.start_page))
                WHERE t.id = ANY(:ids) ORDER BY t.id, p.page_number"""), {"ids": ids}):
            first_pages[nid] = (pid, pno, pack, img, thumb, plabel)
    for nid in ids:
        n = nodes.get(nid)
        if n is None:
            continue
        pid, pno, pack, img, thumb, plabel = first_pages.get(nid, (None, n.start_page, n.pack_start_page, None, None,
                                                                    None))
        c = cands.get(str(nid), {})
        out.append({
            "text": n.summary or f"[{n.doc_number or ''}] {n.title}".strip(),
            "score": c.get("score", 0.0),
            "signals": {"toc_node": {"rank": len(out) + 1, "score": c.get("score", 0.0)}},
            "object_id": None, "object_type": "toc_node", "object_subtype": n.doc_kind, "entity_id": None,
            "table_row_id": None, "document_version_id": str(n.document_version_id),
            "page_number": pno, "pack_page_number": pack, "bbox": None,
            "toc_node": {"id": str(n.id), "title": n.title, "doc_number": n.doc_number, "doc_kind": n.doc_kind},
            "section_path": [], "section": f"{n.doc_number or ''} {n.title}".strip(), "printed_label": plabel,
            "view": None, "uncertain": False,
            "evidence": {"page_id": str(pid) if pid else None, "page_number": pno, "pack_page_number": pack,
                         "printed_label": plabel,
                         "bbox_normalized": n.toc_bbox_normalized, "toc_page_number": n.toc_page_number,
                         "image_uri": img, "thumb_uri": thumb, "region": None, "crop_uri": None,
                         "source_text": None, "verification_status": n.verification_status,
                         "start_page": n.start_page, "end_page": n.end_page},
        })
    return out


# ------------------------------------------------------------------------------------------------ graph
def hub_threshold(s: Session, version_id, gcfg: dict) -> int:
    """Degree above which a node is not expanded through: the configured percentile of node degree over the
    version's stored edges (bounded sample), never below hub.min_degree."""
    hc = gcfg.get("hub") or {}
    floor = max(1, int(hc.get("min_degree", 50)))
    pct = hc.get("percentile")
    if pct is None or version_id is None or is_multi(version_id):
        return floor
    v = s.execute(text("""
        WITH e AS (SELECT src_id, tgt_id FROM graph_edges WHERE document_version_id = :v LIMIT :lim),
             d AS (SELECT n, count(*) AS c FROM (SELECT src_id AS n FROM e UNION ALL SELECT tgt_id FROM e) q GROUP BY n)
        SELECT percentile_disc(:p) WITHIN GROUP (ORDER BY c) FROM d"""),
        {"v": version_id, "lim": int(hc.get("sample_limit", 200000)), "p": float(pct)}).scalar()
    return max(floor, int(v or 0))


def _seeds(s: Session, results: list[dict], gcfg: dict) -> dict[tuple[str, uuid.UUID], dict]:
    """(kind, id) -> {score, n} for the top hits; alias seeds (table object -> table, row -> table,
    drawing_view object -> view region) share the hit's score."""
    seeds: dict[tuple[str, uuid.UUID], dict] = {}

    def add(kind, nid, score, n):
        if nid is None:
            return
        nid = nid if isinstance(nid, uuid.UUID) else uuid.UUID(str(nid))
        cur = seeds.get((kind, nid))
        if cur is None or score > cur["score"]:
            seeds[(kind, nid)] = {"score": score, "n": n}

    top = [r for r in results if r.get("object_type") != "toc_node"][: int(gcfg.get("from_top_hits", 6))]
    for i, r in enumerate(top):
        sc = float(r.get("score") or 0.0)
        if r.get("table_row_id"):
            add("row", r["table_row_id"], sc, i)
        if r.get("object_id"):
            add("object", r["object_id"], sc, i)
        if r.get("entity_id") and r.get("object_type") == "entity":
            add("entity", r["entity_id"], sc, i)
        if r.get("region_id") and r.get("object_type") == "region":  # a view region result (_region_results)
            add("region", r["region_id"], sc, i)
    if not gcfg.get("alias_seeds", True) or not seeds:
        return seeds
    oids = [k[1] for k in seeds if k[0] == "object"]
    rids = [k[1] for k in seeds if k[0] == "row"]
    if oids:
        for tid, oid in s.execute(text("SELECT id, information_object_id FROM extracted_tables "
                                       "WHERE information_object_id = ANY(:o)"), {"o": oids}):
            add("table", tid, seeds[("object", oid)]["score"], seeds[("object", oid)]["n"])
        # a drawing_view hit also seeds its view region (IN_VIEW / REFERENCES_VIEW / SECTION_CUT_IN hang off it)
        for oid, rid in s.execute(text("SELECT id, region_id FROM information_objects WHERE id = ANY(:o) "
                                       "AND object_type = 'drawing_view' AND region_id IS NOT NULL"), {"o": oids}):
            add("region", rid, seeds[("object", oid)]["score"], seeds[("object", oid)]["n"])
    if rids:
        for rid, tid in s.execute(text("SELECT id, table_id FROM table_rows WHERE id = ANY(:r)"), {"r": rids}):
            add("table", tid, seeds[("row", rid)]["score"], seeds[("row", rid)]["n"])
    return seeds


def _paths(nb: dict, seeds: dict, gcfg: dict) -> dict[uuid.UUID, dict]:
    """Best path to every reached node: score = parent score * decay * edge confidence (* uncertain_factor when
    the hop is uncertain); among equal scores a certain path wins. Returns {node_id: {score, uncertain, depth,
    via: [hops], seed}}."""
    decay = float(gcfg.get("score_decay", 0.6))
    ufac = float(gcfg.get("uncertain_factor", 0.5))
    ust = set(gcfg.get("uncertain_statuses") or ["candidate", "needs_review"])
    uti = set(gcfg.get("uncertain_tiers") or ["AMBIGUOUS"])
    best: dict[uuid.UUID, dict] = {}
    for (kind, nid), sd in seeds.items():
        if nid not in best or sd["score"] > best[nid]["score"]:
            best[nid] = {"score": sd["score"], "uncertain": False, "depth": 0, "via": [], "seed": str(nid),
                         "kind": kind}
    nodes = nb["nodes"]
    max_d = max((n.get("depth", 0) for n in nodes.values()), default=0)
    for d in range(1, max_d + 1):
        for e in nb["edges"]:
            for a, b in (("src_id", "tgt_id"), ("tgt_id", "src_id")):
                p, c = e[a], e[b]
                if p not in best or best[p]["depth"] != d - 1 or nodes.get(c, {}).get("depth") != d:
                    continue
                unc_edge = e.get("status") in ust or e.get("tier") in uti
                unc = best[p]["uncertain"] or unc_edge
                score = best[p]["score"] * decay * float(e.get("confidence") if e.get("confidence") is not None
                                                         else 1.0)
                if unc_edge:
                    score *= ufac
                hop = {"rel_type": e["rel_type"], "status": e.get("status"), "tier": e.get("tier"),
                       "confidence": e.get("confidence"), "origin": e.get("origin"), "edge_id": str(e["id"]),
                       "from": {"kind": nodes.get(p, {}).get("kind"), "id": str(p)},
                       "direction": "out" if a == "src_id" else "in"}
                cur = best.get(c)
                if cur is None or (score, not unc) > (cur["score"], not cur["uncertain"]):
                    best[c] = {"score": score, "uncertain": unc, "depth": d, "via": [*best[p]["via"], hop],
                               "seed": best[p]["seed"], "kind": nodes.get(c, {}).get("kind")}
    return best


def _region_results(s: Session, rids: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    """Minimal result dicts for view regions that have no drawing_view object (label + bbox + page)."""
    if not rids:
        return {}
    out = {}
    for r in s.execute(text("""
            SELECT r.id, r.region_type, r.region_subtype, r.label, r.bbox_normalized, r.crop_uri, p.id AS page_id,
                   p.page_number, p.pack_page_number, p.printed_label, p.image_uri, p.thumb_uri, p.document_version_id,
                   v.page_offset, t.id AS toc_id, t.title AS toc_title, t.doc_number, t.doc_kind
            FROM regions r JOIN pages p ON p.id = r.page_id JOIN document_versions v ON v.id = p.document_version_id
            LEFT JOIN toc_nodes t ON t.id = coalesce(r.toc_node_id, p.toc_node_id)
            WHERE r.id = ANY(:ids)"""), {"ids": rids}).mappings():
        pack = r["pack_page_number"] or ((r["page_offset"] or 0) + r["page_number"])
        label = r["label"] or r["region_type"]
        view = {"id": str(r["id"]), "label": r["label"], "region_type": r["region_type"], "subtype": r["region_subtype"],
                "bbox_normalized": r["bbox_normalized"], "page_id": str(r["page_id"]), "via": "self",
                "status": "confirmed"}
        out[r["id"]] = {
            "text": f"Drawing view {label}" + (f" ({r['region_subtype']})" if r["region_subtype"] else ""),
            "score": 0.0, "signals": {}, "object_id": None, "object_type": "region",
            "object_subtype": r["region_subtype"] or r["region_type"], "entity_id": None, "table_row_id": None,
            "region_id": str(r["id"]), "document_version_id": str(r["document_version_id"]),
            "page_number": r["page_number"], "pack_page_number": pack, "bbox": r["bbox_normalized"],
            "toc_node": ({"id": str(r["toc_id"]), "title": r["toc_title"], "doc_number": r["doc_number"],
                          "doc_kind": r["doc_kind"]} if r["toc_id"] else None),
            "section_path": [], "section": None, "printed_label": r["printed_label"], "view": view,
            "uncertain": False,
            "evidence": {"page_id": str(r["page_id"]), "page_number": r["page_number"], "pack_page_number": pack,
                         "printed_label": r["printed_label"], "section": None, "view": view,
                         "bbox_normalized": r["bbox_normalized"], "region": {"id": str(r["id"]),
                         "type": r["region_type"], "label": r["label"], "bbox_normalized": r["bbox_normalized"]},
                         "crop_uri": r["crop_uri"], "image_uri": r["image_uri"], "thumb_uri": r["thumb_uri"],
                         "source_text": None, "evidence_type": "region"},
        }
    return out


def page_section_paths(s: Session, page_ids) -> dict[uuid.UUID, list[dict]]:
    """Page id -> section path (root first) of the deepest TOC node of the page (section_paths for pages)."""
    from types import SimpleNamespace

    ids = [p if isinstance(p, uuid.UUID) else uuid.UUID(str(p)) for p in page_ids or []]
    pages = {p.id: p for p in s.scalars(select(Page).where(Page.id.in_(ids)))} if ids else {}
    return section_paths(s, pages, {pid: SimpleNamespace(page_id=pid, toc_node_id=None) for pid in pages})


def page_results(s: Session, page_ids, snippet_chars: int = 500) -> dict[uuid.UUID, dict]:
    """Minimal result dicts (hydrate shape) for whole pages - visual page hits, page references. bbox is None:
    the evidence is the whole page image, no box is invented."""
    ids = [p if isinstance(p, uuid.UUID) else uuid.UUID(str(p)) for p in page_ids or []]
    if not ids:
        return {}
    paths = page_section_paths(s, ids)
    out = {}
    for r in s.execute(text("""
            SELECT p.id, p.page_number, p.pack_page_number, p.printed_label, p.image_uri, p.thumb_uri,
                   p.document_version_id, p.page_family, p.summary, left(p.full_text, :n) AS full_text,
                   v.page_offset, t.id AS toc_id, t.title AS toc_title, t.doc_number, t.doc_kind
            FROM pages p JOIN document_versions v ON v.id = p.document_version_id
            LEFT JOIN toc_nodes t ON t.id = p.toc_node_id
            WHERE p.id = ANY(:ids)"""), {"ids": ids, "n": int(snippet_chars)}).mappings():
        pack = r["pack_page_number"] or ((r["page_offset"] or 0) + r["page_number"])
        path = paths.get(r["id"]) or []
        body = r["summary"] or r["full_text"] or ""
        label = f"Page {r['page_number']}" + (f' (printed "{r["printed_label"]}")' if r["printed_label"] else "")
        out[r["id"]] = {
            "text": truncate(" ".join(f"{label}. {body}".split()), snippet_chars),
            "score": 0.0, "signals": {}, "object_id": None, "object_type": "page",
            "object_subtype": r["page_family"], "entity_id": None, "table_row_id": None, "region_id": None,
            "page_id": str(r["id"]), "document_version_id": str(r["document_version_id"]),
            "page_number": r["page_number"], "pack_page_number": pack, "bbox": None,
            "toc_node": ({"id": str(r["toc_id"]), "title": r["toc_title"], "doc_number": r["doc_number"],
                          "doc_kind": r["doc_kind"]} if r["toc_id"] else None),
            "section_path": path, "section": section_label(path) or None, "printed_label": r["printed_label"],
            "view": None, "uncertain": False,
            "evidence": {"page_id": str(r["id"]), "page_number": r["page_number"], "pack_page_number": pack,
                         "printed_label": r["printed_label"], "section": section_label(path) or None, "view": None,
                         "bbox_normalized": None, "region": None, "crop_uri": None, "image_uri": r["image_uri"],
                         "thumb_uri": r["thumb_uri"], "source_text": None, "evidence_type": "page"},
        }
    return out


def graph_expand(s: Session, results: list[dict], *, version_id, intent: str, gcfg: dict,
                 snippet_chars: int = 500, view_types=None) -> tuple[list[dict], dict]:
    """Bounded traversal from the top hits over graph_edges_all (eidos.graph.neighbors).

    - depth <= 2 (gcfg.max_depth, hard-capped at 2), edge types from gcfg.intents[intent] (else .default) minus
      gcfg.never_expand, so containment edges (section/page membership) are never followed;
    - nodes above the hub degree threshold are reached but not expanded through;
    - linked objects / entities / table rows / views become extra results with decayed scores;
    - a character budget over the seed hits + linked context: seeds always stay, linked items are added best
      first while they fit;
    - context reached through a candidate / needs_review / AMBIGUOUS edge is marked uncertain.
    Returns (added results, info)."""
    from eidos.graph import neighbors

    info: dict = {"enabled": bool(gcfg.get("enabled", True)), "intent": intent, "seeds": 0, "rel_types": [],
                  "hub_max_degree": None, "visited_nodes": 0, "edges": 0, "hubs": [], "truncated": False,
                  "added": 0, "uncertain_added": 0, "skipped_budget": 0, "budget": {}}
    if not info["enabled"] or not results:
        return [], info
    intents = gcfg.get("intents") or {}
    never = set(gcfg.get("never_expand") or [])
    rel_types = [r for r in dict.fromkeys(intents.get(intent) or intents.get("default") or []) if r not in never]
    info["rel_types"] = rel_types
    seeds = _seeds(s, results, gcfg)
    info["seeds"] = len(seeds)
    if not seeds or not rel_types:
        return [], info
    depth = max(1, min(2, int(gcfg.get("max_depth", 2))))
    hub = hub_threshold(s, version_id, gcfg)
    info["hub_max_degree"] = hub
    nb = neighbors(s, list(seeds), version_id=version_id, rel_types=rel_types, depth=depth,
                   max_nodes=int(gcfg.get("max_nodes", 150)),
                   statuses=tuple(gcfg.get("statuses") or ("confirmed", "candidate", "needs_review")),
                   hub_max_degree=hub)
    info.update(visited_nodes=len(nb["nodes"]), edges=len(nb["edges"]), truncated=nb["truncated"],
                hubs=[str(n) for n, d in nb["nodes"].items() if d.get("hub")])
    best = _paths(nb, seeds, gcfg)
    seed_ids = {k[1] for k in seeds}
    kinds = set(gcfg.get("context_kinds") or ["object", "entity", "row", "region", "table"])
    cand = {nid: p for nid, p in best.items() if nid not in seed_ids and p["kind"] in kinds}
    if not cand:
        return [], info

    # node -> hydration hit (object / entity occurrence / row / table object / view region)
    by_kind: dict[str, list[uuid.UUID]] = defaultdict(list)
    for nid, p in cand.items():
        by_kind[p["kind"]].append(nid)
    hits: dict[uuid.UUID, Hit] = {}
    for nid in by_kind.get("object", []):
        hits[nid] = Hit(("obj", str(nid)), nid)
    if by_kind.get("entity"):
        occ = dict(s.execute(text("""SELECT DISTINCT ON (entity_id) entity_id, information_object_id
                                     FROM object_entities WHERE entity_id = ANY(:e)
                                     ORDER BY entity_id, (association_type = 'depicts') DESC, information_object_id"""),
                             {"e": by_kind["entity"]}).all())
        for nid in by_kind["entity"]:
            hits[nid] = Hit(("ent", str(nid)), occ.get(nid), nid)
    if by_kind.get("row"):
        for rid, oid in s.execute(text("SELECT r.id, t.information_object_id FROM table_rows r "
                                       "JOIN extracted_tables t ON t.id = r.table_id WHERE r.id = ANY(:r)"),
                                  {"r": by_kind["row"]}):
            hits[rid] = Hit(("row", str(rid)), oid, table_row_id=rid)
    if by_kind.get("table"):
        for tid, oid in s.execute(text("SELECT id, information_object_id FROM extracted_tables WHERE id = ANY(:t)"),
                                  {"t": by_kind["table"]}):
            hits[tid] = Hit(("obj", str(oid)), oid)
    region_ids = by_kind.get("region", [])
    region_obj: dict = {}
    if region_ids:
        # a view region is represented by its drawing_view object (same region_id). structured_content.view_id is
        # the printed view id ("A-A", "1"), not a region id, so it is not used for this mapping.
        for oid, rid in s.execute(text("""
                SELECT DISTINCT ON (region_id) id, region_id FROM information_objects
                WHERE object_type = 'drawing_view' AND region_id = ANY(:r)
                ORDER BY region_id, id"""), {"r": region_ids}):
            region_obj[rid] = oid
        for rid in region_ids:
            if rid in region_obj:
                hits[rid] = Hit(("obj", str(region_obj[rid])), region_obj[rid])
    fused = [{"hit": h, "score": 0.0, "signals": {}, "_node": nid} for nid, h in hits.items()]
    hydrated = hydrate(s, fused, snippet_chars, view_types)
    node_of = {}
    for f in fused:  # hydrate keeps order but drops stale hits; map results back by key
        node_of.setdefault(f["hit"].key, f["_node"])
    pending: list[tuple[uuid.UUID, dict]] = []
    for r in hydrated:
        key = ("ent", r["entity_id"]) if r["object_type"] == "entity" else (
            ("row", r["table_row_id"]) if r.get("table_row_id") else ("obj", r["object_id"]))
        nid = node_of.get(key)
        if nid is not None:
            pending.append((nid, r))
    bare = _region_results(s, [rid for rid in region_ids if rid not in region_obj])
    pending.extend(bare.items())

    seen_keys = {(r.get("object_type"), r.get("object_id"), r.get("table_row_id"), r.get("entity_id"))
                 for r in results}
    budget = int(gcfg.get("char_budget", 6000))
    top = [r for r in results if r.get("object_type") != "toc_node"][: int(gcfg.get("from_top_hits", 6))]
    used = sum(len(r.get("text") or "") for r in top)  # seed hits always count and always stay
    added: list[dict] = []
    skipped = 0
    max_added = int(gcfg.get("max_added", 12))
    always_unc = set(gcfg.get("always_uncertain_intents") or [])  # e.g. connectivity: never stated as fact
    for nid, r in sorted(pending, key=lambda t: (-cand[t[0]]["score"], cand[t[0]]["uncertain"], str(t[0]))):
        k = (r.get("object_type"), r.get("object_id"), r.get("table_row_id"), r.get("entity_id"))
        if k in seen_keys:
            continue
        n = len(r.get("text") or "")
        if len(added) >= max_added or used + n > budget:
            skipped += 1
            continue
        p = cand[nid]
        seen_keys.add(k)
        used += n
        r["score"] = round(p["score"], 4)
        unc = bool(p["uncertain"]) or intent in always_unc
        r["uncertain"] = unc
        r["graph"] = {"node": {"kind": p["kind"], "id": str(nid)}, "depth": p["depth"], "seed": p["seed"],
                      "via": p["via"], "uncertain": unc}
        r["signals"] = {**(r.get("signals") or {}),
                        "graph": {"depth": p["depth"], "rel_types": [h["rel_type"] for h in p["via"]],
                                  "uncertain": unc}}
        added.append(r)
    info.update(added=len(added), uncertain_added=sum(1 for r in added if r["uncertain"]), skipped_budget=skipped,
                budget={"chars": budget, "used": used, "seed_chars": sum(len(r.get("text") or "") for r in top)})
    return added, info


# ------------------------------------------------------------------------------------------------ expansion
def expand_references(s: Session, results: list[dict], scope: Scope | None, cfg: dict) -> dict:
    """One hop: document references from the top hits -> referenced TOC nodes; entity relationships."""
    ec = cfg.get("expansion") or {}
    top = results[: int(ec.get("from_top_hits", 5))]
    oids = [uuid.UUID(r["object_id"]) for r in top if r.get("object_id")]
    pids = [uuid.UUID(r["evidence"]["page_id"]) for r in top if r.get("evidence", {}).get("page_id")]
    info: dict = {"references": [], "relationships": [], "referenced_node_ids": []}
    if not oids and not pids:
        return info
    in_scope = {str(x) for x in (scope.all_node_ids if scope else [])}
    rows = s.execute(text("""
        SELECT r.referenced_identifier, r.reference_type, r.referenced_toc_node_id, r.source_information_object_id,
               r.resolution_status, t.title, t.doc_number
        FROM document_references r LEFT JOIN toc_nodes t ON t.id = r.referenced_toc_node_id
        WHERE r.source_information_object_id = ANY(:oids) OR r.source_page_id = ANY(:pids)
        ORDER BY (r.referenced_toc_node_id IS NULL), r.referenced_identifier LIMIT 200"""),
        {"oids": oids or [uuid.uuid4()], "pids": pids or [uuid.uuid4()]}).all()
    seen_nodes: list[str] = []
    for ident, rtype, tnode, src_obj, status, title, docno in rows:
        if len(info["references"]) >= int(ec.get("max_references", 6)) * 3:
            break
        info["references"].append({"identifier": ident, "reference_type": rtype, "resolution_status": status,
                                   "from_object_id": str(src_obj) if src_obj else None,
                                   "toc_node": ({"id": str(tnode), "title": title, "doc_number": docno}
                                                if tnode else None)})
        if tnode and str(tnode) not in in_scope and str(tnode) not in seen_nodes \
                and len(seen_nodes) < int(ec.get("max_references", 6)):
            seen_nodes.append(str(tnode))
    info["referenced_node_ids"] = seen_nodes
    if oids:
        types = ec.get("relationship_types")
        params = {"oids": oids, "n": int(ec.get("max_relationships", 20))}
        type_sql = ""
        if types:
            type_sql = " AND rel.relationship_type = ANY(:types)"
            params["types"] = list(types)
        rel_rows = s.execute(text(f"""
            WITH ents AS (SELECT DISTINCT entity_id FROM object_entities WHERE information_object_id = ANY(:oids))
            SELECT rel.relationship_type, rel.confidence, rel.verification_status,
                   se.id, se.entity_type, coalesce(se.canonical_identifier, se.canonical_name),
                   te.id, te.entity_type, coalesce(te.canonical_identifier, te.canonical_name), p.page_number
            FROM relationships rel
            JOIN entities se ON se.id = rel.source_entity_id JOIN entities te ON te.id = rel.target_entity_id
            LEFT JOIN pages p ON p.id = rel.page_id
            WHERE (rel.source_entity_id IN (SELECT entity_id FROM ents)
                   OR rel.target_entity_id IN (SELECT entity_id FROM ents)) {type_sql}
            ORDER BY rel.confidence DESC NULLS LAST LIMIT :n"""), params).all()
        for rtype, conf, vs, sid, stype, sname, tid, ttype, tname, pno in rel_rows:
            info["relationships"].append({
                "type": rtype, "confidence": conf, "verification_status": vs, "page_number": pno,
                "source": {"id": str(sid), "type": stype, "name": sname},
                "target": {"id": str(tid), "type": ttype, "name": tname}})
    return info


def group_by_node(results: list[dict]) -> dict:
    g = defaultdict(int)
    for r in results:
        if r.get("toc_node"):
            g[r["toc_node"]["id"]] += 1
    return dict(g)
