"""Cross-document list_all / aggregate questions -> structured SQL over entities, information objects,
TOC documents and references (with counts + occurrences). Optional TOC scope."""

from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict

from rapidfuzz import fuzz
from sqlalchemy import distinct, func, or_, select
from sqlalchemy.orm import Session

from eidos.db.models import (
    DocumentReference,
    DocumentVersion,
    Entity,
    InformationObject,
    ObjectEntity,
    Page,
    TocNode,
)
from eidos.query.retrieval import Scope
from eidos.query.vscope import is_multi, veq
from eidos.registry import get_ruleset
from eidos.registry.rules import evaluate

_KEYS = ("entity_types", "object_types", "object_subtypes", "doc_kinds", "node_types")


def _singular(word: str, rules: list[dict]) -> str:
    for r in rules:
        t = r.get("then") or {}
        suf = t.get("suffix")
        if suf and word.endswith(suf) and len(word) > len(suf) + 1:
            return word[: -len(suf)] + t.get("replace", "")
    return word


def resolve_target(s: Session, target: str, version_id, cfg: dict) -> dict:
    spec: dict = {k: [] for k in _KEYS}
    spec["references"] = False
    matched = []
    for out in evaluate(get_ruleset("query_target_types", s), {"target": target}):
        matched.append(out.get("_rule"))
        for k in _KEYS:
            for x in out.get(k) or []:
                if x not in spec[k]:
                    spec[k].append(x)
        spec["references"] = spec["references"] or bool(out.get("references"))
    if matched:
        spec["matched_by"] = {"rules": matched}
        return spec
    # fuzzy match against type names that exist in the database
    sing_rules = get_ruleset("query_singularize", s)
    words = [w for w in re.findall(r"[a-z0-9]+", target.lower())]
    phrase = " ".join(_singular(w, sing_rules) for w in words)
    last = _singular(words[-1], sing_rules) if words else ""
    min_ratio = float((cfg.get("list_all") or {}).get("min_type_match", 85))

    def names(col, where):
        q = select(col).where(col.is_not(None)).distinct()
        if where is not None:
            q = q.where(where)
        return [x for x in s.scalars(q) if x]

    vfilter_e = veq(Entity.document_version_id, version_id) if version_id else None
    vfilter_o = veq(InformationObject.document_version_id, version_id) if version_id else None
    vfilter_t = veq(TocNode.document_version_id, version_id) if version_id else None
    pools = {"entity_types": names(Entity.entity_type, vfilter_e) + names(Entity.entity_subtype, vfilter_e),
             "object_types": names(InformationObject.object_type, vfilter_o),
             "object_subtypes": names(InformationObject.object_subtype, vfilter_o),
             "doc_kinds": names(TocNode.doc_kind, vfilter_t)}
    for k, vals in pools.items():
        for v in set(vals):
            nv = v.lower().replace("_", " ")
            if max(fuzz.ratio(phrase, nv), fuzz.ratio(last, nv)) >= min_ratio:
                spec[k].append(v)
    spec["matched_by"] = {"fuzzy": phrase}
    return spec


def _scope_conds(scope: Scope | None):
    if scope is None or not scope.active:
        return []
    return [or_(InformationObject.toc_node_id.in_(scope.all_node_ids),
                InformationObject.page_id.in_(scope.page_ids or [uuid.uuid4()]))]


def _node_dict(n) -> dict | None:
    return {"id": str(n.id), "title": n.title, "doc_number": n.doc_number, "doc_kind": n.doc_kind} if n else None


