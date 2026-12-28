"""Knowledge-base lookup (contract docs/RAG_CONTRACTS.md).

    kb_lookup(term, version_ids, include_other_versions=False, limit=10) -> [
        {id, concept, label, kind, normalized_label, aliases, domains, status, scope, scope_id,
         applicability, candidate_reference,
         definitions: [{text, exact_text, extraction_method,
                        source: {version, document_version_id, page_id, page_number, region_id, bbox, object_id}}]}]

Matches the normalized label exactly, then label substrings, then definition text. Entries of the given versions
come first; with include_other_versions entries of other versions follow, always as candidate_reference=True
(their applicability shows where they come from - never treat them as this document's definition).
Read-only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from eidos.db.models import KbConcept, KbSource, Page
from eidos.db.session import session_scope
from eidos.kb import normalize_definition, normalize_label


def _esc(t: str) -> str:
    return t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like(t: str) -> str:
    return "%" + _esc(t) + "%"


def _uuids(xs: Iterable) -> list[uuid.UUID]:
    out = []
    for x in xs or []:
        try:
            out.append(x if isinstance(x, uuid.UUID) else uuid.UUID(str(x)))
        except ValueError:
            continue
    return out


def kb_lookup(term: str, version_ids: Iterable, include_other_versions: bool = False, limit: int = 10,
              s: Session | None = None) -> list[dict]:
    if s is None:
        with session_scope() as sess:
            return kb_lookup(term, version_ids, include_other_versions, limit, s=sess)
    nl, nd = normalize_label(term), normalize_definition(term)
    if not nl and not nd:
        return []
    vids = _uuids(version_ids)
    if not vids and not include_other_versions:
        return []
    by_def = select(KbSource.concept_id).where(KbSource.normalized_definition.ilike(_like(nd), escape="\\")) \
        if nd else None
    conds = [KbConcept.normalized_label == nl, KbConcept.normalized_label.ilike(_like(nl), escape="\\"),
             KbConcept.label.ilike(_like(term.strip()), escape="\\")]
    if by_def is not None:
        conds.append(KbConcept.id.in_(by_def))
    in_scope = KbConcept.scope_id.in_(vids) if vids else None
    q = select(KbConcept).where(or_(*conds))
    if not include_other_versions:
        q = q.where(in_scope)
    rank = case((KbConcept.normalized_label == nl, 0),
                (KbConcept.normalized_label.ilike(_esc(nl) + "%", escape="\\"), 1),
                (KbConcept.normalized_label.ilike(_like(nl), escape="\\"), 2), else_=3)
    order = [rank, func.length(KbConcept.normalized_label), KbConcept.normalized_label, KbConcept.id]
    if in_scope is not None:
        order.insert(0, case((in_scope, 0), else_=1))
    concepts = list(s.scalars(q.order_by(*order).limit(max(1, int(limit)))))
    if not concepts:
        return []
    src_rows = s.execute(select(KbSource, Page.page_number).outerjoin(Page, Page.id == KbSource.page_id)
                         .where(KbSource.concept_id.in_([c.id for c in concepts]))
                         .order_by(KbSource.concept_id, Page.page_number, KbSource.id)).all()
    by_concept: dict = {}
    for src, page_number in src_rows:
        by_concept.setdefault(src.concept_id, []).append({
            "text": src.definition_text or src.exact_text, "exact_text": src.exact_text,
            "extraction_method": src.extraction_method,
            "source": {"version": str(src.document_version_id), "document_version_id": str(src.document_version_id),
                       "page_id": str(src.page_id) if src.page_id else None, "page_number": page_number,
                       "region_id": str(src.region_id) if src.region_id else None, "bbox": src.bbox,
                       "object_id": str(src.object_id) if src.object_id else None}})
    vset = set(vids)
    return [{"id": str(c.id), "concept": c.label, "label": c.label, "kind": c.kind,
             "normalized_label": c.normalized_label, "aliases": list(c.aliases or []), "domains": list(c.domains or []),
             "status": c.status, "scope": c.scope, "scope_id": str(c.scope_id) if c.scope_id else None,
             "applicability": dict(c.applicability or {}), "candidate_reference": c.scope_id not in vset,
             "definitions": by_concept.get(c.id, [])} for c in concepts]
