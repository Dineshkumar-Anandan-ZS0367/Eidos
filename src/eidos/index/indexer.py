"""index stage: representations (ruleset `index_representations`) -> embeddings -> Qdrant + vector_index_references.

Idempotent: point id = uuid5(namespace, f"{collection}:{representation}:{source_id}:{model}"); a point whose
content hash (text + payload + model) is unchanged is skipped; points of this version that are no longer
produced (re-extracted objects get new ids) are purged from Qdrant.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime

from qdrant_client import models
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from eidos.db.models import (
    DocumentVersion,
    Entity,
    ExtractedTable,
    InformationObject,
    ObjectEntity,
    Page,
    Region,
    TableRow,
    TocNode,
    VectorIndexReference,
)
from eidos.db.session import session_scope
from eidos.index.config import area_settings, normalize_identifier
from eidos.index.embedder import Embedder, embedding_batch_size, get_embedder
from eidos.index.enrich import _node_pages
from eidos.index.qdrant_store import ensure_collection, get_client, make_filter, match, point_id, scroll_ids
from eidos.index.text import content_hash, flatten_structured, render, truncate
from eidos.pipeline.stages import StageResult
from eidos.registry import get_ruleset
from eidos.registry.rules import matches

log = logging.getLogger(__name__)


@dataclass
class Rep:
    collection: str
    representation: str
    source_id: str
    text: str
    payload: dict
    information_object_id: uuid.UUID | None = None
    toc_node_id: uuid.UUID | None = None
    entity_id: uuid.UUID | None = None
    point_id: str = ""
    hash: str = ""
    extra: dict = field(default_factory=dict)


class TocIndex:
    """TOC node lookups for a version: ancestors, section titles, context strings."""

    def __init__(self, nodes: list[TocNode]):
        self.by_id = {n.id: n for n in nodes}

    def chain(self, nid) -> list[TocNode]:
        out, cur, guard = [], self.by_id.get(nid), 0
        while cur is not None and guard < 50:
            out.append(cur)
            cur = self.by_id.get(cur.parent_id) if cur.parent_id else None
            guard += 1
        return out

    def ids(self, nid) -> list[str]:
        return [str(n.id) for n in self.chain(nid)]

    def section(self, nid) -> TocNode | None:
        for n in self.chain(nid)[1:]:
            if n.node_type == "section":
                return n
        return None

    def doc_node(self, nid) -> TocNode | None:
        """Nearest node carrying a doc number (or the node itself)."""
        ch = self.chain(nid)
        for n in ch:
            if n.doc_number:
                return n
        return ch[0] if ch else None


def _context(tpl: str, toc: TocIndex, nid, section_path) -> str:
    n = toc.by_id.get(nid)
    if n is None:
        return ""
    d = toc.doc_node(nid) or n
    sp = section_path
    if isinstance(sp, list):
        sp = " > ".join(str(x) for x in sp if x)
    sec = toc.section(nid)
    vars_ = {"doc_number": d.doc_number or "", "toc_title": " ".join((n.title or "").split()),
             "section_title": sec.title if sec else "", "section_suffix": f" > {sp}" if sp else ""}
    return re.sub(r"^\[\]\s*", "", render(tpl, vars_))


def _rules_for(rules: list[dict], data: dict) -> list[dict]:
    """All matching rules (priority order); stop rules end evaluation; fallback rules only if nothing matched."""
    out, fallbacks = [], []
    for _, r in sorted(enumerate(rules), key=lambda t: (t[1].get("priority", 100), t[0])):
        if not matches(r.get("when"), data):
            continue
        then = dict(r.get("then") or {})
        then["_rule"] = r.get("id")
        (fallbacks if r.get("fallback") else out).append(then)
        if r.get("stop"):
            break
    if any(t.get("skip") for t in out):
        return []
    return out or fallbacks[:1]


def _columns(header_structure) -> str:
    hs = header_structure or {}
    if isinstance(hs, dict):
        cols = hs.get("columns") or hs.get("headers") or hs.get("header") or list(hs.keys())
    else:
        cols = hs
    if isinstance(cols, list):
        return ", ".join(str(c) for c in cols if c not in (None, ""))
    return str(cols)


def _row_text(row_data) -> str:
    if isinstance(row_data, dict):
        cells = row_data.get("cells") if set(row_data) == {"cells"} else None
        if cells is not None:
            return " | ".join(str(c) for c in cells if c not in (None, ""))
        return "; ".join(f"{k}: {v}" for k, v in row_data.items() if v not in (None, ""))
    if isinstance(row_data, list):
        return " | ".join(str(c) for c in row_data if c not in (None, ""))
    return str(row_data or "")


def build_representations(s: Session, version_id: uuid.UUID, cfg: dict, model: str,
                          page_numbers: list[int] | None = None) -> tuple[list[Rep], list[Rep]]:
    v = s.get(DocumentVersion, version_id)
    text_col, toc_col = cfg["text_collection"], cfg["toc_collection"]
    ns = cfg["point_namespace"]
    max_chars, max_pl = int(cfg.get("max_text_chars", 2000)), int(cfg.get("max_payload_text_chars", 1000))
    ctx_tpl = cfg.get("context_template", "[{doc_number}] {toc_title}{section_suffix}")
    # residual_text objects of the coverage stage (word accounting) are indexed by coverage.yaml's extra rules
    rules = get_ruleset("index_representations", s) + get_ruleset("coverage_index_representations", s)
    nodes = list(s.scalars(select(TocNode).where(TocNode.document_version_id == version_id)
                           .order_by(TocNode.depth, TocNode.order_index, TocNode.id)))
    toc = TocIndex(nodes)
    page_rows = s.execute(select(Page.id, Page.page_number, Page.toc_node_id)
                          .where(Page.document_version_id == version_id)).all()
    page_node = _node_pages(nodes, page_rows)
    pages = {p.id: p for p in s.scalars(select(Page).where(Page.document_version_id == version_id))}
    regions = {r[0]: r for r in s.execute(select(Region.id, Region.is_boilerplate, Region.crop_uri, Region.region_type)
                                          .where(Region.document_version_id == version_id))}
    base = {"document_id": str(v.document_id), "document_version_id": str(version_id),
            "embedding_model": model, "payload_version": int(cfg.get("payload_version", 1))}

    def toc_payload(nid) -> dict:
        n = toc.by_id.get(nid)
        if n is None:
            return {"toc_node_id": None, "toc_node_ids": []}
        d = toc.doc_node(nid) or n
        return {"toc_node_id": str(n.id), "toc_node_ids": toc.ids(nid), "section_key": n.section_key,
                "doc_kind": n.doc_kind, "doc_number": d.doc_number, "toc_title": n.title}

    def page_payload(pid) -> dict:
        p = pages.get(pid)
        if p is None:
            return {}
        return {"page_id": str(p.id), "page_number": p.page_number,
                "pack_page_number": p.pack_page_number or ((v.page_offset or 0) + p.page_number),
                "source_asset_uri": p.image_uri}

    def make(rep_name, source_id, text, payload, **ids) -> Rep:
        text = truncate(text, max_chars)
        pl = {**base, **payload, "representation": rep_name, "content_text": truncate(text, max_pl)}
        pid = point_id(ns, text_col, rep_name, source_id, model)
        return Rep(text_col, rep_name, str(source_id), text, pl, point_id=pid,
                   hash=content_hash(text, pl, model), **ids)

    text_reps: list[Rep] = []
    q = select(InformationObject).where(InformationObject.document_version_id == version_id)
    if page_numbers:
        q = q.join(Page, Page.id == InformationObject.page_id).where(Page.page_number.in_(page_numbers))
    table_objs: dict[uuid.UUID, tuple] = {}
    for io in s.scalars(q.order_by(InformationObject.id)).yield_per(1000):
        nid = io.toc_node_id or page_node.get(io.page_id)
        reg = regions.get(io.region_id) if io.region_id else None
        page = pages.get(io.page_id)
        data = {"source": "object", "object_type": io.object_type, "object_subtype": io.object_subtype,
                "discipline": io.discipline, "extraction_method": io.extraction_method,
                "doc_kind": toc.by_id[nid].doc_kind if nid in toc.by_id else None,
                "text_chars": len(io.content_text or ""), "is_boilerplate": bool(reg[1]) if reg else False,
                "page_family": page.page_family if page else None,
                "region_type": reg[3] if reg else None}
        applied = _rules_for(rules, data)
        if not applied:
            continue
        md = io.metadata_ or {}
        sc = io.structured_content or {}
        structured_text = "\n".join(flatten_structured(sc))
        # producers store the clause hierarchy in structured_content (docling stage); metadata is a fallback
        section_path = sc.get("section_path") or md.get("section_path") or md.get("heading_path")
        vars_ = {"context": _context(ctx_tpl, toc, nid, section_path),
                 "title": io.title or "", "title_line": (io.title + "\n") if io.title else "",
                 "content_text": io.content_text or "", "structured_text": structured_text,
                 "object_type": io.object_type, "object_subtype": io.object_subtype or ""}
        payload = {**toc_payload(nid), **page_payload(io.page_id),
                   "region_id": str(io.region_id) if io.region_id else None,
                   "information_object_id": str(io.id), "entity_id": None,
                   "object_type": io.object_type, "object_subtype": io.object_subtype,
                   "discipline": io.discipline, "extraction_method": io.extraction_method,
                   "verification_status": io.verification_status, "confidence": io.confidence,
                   "bbox_normalized": io.bbox_normalized, "crop_uri": reg[2] if reg else None}
        for r in applied:
            rep_name = render(r.get("representation", "text"), vars_) or "text"
            pl = {**payload, "source_type": r.get("source_type", "text")}
            if r.get("expand") == "table_rows":
                table_objs[io.id] = (r, vars_, pl, rep_name)
                continue
            if "{table_" in r.get("template", ""):  # template wants table metadata
                t = s.scalar(select(ExtractedTable).where(ExtractedTable.information_object_id == io.id).limit(1))
                if t is not None:
                    vars_ = {**vars_, "table_summary": t.table_summary or "",
                             "table_columns": _columns(t.header_structure), "title": io.title or t.title or ""}
            text = render(r.get("template", "{context}\n{content_text}"), vars_)
            body = text.replace(vars_["context"], "", 1).strip()
            if len(body) < int(r.get("min_chars", 1)):
                continue
            text_reps.append(make(rep_name, io.id, text, pl, information_object_id=io.id,
                                  toc_node_id=uuid.UUID(pl["toc_node_id"]) if pl.get("toc_node_id") else None))

    # table rows (one point per row, never per cell)
    max_rows = int(cfg.get("max_table_rows_per_table", 500))
    for io_id, (r, vars_, pl, rep_name) in table_objs.items():
        for t in s.scalars(select(ExtractedTable).where(ExtractedTable.information_object_id == io_id)):
            rows = s.scalars(select(TableRow).where(TableRow.table_id == t.id, TableRow.row_type != "header")
                             .order_by(TableRow.row_index).limit(max_rows))
            for row in rows:
                rt = _row_text(row.row_data)
                if len(rt.strip()) < int(r.get("min_chars", 1)):
                    continue
                text = render(r.get("template", "{context}\n{row_text}"),
                              {**vars_, "row_text": rt, "title": vars_["title"] or t.title or ""})
                rpl = {**pl, "table_id": str(t.id), "table_row_id": str(row.id), "row_index": row.row_index,
                       "bbox_normalized": row.normalized_bbox or pl.get("bbox_normalized")}
                text_reps.append(make(rep_name, row.id, text, rpl, information_object_id=io_id,
                                      toc_node_id=uuid.UUID(pl["toc_node_id"]) if pl.get("toc_node_id") else None))

    # entities (summaries; payload points at the first occurrence)
    if cfg.get("index_entities", True):
        occ_q = (select(ObjectEntity.entity_id, InformationObject.id, InformationObject.page_id,
                        InformationObject.toc_node_id, InformationObject.region_id, InformationObject.bbox_normalized)
                 .join(InformationObject, InformationObject.id == ObjectEntity.information_object_id)
                 .where(InformationObject.document_version_id == version_id))
        if page_numbers:
            occ_q = occ_q.join(Page, Page.id == InformationObject.page_id).where(Page.page_number.in_(page_numbers))
        first_occ: dict = {}
        n_occ: Counter = Counter()
        for eid, oid, pid, tid, rid, bbox in s.execute(occ_q.order_by(InformationObject.created_at)):
            n_occ[eid] += 1
            first_occ.setdefault(eid, (oid, pid, tid, rid, bbox))
        ent_ids = set(first_occ)
        if not page_numbers:
            ent_ids |= set(s.scalars(select(Entity.id).where(Entity.document_version_id == version_id)))
        ent_list = list(ent_ids)
        for i in range(0, len(ent_list), 1000):
            for e in s.scalars(select(Entity).where(Entity.id.in_(ent_list[i:i + 1000]))):
                oid, pid, tid, rid, bbox = first_occ.get(e.id, (None, None, None, None, None))
                nid = tid or page_node.get(pid)
                data = {"source": "entity", "entity_type": e.entity_type, "entity_subtype": e.entity_subtype,
                        "text_chars": len(e.canonical_name or "")}
                for r in _rules_for(rules, data):
                    vars_ = {"context": _context(ctx_tpl, toc, nid, None), "entity_type": e.entity_type,
                             "canonical_identifier": e.canonical_identifier or "", "canonical_name": e.canonical_name,
                             "description": e.description or "",
                             "attributes_text": "; ".join(flatten_structured(e.attributes or {}))}
                    text = render(r.get("template", "{entity_type} {canonical_name}"), vars_)
                    pl = {**toc_payload(nid), **page_payload(pid), "region_id": str(rid) if rid else None,
                          "information_object_id": None, "entity_id": str(e.id),
                          "occurrence_object_id": str(oid) if oid else None,
                          "object_type": "entity", "object_subtype": e.entity_type, "discipline": e.discipline,
                          "extraction_method": "graph", "verification_status": e.resolution_status,
                          "source_type": r.get("source_type", "structured"), "bbox_normalized": bbox,
                          "canonical_identifier": e.canonical_identifier, "occurrences": n_occ.get(e.id, 0)}
                    text_reps.append(make(render(r.get("representation", "entity"), vars_), e.id, text, pl,
                                          entity_id=e.id))

    # TOC collection: one point per node
    toc_reps: list[Rep] = []
    toc_tpl = cfg.get("toc_template", "[{doc_number}] {title}\n{summary}")
    for n in nodes:
        sec = toc.section(n.id)
        text = render(toc_tpl, {"doc_number": n.doc_number or "", "title": " ".join((n.title or "").split()),
                                "doc_kind": (n.doc_kind or "").replace("_", " "),
                                "section_title": sec.title if sec else "",
                                "key_terms": ", ".join(str(k) for k in (n.key_terms or [])),
                                "summary": n.summary or ""})
        text = re.sub(r"^\[\]\s*", "", truncate(text, max_chars))
        pl = {**base, "toc_node_id": str(n.id), "toc_node_ids": toc.ids(n.id), "node_type": n.node_type,
              "doc_number": n.doc_number, "doc_number_normalized": normalize_identifier(n.doc_number) or None,
              "title": n.title, "doc_kind": n.doc_kind, "discipline": n.discipline, "section_key": n.section_key,
              "start_page": n.start_page, "end_page": n.end_page, "in_file": n.in_file,
              "verification_status": n.verification_status, "source_type": "toc", "representation": "toc_entry",
              "content_text": truncate(text, max_pl)}
        pid = point_id(ns, toc_col, "toc_entry", n.id, model)
        toc_reps.append(Rep(toc_col, "toc_entry", str(n.id), text, pl, toc_node_id=n.id, point_id=pid,
                            hash=content_hash(text, pl, model)))
    return text_reps, toc_reps


def run_index(version_id: uuid.UUID, page_numbers: list[int] | None = None, force: bool = False,
              overrides: dict | None = None, embedder: Embedder | None = None) -> StageResult:
    with session_scope() as s:
        cfg = area_settings("index", s, version_id=version_id, overrides=overrides)
        if s.get(DocumentVersion, version_id) is None:
            return StageResult(ok=False, message=f"document version {version_id} not found")
        emb = embedder or get_embedder(cfg.get("embedding_provider", "default_embedding"), s)
        batch = embedding_batch_size(cfg.get("embedding_provider", "default_embedding"), s)
        text_reps, toc_reps = build_representations(s, version_id, cfg, emb.model_name, page_numbers)

    client = get_client()
    kw, ints = cfg.get("payload_keyword_fields", []), cfg.get("payload_integer_fields", [])
    for col in (cfg["text_collection"], cfg["toc_collection"]):
        ensure_collection(client, col, emb.dim, emb.distance, kw, ints)

    counts: Counter = Counter({"representations": 0, "embedded": 0, "skipped_unchanged": 0, "deleted_stale": 0})
    for reps in (text_reps, toc_reps):
        # dedupe (same point id twice in one run -> keep last)
        uniq = {r.point_id: r for r in reps}
        reps[:] = list(uniq.values())
        counts["representations"] += len(reps)
        with session_scope() as s:
            existing: dict[str, str] = {}
            ids = [uuid.UUID(r.point_id) for r in reps]
            for i in range(0, len(ids), 2000):
                for pid, h in s.execute(select(VectorIndexReference.qdrant_point_id, VectorIndexReference.content_hash)
                                        .where(VectorIndexReference.qdrant_point_id.in_(ids[i:i + 2000]))):
                    existing[str(pid)] = h
        todo = [r for r in reps if force or existing.get(r.point_id) != r.hash]
        counts["skipped_unchanged"] += len(reps) - len(todo)
        for i in range(0, len(todo), max(1, int(cfg.get("upsert_batch_size", 128)))):
            chunk = todo[i:i + int(cfg.get("upsert_batch_size", 128))]
            vecs: list[list[float]] = []
            for j in range(0, len(chunk), max(1, batch)):
                vecs.extend(emb.embed([r.text for r in chunk[j:j + batch]]))
            client.upsert(chunk[0].collection, points=[
                models.PointStruct(id=r.point_id, vector=vec, payload=r.payload) for r, vec in zip(chunk, vecs)])
            _write_refs(chunk, emb.model_name, int(cfg.get("payload_version", 1)))
            counts["embedded"] += len(chunk)
            for r in chunk:
                counts[f"rep:{r.representation}"] += 1

    if cfg.get("purge_stale_points", True):
        flt_v = [match("document_version_id", version_id)]
        targets = [(cfg["text_collection"], {r.point_id for r in text_reps})]
        if page_numbers:
            flt_v.append(models.FieldCondition(key="page_number", match=models.MatchAny(any=list(page_numbers))))
        else:
            targets.append((cfg["toc_collection"], {r.point_id for r in toc_reps}))
        for col, keep in targets:
            stale = scroll_ids(client, col, make_filter(flt_v)) - keep
            if stale:
                stale_l = sorted(stale)
                for i in range(0, len(stale_l), 1000):
                    client.delete(col, points_selector=models.PointIdsList(points=stale_l[i:i + 1000]))
                with session_scope() as s:
                    s.execute(delete(VectorIndexReference).where(
                        VectorIndexReference.qdrant_collection == col,
                        VectorIndexReference.qdrant_point_id.in_([uuid.UUID(x) for x in stale_l])))
                counts["deleted_stale"] += len(stale)

    by_rep = {k.removeprefix("rep:"): v for k, v in counts.items() if k.startswith("rep:")}
    out = {k: v for k, v in counts.items() if not k.startswith("rep:")}
    out.update({"text_points": len(text_reps), "toc_points": len(toc_reps), "embedded_by_representation": by_rep,
                "embedding_model": emb.model_name})
    msg = (f"Search index ready: {len(text_reps)} content entries and {len(toc_reps)} TOC entries "
           f"({out.get('embedded', 0)} embedded now, {out.get('skipped_unchanged', 0)} unchanged"
           f"{', ' + str(out['deleted_stale']) + ' stale removed' if out.get('deleted_stale') else ''}).")
    return StageResult(ok=True, counts=out, message=msg)


def _write_refs(chunk: list[Rep], model: str, payload_version: int) -> None:
    now = datetime.now(UTC)
    rows = [{"id": uuid.uuid4(), "information_object_id": r.information_object_id, "toc_node_id": r.toc_node_id,
             "entity_id": r.entity_id, "qdrant_collection": r.collection, "qdrant_point_id": uuid.UUID(r.point_id),
             "vector_type": "text", "representation": r.representation[:64], "model_name": model,
             "payload_version": payload_version, "content_hash": r.hash, "indexing_status": "indexed",
             "indexed_at": now} for r in chunk]
    with session_scope() as s:
        stmt = pg_insert(VectorIndexReference).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["qdrant_collection", "qdrant_point_id"],
            set_={k: getattr(stmt.excluded, k) for k in ("information_object_id", "toc_node_id", "entity_id",
                                                         "representation", "model_name", "payload_version",
                                                         "content_hash", "indexing_status", "indexed_at")})
        s.execute(stmt)