def list_all(s: Session, target: str, version_id, cfg: dict, scope: Scope | None = None) -> tuple[list[dict], dict]:
    lc = cfg.get("list_all") or {}
    max_items, max_occ = int(lc.get("max_items", 200)), int(lc.get("max_occurrences_per_item", 10))
    spec = resolve_target(s, target, version_id, cfg)
    results: list[dict] = []
    agg: dict = {"target": target, "type_spec": spec, "by_type": {}, "entities": 0, "objects": 0,
                 "documents": 0, "references": 0}
    if version_id is None or is_multi(version_id):
        vq = select(DocumentVersion) if version_id is None else \
            select(DocumentVersion).where(veq(DocumentVersion.id, version_id))
        offsets = {v.id: v.page_offset or 0 for v in s.scalars(vq)}
    else:
        offsets = {version_id: (s.get(DocumentVersion, version_id).page_offset or 0)
                   if s.get(DocumentVersion, version_id) else 0}

    def pack(page):
        return page.pack_page_number or (offsets.get(page.document_version_id, 0) + page.page_number)

    # entities
    etypes = spec["entity_types"]
    listed_entity_ids: list = []
    if etypes:
        conds = [or_(Entity.entity_type.in_(etypes), Entity.entity_subtype.in_(etypes))]
        if version_id is not None:
            conds.append(or_(veq(Entity.document_version_id, version_id),
                             veq(InformationObject.document_version_id, version_id)))
        conds += _scope_conds(scope)
        q = (select(Entity, func.count(distinct(ObjectEntity.information_object_id)))
             .outerjoin(ObjectEntity, ObjectEntity.entity_id == Entity.id)
             .outerjoin(InformationObject, InformationObject.id == ObjectEntity.information_object_id)
             .where(*conds).group_by(Entity.id)
             .order_by(Entity.entity_type, Entity.canonical_identifier, Entity.canonical_name))
        rows = s.execute(q).all()
        if scope is not None and scope.active:
            rows = [r for r in rows if r[1] > 0]
        agg["entities"] = len(rows)
        listed_entity_ids = [e.id for e, _ in rows]
        by_type = Counter(e.entity_type for e, _ in rows)
        rows = rows[:max_items]
        occ: dict = defaultdict(list)
        if rows:
            oq = (select(ObjectEntity.entity_id, InformationObject, Page, TocNode)
                  .join(InformationObject, InformationObject.id == ObjectEntity.information_object_id)
                  .join(Page, Page.id == InformationObject.page_id)
                  .outerjoin(TocNode, TocNode.id == func.coalesce(InformationObject.toc_node_id, Page.toc_node_id))
                  .where(ObjectEntity.entity_id.in_([e.id for e, _ in rows]), *_scope_conds(scope))
                  .order_by(Page.page_number))
            if version_id is not None:
                oq = oq.where(veq(InformationObject.document_version_id, version_id))
            for eid, o, p, n in s.execute(oq):
                if len(occ[eid]) < max_occ:
                    occ[eid].append({"object_id": str(o.id), "object_type": o.object_type, "page_number": p.page_number,
                                     "pack_page_number": pack(p), "bbox": o.bbox_normalized, "toc_node": _node_dict(n),
                                     "image_uri": p.image_uri})
        for e, n_occ in rows:
            first = (occ.get(e.id) or [None])[0]
            results.append({
                "text": f"{e.entity_type} {e.canonical_identifier or ''} {e.canonical_name}".replace("  ", " ").strip(),
                "score": 1.0, "signals": {"structured": {"source": "entities"}},
                "object_id": first["object_id"] if first else None, "object_type": "entity",
                "object_subtype": e.entity_type, "entity_id": str(e.id), "table_row_id": None,
                "identifier": e.canonical_identifier, "name": e.canonical_name,
                "document_version_id": str(e.document_version_id) if e.document_version_id else None,
                "page_number": first["page_number"] if first else None,
                "pack_page_number": first["pack_page_number"] if first else None,
                "bbox": first["bbox"] if first else None, "toc_node": first["toc_node"] if first else None,
                "occurrence_count": int(n_occ), "occurrences": occ.get(e.id, []),
                "evidence": {"page_number": first["page_number"] if first else None,
                             "pack_page_number": first["pack_page_number"] if first else None,
                             "bbox_normalized": first["bbox"] if first else None,
                             "image_uri": first["image_uri"] if first else None},
            })
        agg["by_type"].update({f"entity:{k}": v for k, v in by_type.items()})

    # information objects (by type / subtype)
    otypes, osub = spec["object_types"], spec["object_subtypes"]
    if otypes or osub:
        conds = [or_(InformationObject.object_type.in_(otypes or ["\x00"]),
                     InformationObject.object_subtype.in_(osub or ["\x00"]))]
        if version_id is not None:
            conds.append(veq(InformationObject.document_version_id, version_id))
        conds += _scope_conds(scope)
        if listed_entity_ids:  # an object that is an occurrence of a listed entity is not counted twice
            conds.append(~InformationObject.id.in_(select(ObjectEntity.information_object_id)
                                                   .where(ObjectEntity.entity_id.in_(listed_entity_ids))))
        total = s.scalar(select(func.count()).select_from(InformationObject).where(*conds)) or 0
        agg["objects"] = total
        for t, c in s.execute(select(InformationObject.object_type, func.count()).where(*conds)
                              .group_by(InformationObject.object_type)):
            agg["by_type"][f"object:{t}"] = c
        q = (select(InformationObject, Page, TocNode).join(Page, Page.id == InformationObject.page_id)
             .outerjoin(TocNode, TocNode.id == func.coalesce(InformationObject.toc_node_id, Page.toc_node_id))
             .where(*conds).order_by(Page.page_number).limit(max(0, max_items - len(results))))
        for o, p, n in s.execute(q):
            results.append({
                "text": " ".join(x for x in (o.title, o.content_text) if x)[:500],
                "score": 1.0, "signals": {"structured": {"source": "information_objects"}},
                "object_id": str(o.id), "object_type": o.object_type, "object_subtype": o.object_subtype,
                "entity_id": None, "table_row_id": None, "document_version_id": str(o.document_version_id),
                "page_number": p.page_number, "pack_page_number": pack(p), "bbox": o.bbox_normalized,
                "toc_node": _node_dict(n),
                "evidence": {"page_id": str(p.id), "page_number": p.page_number, "pack_page_number": pack(p),
                             "bbox_normalized": o.bbox_normalized, "image_uri": p.image_uri},
            })

    # TOC documents by kind
    kinds, ntypes = spec["doc_kinds"], spec["node_types"]
    if kinds or ntypes:
        conds = [TocNode.doc_kind.in_(kinds)] if kinds else [TocNode.node_type.in_(ntypes)]
        if kinds:
            conds.append(TocNode.node_type.in_(["document", "subsection"]))
        if version_id is not None:
            conds.append(veq(TocNode.document_version_id, version_id))
        if scope is not None and scope.active:
            conds.append(TocNode.id.in_(scope.all_node_ids))
        nodes = list(s.scalars(select(TocNode).where(*conds).order_by(TocNode.order_index, TocNode.start_page)))
        agg["documents"] = len(nodes)
        for k, c in Counter(n.doc_kind or n.node_type for n in nodes).items():
            agg["by_type"][f"document:{k}"] = c
        for n in nodes[: max(0, max_items - len(results))]:
            results.append({
                "text": f"[{n.doc_number or ''}] {n.title}".replace("[] ", ""), "score": 1.0,
                "signals": {"structured": {"source": "toc_nodes"}}, "object_id": None, "object_type": "toc_node",
                "object_subtype": n.doc_kind, "entity_id": None, "table_row_id": None,
                "document_version_id": str(n.document_version_id), "page_number": n.start_page,
                "pack_page_number": n.pack_start_page, "bbox": None, "toc_node": _node_dict(n),
                "evidence": {"page_number": n.start_page, "pack_page_number": n.pack_start_page,
                             "toc_page_number": n.toc_page_number, "bbox_normalized": n.toc_bbox_normalized,
                             "verification_status": n.verification_status},
            })

    # references
    if spec.get("references"):
        q = (select(DocumentReference.referenced_identifier, DocumentReference.reference_type, func.count())
             .join(Page, Page.id == DocumentReference.source_page_id)
             .group_by(DocumentReference.referenced_identifier, DocumentReference.reference_type)
             .order_by(func.count().desc()))
        if version_id is not None:
            q = q.where(veq(Page.document_version_id, version_id))
        if scope is not None and scope.active:
            q = q.where(Page.id.in_(scope.page_ids or [uuid.uuid4()]))
        refs = s.execute(q).all()
        agg["references"] = len(refs)
        for ident, rtype, c in refs[: max(0, max_items - len(results))]:
            results.append({"text": f"{rtype}: {ident}", "score": 1.0, "signals": {"structured": {"source": "references"}},
                            "object_id": None, "object_type": "document_reference", "object_subtype": rtype,
                            "entity_id": None, "table_row_id": None, "identifier": ident, "occurrence_count": c,
                            "page_number": None, "pack_page_number": None, "bbox": None, "toc_node": None,
                            "evidence": {}})

    agg["total"] = agg["entities"] + agg["objects"] + agg["documents"] + agg["references"]
    return results, agg


def structured_answer(intent: str, target: str, agg: dict, results: list[dict]) -> str:
    if not agg.get("total"):
        checked = [x for k in _KEYS for x in (agg["type_spec"].get(k) or [])]
        return (f"No {target} were found in the extracted structured data. "
                f"(Checked types: {', '.join(checked) or 'none matched'}.)")
    parts = []
    for label, key in (("entities", "entities"), ("extracted items", "objects"), ("documents", "documents"),
                       ("referenced identifiers", "references")):
        if agg.get(key):
            parts.append(f"{agg[key]} {label}")
    head = f"Found {agg['total']} {target}" + (f" ({', '.join(parts)})" if len(parts) > 1 else "") + "."
    if intent == "aggregate":
        by = ", ".join(f"{k.split(':', 1)[1]}: {v}" for k, v in sorted(agg["by_type"].items(), key=lambda x: -x[1])[:10])
        return head + (f" By type: {by}." if by else "")
    names = []
    for r in results[:30]:
        label = r.get("identifier") or (r["toc_node"]["doc_number"] if r.get("object_type") == "toc_node"
                                        and r.get("toc_node") else None) or r["text"][:60]
        loc = f" (p.{r['pack_page_number']})" if r.get("pack_page_number") else ""
        names.append(f"{label}{loc}")
    more = f" ... and {len(results) - 30} more" if len(results) > 30 else ""
    return head + " " + "; ".join(names) + more
